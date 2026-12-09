"""Thread-safe virtual target bench for dry-run verification and UI interactive testing."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from probe_auto_dload.drivers.base import (
    ConfigFieldSpec,
    FlashExecutionResult,
    ProbeDriver,
    TargetPresence,
)
from probe_auto_dload.models import CommonConfig


class VirtualTargetBench:
    """Simulates physical MCU insertion/removal and flash timing across any selected ProbeDriver."""

    def __init__(self, *, step_delay_sec: float = 0.12) -> None:
        self._lock = threading.Lock()
        self._target_connected = False
        self._board_counter = 0
        self._active_target_id: str | None = None
        self._inject_next_fault = False
        self._step_delay_sec = step_delay_sec

    def connect_target(self, custom_id: str = "") -> dict[str, Any]:
        with self._lock:
            if not self._target_connected:
                self._board_counter += 1
                self._active_target_id = custom_id or f"SIM-MCU-{self._board_counter:03d}"
                self._target_connected = True
            return self.status()

    def disconnect_target(self) -> dict[str, Any]:
        with self._lock:
            self._target_connected = False
            return self.status()

    def arm_fault_injection(self, enabled: bool = True) -> dict[str, Any]:
        with self._lock:
            self._inject_next_fault = enabled
            return self.status()

    def set_step_delay(self, delay_sec: float) -> None:
        with self._lock:
            self._step_delay_sec = max(0.0, min(delay_sec, 2.0))

    def status(self) -> dict[str, Any]:
        return {
            "target_connected": self._target_connected,
            "target_id": self._active_target_id if self._target_connected else None,
            "inject_next_fault": self._inject_next_fault,
            "board_counter": self._board_counter,
        }

    def create_driver_proxy(self, wrapped: ProbeDriver) -> ProbeDriver:
        return _SimulatedProbeDriverProxy(wrapped, self)

    def _probe(self, common: CommonConfig) -> TargetPresence:
        with self._lock:
            connected = self._target_connected
            target_id = self._active_target_id
        if connected:
            return TargetPresence(
                connected=True,
                detail=f"[仿真靶机] 已识别 {common.mcu_model} ({target_id})",
                target_id=target_id,
            )
        return TargetPresence(connected=False, detail="[仿真靶机] 探针悬空，未检测到目标 MCU")

    def _flash(
        self,
        wrapped: ProbeDriver,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None,
    ) -> FlashExecutionResult:
        started = time.monotonic()
        logs: list[str] = []

        def _log(msg: str) -> None:
            logs.append(msg)
            if emit_log:
                emit_log(msg)

        with self._lock:
            delay = self._step_delay_sec
            should_fail = self._inject_next_fault
            self._inject_next_fault = False
            target_id = self._active_target_id or "SIM-MCU"

        _log(
            f"[仿真/{wrapped.display_name}] 握手成功: {common.mcu_model} ({target_id}) "
            f"via {common.protocol.value.upper()} @ {common.speed_khz} kHz"
        )
        time.sleep(delay)
        _log(f"[仿真/{wrapped.display_name}] 执行 Flash 擦除策略: {common.erase_mode.value}")
        time.sleep(delay)

        if should_fail:
            elapsed = time.monotonic() - started
            err = "仿真故障注入：Flash 扇区校验失败 (0x08004000 处 CRC 不一致)"
            _log(f"[仿真/{wrapped.display_name}] 错误: {err}")
            return FlashExecutionResult(
                success=False,
                erased=True,
                flashed_files=(),
                duration_sec=elapsed,
                message=err,
                logs=tuple(logs),
            )

        flashed: list[str] = []
        active_fws = common.active_firmwares
        for idx, fw in enumerate(active_fws, start=1):
            addr_text = f" @ {fw.address_hex}" if fw.address is not None else " (内嵌地址)"
            size_bytes = Path(fw.path).stat().st_size if Path(fw.path).is_file() else 0
            _log(
                f"[仿真/{wrapped.display_name}] 写入固件 ({idx}/{len(active_fws)}): "
                f"{Path(fw.path).name}{addr_text} ({size_bytes} bytes)"
            )
            time.sleep(delay)
            flashed.append(fw.path)

        _log(f"[仿真/{wrapped.display_name}] 校验通过，已触发复位运行。")
        elapsed = time.monotonic() - started
        return FlashExecutionResult(
            success=True,
            erased=common.erase_mode.value != "none",
            flashed_files=tuple(flashed),
            duration_sec=elapsed,
            message=f"仿真烧录完成，共更新 {len(flashed)} 个固件",
            logs=tuple(logs),
        )


class _SimulatedProbeDriverProxy(ProbeDriver):
    def __init__(self, wrapped: ProbeDriver, bench: VirtualTargetBench) -> None:
        self._wrapped = wrapped
        self._bench = bench
        self.driver_id = wrapped.driver_id
        self.display_name = f"{wrapped.display_name} [仿真]"
        self.description = wrapped.description
        self.supported_protocols = wrapped.supported_protocols
        self.supported_erase_modes = wrapped.supported_erase_modes

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return self._wrapped.config_schema()

    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        return self._bench._probe(common)

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        return self._bench._flash(self._wrapped, common, driver_config, emit_log)
