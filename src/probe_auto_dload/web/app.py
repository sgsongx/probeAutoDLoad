"""FastAPI REST, local filesystem browser, and WebSocket live telemetry server."""

from __future__ import annotations

import asyncio
import os
import string
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from probe_auto_dload.drivers import create_default_registry
from probe_auto_dload.drivers.jlink import _pylink_available, discover_jlink_executable
from probe_auto_dload.drivers.openocd import discover_openocd_executable
from probe_auto_dload.drivers.pyocd_driver import (
    _pyocd_module_available,
    discover_pyocd_executable,
)
from probe_auto_dload.drivers.simulator import VirtualTargetBench
from probe_auto_dload.engine import BatchAutoFlashEngine
from probe_auto_dload.models import ConfigValidationError, FlashJobConfig
from probe_auto_dload.profiles import ProfileStore
from probe_auto_dload.registry import DriverRegistry

STATIC_DIR = Path(__file__).parent / "static"


class _AsyncWebSocketHub:
    """Bridges synchronous worker-thread engine events to async FastAPI WebSocket clients."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def _broadcast_async(self, message: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(message)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self._clients.discard(ws)

    def broadcast_from_thread(self, message: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._clients:
            return
        try:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._broadcast_async(message)))
        except RuntimeError:
            pass


def _detect_host_toolchains() -> dict[str, Any]:
    return {
        "jlink_exe": discover_jlink_executable() or "",
        "pylink_sdk": _pylink_available(),
        "pyocd_exe": discover_pyocd_executable() or "",
        "pyocd_sdk": _pyocd_module_available(),
        "openocd_exe": discover_openocd_executable() or "",
    }


def _list_windows_drives() -> list[dict[str, Any]]:
    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"
            if os.path.exists(drive):
                drives.append({"name": drive, "path": drive, "is_dir": True, "size": 0})
    else:
        drives.append({"name": "/", "path": "/", "is_dir": True, "size": 0})
    return drives


def create_app(
    *,
    registry: DriverRegistry | None = None,
    runtime_dir: Path | None = None,
    sim_step_delay_sec: float = 0.14,
) -> FastAPI:
    active_registry = registry or create_default_registry()
    base_runtime = runtime_dir or (Path.cwd() / ".probe_auto_dload_runtime")
    uploads_dir = base_runtime / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    profiles = ProfileStore(base_runtime / "profiles.json")
    bench = VirtualTargetBench(step_delay_sec=sim_step_delay_sec)
    engine = BatchAutoFlashEngine(active_registry)
    ws_hub = _AsyncWebSocketHub()
    unsubscribe = engine.subscribe(ws_hub.broadcast_from_thread)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ws_hub.bind_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            engine.stop(timeout_sec=3.0)
            unsubscribe()

    app = FastAPI(
        title="ProbeAutoDLoad",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.state.registry = active_registry
    app.state.engine = engine
    app.state.bench = bench
    app.state.profiles = profiles

    @app.exception_handler(ConfigValidationError)
    async def _handle_validation_error(_req, exc: ConfigValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": str(exc),
                "user_message": exc.user_message,
                "field": exc.field_name or "general",
            },
        )

    @app.get("/api/drivers")
    async def get_drivers() -> dict[str, Any]:
        return {
            "drivers": active_registry.list_descriptors(),
            "detected_tools": _detect_host_toolchains(),
            "last_draft": profiles.get_last_draft(),
        }

    @app.get("/api/session")
    async def get_session() -> dict[str, Any]:
        return {
            "snapshot": engine.snapshot().to_dict(),
            "simulation": bench.status(),
        }

    @app.post("/api/session/validate")
    async def validate_session(payload: dict[str, Any]) -> dict[str, Any]:
        check_exists = bool(payload.get("check_files_exist", True))
        job = FlashJobConfig.from_dict(payload, check_files_exist=check_exists)
        validated = active_registry.resolve_and_validate_job(job, check_files_exist=check_exists)
        return {"valid": True, "job": validated.to_dict()}

    @app.post("/api/session/start")
    async def start_session(payload: dict[str, Any]) -> JSONResponse:
        raw_job = payload.get("job", payload)
        simulation = bool(payload.get("simulation", False))
        job = FlashJobConfig.from_dict(raw_job, check_files_exist=True)
        validated = active_registry.resolve_and_validate_job(job, check_files_exist=True)

        if engine.snapshot().running:
            return JSONResponse(
                status_code=409,
                content={"detail": "批量烧录会话已在运行中，请先点击停止", "field": "session"},
            )

        profiles.save_last_draft(validated.to_dict())
        real_driver = active_registry.get(validated.driver_id)
        driver_override = bench.create_driver_proxy(real_driver) if simulation else None
        engine.start(
            validated,
            driver_override=driver_override,
            simulation_mode=simulation,
            check_files_exist=True,
        )
        return JSONResponse(
            status_code=200,
            content={
                "snapshot": engine.snapshot().to_dict(),
                "simulation": bench.status(),
                "job": validated.to_dict(),
            },
        )

    @app.post("/api/session/stop")
    async def stop_session() -> dict[str, Any]:
        snap = engine.stop()
        return {"snapshot": snap.to_dict(), "simulation": bench.status()}

    @app.post("/api/session/reset-stats")
    async def reset_session_stats() -> dict[str, Any]:
        snap = engine.reset_stats()
        return {"snapshot": snap.to_dict(), "simulation": bench.status()}

    @app.post("/api/simulation/target")
    async def control_simulation_target(payload: dict[str, Any]) -> JSONResponse:
        action = str(payload.get("action", "")).strip().lower()
        target_id = str(payload.get("target_id", "")).strip()
        if action == "connect":
            status = bench.connect_target(custom_id=target_id)
        elif action == "disconnect":
            status = bench.disconnect_target()
        elif action == "fault_on":
            status = bench.arm_fault_injection(True)
        elif action == "fault_off":
            status = bench.arm_fault_injection(False)
        else:
            return JSONResponse(
                status_code=400,
                content={"detail": f"Unsupported simulation action: {action!r}"},
            )
        await ws_hub._broadcast_async({"type": "simulation_changed", "simulation": status})
        return JSONResponse(status_code=200, content={"simulation": status})

    @app.get("/api/profiles")
    async def list_profiles() -> dict[str, Any]:
        return {"profiles": profiles.list_profiles()}

    @app.post("/api/profiles")
    async def save_profile(payload: dict[str, Any]) -> JSONResponse:
        name = str(payload.get("name", "")).strip()
        raw_job = payload.get("job")
        if not name:
            return JSONResponse(
                status_code=422,
                content={"detail": "预设方案名称不能为空", "field": "profile_name"},
            )
        if not isinstance(raw_job, dict):
            return JSONResponse(
                status_code=422,
                content={"detail": "缺少有效的烧录配置内容", "field": "job"},
            )
        job = FlashJobConfig.from_dict(raw_job, check_files_exist=False)
        validated = active_registry.resolve_and_validate_job(job, check_files_exist=False)
        saved = profiles.save_profile(name, validated.to_dict())
        return JSONResponse(status_code=200, content={"profile": saved})

    @app.delete("/api/profiles/{name}")
    async def remove_profile(name: str) -> dict[str, Any]:
        deleted = profiles.delete_profile(name)
        return {"deleted": deleted}

    @app.post("/api/firmwares/upload")
    async def upload_firmware(file: Annotated[UploadFile, File(...)]) -> JSONResponse:
        safe_name = Path(file.filename or "firmware.bin").name
        if not safe_name:
            safe_name = "firmware.bin"
        dest = uploads_dir / safe_name
        content = await file.read()
        dest.write_bytes(content)
        resolved = str(dest.resolve())
        ext = dest.suffix.lower().lstrip(".") or "bin"
        return JSONResponse(
            status_code=200,
            content={
                "filename": safe_name,
                "path": resolved,
                "size": len(content),
                "format": ext,
                "requires_address": ext == "bin",
            },
        )

    @app.get("/api/fs/list")
    async def list_filesystem(path: str = Query(default="")) -> JSONResponse:
        cleaned = path.strip()
        if not cleaned:
            return JSONResponse(
                status_code=200,
                content={
                    "current_path": "",
                    "parent_path": "",
                    "entries": _list_windows_drives(),
                },
            )
        target = Path(cleaned)
        if not target.exists():
            return JSONResponse(
                status_code=404,
                content={"detail": f"路径不存在: {cleaned}"},
            )
        if target.is_file():
            target = target.parent

        entries: list[dict[str, Any]] = []
        try:
            children = sorted(
                target.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
            for child in children:
                if child.name.startswith("."):
                    continue
                is_dir = child.is_dir()
                size = 0
                if not is_dir:
                    try:
                        size = child.stat().st_size
                    except OSError:
                        size = 0
                entries.append(
                    {
                        "name": child.name,
                        "path": str(child.resolve()),
                        "is_dir": is_dir,
                        "size": size,
                    }
                )
        except PermissionError:
            return JSONResponse(
                status_code=403,
                content={"detail": f"无权限访问该目录: {target}"},
            )

        resolved_target = target.resolve()
        parent = str(resolved_target.parent) if resolved_target.parent != resolved_target else ""
        return JSONResponse(
            status_code=200,
            content={
                "current_path": str(resolved_target),
                "parent_path": parent,
                "entries": entries[:300],
            },
        )

    @app.websocket("/ws/events")
    async def websocket_events(ws: WebSocket) -> None:
        await ws_hub.connect(ws)
        try:
            await ws.send_json(
                {
                    "type": "init",
                    "snapshot": engine.snapshot().to_dict(),
                    "simulation": bench.status(),
                }
            )
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            ws_hub.disconnect(ws)
        except Exception:
            ws_hub.disconnect(ws)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_model=None)
    async def serve_index():
        index_file = STATIC_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(str(index_file))
        return JSONResponse({"service": "ProbeAutoDLoad", "status": "ok"})

    return app
