import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from probe_auto_dload.drivers.base import (
    ConfigFieldSpec,
    DriverExecutionError,
    FlashExecutionResult,
    ProbeDriver,
    TargetPresence,
)
from probe_auto_dload.engine import BatchAutoFlashEngine, SessionPhase
from probe_auto_dload.models import CommonConfig, FlashJobConfig
from probe_auto_dload.registry import DriverRegistry


class ControllableBenchDriver(ProbeDriver):
    """Test adapter at ProbeDriver seam simulating physical pogo-pin MCU plug/unplug events."""

    driver_id = "bench_probe"
    display_name = "Controllable Bench Probe"
    description = "Deterministic hardware bench stand-in"

    def __init__(self) -> None:
        self.mcu_attached = False
        self.target_id = "0x2BA01477"
        self.fail_next_flash = False
        self.raise_fatal_on_probe = False
        self.flash_call_count = 0
        self.on_flash_started: threading.Event = threading.Event()

    def config_schema(self) -> tuple[ConfigFieldSpec, ...]:
        return ()

    def probe_target(self, common: CommonConfig, driver_config: dict[str, Any]) -> TargetPresence:
        if self.raise_fatal_on_probe:
            raise DriverExecutionError("Executable openocd.exe not found")
        if self.mcu_attached:
            return TargetPresence(
                connected=True,
                detail=f"MCU {common.mcu_model} detected",
                target_id=self.target_id,
            )
        return TargetPresence(connected=False, detail="No target on SWD bus")

    def erase_and_flash(
        self,
        common: CommonConfig,
        driver_config: dict[str, Any],
        emit_log: Callable[[str], None] | None = None,
    ) -> FlashExecutionResult:
        self.flash_call_count += 1
        self.on_flash_started.set()
        if emit_log:
            emit_log(f"Erasing {common.erase_mode.value}...")
            for fw in common.active_firmwares:
                emit_log(f"Programming {Path(fw.path).name}...")
        if self.fail_next_flash:
            self.fail_next_flash = False
            return FlashExecutionResult(
                success=False,
                erased=False,
                flashed_files=(),
                duration_sec=0.05,
                message="Flash write verify mismatch at 0x08001000",
            )
        return FlashExecutionResult(
            success=True,
            erased=True,
            flashed_files=tuple(fw.path for fw in common.active_firmwares),
            duration_sec=0.08,
            message="All firmwares programmed and verified",
        )


def _make_job(tmp_path: Path) -> FlashJobConfig:
    boot = tmp_path / "boot.bin"
    app = tmp_path / "app.bin"
    boot.write_bytes(b"\x01\x02")
    app.write_bytes(b"\x03\x04")
    return FlashJobConfig.from_dict(
        {
            "driver_id": "bench_probe",
            "common": {
                "mcu_model": "STM32F407VG",
                "protocol": "swd",
                "speed_khz": 4000,
                "erase_mode": "sector",
                "firmwares": [
                    {"path": str(boot), "address": "0x08000000", "enabled": True},
                    {"path": str(app), "address": "0x08008000", "enabled": True},
                ],
            },
            "driver_config": {},
            "poll_interval_sec": 0.01,
            "connect_debounce_count": 2,
            "disconnect_debounce_count": 2,
        },
        check_files_exist=True,
    )


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("Timed out waiting for expected engine condition")


def test_engine_executes_connect_flash_wait_disconnect_and_next_mcu_cycle_without_double_flashing(
    tmp_path: Path,
) -> None:
    bench = ControllableBenchDriver()
    registry = DriverRegistry()
    registry.register(bench)
    engine = BatchAutoFlashEngine(registry)

    observed_phases: list[SessionPhase] = []
    engine.subscribe(
        lambda event: observed_phases.append(SessionPhase(event["snapshot"]["phase"]))
        if event["type"] == "state_changed"
        else None
    )

    job = _make_job(tmp_path)
    engine.start(job)
    try:
        _wait_until(lambda: engine.snapshot().phase is SessionPhase.WAITING_CONNECT)

        # Board #1 attached: must flash ONCE and then wait in WAITING_DISCONNECT
        bench.target_id = "MCU-001"
        bench.mcu_attached = True
        _wait_until(lambda: engine.snapshot().phase is SessionPhase.WAITING_DISCONNECT)

        # Even if Board #1 stays connected for extra poll intervals, it MUST NOT re-flash!
        time.sleep(0.05)
        snap1 = engine.snapshot()
        assert bench.flash_call_count == 1
        assert snap1.succeeded_count == 1
        assert snap1.failed_count == 0
        assert snap1.last_cycle_outcome == "pass"
        assert snap1.phase is SessionPhase.WAITING_DISCONNECT

        # Operator removes Board #1 -> engine must return to WAITING_CONNECT
        bench.mcu_attached = False
        _wait_until(lambda: engine.snapshot().phase is SessionPhase.WAITING_CONNECT)

        # Operator attaches Board #2 (injecting a flash failure) -> must record fail & wait disconnect
        bench.target_id = "MCU-002"
        bench.fail_next_flash = True
        bench.mcu_attached = True
        _wait_until(lambda: engine.snapshot().phase is SessionPhase.WAITING_DISCONNECT)
        time.sleep(0.04)
        snap2 = engine.snapshot()
        assert bench.flash_call_count == 2
        assert snap2.succeeded_count == 1
        assert snap2.failed_count == 1
        assert snap2.last_cycle_outcome == "fail"

        # Operator removes faulty Board #2 and attaches good Board #3
        bench.mcu_attached = False
        _wait_until(lambda: engine.snapshot().phase is SessionPhase.WAITING_CONNECT)

        bench.target_id = "MCU-003"
        bench.mcu_attached = True
        _wait_until(
            lambda: engine.snapshot().phase is SessionPhase.WAITING_DISCONNECT
            and engine.snapshot().succeeded_count == 2
        )

        final_snap = engine.snapshot()
        assert final_snap.total_cycles == 3
        assert final_snap.succeeded_count == 2
        assert final_snap.failed_count == 1
        assert len(final_snap.history) == 3
        assert [rec.target_id for rec in final_snap.history] == ["MCU-001", "MCU-002", "MCU-003"]
    finally:
        engine.stop()

    assert engine.snapshot().phase is SessionPhase.IDLE
    assert SessionPhase.FLASHING in observed_phases


def test_engine_debounce_ignores_single_tick_pogo_pin_bounce(tmp_path: Path) -> None:
    bench = ControllableBenchDriver()
    registry = DriverRegistry()
    registry.register(bench)
    engine = BatchAutoFlashEngine(registry)

    job = _make_job(tmp_path)  # connect_debounce_count = 2
    engine.prepare_manual_session(job)

    # 1 positive tick followed by 1 negative tick (contact bounce) must NOT trigger flash
    bench.mcu_attached = True
    engine.step_once()
    assert engine.snapshot().phase is SessionPhase.WAITING_CONNECT
    assert bench.flash_call_count == 0

    bench.mcu_attached = False
    engine.step_once()
    assert engine.snapshot().phase is SessionPhase.WAITING_CONNECT
    assert bench.flash_call_count == 0

    # 2 consecutive positive ticks trigger flash and land in WAITING_DISCONNECT
    bench.mcu_attached = True
    engine.step_once()
    assert bench.flash_call_count == 0
    engine.step_once()
    assert bench.flash_call_count == 1
    assert engine.snapshot().phase is SessionPhase.WAITING_DISCONNECT


def test_engine_transitions_to_error_phase_when_driver_executable_is_missing(
    tmp_path: Path,
) -> None:
    bench = ControllableBenchDriver()
    bench.raise_fatal_on_probe = True
    registry = DriverRegistry()
    registry.register(bench)
    engine = BatchAutoFlashEngine(registry)

    engine.start(_make_job(tmp_path))
    _wait_until(lambda: engine.snapshot().phase is SessionPhase.ERROR)
    snap = engine.snapshot()
    assert "openocd.exe not found" in snap.status_message
    stopped = engine.stop()
    assert stopped.phase is SessionPhase.IDLE
    assert stopped.last_probe_detail == ""


def test_engine_stop_clears_stale_probe_detail(tmp_path: Path) -> None:
    bench = ControllableBenchDriver()
    registry = DriverRegistry()
    registry.register(bench)
    engine = BatchAutoFlashEngine(registry)

    engine.prepare_manual_session(_make_job(tmp_path))
    engine.step_once()
    assert engine.snapshot().last_probe_detail == "No target on SWD bus"

    stopped = engine.stop()
    assert stopped.phase is SessionPhase.IDLE
    assert stopped.status_message == "批量自动烧录已停止"
    assert stopped.last_probe_detail == ""
