from pathlib import Path

import pytest

from probe_auto_dload.models import (
    CommonConfig,
    ConfigValidationError,
    EraseMode,
    FlashJobConfig,
    TransportProtocol,
)


def test_multi_firmware_common_config_accepts_bin_with_hex_address_and_elf_without_address(
    tmp_path: Path,
) -> None:
    boot_bin = tmp_path / "bootloader.bin"
    app_bin = tmp_path / "application.bin"
    extra_elf = tmp_path / "factory_cal.elf"
    disabled_bin = tmp_path / "unused.bin"
    boot_bin.write_bytes(b"\x00\x20\x00\x20")
    app_bin.write_bytes(b"\x01\x02\x03\x04")
    extra_elf.write_bytes(b"\x7fELF")

    config = CommonConfig.from_dict(
        {
            "mcu_model": "  STM32F407VG  ",
            "protocol": "SWD",
            "speed_khz": "4000",
            "erase_mode": "sector",
            "firmwares": [
                {"path": str(boot_bin), "address": "0x08000000", "enabled": True, "label": "Boot"},
                {"path": str(app_bin), "address": 0x08008000, "enabled": True, "label": "App"},
                {"path": str(extra_elf), "address": "", "enabled": True, "label": "Calib"},
                {"path": str(disabled_bin), "address": "", "enabled": False, "label": "Skipped"},
            ],
        },
        check_files_exist=True,
    )

    assert config.mcu_model == "STM32F407VG"
    assert config.protocol is TransportProtocol.SWD
    assert config.speed_khz == 4000
    assert config.erase_mode is EraseMode.SECTOR
    assert len(config.firmwares) == 4
    assert [fw.label for fw in config.active_firmwares] == ["Boot", "App", "Calib"]
    assert config.active_firmwares[0].address == 0x08000000
    assert config.active_firmwares[0].address_hex == "0x08000000"
    assert config.active_firmwares[1].address == 0x08008000
    assert config.active_firmwares[2].address is None
    assert config.active_firmwares[2].file_format == "elf"


def test_bin_firmware_without_start_address_is_rejected(tmp_path: Path) -> None:
    app_bin = tmp_path / "app.bin"
    app_bin.write_bytes(b"\xaa\xbb")

    with pytest.raises(ConfigValidationError, match="address"):
        CommonConfig.from_dict(
            {
                "mcu_model": "STM32F103C8",
                "protocol": "swd",
                "speed_khz": 2000,
                "erase_mode": "chip",
                "firmwares": [{"path": str(app_bin), "address": None, "enabled": True}],
            },
            check_files_exist=True,
        )


def test_common_config_rejects_missing_active_firmware_file_or_empty_active_list(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "nonexistent.hex"

    with pytest.raises(ConfigValidationError, match="nonexistent.hex"):
        CommonConfig.from_dict(
            {
                "mcu_model": "STM32F103C8",
                "protocol": "jtag",
                "speed_khz": 1000,
                "erase_mode": "mass",
                "firmwares": [{"path": str(missing), "enabled": True}],
            },
            check_files_exist=True,
        )

    existing = tmp_path / "valid.hex"
    existing.write_text(":00000001FF\n", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="firmware"):
        CommonConfig.from_dict(
            {
                "mcu_model": "STM32F103C8",
                "protocol": "swd",
                "speed_khz": 1000,
                "erase_mode": "none",
                "firmwares": [{"path": str(existing), "enabled": False}],
            },
            check_files_exist=True,
        )


@pytest.mark.parametrize(
    ("patch", "expected_field"),
    [
        ({"mcu_model": "   "}, "mcu_model"),
        ({"speed_khz": 0}, "speed_khz"),
        ({"speed_khz": -500}, "speed_khz"),
        ({"protocol": "uart"}, "protocol"),
        ({"erase_mode": "random"}, "erase_mode"),
    ],
)
def test_common_config_rejects_invalid_public_parameters(
    tmp_path: Path, patch: dict, expected_field: str
) -> None:
    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")
    payload = {
        "mcu_model": "nRF52840_xxAA",
        "protocol": "swd",
        "speed_khz": 4000,
        "erase_mode": "sector",
        "firmwares": [{"path": str(fw), "enabled": True}],
    }
    payload.update(patch)

    with pytest.raises(ConfigValidationError, match=expected_field):
        CommonConfig.from_dict(payload, check_files_exist=True)


def test_flash_job_config_roundtrip_and_debounce_validation(tmp_path: Path) -> None:
    fw = tmp_path / "app.bin"
    fw.write_bytes(b"\x01\x02")

    job = FlashJobConfig.from_dict(
        {
            "driver_id": "jlink",
            "common": {
                "mcu_model": "STM32G474RE",
                "protocol": "swd",
                "speed_khz": 8000,
                "erase_mode": "chip",
                "firmwares": [{"path": str(fw), "address": "0x08000000"}],
            },
            "driver_config": {"serial_no": "123456789", "reset_after_flash": True},
            "poll_interval_sec": 0.2,
            "connect_debounce_count": 2,
            "disconnect_debounce_count": 3,
        },
        check_files_exist=True,
    )

    exported = job.to_dict()
    assert exported["driver_id"] == "jlink"
    assert exported["common"]["firmwares"][0]["address"] == "0x08000000"
    assert exported["disconnect_debounce_count"] == 3

    with pytest.raises(ConfigValidationError, match="connect_debounce_count"):
        FlashJobConfig.from_dict(
            {**exported, "connect_debounce_count": 0},
            check_files_exist=True,
        )


def test_common_config_supports_s37_without_start_address_and_rejects_unsupported_extension(
    tmp_path: Path,
) -> None:
    s37_fw = tmp_path / "app_efr32_or_stm32.s37"
    s37_fw.write_text(
        "S00600004844521B\nS30908000000112233443E\nS70508000000F2\n",
        encoding="utf-8",
    )
    cfg = CommonConfig.from_dict(
        {
            "mcu_model": "STM32F103ZE",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "sector",
            "firmwares": [{"path": str(s37_fw), "address": "", "enabled": True}],
        },
        check_files_exist=True,
    )
    assert cfg.active_firmwares[0].file_format == "s37"
    assert cfg.active_firmwares[0].requires_address is False
    assert cfg.active_firmwares[0].address is None

    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("not a firmware", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="s37"):
        CommonConfig.from_dict(
            {
                "mcu_model": "STM32F103ZE",
                "protocol": "swd",
                "speed_khz": 4000,
                "erase_mode": "sector",
                "firmwares": [{"path": str(bad_ext), "enabled": True}],
            },
            check_files_exist=True,
        )
