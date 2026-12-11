"""Batch MCU auto-detection, erase/flash execution, and disconnect-wait state machine."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from probe_auto_dload.drivers.base import DriverExecutionError, ProbeDriver
from probe_auto_dload.models import FlashJobConfig
from probe_auto_dload.registry import DriverRegistry


class SessionPhase(str, Enum):
    """Lifecycle phases of a continuous batch auto-flashing session."""

    IDLE = "idle"
    WAITING_CONNECT = "waiting_connect"
    FLASHING = "flashing"
    WAITING_DISCONNECT = "waiting_disconnect"
    ERROR = "error"


@dataclass(frozen=True)
class CycleRecord:
    """Immutable audit record for one completed single-board Flash Cycle."""

    cycle_id: int
    timestamp: str
    driver_id: str
    mcu_model: str
    target_id: str | None
    success: bool
    duration_sec: float
    flashed_files: tuple[str, ...]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "timestamp": self.timestamp,
            "driver_id": self.driver_id,
            "mcu_model": self.mcu_model,
            "target_id": self.target_id,
            "success": self.success,
            "duration_sec": round(self.duration_sec, 3),
            "flashed_files": list(self.flashed_files),
            "message": self.message,
        }


@dataclass(frozen=True)
class EngineSnapshot:
    """Thread-safe read-only view of the batch engine's live state and statistics."""

    phase: SessionPhase
    running: bool
    simulation_mode: bool
    driver_id: str | None
    mcu_model: str | None
    status_message: str
    last_probe_detail: str
    current_target_id: str | None
    last_cycle_outcome: str | None  # "pass" | "fail" | None
    connect_streak: int
    disconnect_streak: int
    succeeded_count: int
    failed_count: int
    history: tuple[CycleRecord, ...]
    recent_logs: tuple[dict[str, str], ...]

    @property
    def total_cycles(self) -> int:
        return self.succeeded_count + self.failed_count

    @property
    def yield_rate(self) -> float:
        total = self.total_cycles
        return round((self.succeeded_count / total) * 100.0, 1) if total > 0 else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase.value,
            "running": self.running,
            "simulation_mode": self.simulation_mode,
            "driver_id": self.driver_id,
            "mcu_model": self.mcu_model,
            "status_message": self.status_message,
            "last_probe_detail": self.last_probe_detail,
            "current_target_id": self.current_target_id,
            "last_cycle_outcome": self.last_cycle_outcome,
            "connect_streak": self.connect_streak,
            "disconnect_streak": self.disconnect_streak,
            "total_cycles": self.total_cycles,
            "succeeded_count": self.succeeded_count,
            "failed_count": self.failed_count,
            "yield_rate": self.yield_rate,
            "history": [item.to_dict() for item in self.history],
            "recent_logs": list(self.recent_logs),
        }


EventListener = Callable[[dict[str, Any]], None]


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class BatchAutoFlashEngine:
    """Orchestrates continuous MCU connect -> erase & flash -> disconnect -> next MCU loops."""

    def __init__(self, registry: DriverRegistry) -> None:
        self._registry = registry
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._listeners: list[EventListener] = []

        self._active_job: FlashJobConfig | None = None
        self._active_driver: ProbeDriver | None = None
        self._simulation_mode: bool = False

        self._phase: SessionPhase = SessionPhase.IDLE
        self._status_message: str = "空闲待命，请配置烧录参数后点击开始"
        self._last_probe_detail: str = ""
        self._current_target_id: str | None = None
        self._last_cycle_outcome: str | None = None
        self._connect_streak: int = 0
        self._disconnect_streak: int = 0

        self._succeeded_count: int = 0
        self._failed_count: int = 0
        self._history: deque[CycleRecord] = deque(maxlen=200)
        self._logs: deque[dict[str, str]] = deque(maxlen=500)

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def _unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return _unsubscribe

    def snapshot(self) -> EngineSnapshot:
        with self._lock:
            running = self._phase in (
                SessionPhase.WAITING_CONNECT,
                SessionPhase.FLASHING,
                SessionPhase.WAITING_DISCONNECT,
            )
            return EngineSnapshot(
                phase=self._phase,
                running=running,
                simulation_mode=self._simulation_mode,
                driver_id=self._active_job.driver_id if self._active_job else None,
                mcu_model=self._active_job.common.mcu_model if self._active_job else None,
                status_message=self._status_message,
                last_probe_detail=self._last_probe_detail,
                current_target_id=self._current_target_id,
                last_cycle_outcome=self._last_cycle_outcome,
                connect_streak=self._connect_streak,
                disconnect_streak=self._disconnect_streak,
                succeeded_count=self._succeeded_count,
                failed_count=self._failed_count,
                history=tuple(self._history),
                recent_logs=tuple(self._logs),
            )

    def reset_stats(self) -> EngineSnapshot:
        with self._lock:
            self._succeeded_count = 0
            self._failed_count = 0
            self._last_cycle_outcome = None
            if self._phase is SessionPhase.IDLE:
                self._last_probe_detail = ""
            self._history.clear()
            self._logs.clear()
        snap = self.snapshot()
        self._emit({"type": "state_changed", "snapshot": snap.to_dict()})
        return snap

    def prepare_manual_session(
        self,
        job: FlashJobConfig,
        *,
        driver_override: ProbeDriver | None = None,
        simulation_mode: bool = False,
        check_files_exist: bool = True,
    ) -> FlashJobConfig:
        """Validate job and enter WAITING_CONNECT without spawning a background polling thread."""
        validated = self._registry.resolve_and_validate_job(
            job, check_files_exist=check_files_exist
        )
        driver = driver_override or self._registry.get(validated.driver_id)
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                raise RuntimeError("Batch session is already running")
            self._active_job = validated
            self._active_driver = driver
            self._simulation_mode = simulation_mode
            self._connect_streak = 0
            self._disconnect_streak = 0
            self._current_target_id = None
            self._last_probe_detail = ""
            self._last_cycle_outcome = None
            self._phase = SessionPhase.WAITING_CONNECT
            self._status_message = f"等待目标 MCU ({validated.common.mcu_model}) 接入..."
        self._append_log(
            "info",
            f"批量自动烧录已就绪：驱动={driver.display_name}，芯片={validated.common.mcu_model}，"
            f"协议={validated.common.protocol.value.upper()} @ {validated.common.speed_khz} kHz，"
            f"固件数={len(validated.common.active_firmwares)}，擦除={validated.common.erase_mode.value}",
        )
        self._broadcast_state()
        return validated

    def start(
        self,
        job: FlashJobConfig,
        *,
        driver_override: ProbeDriver | None = None,
        simulation_mode: bool = False,
        check_files_exist: bool = True,
    ) -> FlashJobConfig:
        """Validate configuration and start background auto-detect & flash polling loop."""
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                raise RuntimeError("Batch session is already running")
            self._stop_event.clear()

        validated = self.prepare_manual_session(
            job,
            driver_override=driver_override,
            simulation_mode=simulation_mode,
            check_files_exist=check_files_exist,
        )
        worker = threading.Thread(
            target=self._run_loop,
            name="ProbeAutoDLoad-BatchWorker",
            daemon=True,
        )
        with self._lock:
            self._worker = worker
        worker.start()
        return validated

    def stop(self, timeout_sec: float = 5.0) -> EngineSnapshot:
        """Stop active batch session cleanly and return to IDLE."""
        self._stop_event.set()
        with self._lock:
            worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=timeout_sec)

        with self._lock:
            self._worker = None
            was_active = self._phase is not SessionPhase.IDLE
            self._phase = SessionPhase.IDLE
            self._connect_streak = 0
            self._disconnect_streak = 0
            self._current_target_id = None
            self._last_probe_detail = ""
            self._status_message = "批量自动烧录已停止"
        if was_active:
            self._append_log("info", "批量自动烧录会话已停止。")
        self._broadcast_state()
        return self.snapshot()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                job = self._active_job
                phase = self._phase
            if job is None or phase in (SessionPhase.IDLE, SessionPhase.ERROR):
                break
            self.step_once()
            with self._lock:
                still_active = self._phase not in (SessionPhase.IDLE, SessionPhase.ERROR)
            if not still_active:
                break
            self._stop_event.wait(timeout=job.poll_interval_sec)

    def step_once(self) -> None:
        """Execute one deterministic state-machine tick."""
        with self._lock:
            job = self._active_job
            driver = self._active_driver
            phase = self._phase
        if job is None or driver is None or phase in (SessionPhase.IDLE, SessionPhase.ERROR):
            return

        if phase is SessionPhase.WAITING_CONNECT:
            self._tick_waiting_connect(job, driver)
        elif phase is SessionPhase.WAITING_DISCONNECT:
            self._tick_waiting_disconnect(job, driver)

    def _tick_waiting_connect(self, job: FlashJobConfig, driver: ProbeDriver) -> None:
        try:
            presence = driver.probe_target(job.common, job.driver_config)
        except DriverExecutionError as exc:
            self._enter_fatal_error(str(exc))
            return
        except Exception as exc:
            self._update_probe_detail(f"探测异常: {exc}", reset_connect=True)
            return

        if not presence.connected:
            with self._lock:
                changed = self._connect_streak != 0 or self._last_probe_detail != presence.detail
                self._connect_streak = 0
                self._last_probe_detail = presence.detail
                self._status_message = f"等待目标 MCU ({job.common.mcu_model}) 接入..."
            if changed:
                self._broadcast_state()
            return

        with self._lock:
            self._connect_streak += 1
            self._last_probe_detail = presence.detail
            self._current_target_id = presence.target_id
            streak = self._connect_streak
            needed = job.connect_debounce_count
            if streak < needed:
                self._status_message = f"检测到 MCU 信号，稳定确认中 ({streak}/{needed})..."

        if streak < needed:
            self._broadcast_state()
            return

        if self._stop_event.is_set():
            return
        # Allow USB debug probe endpoint teardown after probe_target() before opening flash session
        if not self._simulation_mode and job.poll_interval_sec >= 0.05:
            if self._stop_event.wait(timeout=min(0.12, job.poll_interval_sec)):
                return
        self._execute_flash_cycle(job, driver, presence.target_id)

    def _execute_flash_cycle(
        self, job: FlashJobConfig, driver: ProbeDriver, target_id: str | None
    ) -> None:
        with self._lock:
            cycle_num = self._succeeded_count + self._failed_count + 1
            self._phase = SessionPhase.FLASHING
            self._connect_streak = 0
            self._disconnect_streak = 0
            self._status_message = (
                f"第 #{cycle_num} 片 MCU 已识别接入，正在执行 Flash 擦除与多固件更新..."
            )
        target_note = f" (ID={target_id})" if target_id else ""
        self._append_log(
            "info", f"=== 开始烧录第 #{cycle_num} 片目标 {job.common.mcu_model}{target_note} ==="
        )
        self._broadcast_state()

        try:
            result = driver.erase_and_flash(
                job.common,
                job.driver_config,
                emit_log=lambda line: self._append_log("driver", line),
            )
        except DriverExecutionError as exc:
            self._enter_fatal_error(str(exc))
            return
        except Exception as exc:
            from probe_auto_dload.drivers.base import FlashExecutionResult

            result = FlashExecutionResult(
                success=False,
                erased=False,
                flashed_files=(),
                duration_sec=0.0,
                message=f"Unexpected driver exception: {exc}",
            )

        record = CycleRecord(
            cycle_id=cycle_num,
            timestamp=_now_iso(),
            driver_id=job.driver_id,
            mcu_model=job.common.mcu_model,
            target_id=target_id,
            success=result.success,
            duration_sec=result.duration_sec,
            flashed_files=result.flashed_files,
            message=result.message,
        )

        with self._lock:
            self._history.append(record)
            if result.success:
                self._succeeded_count += 1
                self._last_cycle_outcome = "pass"
                self._status_message = (
                    f"第 #{cycle_num} 片烧录成功（耗时 {result.duration_sec:.2f}s）— 请断开当前 MCU"
                )
            else:
                self._failed_count += 1
                self._last_cycle_outcome = "fail"
                self._status_message = (
                    f"第 #{cycle_num} 片烧录失败：{result.message} — 请断开当前 MCU"
                )
            if not self._stop_event.is_set():
                self._phase = SessionPhase.WAITING_DISCONNECT
                self._disconnect_streak = 0

        level = "success" if result.success else "error"
        self._append_log(
            level,
            f"第 #{cycle_num} 片结果：{'成功' if result.success else '失败'} | {result.message} | 等待当前 MCU 断开...",
        )
        self._broadcast_state()

    def _tick_waiting_disconnect(self, job: FlashJobConfig, driver: ProbeDriver) -> None:
        try:
            presence = driver.probe_target(job.common, job.driver_config)
        except DriverExecutionError as exc:
            self._enter_fatal_error(str(exc))
            return
        except Exception:
            # Communication failure while waiting disconnect typically indicates physical removal
            presence_connected = False
            presence_detail = "Target disconnected"
        else:
            presence_connected = presence.connected
            presence_detail = presence.detail

        if presence_connected:
            with self._lock:
                self._disconnect_streak = 0
                self._last_probe_detail = presence_detail
            return

        with self._lock:
            self._disconnect_streak += 1
            self._last_probe_detail = presence_detail
            streak = self._disconnect_streak
            needed = job.disconnect_debounce_count
            if streak >= needed:
                self._phase = SessionPhase.WAITING_CONNECT
                self._connect_streak = 0
                self._disconnect_streak = 0
                self._current_target_id = None
                self._status_message = (
                    f"当前 MCU 已断开，等待下一颗 MCU ({job.common.mcu_model}) 接入..."
                )

        if streak >= needed:
            self._append_log("info", "检测到当前 MCU 已断开，系统自动归位，等待下一颗 MCU 接入...")
        self._broadcast_state()

    def _update_probe_detail(self, detail: str, *, reset_connect: bool = False) -> None:
        with self._lock:
            if reset_connect:
                self._connect_streak = 0
            self._last_probe_detail = detail
        self._broadcast_state()

    def _enter_fatal_error(self, error_msg: str) -> None:
        with self._lock:
            self._phase = SessionPhase.ERROR
            self._status_message = f"驱动执行错误：{error_msg}"
        self._append_log("error", f"致命错误，会话已中止：{error_msg}")
        self._broadcast_state()

    def _append_log(self, level: str, message: str) -> None:
        entry = {"time": _now_hms(), "level": level, "message": message}
        with self._lock:
            self._logs.append(entry)
        self._emit({"type": "log", "entry": entry})

    def _broadcast_state(self) -> None:
        snap = self.snapshot()
        self._emit({"type": "state_changed", "snapshot": snap.to_dict()})

    def _emit(self, payload: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(payload)
            except Exception:
                pass
