"""Core domain value objects and configuration validation for ProbeAutoDLoad."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class ConfigValidationError(ValueError):
    """Raised when user-supplied common or driver configuration violates domain rules."""

    def __init__(self, message: str, field_name: str | None = None) -> None:
        self.field_name = field_name
        self.user_message = message
        prefix = f"[{field_name}] " if field_name else ""
        super().__init__(f"{prefix}{message}")


class TransportProtocol(str, Enum):
    """Physical debug bus protocol between Probe and Target MCU."""

    SWD = "swd"
    JTAG = "jtag"

    @classmethod
    def parse(cls, raw: Any) -> TransportProtocol:
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, str):
            normalized = raw.strip().lower()
            for item in cls:
                if item.value == normalized:
                    return item
        raise ConfigValidationError(
            f"Unsupported protocol {raw!r}; expected one of {[p.value for p in cls]}",
            field_name="protocol",
        )


class EraseMode(str, Enum):
    """Flash erase strategy executed prior to or during firmware programming."""

    SECTOR = "sector"
    CHIP = "chip"
    MASS = "mass"
    NONE = "none"

    @classmethod
    def parse(cls, raw: Any) -> EraseMode:
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, str):
            normalized = raw.strip().lower()
            for item in cls:
                if item.value == normalized:
                    return item
        raise ConfigValidationError(
            f"Unsupported erase_mode {raw!r}; expected one of {[m.value for m in cls]}",
            field_name="erase_mode",
        )


SUPPORTED_FIRMWARE_FORMATS: tuple[str, ...] = (
    "bin",
    "hex",
    "elf",
    "axf",
    "out",
    "s19",
    "s28",
    "s37",
    "srec",
    "mot",
)

SRECORD_FIRMWARE_FORMATS: tuple[str, ...] = ("s19", "s28", "s37", "srec", "mot")


def parse_optional_address(raw: Any) -> int | None:
    """Parse an optional memory address from int or decimal/hex string (e.g. '0x08000000')."""
    if raw is None or isinstance(raw, bool):
        if isinstance(raw, bool):
            raise ConfigValidationError("Invalid boolean address", field_name="address")
        return None
    if isinstance(raw, int):
        if raw < 0:
            raise ConfigValidationError(
                f"Address must be non-negative, got {raw}", field_name="address"
            )
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = int(text, 0)
        except ValueError as exc:
            raise ConfigValidationError(
                f"Malformed memory address {raw!r}; use hex like '0x08000000' or integer",
                field_name="address",
            ) from exc
        if value < 0:
            raise ConfigValidationError(
                f"Address must be non-negative, got {raw!r}", field_name="address"
            )
        return value
    raise ConfigValidationError(
        f"Unsupported address type {type(raw).__name__}", field_name="address"
    )


@dataclass(frozen=True)
class FirmwareImage:
    """A single firmware image entry in an ordered multi-firmware programming plan."""

    path: str
    address: int | None = None
    enabled: bool = True
    label: str = ""

    @property
    def file_format(self) -> str:
        ext = Path(self.path).suffix.lower().lstrip(".")
        return ext or "bin"

    @property
    def requires_address(self) -> bool:
        return self.file_format == "bin"

    @property
    def address_hex(self) -> str | None:
        if self.address is None:
            return None
        return f"0x{self.address:08X}"

    def validate(self, *, check_exists: bool = True, index: int = 0) -> None:
        clean_path = self.path.strip()
        if not clean_path:
            raise ConfigValidationError(
                f"第 #{index + 1} 项固件尚未填写文件路径", field_name="firmwares"
            )
        if self.file_format not in SUPPORTED_FIRMWARE_FORMATS:
            allowed = ", ".join(f".{ext}" for ext in SUPPORTED_FIRMWARE_FORMATS)
            raise ConfigValidationError(
                f"不支持的固件格式 '.{self.file_format}'（第 #{index + 1} 项），支持格式：{allowed}",
                field_name="firmwares",
            )
        if self.address is not None and self.address < 0:
            raise ConfigValidationError(
                f"第 #{index + 1} 项固件起始地址不能为负数", field_name="address"
            )
        if self.requires_address and self.address is None:
            raise ConfigValidationError(
                f"二进制固件 {Path(clean_path).name!r}（第 #{index + 1} 项）"
                "不含内嵌地址，请填写起始地址（如 0x08000000）",
                field_name="address",
            )
        if check_exists:
            target = Path(clean_path)
            if not target.is_file():
                raise ConfigValidationError(
                    f"找不到指定的固件文件：{clean_path}",
                    field_name="firmwares",
                )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FirmwareImage:
        if not isinstance(data, dict):
            raise ConfigValidationError("Each firmware entry must be an object", "firmwares")
        raw_path = str(data.get("path", "")).strip()
        enabled = bool(data.get("enabled", True))
        address = parse_optional_address(data.get("address"))
        label = str(data.get("label", "")).strip()
        return cls(path=raw_path, address=address, enabled=enabled, label=label)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "address": self.address_hex,
            "enabled": self.enabled,
            "label": self.label,
        }


@dataclass(frozen=True)
class CommonConfig:
    """Public debugger and target configuration shared across all probe drivers."""

    mcu_model: str
    protocol: TransportProtocol = TransportProtocol.SWD
    speed_khz: int = 4000
    erase_mode: EraseMode = EraseMode.SECTOR
    firmwares: tuple[FirmwareImage, ...] = field(default_factory=tuple)

    @property
    def active_firmwares(self) -> tuple[FirmwareImage, ...]:
        return tuple(fw for fw in self.firmwares if fw.enabled)

    def validate(self, *, check_files_exist: bool = True) -> None:
        if not self.mcu_model or not self.mcu_model.strip():
            raise ConfigValidationError("请填写待烧录的 MCU 型号", field_name="mcu_model")
        if (
            isinstance(self.speed_khz, bool)
            or not isinstance(self.speed_khz, int)
            or self.speed_khz <= 0
        ):
            raise ConfigValidationError(
                f"调试器时钟速率必须为正整数 (kHz)，当前值：{self.speed_khz!r}",
                field_name="speed_khz",
            )
        if self.speed_khz > 100_000:
            raise ConfigValidationError(
                f"调试器时钟速率 {self.speed_khz} kHz 超出上限 (100000 kHz)",
                field_name="speed_khz",
            )
        active = self.active_firmwares
        if not active:
            raise ConfigValidationError(
                "请至少启用并配置一项待烧录固件",
                field_name="firmwares",
            )
        for idx, fw in enumerate(self.firmwares):
            if fw.enabled:
                fw.validate(check_exists=check_files_exist, index=idx)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, check_files_exist: bool = True) -> CommonConfig:
        if not isinstance(data, dict):
            raise ConfigValidationError("Common configuration must be an object", "common")
        mcu_model = str(data.get("mcu_model", "")).strip()
        protocol = TransportProtocol.parse(data.get("protocol", "swd"))
        raw_speed = data.get("speed_khz", 4000)
        if isinstance(raw_speed, bool):
            raise ConfigValidationError("speed_khz must be an integer", field_name="speed_khz")
        try:
            speed_khz = (
                int(str(raw_speed).strip()) if isinstance(raw_speed, str) else int(raw_speed)
            )
        except (TypeError, ValueError) as exc:
            raise ConfigValidationError(
                f"speed_khz must be a positive integer, got {raw_speed!r}",
                field_name="speed_khz",
            ) from exc
        erase_mode = EraseMode.parse(data.get("erase_mode", "sector"))
        raw_fws = data.get("firmwares", [])
        if not isinstance(raw_fws, list | tuple):
            raise ConfigValidationError("firmwares must be a list", field_name="firmwares")
        firmwares = tuple(FirmwareImage.from_dict(item) for item in raw_fws)
        instance = cls(
            mcu_model=mcu_model,
            protocol=protocol,
            speed_khz=speed_khz,
            erase_mode=erase_mode,
            firmwares=firmwares,
        )
        instance.validate(check_files_exist=check_files_exist)
        return instance

    def to_dict(self) -> dict[str, Any]:
        return {
            "mcu_model": self.mcu_model,
            "protocol": self.protocol.value,
            "speed_khz": self.speed_khz,
            "erase_mode": self.erase_mode.value,
            "firmwares": [fw.to_dict() for fw in self.firmwares],
        }


@dataclass(frozen=True)
class FlashJobConfig:
    """Complete validated configuration for a batch auto-detection and flashing session."""

    driver_id: str
    common: CommonConfig
    driver_config: dict[str, Any] = field(default_factory=dict)
    poll_interval_sec: float = 0.25
    connect_debounce_count: int = 2
    disconnect_debounce_count: int = 2

    def validate(self, *, check_files_exist: bool = True) -> None:
        if not self.driver_id or not self.driver_id.strip():
            raise ConfigValidationError("driver_id cannot be empty", field_name="driver_id")
        self.common.validate(check_files_exist=check_files_exist)
        if self.poll_interval_sec <= 0 or self.poll_interval_sec > 30.0:
            raise ConfigValidationError(
                "poll_interval_sec must be between 0 and 30 seconds",
                field_name="poll_interval_sec",
            )
        if self.connect_debounce_count < 1:
            raise ConfigValidationError(
                "connect_debounce_count must be >= 1",
                field_name="connect_debounce_count",
            )
        if self.disconnect_debounce_count < 1:
            raise ConfigValidationError(
                "disconnect_debounce_count must be >= 1",
                field_name="disconnect_debounce_count",
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, check_files_exist: bool = True) -> FlashJobConfig:
        if not isinstance(data, dict):
            raise ConfigValidationError("Job configuration must be an object")
        driver_id = str(data.get("driver_id", "")).strip().lower()
        common = CommonConfig.from_dict(data.get("common", {}), check_files_exist=check_files_exist)
        raw_driver_cfg = data.get("driver_config") or {}
        if not isinstance(raw_driver_cfg, dict):
            raise ConfigValidationError(
                "driver_config must be an object", field_name="driver_config"
            )
        try:
            poll_interval = float(data.get("poll_interval_sec", 0.25))
        except (TypeError, ValueError) as exc:
            raise ConfigValidationError(
                "Invalid poll_interval_sec", field_name="poll_interval_sec"
            ) from exc
        try:
            connect_debounce = int(data.get("connect_debounce_count", 2))
        except (TypeError, ValueError) as exc:
            raise ConfigValidationError(
                "Invalid connect_debounce_count", field_name="connect_debounce_count"
            ) from exc
        try:
            disconnect_debounce = int(data.get("disconnect_debounce_count", 2))
        except (TypeError, ValueError) as exc:
            raise ConfigValidationError(
                "Invalid disconnect_debounce_count", field_name="disconnect_debounce_count"
            ) from exc

        job = cls(
            driver_id=driver_id,
            common=common,
            driver_config=dict(raw_driver_cfg),
            poll_interval_sec=poll_interval,
            connect_debounce_count=connect_debounce,
            disconnect_debounce_count=disconnect_debounce,
        )
        job.validate(check_files_exist=check_files_exist)
        return job

    def to_dict(self) -> dict[str, Any]:
        return {
            "driver_id": self.driver_id,
            "common": self.common.to_dict(),
            "driver_config": dict(self.driver_config),
            "poll_interval_sec": self.poll_interval_sec,
            "connect_debounce_count": self.connect_debounce_count,
            "disconnect_debounce_count": self.disconnect_debounce_count,
        }
