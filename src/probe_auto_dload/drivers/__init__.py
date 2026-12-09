"""Built-in probe drivers package and default registry bootstrap."""

from probe_auto_dload.drivers.base import (
    CommandResult,
    CommandRunner,
    ConfigFieldSpec,
    DriverExecutionError,
    FieldType,
    FlashExecutionResult,
    ProbeDriver,
    SelectOption,
    SubprocessCommandRunner,
    TargetPresence,
)
from probe_auto_dload.drivers.jlink import JLinkDriver
from probe_auto_dload.drivers.openocd import OpenOcdDriver
from probe_auto_dload.drivers.pyocd_driver import PyOcdDriver
from probe_auto_dload.registry import DriverRegistry


def create_default_registry() -> DriverRegistry:
    """Create a DriverRegistry pre-populated with J-Link, pyOCD, and OpenOCD drivers."""
    registry = DriverRegistry()
    registry.register(JLinkDriver())
    registry.register(PyOcdDriver())
    registry.register(OpenOcdDriver())
    return registry


__all__ = [
    "CommandResult",
    "CommandRunner",
    "ConfigFieldSpec",
    "DriverExecutionError",
    "FieldType",
    "FlashExecutionResult",
    "JLinkDriver",
    "OpenOcdDriver",
    "ProbeDriver",
    "PyOcdDriver",
    "SelectOption",
    "SubprocessCommandRunner",
    "TargetPresence",
    "create_default_registry",
]
