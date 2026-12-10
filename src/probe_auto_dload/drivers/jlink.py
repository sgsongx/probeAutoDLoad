"""SEGGER J-Link probe driver supporting both pylink DLL SDK and JLink.exe Commander CLI."""

from __future__ import annotations

import re
import shutil
import tempfile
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
from probe_auto_dload.models import CommonConfig, EraseMode, TransportProtocol

_DP_ID_RE = re.compile(r"0x[0-9A-Fa-f]{6,8}")
_JLINK_FAILURE_MARKERS = (
    "cannot connect to target",
    "failed to connect",
    "failed to open file",
    "failed to ",
    "could not connect",
    "cannot connect to j-link",
    "no j-link found",
    "communication timed out",
    "error:",
    "programming failed",
    "verification failed",
    "unknown device",
)

_JLINK_TRANSIENT_USB_MARKERS = (
    "cannot connect to j-link",
    "communication timed out",
)

# SEGGER TIF constants matching pylink.enums.JLinkInterfaces (JTAG=0, SWD=1)
_TIF_JTAG = 0
_TIF_SWD = 1


def discover_jlink_executable(custom_path: str = "") -> str | None:
    """Locate JLink.exe (Windows) or JLinkExe (Linux/macOS) from user path, PATH, or SEGGER dirs."""
    if custom_path:
        p = Path(custom_path)
        if p.is_file():
            return str(p)
        if p.is_dir():
            for name in ("JLink.exe", "JLinkExe"):
                cand = p / name
                if cand.is_file():
                    return str(cand)

    for exe_name in ("JLink.exe", "JLinkExe"):
        found = shutil.which(exe_name)
        if found:
            return found

    search_roots = [
        Path("C:/Program Files/SEGGER"),
        Path("C:/Program Files (x86)/SEGGER"),
        Path("/opt/SEGGER"),
    ]
    candidates: list[Path] = []
    for root in search_roots:
        if root.is_dir():
            for sub in sorted(root.glob("JLink*"), reverse=True):
                for name in ("JLink.exe", "JLinkExe"):
                    cand = sub / name
                    if cand.is_file():
                        candidates.append(cand)
    return str(candidates[0]) if candidates else None


def _default_pylink_factory(dll_path: str = "") -> Any:
    import pylink  # type: ignore[import-not-found]

    if dll_path:
        p = Path(dll_path)
        if p.is_dir():
            for dll_name in (
                "JLink_x64.dll",
                "JLinkARM.dll",
                "libjlinkarm.so",
                "libjlinkarm.dylib",
            ):
                cand = p / dll_name
                if cand.is_file():
                    p = cand
                    break
        lib = pylink.library.Library(dllpath=str(p))
        return pylink.JLink(lib=lib)
    return pylink.JLink()


def _pylink_available() -> bool:
    try:
        import pylink  # noqa: F401

        return True
    except Exception:
        return False


class JLinkDriver(ProbeDriver):
    """ProbeDriver adapter for SEGGER J-Link debug probes."""

    driver_id = "jlink"
    display_name = "SEGGER J-Link"
    description = (
        "支持 pylink 原生 DLL 接口与 JLink.exe 命令行脚本两种后端，支持供电控制与序列号绑定"
    )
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
        pylink_factory: Callable[[str], Any] | None = None,
        executable_finder: Callable[[str], str | None] | None = None,
    ) -> None:
        self._runner = command_runner or SubprocessCommandRunner()
        self._pylink_factory = pylink_factory
        self._find_exe = executable_finder or discover_jlink_executable

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return (
            ConfigFieldSpec(
                key="backend",
                label="执行后端",
                field_type=FieldType.SELECT,
                default="auto",
                options=(
                    SelectOption("auto", "自动选择 (优先 pylink SDK)"),
                    SelectOption("pylink", "pylink 原生 DLL SDK"),
                    SelectOption("jlink_exe", "JLink.exe 命令行脚本"),
                ),
                help_text="自动模式下优先调用已安装的 pylink DLL，否则回退调用 SEGGER JLink.exe",
            ),
            ConfigFieldSpec(
                key="tool_path",
                label="J-Link 工具/DLL 路径",
                field_type=FieldType.PATH,
                default="",
                placeholder="留空自动搜索 C:\\Program Files\\SEGGER\\JLink*",
                help_text="可填写 JLink.exe、JLink_x64.dll 或 SEGGER 安装目录路径",
            ),
            ConfigFieldSpec(
                key="serial_no",
                label="探针序列号 (S/N)",
                field_type=FieldType.TEXT,
                default="",
                placeholder="如 123456789（单探针留空即可）",
                help_text="多台 J-Link 同时接入电脑时，指定目标 J-Link 的 USB 序列号",
            ),
            ConfigFieldSpec(
                key="ip_addr",
                label="远程 J-Link IP",
                field_type=FieldType.TEXT,
                default="",
                placeholder="如 192.168.1.50（USB 直连留空）",
                help_text="通过以太网连接 J-Link Remote Server 时填写",
            ),
            ConfigFieldSpec(
                key="power_target",
                label="J-Link 对目标板供电 (5V)",
                field_type=FieldType.BOOLEAN,
                default=False,
                help_text="烧录前开启 J-Link Pin 19 供电 (power on)",
            ),
            ConfigFieldSpec(
                key="verify_after_flash",
                label="烧录后校验 Flash",
                field_type=FieldType.BOOLEAN,
                default=True,
                help_text="启用数据回读比对校验，确保写入无误",
            ),
            ConfigFieldSpec(
                key="reset_after_flash",
                label="烧录后复位并运行",
                field_type=FieldType.BOOLEAN,
                default=True,
                help_text="全部固件写入完成后触发硬件/内核复位并启动运行",
            ),
            ConfigFieldSpec(
                key="extra_commands",
                label="附加 J-Link 指令",
                field_type=FieldType.TEXTAREA,
                default="",
                placeholder="每行一条可选指令，例如：SetResetType 2",
                help_text="在连接目标前附加执行的 J-Link Commander 扩展指令",
            ),
        )

    def _select_backend(self, driver_config: dict[str, Any]) -> str:
        requested = str(driver_config.get("backend", "auto")).strip().lower()
        if requested in ("pylink", "jlink_exe"):
            return requested
        if self._pylink_factory is not None or _pylink_available():
            return "pylink"
        return "jlink_exe"

    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        backend = self._select_backend(driver_config)
        if backend == "pylink":
            return self._probe_via_pylink(common, driver_config)
        return self._probe_via_cli(common, driver_config)

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        backend = self._select_backend(driver_config)
        if backend == "pylink":
            return self._flash_via_pylink(common, driver_config, emit_log=emit_log)
        return self._flash_via_cli(common, driver_config, emit_log=emit_log)

    # ------------------------------------------------------------------
    # pylink Native DLL Backend
    # ------------------------------------------------------------------
    def _open_pylink_handle(self, driver_config: dict[str, Any]) -> Any:
        factory = self._pylink_factory or _default_pylink_factory
        tool_path = str(driver_config.get("tool_path") or "").strip()
        return factory(tool_path)

    def _probe_via_pylink(
        self, common: CommonConfig, driver_config: dict[str, Any]
    ) -> TargetPresence:
        handle = self._open_pylink_handle(driver_config)
        try:
            serial_raw = str(driver_config.get("serial_no") or "").strip()
            serial_no = int(serial_raw) if serial_raw else None
            ip_addr = str(driver_config.get("ip_addr") or "").strip() or None
            handle.open(serial_no=serial_no, ip_addr=ip_addr)

            if driver_config.get("power_target"):
                handle.power_on()

            tif = _TIF_SWD if common.protocol is TransportProtocol.SWD else _TIF_JTAG
            handle.set_tif(tif)
            for cmd in _split_extra_commands(driver_config.get("extra_commands")):
                handle.exec_command(cmd)

            handle.connect(common.mcu_model, speed=common.speed_khz)
            if not handle.target_connected():
                return TargetPresence(connected=False, detail="Target MCU not connected")
            core_id = handle.core_id()
            if core_id in (0, -1):
                return TargetPresence(connected=False, detail="No valid ARM core ID detected")
            hex_id = f"0x{core_id:08X}"
            return TargetPresence(
                connected=True,
                detail=f"J-Link pylink connected ({common.mcu_model}, CoreID={hex_id})",
                target_id=hex_id,
            )
        except Exception as exc:
            return TargetPresence(connected=False, detail=str(exc))
        finally:
            try:
                handle.close()
            except Exception:
                pass

    def _flash_via_pylink(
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

        handle = self._open_pylink_handle(driver_config)
        flashed: list[str] = []
        erased = False
        try:
            serial_raw = str(driver_config.get("serial_no") or "").strip()
            serial_no = int(serial_raw) if serial_raw else None
            ip_addr = str(driver_config.get("ip_addr") or "").strip() or None
            _log(f"[J-Link/pylink] Opening probe (serial={serial_no or 'auto'})...")
            handle.open(serial_no=serial_no, ip_addr=ip_addr)

            if driver_config.get("power_target"):
                _log("[J-Link/pylink] Enabling 5V target power supply...")
                handle.power_on()

            tif = _TIF_SWD if common.protocol is TransportProtocol.SWD else _TIF_JTAG
            handle.set_tif(tif)
            verify_flag = 1 if driver_config.get("verify_after_flash", True) else 0
            handle.exec_command(f"SetVerifyDownload = {verify_flag}")
            for cmd in _split_extra_commands(driver_config.get("extra_commands")):
                handle.exec_command(cmd)

            _log(
                f"[J-Link/pylink] Connecting to {common.mcu_model} via {common.protocol.value.upper()} @ {common.speed_khz} kHz..."
            )
            handle.connect(common.mcu_model, speed=common.speed_khz)

            if common.erase_mode in (EraseMode.CHIP, EraseMode.MASS):
                _log(f"[J-Link/pylink] Executing {common.erase_mode.value} flash erase...")
                handle.erase()
                erased = True
            elif common.erase_mode is EraseMode.SECTOR:
                _log("[J-Link/pylink] Using automatic sector erase during flash download.")
                erased = True

            for idx, fw in enumerate(common.active_firmwares, start=1):
                use_addr = fw.requires_address and fw.address is not None
                addr = fw.address if use_addr and fw.address is not None else 0
                addr_note = f" @ {fw.address_hex}" if use_addr else " (embedded address)"
                _log(
                    f"[J-Link/pylink] Flashing firmware ({idx}/{len(common.active_firmwares)}): {fw.path}{addr_note}"
                )
                handle.flash_file(fw.path, addr)
                flashed.append(fw.path)

            if driver_config.get("reset_after_flash", True):
                _log("[J-Link/pylink] Resetting and starting target MCU...")
                handle.reset(ms=10, halt=False)

            elapsed = time.monotonic() - started
            _log(f"[J-Link/pylink] Completed {len(flashed)} firmware(s) in {elapsed:.2f}s.")
            return FlashExecutionResult(
                success=True,
                erased=erased,
                flashed_files=tuple(flashed),
                duration_sec=elapsed,
                message=f"Flashed {len(flashed)} firmware(s) successfully",
                logs=tuple(logs),
            )
        except Exception as exc:
            elapsed = time.monotonic() - started
            err_msg = f"J-Link pylink flash failed: {exc}"
            _log(f"[J-Link/pylink] ERROR: {err_msg}")
            return FlashExecutionResult(
                success=False,
                erased=erased,
                flashed_files=tuple(flashed),
                duration_sec=elapsed,
                message=err_msg,
                logs=tuple(logs),
            )
        finally:
            try:
                handle.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # JLink.exe Commander CLI Backend
    # ------------------------------------------------------------------
    def _resolve_cli_exe(self, driver_config: dict[str, Any]) -> str:
        custom = str(driver_config.get("tool_path") or "").strip()
        exe = self._find_exe(custom)
        if not exe:
            raise DriverExecutionError(
                "JLink.exe not found; install SEGGER J-Link or specify tool_path in J-Link driver settings"
            )
        return exe

    def _build_cli_args(
        self, exe: str, script_path: str, driver_config: dict[str, Any]
    ) -> list[str]:
        args = [exe, "-NoGui", "1", "-ExitOnError", "1"]
        serial_no = str(driver_config.get("serial_no") or "").strip()
        ip_addr = str(driver_config.get("ip_addr") or "").strip()
        if serial_no:
            args.extend(["-USB", serial_no])
        if ip_addr:
            args.extend(["-IP", ip_addr])
        args.extend(["-CommandFile", script_path])
        return args

    def _build_header_lines(self, common: CommonConfig, driver_config: dict[str, Any]) -> list[str]:
        lines: list[str] = []
        if driver_config.get("power_target"):
            lines.append("power on")
            lines.append("sleep 50")
        for cmd in _split_extra_commands(driver_config.get("extra_commands")):
            lines.append(cmd)
        tif_str = "SWD" if common.protocol is TransportProtocol.SWD else "JTAG"
        lines.append(f"si {tif_str}")
        lines.append(f"speed {common.speed_khz}")
        lines.append(f"device {common.mcu_model}")
        lines.append("connect")
        return lines

    def _run_jlink_script(
        self,
        lines: list[str],
        driver_config: dict[str, Any],
        *,
        timeout_sec: float = 60.0,
    ) -> tuple[int, str]:
        exe = self._resolve_cli_exe(driver_config)
        script_text = "\n".join([*lines, "q", ""])
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".jlink", encoding="utf-8", delete=False
        ) as tmp:
            tmp.write(script_text)
            tmp_path = Path(tmp.name)
        try:
            args = self._build_cli_args(exe, str(tmp_path), driver_config)
            res = self._runner.run(args, timeout_sec=timeout_sec)
            return res.returncode, res.combined_output
        finally:
            tmp_path.unlink(missing_ok=True)

    def _probe_via_cli(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        lines = self._build_header_lines(common, driver_config)
        code, output = self._run_jlink_script(lines, driver_config, timeout_sec=10.0)
        lowered = output.lower()
        if code != 0 or any(marker in lowered for marker in _JLINK_FAILURE_MARKERS):
            summary = _extract_last_meaningful_line(output) or "Target MCU not detected"
            return TargetPresence(connected=False, detail=summary)
        dp_match = _DP_ID_RE.search(output)
        target_id = dp_match.group(0) if dp_match else None
        return TargetPresence(
            connected=True,
            detail=f"J-Link connected ({common.mcu_model}{', ' + target_id if target_id else ''})",
            target_id=target_id,
        )

    def _flash_via_cli(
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

        lines = self._build_header_lines(common, driver_config)
        lines.append("h")
        verify_enabled = bool(driver_config.get("verify_after_flash", True))
        lines.append(f"exec SetVerifyDownload = {1 if verify_enabled else 0}")
        if common.erase_mode is EraseMode.NONE:
            lines.append("exec SetAllowFlashCache = 0")

        erased = common.erase_mode is not EraseMode.NONE
        if common.erase_mode in (EraseMode.CHIP, EraseMode.MASS):
            lines.append("erase")

        active_fws = common.active_firmwares
        for fw in active_fws:
            norm_path = str(Path(fw.path))
            if fw.requires_address and fw.address is not None:
                lines.append(f'loadfile "{norm_path}", {fw.address_hex}')
                if verify_enabled:
                    lines.append(f'verifybin "{norm_path}", {fw.address_hex}')
            else:
                lines.append(f'loadfile "{norm_path}"')

        if driver_config.get("reset_after_flash", True):
            lines.append("r")
            lines.append("g")

        _log(
            f"[J-Link/CLI] Executing batch flash for {common.mcu_model} ({len(active_fws)} firmware(s), erase={common.erase_mode.value})..."
        )
        code, output = self._run_jlink_script(lines, driver_config, timeout_sec=120.0)
        if any(m in output.lower() for m in _JLINK_TRANSIENT_USB_MARKERS):
            time.sleep(0.15)
            code, output = self._run_jlink_script(lines, driver_config, timeout_sec=120.0)

        for out_line in output.splitlines():
            if out_line.strip():
                _log(f"[J-Link] {out_line.strip()}")

        elapsed = time.monotonic() - started
        lowered = output.lower()
        failed = code != 0 or any(marker in lowered for marker in _JLINK_FAILURE_MARKERS)
        if failed:
            reason = _extract_jlink_error_line(output) or f"JLink.exe exited with code {code}"
            return FlashExecutionResult(
                success=False,
                erased=False,
                flashed_files=(),
                duration_sec=elapsed,
                message=f"J-Link flash failed: {reason}",
                logs=tuple(logs),
            )

        return FlashExecutionResult(
            success=True,
            erased=erased,
            flashed_files=tuple(fw.path for fw in active_fws),
            duration_sec=elapsed,
            message=f"Flashed {len(active_fws)} firmware(s) via J-Link in {elapsed:.2f}s",
            logs=tuple(logs),
        )


def _split_extra_commands(raw: Any) -> list[str]:
    if not raw:
        return []
    return [line.strip() for line in str(raw).splitlines() if line.strip()]


def _extract_last_meaningful_line(output: str) -> str:
    return _extract_jlink_error_line(output)


_JLINK_TEARDOWN_PREFIXES = (
    "ondisconnecttarget(",
    "script processing completed",
    "j-link>q",
)


def _extract_jlink_error_line(output: str) -> str:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    for ln in reversed(lines):
        low = ln.lower()
        if any(marker in low for marker in _JLINK_FAILURE_MARKERS):
            return ln
    for ln in reversed(lines):
        low = ln.lower()
        if not low.startswith(_JLINK_TEARDOWN_PREFIXES):
            return ln
    return lines[-1] if lines else ""
