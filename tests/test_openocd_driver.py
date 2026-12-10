from pathlib import Path

import pytest

from probe_auto_dload.drivers.base import CommandResult
from probe_auto_dload.drivers.openocd import OpenOcdDriver, infer_openocd_target_cfg
from probe_auto_dload.models import CommonConfig, ConfigValidationError
from probe_auto_dload.registry import DriverRegistry


class FakeOpenOcdRunner:
    """System-boundary fake capturing OpenOCD CLI arguments."""

    def __init__(self, *, target_present: bool = True, fail_flash: bool = False) -> None:
        self.target_present = target_present
        self.fail_flash = fail_flash
        self.calls: list[list[str]] = []

    def run(self, args: list[str], *, timeout_sec: float = 60.0) -> CommandResult:
        self.calls.append(list(args))
        joined = " ".join(args)
        if not self.target_present:
            return CommandResult(
                returncode=1,
                stdout="",
                stderr="Error: Error connecting DP: cannot read IDR\n",
            )
        if self.fail_flash and "flash write_image" in joined:
            return CommandResult(
                returncode=1,
                stdout="",
                stderr="Error: flash write algorithm aborted by target\n",
            )
        return CommandResult(
            returncode=0,
            stdout="Info : stm32f4x.cpu: Cortex-M4 r0p1 processor detected\nwrote 32768 bytes\n",
            stderr="",
        )


def test_openocd_infers_target_cfg_and_brace_quotes_windows_paths_with_spaces(
    tmp_path: Path,
) -> None:
    fw_dir = tmp_path / "build output"
    fw_dir.mkdir()
    boot = fw_dir / "boot loader.bin"
    app_elf = fw_dir / "main app.elf"
    boot.write_bytes(b"\x01\x02\x03\x04")
    app_elf.write_bytes(b"\x7fELF")

    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F407VGT6",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "sector",
            "firmwares": [
                {"path": str(boot), "address": "0x08000000", "enabled": True},
                {"path": str(app_elf), "enabled": True},
            ],
        },
        check_files_exist=True,
    )

    runner = FakeOpenOcdRunner(target_present=True)
    driver = OpenOcdDriver(
        command_runner=runner,
        executable_finder=lambda _: "D:/tools/openocd/bin/openocd.exe",
    )
    registry = DriverRegistry()
    registry.register(driver)

    cfg = registry.normalize_driver_config(
        driver,
        {
            "interface_cfg": "interface/cmsis-dap.cfg",
            "target_cfg": "",  # auto-inferred from STM32F407VGT6 -> target/stm32f4x.cfg
            "adapter_serial": "DAP9988",
            "reset_config": "connect_assert_srst",
            "verify_after_flash": True,
            "reset_after_flash": True,
        },
    )
    driver.validate_driver_config(common, cfg, check_files_exist=True)

    presence = driver.probe_target(common, cfg)
    assert presence.connected is True
    probe_args = " ".join(runner.calls[0])
    assert "interface/cmsis-dap.cfg" in probe_args
    assert "target/stm32f4x.cfg" in probe_args
    assert "transport select swd" in probe_args
    assert "adapter speed 4000" in probe_args
    assert "adapter serial DAP9988" in probe_args

    res = driver.erase_and_flash(common, cfg)
    assert res.success is True
    assert len(res.flashed_files) == 2

    flash_cmd = " ".join(runner.calls[1])
    boot_posix = boot.as_posix()
    elf_posix = app_elf.as_posix()
    assert f"flash write_image erase unlock {{{boot_posix}}} 0x08000000" in flash_cmd
    assert f"flash write_image erase unlock {{{elf_posix}}}" in flash_cmd
    assert f"verify_image {{{boot_posix}}} 0x08000000" in flash_cmd
    assert f"verify_image {{{elf_posix}}}" in flash_cmd
    assert "reset run" in flash_cmd
    assert "shutdown" in flash_cmd


def test_openocd_chip_erase_erases_all_banks_before_writing_without_redundant_sector_erase(
    tmp_path: Path,
) -> None:
    fw = tmp_path / "app.bin"
    fw.write_bytes(b"\xaa\xbb\xcc\xdd")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "nRF52840_xxAA",
            "protocol": "swd",
            "speed_khz": 2000,
            "erase_mode": "chip",
            "firmwares": [{"path": str(fw), "address": "0x00000000"}],
        },
        check_files_exist=True,
    )

    runner = FakeOpenOcdRunner(target_present=True)
    driver = OpenOcdDriver(
        command_runner=runner,
        executable_finder=lambda _: "D:/tools/openocd/bin/openocd.exe",
    )
    registry = DriverRegistry()
    registry.register(driver)
    cfg = registry.normalize_driver_config(driver, {"verify_after_flash": False})

    res = driver.erase_and_flash(common, cfg)
    assert res.success is True
    flash_cmd = " ".join(runner.calls[0])
    assert "target/nrf52.cfg" in flash_cmd
    assert "flash erase_sector $b 0 last" in flash_cmd
    assert f"flash write_image unlock {{{fw.as_posix()}}} 0x00000000" in flash_cmd
    assert "verify_image" not in flash_cmd


def test_openocd_requires_explicit_target_cfg_when_mcu_family_cannot_be_inferred(
    tmp_path: Path,
) -> None:
    assert infer_openocd_target_cfg("STM32H743VIT6") == "target/stm32h7x.cfg"
    assert infer_openocd_target_cfg("UnknownVendor9999") is None

    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "UnknownVendor9999",
            "protocol": "jtag",
            "speed_khz": 1000,
            "erase_mode": "sector",
            "firmwares": [{"path": str(fw)}],
        },
        check_files_exist=True,
    )

    driver = OpenOcdDriver(executable_finder=lambda _: "openocd")
    registry = DriverRegistry()
    registry.register(driver)
    cfg = registry.normalize_driver_config(driver, {"target_cfg": ""})

    with pytest.raises(ConfigValidationError, match="target_cfg"):
        driver.validate_driver_config(common, cfg, check_files_exist=True)


def test_openocd_omits_address_offset_for_hex_or_elf_even_if_address_field_populated(
    tmp_path: Path,
) -> None:
    led_hex = tmp_path / "LED.hex"
    led_hex.write_text(":020000040800F2\n:00000001FF\n", encoding="utf-8")
    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F103ZE",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "sector",
            "firmwares": [{"path": str(led_hex), "address": "0x08000000"}],
        },
        check_files_exist=True,
    )
    runner = FakeOpenOcdRunner(target_present=True)
    driver = OpenOcdDriver(command_runner=runner, executable_finder=lambda _: "openocd")
    registry = DriverRegistry()
    registry.register(driver)
    cfg = registry.normalize_driver_config(driver, {"verify_after_flash": True})

    res = driver.erase_and_flash(common, cfg)
    assert res.success is True
    flash_cmd = " ".join(runner.calls[0])
    assert f"flash write_image erase unlock {{{led_hex.as_posix()}}}" in flash_cmd
    assert f"{{{led_hex.as_posix()}}} 0x08000000" not in flash_cmd
