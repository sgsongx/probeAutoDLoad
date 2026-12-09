from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from probe_auto_dload.drivers.base import (
    ConfigFieldSpec,
    FieldType,
    FlashExecutionResult,
    ProbeDriver,
    SelectOption,
    TargetPresence,
)
from probe_auto_dload.models import (
    CommonConfig,
    ConfigValidationError,
    EraseMode,
    FlashJobConfig,
    TransportProtocol,
)
from probe_auto_dload.registry import DriverRegistry


class DummyCustomDriver(ProbeDriver):
    driver_id = "dummy_probe"
    display_name = "Dummy Probe"
    description = "Custom extensible test driver"
    supported_protocols = (TransportProtocol.SWD,)
    supported_erase_modes = (EraseMode.SECTOR, EraseMode.CHIP)

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return (
            ConfigFieldSpec(
                key="device_port",
                label="Port",
                field_type=FieldType.TEXT,
                required=True,
            ),
            ConfigFieldSpec(
                key="retry_limit",
                label="Retry Limit",
                field_type=FieldType.NUMBER,
                default=3,
                min_value=0,
                max_value=10,
            ),
            ConfigFieldSpec(
                key="connect_strategy",
                label="Connect Strategy",
                field_type=FieldType.SELECT,
                default="normal",
                options=(
                    SelectOption(value="normal", label="Normal"),
                    SelectOption(value="under_reset", label="Under Reset"),
                ),
            ),
            ConfigFieldSpec(
                key="verify_flash",
                label="Verify Flash",
                field_type=FieldType.BOOLEAN,
                default=True,
            ),
        )

    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        return TargetPresence(connected=True, detail=f"Connected on {driver_config['device_port']}")

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        return FlashExecutionResult(
            success=True,
            erased=True,
            flashed_files=tuple(fw.path for fw in common.active_firmwares),
            duration_sec=0.1,
            message="OK",
        )


def _sample_job(tmp_path: Path, **overrides: Any) -> FlashJobConfig:
    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")
    payload: dict[str, Any] = {
        "driver_id": "dummy_probe",
        "common": {
            "mcu_model": "STM32F407VG",
            "protocol": "swd",
            "speed_khz": 4000,
            "erase_mode": "sector",
            "firmwares": [{"path": str(fw), "enabled": True}],
        },
        "driver_config": {"device_port": "COM7", "retry_limit": "5", "verify_flash": "false"},
    }
    payload.update(overrides)
    return FlashJobConfig.from_dict(payload, check_files_exist=True)


def test_registry_exports_driver_descriptor_and_hydrates_driver_config_defaults(
    tmp_path: Path,
) -> None:
    registry = DriverRegistry()
    registry.register(DummyCustomDriver())

    descriptors = registry.list_descriptors()
    assert len(descriptors) == 1
    assert descriptors[0]["driver_id"] == "dummy_probe"
    assert descriptors[0]["supported_protocols"] == ["swd"]
    assert [f["key"] for f in descriptors[0]["config_schema"]] == [
        "device_port",
        "retry_limit",
        "connect_strategy",
        "verify_flash",
    ]

    job = _sample_job(tmp_path)
    validated = registry.resolve_and_validate_job(job, check_files_exist=True)
    assert validated.driver_config == {
        "device_port": "COM7",
        "retry_limit": 5,
        "connect_strategy": "normal",
        "verify_flash": False,
    }


def test_registry_rejects_missing_required_or_out_of_range_or_bad_select_driver_fields(
    tmp_path: Path,
) -> None:
    registry = DriverRegistry()
    registry.register(DummyCustomDriver())

    # Missing required 'device_port'
    with pytest.raises(ConfigValidationError, match="device_port"):
        registry.resolve_and_validate_job(
            _sample_job(tmp_path, driver_config={}), check_files_exist=True
        )

    # Out of range 'retry_limit'
    with pytest.raises(ConfigValidationError, match="retry_limit"):
        registry.resolve_and_validate_job(
            _sample_job(tmp_path, driver_config={"device_port": "COM3", "retry_limit": 99}),
            check_files_exist=True,
        )

    # Invalid select option
    with pytest.raises(ConfigValidationError, match="connect_strategy"):
        registry.resolve_and_validate_job(
            _sample_job(
                tmp_path,
                driver_config={"device_port": "COM3", "connect_strategy": "invalid_opt"},
            ),
            check_files_exist=True,
        )


def test_registry_rejects_protocol_or_erase_mode_unsupported_by_driver(tmp_path: Path) -> None:
    registry = DriverRegistry()
    registry.register(DummyCustomDriver())

    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")

    jtag_job = FlashJobConfig.from_dict(
        {
            "driver_id": "dummy_probe",
            "common": {
                "mcu_model": "STM32F407VG",
                "protocol": "jtag",
                "speed_khz": 4000,
                "erase_mode": "sector",
                "firmwares": [{"path": str(fw)}],
            },
            "driver_config": {"device_port": "COM3"},
        },
        check_files_exist=True,
    )
    with pytest.raises(ConfigValidationError, match="protocol"):
        registry.resolve_and_validate_job(jtag_job, check_files_exist=True)
