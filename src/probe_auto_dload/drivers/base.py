"""Probe driver base abstractions and schema primitives."""

from __future__ import annotations

import locale
import os
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from probe_auto_dload.models import CommonConfig, EraseMode, TransportProtocol


class DriverExecutionError(RuntimeError):
    """Raised when a driver cannot execute due to tool/probe/configuration fatal errors."""


class FieldType(str, Enum):
    """Supported declarative UI input types for driver-specific configuration schemas."""

    TEXT = "text"
    NUMBER = "number"
    BOOLEAN = "boolean"
    SELECT = "select"
    PATH = "path"
    TEXTAREA = "textarea"


@dataclass(frozen=True)
class SelectOption:
    """Single choice item for a SELECT driver configuration field."""

    value: str
    label: str

    def to_dict(self) -> dict[str, str]:
        return {"value": self.value, "label": self.label}


@dataclass(frozen=True)
class ConfigFieldSpec:
    """Self-describing metadata and validation constraints for one driver config field."""

    key: str
    label: str
    field_type: FieldType = FieldType.TEXT
    default: Any = None
    required: bool = False
    placeholder: str = ""
    help_text: str = ""
    options: tuple[SelectOption, ...] = field(default_factory=tuple)
    min_value: int | float | None = None
    max_value: int | float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "field_type": self.field_type.value,
            "default": self.default,
            "required": self.required,
            "placeholder": self.placeholder,
            "help_text": self.help_text,
            "options": [opt.to_dict() for opt in self.options],
            "min_value": self.min_value,
            "max_value": self.max_value,
        }


@dataclass(frozen=True)
class TargetPresence:
    """Observable result of checking whether a Target MCU is currently connected."""

    connected: bool
    detail: str = ""
    target_id: str | None = None


@dataclass(frozen=True)
class FlashExecutionResult:
    """Observable outcome of a single erase + multi-firmware programming execution."""

    success: bool
    erased: bool
    flashed_files: tuple[str, ...] = field(default_factory=tuple)
    duration_sec: float = 0.0
    message: str = ""
    logs: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CommandResult:
    """Result returned by an external CLI command execution at the OS boundary."""

    returncode: int
    stdout: str
    stderr: str

    @property
    def combined_output(self) -> str:
        parts = [p.strip() for p in (self.stdout, self.stderr) if p and p.strip()]
        return "\n".join(parts)


class CommandRunner(Protocol):
    """System-boundary port for invoking external debugger CLI tools."""

    def run(self, args: list[str], *, timeout_sec: float = 60.0) -> CommandResult: ...


def _candidate_fallback_encodings() -> tuple[str, ...]:
    candidates: list[str] = []
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            for cp in (kernel32.GetConsoleOutputCP(), kernel32.GetACP(), kernel32.GetOEMCP()):
                if cp:
                    candidates.append(f"cp{cp}")
        except Exception:
            pass
        candidates.append("mbcs")
    preferred = locale.getpreferredencoding(False)
    if preferred:
        candidates.append(preferred)

    seen: set[str] = {"utf-8", "utf8", "utf_8"}
    unique: list[str] = []
    for enc in candidates:
        norm = enc.lower().replace("-", "_")
        if norm not in seen:
            seen.add(norm)
            unique.append(enc)
    return tuple(unique)


def decode_subprocess_output(raw: bytes | str | None) -> str:
    """Decode subprocess bytes trying UTF-8 first, then OS native codepages (e.g. Windows CP936)."""
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw.replace("\r\n", "\n").replace("\r", "\n")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = ""
        for enc in _candidate_fallback_encodings():
            try:
                text = raw.decode(enc)
                break
            except (UnicodeDecodeError, LookupError):
                continue
        else:
            text = raw.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


class SubprocessCommandRunner:
    """Production CommandRunner executing external CLI binaries via subprocess."""

    def run(self, args: list[str], *, timeout_sec: float = 60.0) -> CommandResult:
        try:
            completed = subprocess.run(
                args,
                capture_output=True,
                timeout=timeout_sec,
                check=False,
            )
        except FileNotFoundError as exc:
            raise DriverExecutionError(f"Executable not found: {args[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DriverExecutionError(
                f"Command timed out after {timeout_sec:.1f}s: {' '.join(args[:3])}"
            ) from exc
        return CommandResult(
            returncode=completed.returncode,
            stdout=decode_subprocess_output(completed.stdout),
            stderr=decode_subprocess_output(completed.stderr),
        )


class ProbeDriver(ABC):
    """Deep module interface that every probe driver adapter must implement."""

    driver_id: str = ""
    display_name: str = ""
    description: str = ""
    supported_protocols: tuple[TransportProtocol, ...] = (
        TransportProtocol.SWD,
        TransportProtocol.JTAG,
    )
    supported_erase_modes: tuple[EraseMode, ...] = (
        EraseMode.SECTOR,
        EraseMode.CHIP,
        EraseMode.MASS,
        EraseMode.NONE,
    )

    @abstractmethod
    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        """Declare driver-specific configuration fields for validation and dynamic UI rendering."""

    def validate_driver_config(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        *,
        check_files_exist: bool = True,
    ) -> None:
        """Optional hook for driver-specific cross-field validation."""
        return None

    @abstractmethod
    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        """Check whether a Target MCU is currently electrically connected and responsive."""

    @abstractmethod
    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        """Execute configured flash erase and program all enabled firmware images."""

    def to_descriptor(self) -> dict[str, Any]:
        return {
            "driver_id": self.driver_id,
            "display_name": self.display_name,
            "description": self.description,
            "supported_protocols": [p.value for p in self.supported_protocols],
            "supported_erase_modes": [m.value for m in self.supported_erase_modes],
            "config_schema": [spec.to_dict() for spec in self.config_schema()],
        }
