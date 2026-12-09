"""Schema-driven registry for discovering and validating extensible probe drivers."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from probe_auto_dload.drivers.base import ConfigFieldSpec, FieldType, ProbeDriver
from probe_auto_dload.models import ConfigValidationError, FlashJobConfig


def _coerce_boolean(raw: Any, field_key: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int | float) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if norm in ("true", "1", "yes", "on"):
            return True
        if norm in ("false", "0", "no", "off"):
            return False
    raise ConfigValidationError(f"Expected boolean value for {field_key!r}", field_name=field_key)


def _coerce_number(spec: ConfigFieldSpec, raw: Any) -> int | float:
    if isinstance(raw, bool):
        raise ConfigValidationError(f"Expected numeric value for {spec.key!r}", field_name=spec.key)
    wants_float = (
        isinstance(spec.default, float)
        or isinstance(spec.min_value, float)
        or isinstance(spec.max_value, float)
    )
    try:
        if wants_float:
            num: int | float = float(raw)
        else:
            num = int(str(raw).strip()) if isinstance(raw, str) else int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigValidationError(
            f"Expected numeric value for {spec.key!r}, got {raw!r}", field_name=spec.key
        ) from exc
    if spec.min_value is not None and num < spec.min_value:
        raise ConfigValidationError(
            f"{spec.key!r} must be >= {spec.min_value}, got {num}", field_name=spec.key
        )
    if spec.max_value is not None and num > spec.max_value:
        raise ConfigValidationError(
            f"{spec.key!r} must be <= {spec.max_value}, got {num}", field_name=spec.key
        )
    return num


def _normalize_field_value(spec: ConfigFieldSpec, raw: Any) -> Any:
    if raw is None or (
        isinstance(raw, str) and raw.strip() == "" and spec.field_type != FieldType.BOOLEAN
    ):
        if spec.default is not None:
            raw = spec.default
        elif spec.required:
            raise ConfigValidationError(
                f"Required driver configuration field {spec.key!r} ({spec.label}) is missing",
                field_name=spec.key,
            )
        else:
            return (
                ""
                if spec.field_type in (FieldType.TEXT, FieldType.PATH, FieldType.TEXTAREA)
                else None
            )

    if spec.field_type is FieldType.BOOLEAN:
        return _coerce_boolean(raw, spec.key)
    if spec.field_type is FieldType.NUMBER:
        return _coerce_number(spec, raw)
    if spec.field_type is FieldType.SELECT:
        val = str(raw).strip()
        allowed = [opt.value for opt in spec.options]
        if allowed and val not in allowed:
            raise ConfigValidationError(
                f"Invalid option {val!r} for {spec.key!r}; allowed: {allowed}",
                field_name=spec.key,
            )
        return val
    # TEXT, PATH, TEXTAREA
    text = str(raw).strip()
    if spec.required and not text:
        raise ConfigValidationError(
            f"Required driver configuration field {spec.key!r} cannot be blank",
            field_name=spec.key,
        )
    return text


class DriverRegistry:
    """Central registry decoupling the engine and UI from concrete probe driver classes."""

    def __init__(self) -> None:
        self._drivers: dict[str, ProbeDriver] = {}

    def register(self, driver: ProbeDriver, *, allow_replace: bool = False) -> None:
        driver_id = driver.driver_id.strip().lower()
        if not driver_id:
            raise ValueError("ProbeDriver must define a non-empty driver_id")
        if driver_id in self._drivers and not allow_replace:
            raise ValueError(f"Driver {driver_id!r} is already registered")
        self._drivers[driver_id] = driver

    def get(self, driver_id: str) -> ProbeDriver:
        key = driver_id.strip().lower()
        driver = self._drivers.get(key)
        if driver is None:
            raise ConfigValidationError(
                f"Unknown driver {driver_id!r}; registered drivers: {list(self._drivers)}",
                field_name="driver_id",
            )
        return driver

    def list_drivers(self) -> list[ProbeDriver]:
        return list(self._drivers.values())

    def list_descriptors(self) -> list[dict[str, Any]]:
        return [drv.to_descriptor() for drv in self._drivers.values()]

    def normalize_driver_config(
        self, driver: ProbeDriver, raw_config: dict[str, Any]
    ) -> dict[str, Any]:
        schema = driver.config_schema()
        known_keys = {spec.key for spec in schema}
        unknown_keys = sorted(set(raw_config.keys()) - known_keys)
        if unknown_keys:
            raise ConfigValidationError(
                f"Unknown configuration field(s) for driver {driver.driver_id!r}: {unknown_keys}",
                field_name=unknown_keys[0],
            )
        normalized: dict[str, Any] = {}
        for spec in schema:
            normalized[spec.key] = _normalize_field_value(spec, raw_config.get(spec.key))
        return normalized

    def resolve_and_validate_job(
        self, job: FlashJobConfig, *, check_files_exist: bool = True
    ) -> FlashJobConfig:
        job.validate(check_files_exist=check_files_exist)
        driver = self.get(job.driver_id)

        if job.common.protocol not in driver.supported_protocols:
            raise ConfigValidationError(
                f"Driver {driver.display_name} does not support "
                f"protocol {job.common.protocol.value!r}",
                field_name="protocol",
            )
        if job.common.erase_mode not in driver.supported_erase_modes:
            raise ConfigValidationError(
                f"Driver {driver.display_name} does not support "
                f"erase_mode {job.common.erase_mode.value!r}",
                field_name="erase_mode",
            )

        normalized_cfg = self.normalize_driver_config(driver, job.driver_config)
        driver.validate_driver_config(
            job.common, normalized_cfg, check_files_exist=check_files_exist
        )
        return replace(job, driver_id=driver.driver_id, driver_config=normalized_cfg)
