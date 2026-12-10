from pathlib import Path
from typing import Any

import pytest

from probe_auto_dload.drivers.base import CommandResult
from probe_auto_dload.drivers.pyocd_driver import PyOcdDriver, convert_srecord_to_intel_hex
from probe_auto_dload.models import CommonConfig
from probe_auto_dload.registry import DriverRegistry


class FakePyOcdApiGateway:
    """System-boundary fake for pyOCD Python SDK operations."""

    def __init__(self, *, target_present: bool = True, fail_commit: bool = False) -> None:
        self.target_present = target_present
        self.fail_commit = fail_commit
        self.events: list[tuple[Any, ...]] = []

    def probe(
        self, *, unique_id: str | None, options: dict[str, Any]
    ) -> tuple[bool, str, str | None]:
        self.events.append(("probe", unique_id, dict(options)))
        if not self.target_present:
            return False, "No target DP response on SWD", None
        return True, "Connected to Cortex-M4 (stm32f407vg)", "stm32f407vg"

    def flash(
        self,
        *,
        unique_id: str | None,
        options: dict[str, Any],
        erase_mode: str,
        files: list[tuple[str, str, int | None]],
        smart_flash: bool,
        trust_crc: bool,
        keep_unwritten: bool,
        reset_after: bool,
    ) -> None:
        self.events.append(
            (
                "flash",
                unique_id,
                dict(options),
                erase_mode,
                list(files),
                smart_flash,
                trust_crc,
                keep_unwritten,
                reset_after,
            )
        )
        if self.fail_commit:
            raise RuntimeError("SWD transfer fault during page program")


class FakePyOcdCliRunner:
    """System-boundary fake capturing pyocd CLI invocations."""

    def __init__(self, *, target_present: bool = True, fail_load: bool = False) -> None:
        self.target_present = target_present
        self.fail_load = fail_load
        self.calls: list[list[str]] = []

    def run(self, args: list[str], *, timeout_sec: float = 60.0) -> CommandResult:
        self.calls.append(list(args))
        if "cmd" in args:
            if not self.target_present:
                return CommandResult(1, "", "Error: No available debug probes are connected")
            return CommandResult(0, "Target state: HALTED\n", "")
        if "load" in args and self.fail_load:
            return CommandResult(1, "", "CRITICAL: Flash programming error")
        return CommandResult(0, "Erased 2 sectors, programmed 16384 bytes\n", "")


def _multi_fw_common(tmp_path: Path, erase_mode: str = "sector") -> CommonConfig:
    boot = tmp_path / "boot.bin"
    app = tmp_path / "app.bin"
    elf = tmp_path / "extra.elf"
    boot.write_bytes(b"\x01\x02")
    app.write_bytes(b"\x03\x04")
    elf.write_bytes(b"\x7fELF")
    return CommonConfig.from_dict(
        {
            "mcu_model": "STM32F407VG",
            "protocol": "swd",
            "speed_khz": 2500,
            "erase_mode": erase_mode,
            "firmwares": [
                {"path": str(boot), "address": "0x08000000", "enabled": True},
                {"path": str(app), "address": "0x08004000", "enabled": True},
                {"path": str(elf), "enabled": True},
            ],
        },
        check_files_exist=True,
    )


def test_pyocd_python_api_converts_khz_to_hz_and_commits_multiple_firmwares_atomically(
    tmp_path: Path,
) -> None:
    gateway = FakePyOcdApiGateway(target_present=True)
    driver = PyOcdDriver(api_gateway=gateway)
    registry = DriverRegistry()
    registry.register(driver)

    pack_file = tmp_path / "Keil.STM32F4xx_DFP.pack"
    pack_file.write_bytes(b"PK\x03\x04")

    common = _multi_fw_common(tmp_path, erase_mode="mass")
    cfg = registry.normalize_driver_config(
        driver,
        {
            "backend": "python_api",
            "probe_uid": "07000001066eff",
            "pack_path": str(pack_file),
            "connect_mode": "under-reset",
            "trust_crc": True,
            "reset_after_flash": True,
            "extra_options": "enable_multicore=false",
        },
    )

    presence = driver.probe_target(common, cfg)
    assert presence.connected is True
    _, probe_uid, probe_opts = gateway.events[0]
    assert probe_uid == "07000001066eff"
    assert probe_opts["frequency"] == 2_500_000
    assert probe_opts["target_override"] == "stm32f407vg"
    assert probe_opts["wire_protocol"] == "swd"
    assert probe_opts["connect_mode"] == "under-reset"
    assert probe_opts["pack"] == [str(pack_file)]
    assert probe_opts["enable_multicore"] == "false"

    result = driver.erase_and_flash(common, cfg)
    assert result.success is True
    assert result.erased is True
    assert len(result.flashed_files) == 3

    flash_event = gateway.events[1]
    assert flash_event[0] == "flash"
    assert flash_event[3] == "mass"
    programmed_files = flash_event[4]
    assert programmed_files[0][1:] == ("bin", 0x08000000)
    assert programmed_files[1][1:] == ("bin", 0x08004000)
    assert programmed_files[2][1:] == ("elf", None)
    assert flash_event[6] is True  # trust_crc
    assert flash_event[8] is True  # reset_after


def test_pyocd_cli_backend_uses_nonblocking_flag_and_multi_file_at_address_syntax(
    tmp_path: Path,
) -> None:
    runner = FakePyOcdCliRunner(target_present=True)
    driver = PyOcdDriver(
        command_runner=runner,
        executable_finder=lambda _: "E:/miniforge3/Scripts/pyocd.exe",
    )
    registry = DriverRegistry()
    registry.register(driver)

    common = _multi_fw_common(tmp_path, erase_mode="mass")
    cfg = registry.normalize_driver_config(
        driver,
        {
            "backend": "pyocd_cli",
            "probe_uid": "CMSIS123",
            "connect_mode": "halt",
            "reset_after_flash": False,
        },
    )

    assert driver.probe_target(common, cfg).connected is True
    probe_cmd = runner.calls[0]
    assert "cmd" in probe_cmd
    assert "-W" in probe_cmd
    assert "-f" in probe_cmd and "2500000" in probe_cmd

    res = driver.erase_and_flash(common, cfg)
    assert res.success is True
    # Mass erase runs 'pyocd erase ... --mass', followed by 'pyocd load ...'
    assert len(runner.calls) == 3
    erase_cmd = runner.calls[1]
    load_cmd = runner.calls[2]
    assert "erase" in erase_cmd and "--mass" in erase_cmd
    assert "load" in load_cmd and "-W" in load_cmd and "--no-reset" in load_cmd
    assert any(arg.endswith("boot.bin@0x08000000") for arg in load_cmd)
    assert any(arg.endswith("app.bin@0x08004000") for arg in load_cmd)
    assert any(arg.endswith("extra.elf") for arg in load_cmd)


def _make_s37_line(addr: int, payload: bytes) -> str:
    count = 4 + len(payload) + 1
    addr_bytes = addr.to_bytes(4, "big")
    csum = (~(count + sum(addr_bytes) + sum(payload))) & 0xFF
    return f"S3{count:02X}{addr:08X}{payload.hex().upper()}{csum:02X}"


def test_pyocd_converts_s37_across_64kb_segments_for_sdk_and_cli_and_cleans_temp_files(
    tmp_path: Path,
) -> None:
    # Span two 64KB upper-address segments (0x0800_FFF8 and 0x0801_0000) as on 512KB STM32F103ZE
    s37 = tmp_path / "firmware.s37"
    s37_content = "\n".join(
        [
            "S00600004844521B",
            _make_s37_line(0x0800FFF8, b"\x01\x02\x03\x04\x05\x06\x07\x08"),
            _make_s37_line(0x08010000, b"\xaa\xbb\xcc\xdd"),
            "S70508000000F2",
            "",
        ]
    )
    s37.write_text(s37_content, encoding="utf-8")

    hex_text = convert_srecord_to_intel_hex(s37)
    # Must contain Extended Linear Address records for both 0x0800 and 0x0801 plus EOF
    assert ":020000040800F2" in hex_text
    assert ":020000040801F1" in hex_text
    assert hex_text.strip().endswith(":00000001FF")

    # Corrupted checksum in .s37 must raise ValueError
    bad_s37 = tmp_path / "corrupt.s37"
    bad_s37.write_text("S309080000001122334400\n", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        convert_srecord_to_intel_hex(bad_s37)

    common = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F103ZE",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "sector",
            "firmwares": [{"path": str(s37), "enabled": True}],
        },
        check_files_exist=True,
    )

    # 1) Python SDK backend receives a converted .hex file and cleans it up afterward
    captured_paths: list[str] = []

    class InspectingGateway(FakePyOcdApiGateway):
        def flash(self, **kwargs: Any) -> None:
            for file_path, fmt, base_addr in kwargs["files"]:
                assert Path(file_path).is_file()
                assert file_path.endswith(".hex")
                assert fmt == "hex"
                assert base_addr is None
                captured_paths.append(file_path)
            super().flash(**kwargs)

    gw = InspectingGateway(target_present=True)
    drv_sdk = PyOcdDriver(api_gateway=gw)
    reg = DriverRegistry()
    reg.register(drv_sdk)
    res_sdk = drv_sdk.erase_and_flash(
        common, reg.normalize_driver_config(drv_sdk, {"backend": "python_api"})
    )
    assert res_sdk.success is True
    assert res_sdk.flashed_files == (str(s37),)
    assert len(captured_paths) == 1
    assert not Path(captured_paths[0]).exists()

    # 2) CLI backend passes converted .hex file to 'pyocd load' and cleans it up afterward
    cli_runner = FakePyOcdCliRunner(target_present=True)
    drv_cli = PyOcdDriver(command_runner=cli_runner, executable_finder=lambda _: "pyocd")
    res_cli = drv_cli.erase_and_flash(
        common, reg.normalize_driver_config(drv_cli, {"backend": "pyocd_cli"})
    )
    assert res_cli.success is True
    load_arg = cli_runner.calls[0][-1]
    assert load_arg.endswith(".hex")
    assert not Path(load_arg).exists()
