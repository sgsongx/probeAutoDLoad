"""pyOCD probe driver supporting both pyOCD Python SDK and pyocd CLI binary."""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Protocol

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
    SRECORD_FIRMWARE_FORMATS,
    CommonConfig,
    ConfigValidationError,
    EraseMode,
    FirmwareImage,
    TransportProtocol,
)


class PyOcdApiGateway(Protocol):
    """System-boundary port wrapping the pyOCD Python SDK."""

    def probe(
        self, *, unique_id: str | None, options: dict[str, Any]
    ) -> tuple[bool, str, str | None]: ...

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
    ) -> None: ...


class RealPyOcdApiGateway:
    """Production adapter calling pyocd.core.helpers.ConnectHelper, FlashEraser, and FileProgrammer."""

    def probe(
        self, *, unique_id: str | None, options: dict[str, Any]
    ) -> tuple[bool, str, str | None]:
        from pyocd.core.helpers import ConnectHelper  # type: ignore[import-not-found]

        session = ConnectHelper.session_with_chosen_probe(
            blocking=False,
            return_first=True,
            unique_id=unique_id,
            auto_open=False,
            options=options,
        )
        if session is None:
            return False, "No pyOCD-compatible debug probe connected", None
        try:
            session.open(init_board=True)
            target = session.target
            part = getattr(target, "part_number", None) or options.get("target_override")
            return True, f"pyOCD connected to {part}", str(part) if part else None
        except Exception as exc:
            return False, str(exc), None
        finally:
            try:
                session.close()
            except Exception:
                pass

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
        from pyocd.core.helpers import ConnectHelper  # type: ignore[import-not-found]
        from pyocd.flash.eraser import FlashEraser  # type: ignore[import-not-found]
        from pyocd.flash.file_programmer import FileProgrammer  # type: ignore[import-not-found]

        session = ConnectHelper.session_with_chosen_probe(
            blocking=False,
            return_first=True,
            unique_id=unique_id,
            auto_open=False,
            options=options,
        )
        if session is None:
            raise DriverExecutionError("No pyOCD-compatible debug probe connected")

        try:
            session.open(init_board=True)
            if erase_mode == EraseMode.MASS.value:
                FlashEraser(session, FlashEraser.Mode.MASS).erase()
                programmer_erase = "sector"
            elif erase_mode == EraseMode.CHIP.value:
                FlashEraser(session, FlashEraser.Mode.CHIP).erase()
                programmer_erase = "sector"
            else:
                programmer_erase = "sector"

            programmer = FileProgrammer(
                session,
                chip_erase=programmer_erase,
                smart_flash=smart_flash if erase_mode != EraseMode.NONE.value else True,
                trust_crc=trust_crc,
                keep_unwritten=keep_unwritten,
                no_reset=True,
            )
            for file_path, fmt, base_addr in files:
                kwargs: dict[str, Any] = {}
                if base_addr is not None and fmt == "bin":
                    kwargs["base_address"] = base_addr
                programmer.add_file(file_path, file_format=None, **kwargs)
            programmer.commit()

            if reset_after and session.target is not None:
                session.target.reset()
        finally:
            try:
                session.close()
            except Exception:
                pass


def _pyocd_module_available() -> bool:
    try:
        import pyocd  # noqa: F401

        return True
    except Exception:
        return False


def discover_pyocd_executable(custom_path: str = "") -> str | None:
    if custom_path:
        p = Path(custom_path)
        if p.is_file():
            return str(p)
        if p.is_dir():
            for name in ("pyocd.exe", "pyocd"):
                cand = p / name
                if cand.is_file():
                    return str(cand)
    for name in ("pyocd.exe", "pyocd"):
        found = shutil.which(name)
        if found:
            return found
    return None


class PyOcdDriver(ProbeDriver):
    """ProbeDriver adapter for pyOCD (CMSIS-DAP / DAPLink / ST-Link / J-Link)."""

    driver_id = "pyocd"
    display_name = "pyOCD"
    description = "面向 Arm Cortex-M 的开源调试烧录框架，原生支持 CMSIS-DAP / DAPLink / ST-Link 及 CMSIS-Pack 器件包"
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
        api_gateway: PyOcdApiGateway | None = None,
        command_runner: CommandRunner | None = None,
        executable_finder: Callable[[str], str | None] | None = None,
    ) -> None:
        self._api = api_gateway
        self._runner = command_runner or SubprocessCommandRunner()
        self._find_exe = executable_finder or discover_pyocd_executable

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return (
            ConfigFieldSpec(
                key="backend",
                label="执行后端",
                field_type=FieldType.SELECT,
                default="auto",
                options=(
                    SelectOption("auto", "自动选择 (优先 Python SDK)"),
                    SelectOption("python_api", "pyOCD Python SDK"),
                    SelectOption("pyocd_cli", "pyocd 命令行工具"),
                ),
                help_text="Python SDK 模式支持多固件同扇区智能合并提交；跨环境时可自动回退 CLI",
            ),
            ConfigFieldSpec(
                key="pyocd_path",
                label="pyocd 可执行文件路径",
                field_type=FieldType.PATH,
                default="",
                placeholder="留空自动从系统 PATH 检测 pyocd",
                help_text="使用 CLI 后端时的 pyocd 可执行文件位置",
            ),
            ConfigFieldSpec(
                key="probe_uid",
                label="探针 Unique ID",
                field_type=FieldType.TEXT,
                default="",
                placeholder="如 07000001066eff（单探针留空自动匹配）",
                help_text="多探针并存时按完整或前缀 Unique ID 指定目标调试器",
            ),
            ConfigFieldSpec(
                key="pack_path",
                label="CMSIS-Pack (.pack) 路径",
                field_type=FieldType.PATH,
                default="",
                placeholder="如 E:\\Packs\\Keil.STM32F4xx_DFP.pack（内置型号留空）",
                help_text="烧录非 pyOCD 内置型号时加载外部 CMSIS 器件支持包",
            ),
            ConfigFieldSpec(
                key="connect_mode",
                label="连接复位策略",
                field_type=FieldType.SELECT,
                default="under-reset",
                options=(
                    SelectOption("under-reset", "按住复位连接 (Under-Reset)"),
                    SelectOption("halt", "连接后暂停内核 (Halt)"),
                    SelectOption("pre-reset", "连接前脉冲复位 (Pre-Reset)"),
                    SelectOption("attach", "不暂停附加 (Attach)"),
                ),
                help_text="控制 pyOCD 握手期间对目标芯片 nRST 与内核暂停的处理方式（低功耗恢复推荐按住复位连接）",
            ),
            ConfigFieldSpec(
                key="smart_flash",
                label="智能差异写入 (Smart Flash)",
                field_type=FieldType.BOOLEAN,
                default=True,
                help_text="写入前对比目标页内容，跳过相同数据页以缩短批量烧录耗时",
            ),
            ConfigFieldSpec(
                key="trust_crc",
                label="启用快速 CRC 校验 (Trust CRC)",
                field_type=FieldType.BOOLEAN,
                default=False,
                help_text="仅对比 Flash 页 CRC32 判断数据一致性，进一步加速检验",
            ),
            ConfigFieldSpec(
                key="reset_after_flash",
                label="烧录后复位并运行",
                field_type=FieldType.BOOLEAN,
                default=True,
                help_text="固件提交完成后触发目标 MCU 复位启动",
            ),
            ConfigFieldSpec(
                key="extra_options",
                label="附加会话选项 (key=value)",
                field_type=FieldType.TEXTAREA,
                default="",
                placeholder="每行一项，例如：enable_multicore=false",
                help_text="传递给 pyOCD Session 的高级选项参数",
            ),
        )

    def validate_driver_config(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        *,
        check_files_exist: bool = True,
    ) -> None:
        pack_path = str(driver_config.get("pack_path") or "").strip()
        if check_files_exist and pack_path and not Path(pack_path).is_file():
            raise ConfigValidationError(
                f"CMSIS-Pack file does not exist: {pack_path}",
                field_name="pack_path",
            )
        _parse_key_value_options(driver_config.get("extra_options"))

    def _select_backend(self, driver_config: dict[str, Any]) -> str:
        requested = str(driver_config.get("backend", "auto")).strip().lower()
        if requested in ("python_api", "pyocd_cli"):
            return requested
        if self._api is not None or _pyocd_module_available():
            return "python_api"
        return "pyocd_cli"

    def _build_session_options(
        self, common: CommonConfig, driver_config: dict[str, Any]
    ) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "frequency": common.speed_khz * 1000,
            "target_override": common.mcu_model.strip().lower(),
            "wire_protocol": common.protocol.value,
            "connect_mode": str(driver_config.get("connect_mode") or "under-reset"),
        }
        pack_path = str(driver_config.get("pack_path") or "").strip()
        if pack_path:
            opts["pack"] = [pack_path]
        opts.update(_parse_key_value_options(driver_config.get("extra_options")))
        return opts

    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        backend = self._select_backend(driver_config)
        if backend == "python_api":
            gateway = self._api or RealPyOcdApiGateway()
            uid = str(driver_config.get("probe_uid") or "").strip() or None
            opts = self._build_session_options(common, driver_config)
            connected, detail, target_id = gateway.probe(unique_id=uid, options=opts)
            return TargetPresence(connected=connected, detail=detail, target_id=target_id)
        return self._probe_via_cli(common, driver_config)

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        backend = self._select_backend(driver_config)
        if backend == "python_api":
            return self._flash_via_api(common, driver_config, emit_log=emit_log)
        return self._flash_via_cli(common, driver_config, emit_log=emit_log)

    def _flash_via_api(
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

        gateway = self._api or RealPyOcdApiGateway()
        uid = str(driver_config.get("probe_uid") or "").strip() or None
        opts = self._build_session_options(common, driver_config)
        active_fws = common.active_firmwares
        with ExitStack() as stack:
            try:
                files = self._prepare_pyocd_files(active_fws, stack, _log)
                keep_unwritten = common.erase_mode is EraseMode.NONE

                _log(
                    f"[pyOCD/SDK] Connecting to {common.mcu_model} ({common.protocol.value.upper()} @ {common.speed_khz} kHz, erase={common.erase_mode.value})..."
                )
                gateway.flash(
                    unique_id=uid,
                    options=opts,
                    erase_mode=common.erase_mode.value,
                    files=files,
                    smart_flash=bool(driver_config.get("smart_flash", True)),
                    trust_crc=bool(driver_config.get("trust_crc", False)),
                    keep_unwritten=keep_unwritten,
                    reset_after=bool(driver_config.get("reset_after_flash", True)),
                )
                elapsed = time.monotonic() - started
                _log(f"[pyOCD/SDK] Programmed {len(active_fws)} firmware(s) in {elapsed:.2f}s.")
                return FlashExecutionResult(
                    success=True,
                    erased=common.erase_mode is not EraseMode.NONE,
                    flashed_files=tuple(fw.path for fw in active_fws),
                    duration_sec=elapsed,
                    message=f"Flashed {len(active_fws)} firmware(s) via pyOCD SDK in {elapsed:.2f}s",
                    logs=tuple(logs),
                )
            except Exception as exc:
                elapsed = time.monotonic() - started
                err = f"pyOCD flash failed: {exc}"
                _log(f"[pyOCD/SDK] ERROR: {err}")
                return FlashExecutionResult(
                    success=False,
                    erased=False,
                    flashed_files=(),
                    duration_sec=elapsed,
                    message=err,
                    logs=tuple(logs),
                )

    # ------------------------------------------------------------------
    # pyocd CLI Backend
    # ------------------------------------------------------------------
    def _resolve_cli_exe(self, driver_config: dict[str, Any]) -> str:
        custom = str(driver_config.get("pyocd_path") or "").strip()
        exe = self._find_exe(custom)
        if not exe:
            raise DriverExecutionError(
                "pyocd executable not found; install pyocd or configure pyocd_path"
            )
        return exe

    def _build_common_cli_flags(
        self, common: CommonConfig, driver_config: dict[str, Any]
    ) -> list[str]:
        flags = [
            "-W",
            "--no-config",
            "-t",
            common.mcu_model.strip().lower(),
            "-f",
            str(common.speed_khz * 1000),
            "-M",
            str(driver_config.get("connect_mode") or "under-reset"),
            "-O",
            f"wire_protocol={common.protocol.value}",
        ]
        uid = str(driver_config.get("probe_uid") or "").strip()
        if uid:
            flags.extend(["-u", uid])
        pack_path = str(driver_config.get("pack_path") or "").strip()
        if pack_path:
            flags.extend(["--pack", pack_path])
        for key, val in _parse_key_value_options(driver_config.get("extra_options")).items():
            flags.extend(["-O", f"{key}={val}"])
        return flags

    def _probe_via_cli(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        exe = self._resolve_cli_exe(driver_config)
        args = [exe, "cmd", *self._build_common_cli_flags(common, driver_config), "-c", "status"]
        res = self._runner.run(args, timeout_sec=10.0)
        if res.returncode != 0:
            lines = [ln.strip() for ln in res.combined_output.splitlines() if ln.strip()]
            return TargetPresence(
                connected=False,
                detail=lines[-1] if lines else "Target MCU not detected by pyocd",
            )
        return TargetPresence(
            connected=True,
            detail=f"pyOCD CLI connected ({common.mcu_model})",
            target_id=common.mcu_model.strip().lower(),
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

        exe = self._resolve_cli_exe(driver_config)
        common_flags = self._build_common_cli_flags(common, driver_config)

        if common.erase_mode is EraseMode.MASS:
            _log("[pyOCD/CLI] Executing mass erase...")
            erase_res = self._runner.run([exe, "erase", *common_flags, "--mass"], timeout_sec=60.0)
            if erase_res.combined_output:
                _log(f"[pyOCD/CLI] {erase_res.combined_output}")
            if erase_res.returncode != 0:
                return FlashExecutionResult(
                    success=False,
                    erased=False,
                    flashed_files=(),
                    duration_sec=time.monotonic() - started,
                    message=f"pyOCD mass erase failed: {erase_res.combined_output}",
                    logs=tuple(logs),
                )

        erase_arg = "chip" if common.erase_mode is EraseMode.CHIP else "sector"
        load_args = [exe, "load", *common_flags, "-e", erase_arg]
        if driver_config.get("trust_crc"):
            load_args.append("--trust-crc")
        if not driver_config.get("reset_after_flash", True):
            load_args.append("--no-reset")
        if common.erase_mode is EraseMode.NONE:
            load_args.extend(["-O", "keep_unwritten=true"])

        active_fws = common.active_firmwares
        with ExitStack() as stack:
            try:
                prepared = self._prepare_pyocd_files(active_fws, stack, _log)
            except Exception as exc:
                return FlashExecutionResult(
                    success=False,
                    erased=False,
                    flashed_files=(),
                    duration_sec=time.monotonic() - started,
                    message=f"pyOCD firmware preparation failed: {exc}",
                    logs=tuple(logs),
                )
            for file_path, fmt, addr in prepared:
                if addr is not None and fmt == "bin":
                    load_args.append(f"{file_path}@0x{addr:08x}")
                else:
                    load_args.append(file_path)

            _log(f"[pyOCD/CLI] Programming {len(active_fws)} firmware image(s)...")
            res = self._runner.run(load_args, timeout_sec=120.0)
        if res.combined_output:
            for ln in res.combined_output.splitlines():
                if ln.strip():
                    _log(f"[pyOCD] {ln.strip()}")

        elapsed = time.monotonic() - started
        if res.returncode != 0:
            err_lines = [ln.strip() for ln in res.combined_output.splitlines() if ln.strip()]
            detail = err_lines[-1] if err_lines else f"exit {res.returncode}"
            return FlashExecutionResult(
                success=False,
                erased=False,
                flashed_files=(),
                duration_sec=elapsed,
                message=f"pyOCD load failed: {detail}",
                logs=tuple(logs),
            )
        return FlashExecutionResult(
            success=True,
            erased=common.erase_mode is not EraseMode.NONE,
            flashed_files=tuple(fw.path for fw in active_fws),
            duration_sec=elapsed,
            message=f"Flashed {len(active_fws)} firmware(s) via pyOCD CLI in {elapsed:.2f}s",
            logs=tuple(logs),
        )

    def _prepare_pyocd_files(
        self,
        firmwares: tuple[FirmwareImage, ...],
        stack: ExitStack,
        log_fn: Callable[[str], None],
    ) -> list[tuple[str, str, int | None]]:
        """Convert Motorola S-Record (.s37/.s19/.s28/.srec/.mot) files into temporary .hex files for pyOCD."""
        prepared: list[tuple[str, str, int | None]] = []
        for fw in firmwares:
            if fw.file_format in SRECORD_FIRMWARE_FORMATS:
                hex_text = convert_srecord_to_intel_hex(Path(fw.path))
                tmp = tempfile.NamedTemporaryFile(
                    mode="w", suffix=".hex", encoding="utf-8", delete=False
                )
                tmp.write(hex_text)
                tmp.close()
                tmp_path = Path(tmp.name)
                stack.callback(lambda p=tmp_path: p.unlink(missing_ok=True))
                log_fn(
                    f"[pyOCD] Converted Motorola S-Record {Path(fw.path).name} -> temporary Intel HEX"
                )
                prepared.append((str(tmp_path), "hex", None))
            else:
                prepared.append((fw.path, fw.file_format, fw.address))
        return prepared


def _format_ihex_record(length: int, offset: int, rec_type: int, data: bytes) -> str:
    header = bytes([length, (offset >> 8) & 0xFF, offset & 0xFF, rec_type])
    checksum = (-sum(header + data)) & 0xFF
    return f":{(header + data).hex().upper()}{checksum:02X}"


def convert_srecord_to_intel_hex(srec_path: Path | str) -> str:
    """Parse Motorola S-Record (.s37/.s19/.s28/.srec/.mot) with checksum verification into Intel HEX."""
    addr_len_by_type = {"1": 2, "2": 3, "3": 4}
    out_lines: list[str] = []
    current_upper: int | None = None

    raw_text = Path(srec_path).read_text(encoding="utf-8", errors="strict")
    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith(("S", "s")) or len(line) < 10:
            raise ValueError(f"Invalid S-Record header at line {line_no}")
        rec_kind = line[1]
        try:
            raw_bytes = bytes.fromhex(line[2:])
        except ValueError as exc:
            raise ValueError(f"Malformed hex digits in S-Record at line {line_no}") from exc

        byte_count = raw_bytes[0]
        if byte_count != len(raw_bytes) - 1:
            raise ValueError(f"S-Record byte count mismatch at line {line_no}")
        if (sum(raw_bytes) & 0xFF) != 0xFF:
            raise ValueError(f"S-Record checksum mismatch at line {line_no}")

        if rec_kind not in addr_len_by_type:
            continue

        addr_bytes = addr_len_by_type[rec_kind]
        if len(raw_bytes) < 1 + addr_bytes + 1:
            raise ValueError(f"Truncated S{rec_kind} record at line {line_no}")
        base_addr = int.from_bytes(raw_bytes[1 : 1 + addr_bytes], "big")
        payload = raw_bytes[1 + addr_bytes : -1]

        pos = 0
        while pos < len(payload):
            cur_addr = base_addr + pos
            upper = (cur_addr >> 16) & 0xFFFF
            offset = cur_addr & 0xFFFF
            if upper != current_upper:
                out_lines.append(_format_ihex_record(2, 0, 0x04, upper.to_bytes(2, "big")))
                current_upper = upper
            chunk_len = min(16, len(payload) - pos, 0x10000 - offset)
            out_lines.append(
                _format_ihex_record(chunk_len, offset, 0x00, payload[pos : pos + chunk_len])
            )
            pos += chunk_len

    out_lines.append(":00000001FF")
    return "\n".join(out_lines) + "\n"


def _parse_key_value_options(raw: Any) -> dict[str, str]:
    if not raw:
        return {}
    result: dict[str, str] = {}
    for idx, line in enumerate(str(raw).splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ConfigValidationError(
                f"extra_options line #{idx} must be in 'key=value' format, got {stripped!r}",
                field_name="extra_options",
            )
        key, val = stripped.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigValidationError(
                f"extra_options line #{idx} has empty key",
                field_name="extra_options",
            )
        result[key] = val.strip()
    return result
