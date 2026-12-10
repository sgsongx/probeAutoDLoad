"""OpenOCD probe driver supporting Tcl-safe multi-firmware programming and MCU target inference."""

from __future__ import annotations

import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from probe_auto_dload.drivers.base import (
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
from probe_auto_dload.models import (
    CommonConfig,
    ConfigValidationError,
    EraseMode,
    TransportProtocol,
)

_TARGET_CFG_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^stm32f0", re.IGNORECASE), "target/stm32f0x.cfg"),
    (re.compile(r"^stm32f1", re.IGNORECASE), "target/stm32f1x.cfg"),
    (re.compile(r"^stm32f2", re.IGNORECASE), "target/stm32f2x.cfg"),
    (re.compile(r"^stm32f3", re.IGNORECASE), "target/stm32f3x.cfg"),
    (re.compile(r"^stm32f4", re.IGNORECASE), "target/stm32f4x.cfg"),
    (re.compile(r"^stm32f7", re.IGNORECASE), "target/stm32f7x.cfg"),
    (re.compile(r"^stm32g0", re.IGNORECASE), "target/stm32g0x.cfg"),
    (re.compile(r"^stm32g4", re.IGNORECASE), "target/stm32g4x.cfg"),
    (re.compile(r"^stm32h7", re.IGNORECASE), "target/stm32h7x.cfg"),
    (re.compile(r"^stm32l0", re.IGNORECASE), "target/stm32l0.cfg"),
    (re.compile(r"^stm32l1", re.IGNORECASE), "target/stm32l1.cfg"),
    (re.compile(r"^stm32l4", re.IGNORECASE), "target/stm32l4x.cfg"),
    (re.compile(r"^stm32l5", re.IGNORECASE), "target/stm32l5x.cfg"),
    (re.compile(r"^stm32u5", re.IGNORECASE), "target/stm32u5x.cfg"),
    (re.compile(r"^stm32wb", re.IGNORECASE), "target/stm32wbx.cfg"),
    (re.compile(r"^stm32wl", re.IGNORECASE), "target/stm32wlx.cfg"),
    (re.compile(r"^gd32f[13]", re.IGNORECASE), "target/stm32f1x.cfg"),
    (re.compile(r"^gd32e23", re.IGNORECASE), "target/gd32e23x.cfg"),
    (re.compile(r"^gd32vf103", re.IGNORECASE), "target/gd32vf103.cfg"),
    (re.compile(r"^nrf51", re.IGNORECASE), "target/nrf51.cfg"),
    (re.compile(r"^nrf52", re.IGNORECASE), "target/nrf52.cfg"),
    (re.compile(r"^nrf91", re.IGNORECASE), "target/nrf91.cfg"),
    (re.compile(r"^rp2040", re.IGNORECASE), "target/rp2040.cfg"),
    (re.compile(r"^at32f4", re.IGNORECASE), "target/stm32f4x.cfg"),
)


def infer_openocd_target_cfg(mcu_model: str) -> str | None:
    """Infer standard OpenOCD target/*.cfg path from common MCU model strings."""
    cleaned = mcu_model.strip()
    if cleaned.endswith(".cfg"):
        return cleaned
    for pattern, cfg in _TARGET_CFG_PATTERNS:
        if pattern.search(cleaned):
            return cfg
    return None


def discover_openocd_executable(custom_path: str = "") -> str | None:
    """Locate openocd binary from custom path, system PATH, or common Windows/Linux locations."""
    if custom_path:
        p = Path(custom_path)
        if p.is_file():
            return str(p)
        if p.is_dir():
            for rel in ("openocd.exe", "openocd", "bin/openocd.exe", "bin/openocd"):
                cand = p / rel
                if cand.is_file():
                    return str(cand)

    for exe_name in ("openocd.exe", "openocd"):
        found = shutil.which(exe_name)
        if found:
            return found

    for cand_str in (
        "C:/OpenOCD/bin/openocd.exe",
        "C:/Program Files/OpenOCD/bin/openocd.exe",
        "/usr/bin/openocd",
        "/usr/local/bin/openocd",
    ):
        if Path(cand_str).is_file():
            return cand_str
    return None


def _infer_scripts_dir(exe_path: str, explicit_scripts_dir: str) -> str | None:
    if explicit_scripts_dir:
        return Path(explicit_scripts_dir).as_posix()
    exe = Path(exe_path)
    sibling_share = exe.parent.parent / "share" / "openocd" / "scripts"
    if sibling_share.is_dir():
        return sibling_share.as_posix()
    return None


def _tcl_brace_path(raw_path: str) -> str:
    """Convert local path to forward-slash Tcl brace-quoted literal safe for spaces and backslashes."""
    posix = Path(raw_path).as_posix()
    return f"{{{posix}}}"


class OpenOcdDriver(ProbeDriver):
    """ProbeDriver adapter for Open On-Chip Debugger (OpenOCD)."""

    driver_id = "openocd"
    display_name = "OpenOCD"
    description = "跨架构开源片上调试与烧录工具，支持 CMSIS-DAP、ST-Link、J-Link、FTDI 等各类接口及自定义 Tcl 脚本"
    supported_protocols = (TransportProtocol.SWD, TransportProtocol.JTAG)
    supported_erase_modes = (
        EraseMode.SECTOR,
        EraseMode.CHIP,
        EraseMode.MASS,
        EraseMode.NONE,
    )

    def __init__(
        self,
        *,
        command_runner: CommandRunner | None = None,
        executable_finder: Callable[[str], str | None] | None = None,
    ) -> None:
        self._runner = command_runner or SubprocessCommandRunner()
        self._find_exe = executable_finder or discover_openocd_executable

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return (
            ConfigFieldSpec(
                key="interface_cfg",
                label="调试器接口配置 (-f interface)",
                field_type=FieldType.SELECT,
                default="interface/cmsis-dap.cfg",
                required=True,
                options=(
                    SelectOption("interface/cmsis-dap.cfg", "CMSIS-DAP / DAPLink"),
                    SelectOption("interface/stlink.cfg", "ST-Link V2 / V3"),
                    SelectOption("interface/jlink.cfg", "SEGGER J-Link"),
                    SelectOption("interface/ftdi/olimex-arm-usb-ocd-h.cfg", "FTDI Olimex OCD-H"),
                ),
                help_text="对应 OpenOCD interface/*.cfg 硬件调试接口脚本",
            ),
            ConfigFieldSpec(
                key="target_cfg",
                label="目标芯片配置 (-f target)",
                field_type=FieldType.TEXT,
                default="",
                placeholder="留空按 MCU 型号自动推导（如 target/stm32f4x.cfg）",
                help_text="OpenOCD 目标芯片脚本相对或绝对路径；常见 STM32/GD32/nRF52/RP2040 可自动匹配",
            ),
            ConfigFieldSpec(
                key="openocd_path",
                label="OpenOCD 可执行文件路径",
                field_type=FieldType.PATH,
                default="",
                placeholder="留空自动从系统 PATH 检测 openocd",
                help_text="openocd.exe 或其所在安装目录路径",
            ),
            ConfigFieldSpec(
                key="scripts_dir",
                label="OpenOCD Scripts 目录 (-s)",
                field_type=FieldType.PATH,
                default="",
                placeholder="留空自动使用 ../share/openocd/scripts",
                help_text="自定义 OpenOCD Tcl 脚本搜索根目录",
            ),
            ConfigFieldSpec(
                key="adapter_serial",
                label="调试器序列号 (adapter serial)",
                field_type=FieldType.TEXT,
                default="",
                placeholder="单调试器留空即可",
                help_text="多探针接入时通过 adapter serial 锁定特定硬件",
            ),
            ConfigFieldSpec(
                key="reset_config",
                label="硬件复位线策略 (reset_config)",
                field_type=FieldType.SELECT,
                default="none",
                options=(
                    SelectOption("none", "默认软复位 (none)"),
                    SelectOption("srst_only", "启用 nSRST 引脚 (srst_only)"),
                    SelectOption("connect_assert_srst", "按住硬件复位连接 (assert_srst)"),
                ),
                help_text="针对低功耗休眠或 SWD 引脚复用目标，建议选“按住硬件复位连接”",
            ),
            ConfigFieldSpec(
                key="verify_after_flash",
                label="烧录后校验镜像 (verify_image)",
                field_type=FieldType.BOOLEAN,
                default=True,
                help_text="全部固件写入后逐一执行 verify_image 比对校验",
            ),
            ConfigFieldSpec(
                key="reset_after_flash",
                label="烧录后复位并运行 (reset run)",
                field_type=FieldType.BOOLEAN,
                default=True,
                help_text="烧录校验完成后自动执行 reset run 启动程序",
            ),
            ConfigFieldSpec(
                key="extra_commands",
                label="附加 Tcl 初始化指令",
                field_type=FieldType.TEXTAREA,
                default="",
                placeholder="每行一条 OpenOCD Tcl 指令（在 init 前执行）",
                help_text="用于特殊解锁、双核配置或外部 QSPI 初始化",
            ),
        )

    def _resolve_target_cfg(self, common: CommonConfig, driver_config: dict[str, Any]) -> str:
        explicit = str(driver_config.get("target_cfg") or "").strip()
        if explicit:
            return Path(explicit).as_posix() if ("\\" in explicit or ":" in explicit) else explicit
        inferred = infer_openocd_target_cfg(common.mcu_model)
        if inferred:
            return inferred
        raise ConfigValidationError(
            f"Cannot automatically infer OpenOCD target_cfg from MCU model {common.mcu_model!r}; "
            "please specify target_cfg explicitly (e.g. 'target/stm32f4x.cfg')",
            field_name="target_cfg",
        )

    def validate_driver_config(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        *,
        check_files_exist: bool = True,
    ) -> None:
        self._resolve_target_cfg(common, driver_config)

    def _resolve_exe(self, driver_config: dict[str, Any]) -> str:
        custom = str(driver_config.get("openocd_path") or "").strip()
        exe = self._find_exe(custom)
        if not exe:
            raise DriverExecutionError(
                "openocd executable not found; install OpenOCD or specify openocd_path"
            )
        return exe

    def _build_base_args(
        self, exe: str, common: CommonConfig, driver_config: dict[str, Any]
    ) -> list[str]:
        args = [exe]
        scripts_dir = _infer_scripts_dir(exe, str(driver_config.get("scripts_dir") or "").strip())
        if scripts_dir:
            args.extend(["-s", scripts_dir])

        interface_cfg = str(driver_config.get("interface_cfg") or "interface/cmsis-dap.cfg").strip()
        args.extend(["-f", interface_cfg])

        serial = str(driver_config.get("adapter_serial") or "").strip()
        if serial:
            args.extend(["-c", f"adapter serial {serial}"])

        args.extend(["-c", f"transport select {common.protocol.value}"])
        args.extend(["-c", f"adapter speed {common.speed_khz}"])

        target_cfg = self._resolve_target_cfg(common, driver_config)
        args.extend(["-f", target_cfg])

        reset_cfg = str(driver_config.get("reset_config") or "none").strip()
        if reset_cfg == "srst_only":
            args.extend(["-c", "reset_config srst_only"])
        elif reset_cfg == "connect_assert_srst":
            args.extend(["-c", "reset_config srst_only srst_nogate connect_assert_srst"])

        raw_extra = driver_config.get("extra_commands")
        if raw_extra:
            for line in str(raw_extra).splitlines():
                cmd = line.strip()
                if cmd and not cmd.startswith("#"):
                    args.extend(["-c", cmd])
        return args

    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        exe = self._resolve_exe(driver_config)
        args = [*self._build_base_args(exe, common, driver_config), "-c", "init; shutdown"]
        res = self._runner.run(args, timeout_sec=10.0)
        output = res.combined_output
        if res.returncode != 0 or _has_openocd_error(output):
            detail = _extract_openocd_error_line(output) or "Target MCU not detected by OpenOCD"
            return TargetPresence(connected=False, detail=detail)
        return TargetPresence(
            connected=True,
            detail=f"OpenOCD connected ({common.mcu_model})",
            target_id=common.mcu_model,
        )

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        started = time.monotonic()
        logs: list[str] = []

        def _log(msg: str) -> None:
            logs.append(msg)
            if emit_log:
                emit_log(msg)

        exe = self._resolve_exe(driver_config)
        args = self._build_base_args(exe, common, driver_config)

        tcl_steps: list[str] = ["init", "reset init"]
        if common.erase_mode in (EraseMode.CHIP, EraseMode.MASS):
            tcl_steps.append(
                "for {set b 0} {$b < [llength [flash list]]} {incr b} { flash erase_sector $b 0 last }"
            )

        active_fws = common.active_firmwares
        for fw in active_fws:
            braced_path = _tcl_brace_path(fw.path)
            addr_suffix = (
                f" {fw.address_hex}" if (fw.requires_address and fw.address is not None) else ""
            )
            if common.erase_mode is EraseMode.SECTOR:
                tcl_steps.append(f"flash write_image erase unlock {braced_path}{addr_suffix}")
            elif common.erase_mode in (EraseMode.CHIP, EraseMode.MASS):
                tcl_steps.append(f"flash write_image unlock {braced_path}{addr_suffix}")
            else:
                tcl_steps.append(f"flash write_image {braced_path}{addr_suffix}")

        if driver_config.get("verify_after_flash", True):
            for fw in active_fws:
                braced_path = _tcl_brace_path(fw.path)
                addr_suffix = (
                    f" {fw.address_hex}" if (fw.requires_address and fw.address is not None) else ""
                )
                tcl_steps.append(f"verify_image {braced_path}{addr_suffix}")

        if driver_config.get("reset_after_flash", True):
            tcl_steps.append("reset run")
        tcl_steps.append("shutdown")

        for step in tcl_steps:
            args.extend(["-c", step])

        _log(
            f"[OpenOCD] Programming {len(active_fws)} firmware(s) for {common.mcu_model} (erase={common.erase_mode.value})..."
        )
        res = self._runner.run(args, timeout_sec=120.0)
        output = res.combined_output
        for line in output.splitlines():
            if line.strip():
                _log(f"[OpenOCD] {line.strip()}")

        elapsed = time.monotonic() - started
        if res.returncode != 0 or _has_openocd_error(output):
            err_line = _extract_openocd_error_line(output) or f"exit code {res.returncode}"
            return FlashExecutionResult(
                success=False,
                erased=False,
                flashed_files=(),
                duration_sec=elapsed,
                message=f"OpenOCD flash failed: {err_line}",
                logs=tuple(logs),
            )

        return FlashExecutionResult(
            success=True,
            erased=common.erase_mode is not EraseMode.NONE,
            flashed_files=tuple(fw.path for fw in active_fws),
            duration_sec=elapsed,
            message=f"Flashed {len(active_fws)} firmware(s) via OpenOCD in {elapsed:.2f}s",
            logs=tuple(logs),
        )


def _has_openocd_error(output: str) -> bool:
    for line in output.splitlines():
        if line.lstrip().startswith("Error:"):
            return True
    return False


def _extract_openocd_error_line(output: str) -> str:
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if stripped.startswith("Error:"):
            return stripped
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    return lines[-1] if lines else ""
