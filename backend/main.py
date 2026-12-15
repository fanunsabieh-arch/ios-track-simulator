"""FastAPI backend, WebSocket live telemetry hub, and simulation lifecycle controller."""

from __future__ import annotations

import asyncio
import importlib.metadata
import logging
import signal
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.coords import gcj02_to_wgs84, haversine_distance, wgs84_to_gcj02
from backend.engine import RealisticMotionEngine
from backend.ios_device import IOSDeviceService, IOSLocationSession
from backend.models import (
    CoordinateCheckRequest,
    CoordinateCheckResponse,
    DeviceStatusResponse,
    PresetCreate,
    PresetItem,
    SimulationConfig,
    TelemetryFrame,
    TrackPreviewRequest,
    TrackPreviewResponse,
)
from backend.presets import PresetStore
from backend.spline import ClosedTrackSpline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ios-track-sim")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DATA_DIR = PROJECT_ROOT / "data"


class WebSocketHub:
    """Broadcasts real-time TelemetryFrame updates to all connected browser clients."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        if not self._clients:
            return
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


class SimulationController:
    """Orchestrates the async simulation loop, pause/resume/stop, and automatic iOS GPS cleanup."""

    def __init__(self, device_service: IOSDeviceService, ws_hub: WebSocketHub) -> None:
        self.device_service = device_service
        self.ws_hub = ws_hub

        self._task: Optional[asyncio.Task[None]] = None
        self._engine: Optional[RealisticMotionEngine] = None
        self._session: Optional[IOSLocationSession] = None
        self._state: str = "idle"
        self._paused: bool = False
        self._stop_requested: bool = False
        self._wake_event = asyncio.Event()
        self._last_frame = TelemetryFrame(state="idle", dry_run=True, message="就绪：请在地图上描点或选择操场预设")
        self._op_lock = asyncio.Lock()

    @property
    def last_frame(self) -> TelemetryFrame:
        return self._last_frame

    async def _emit(self, frame: TelemetryFrame) -> None:
        self._last_frame = frame
        await self.ws_hub.broadcast({"type": "telemetry", "data": frame.model_dump()})

    async def start(self, config: SimulationConfig) -> TelemetryFrame:
        async with self._op_lock:
            # Stop any prior run cleanly first
            if self._task is not None and not self._task.done():
                await self._stop_locked(reason="开始新任务，先停止旧任务")

            # Build motion engine (validates spline & parameters before touching hardware)
            try:
                engine = RealisticMotionEngine(config)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            # Open persistent iOS connection if not Dry-Run
            session: Optional[IOSLocationSession] = None
            if not config.dry_run:
                try:
                    session = await self.device_service.open_session(udid=config.device_udid)
                    config.device_udid = session.connected_udid
                except Exception as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

            self._engine = engine
            self._session = session
            self._paused = False
            self._stop_requested = False
            self._state = "running"
            self._wake_event.clear()

            # Emit & push initial point immediately
            init_step = engine.initial_frame()
            if session is not None:
                try:
                    await session.set_location(init_step.wgs84[0], init_step.wgs84[1])
                except Exception as exc:
                    await self.device_service.release_session(session)
                    self._session = None
                    self._state = "error"
                    raise HTTPException(status_code=500, detail=f"推送起始坐标失败：{exc}") from exc

            await self._emit(init_step.telemetry)
            self._task = asyncio.create_task(self._run_loop(engine, session), name="simulation-loop")
            return init_step.telemetry

    async def pause(self) -> TelemetryFrame:
        async with self._op_lock:
            if self._state != "running" or self._task is None or self._task.done():
                raise HTTPException(status_code=400, detail="当前没有正在运行的模拟任务")
            self._paused = True
            self._state = "paused"
            self._wake_event.set()
            frame = self._last_frame.model_copy(update={"state": "paused", "message": "已暂停（当前坐标保持不变）"})
            await self._emit(frame)
            return frame

    async def resume(self) -> TelemetryFrame:
        async with self._op_lock:
            if self._state != "paused" or self._task is None or self._task.done():
                raise HTTPException(status_code=400, detail="当前未处于暂停状态")
            self._paused = False
            self._state = "running"
            if self._engine is not None:
                self._engine.notify_resumed()
            self._wake_event.set()
            frame = self._last_frame.model_copy(update={"state": "running", "message": "已继续运行（平滑提速中）"})
            await self._emit(frame)
            return frame

    async def stop(self, reason: str = "已手动提前结束并恢复真实定位") -> TelemetryFrame:
        async with self._op_lock:
            return await self._stop_locked(reason=reason)

    async def _stop_locked(self, reason: str) -> TelemetryFrame:
        self._stop_requested = True
        self._paused = False
        self._wake_event.set()
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=8.0)
        self._task = None

        cleared_msg = ""
        if self._session is not None:
            cleared = await self.device_service.release_session(self._session)
            self._session = None
            cleared_msg = "（已自动清除虚拟定位）" if cleared else "（定位会话已关闭）"

        self._state = "stopped"
        frame = self._last_frame.model_copy(
            update={
                "state": "stopped",
                "speed_mps": 0.0,
                "message": f"{reason}{cleared_msg}",
            }
        )
        await self._emit(frame)
        return frame

    async def shutdown(self) -> None:
        """Called during FastAPI lifespan shutdown to guarantee GPS recovery."""
        logger.info("Shutting down simulation controller and cleaning up any active iOS session...")
        if self._task is not None and not self._task.done():
            await self.stop(reason="服务退出，自动停止模拟")
        elif self.device_service.active_session is not None:
            await self.device_service.release_session()

    async def _sleep_interruptible(self, seconds: float) -> bool:
        """Sleep for ``seconds`` unless woken by pause/stop. Returns True if interrupted."""
        self._wake_event.clear()
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def _run_loop(
        self,
        engine: RealisticMotionEngine,
        session: Optional[IOSLocationSession],
    ) -> None:
        last_tick_mono = time.monotonic()
        try:
            while not self._stop_requested:
                if self._paused:
                    self._wake_event.clear()
                    await self._wake_event.wait()
                    last_tick_mono = time.monotonic()
                    continue

                interval = engine.next_sleep_interval()
                interrupted = await self._sleep_interruptible(interval)
                if self._stop_requested:
                    break
                if interrupted and self._paused:
                    continue

                now = time.monotonic()
                real_dt = max(0.05, now - last_tick_mono)
                last_tick_mono = now

                step = engine.step(real_dt)

                if session is not None:
                    await session.set_location(step.wgs84[0], step.wgs84[1])

                await self._emit(step.telemetry)

                if step.completed:
                    self._state = "completed"
                    break

        except asyncio.CancelledError:
            logger.info("Simulation loop cancelled cleanly.")
            raise
        except Exception as exc:
            logger.exception("Simulation loop error: %s", exc)
            self._state = "error"
            err_frame = self._last_frame.model_copy(
                update={
                    "state": "error",
                    "speed_mps": 0.0,
                    "message": f"模拟中断：{exc}（正在自动恢复真实定位）",
                }
            )
            await self._emit(err_frame)
        finally:
            # Always restore real iOS GPS on normal completion, error, or cancellation
            if session is not None:
                cleared = await self.device_service.release_session(session)
                if self._session is session:
                    self._session = None
                if self._state == "completed":
                    suffix = "，已自动恢复手机真实 GPS 定位" if cleared else "，会话已关闭"
                    done_frame = self._last_frame.model_copy(
                        update={
                            "state": "completed",
                            "speed_mps": 0.0,
                            "message": f"已完成全部目标轨迹{suffix}",
                        }
                    )
                    await self._emit(done_frame)


# Singleton instances initialized for FastAPI app
preset_store = PresetStore(DATA_DIR / "presets.json")
device_service = IOSDeviceService()
ws_hub = WebSocketHub()
controller = SimulationController(device_service=device_service, ws_hub=ws_hub)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("iOS Realistic Track Simulator starting up...")
    # Probe tunneld once on startup for console visibility
    try:
        status = await device_service.inspect_status()
        logger.info(
            "Startup probe: tunneld=%s (%s), detected_devices=%d",
            status.tunneld_running,
            status.tunneld_address,
            len(status.devices),
        )
    except Exception as exc:
        logger.warning("Startup device probe warning: %s", exc)

    yield

    await controller.shutdown()
    logger.info("iOS Realistic Track Simulator shutdown complete.")


app = FastAPI(
    title="iOS 拟真轨迹模拟工具",
    description="基于 pymobiledevice3 持久通道与平滑样条拟真引擎的本地操场轨迹模拟器",
    version="1.0.0",
    lifespan=lifespan,
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="前端页面尚未生成")
    return FileResponse(str(index_path))


@app.get("/api/health")
async def health_check() -> dict:
    try:
        pmd3_ver = importlib.metadata.version("pymobiledevice3")
    except Exception:
        pmd3_ver = "unknown"
    return {
        "status": "ok",
        "pymobiledevice3_version": pmd3_ver,
        "simulation_state": controller.last_frame.state,
    }


@app.post("/api/track/preview", response_model=TrackPreviewResponse)
async def preview_track(req: TrackPreviewRequest) -> TrackPreviewResponse:
    try:
        spline = ClosedTrackSpline([(p[0], p[1]) for p in req.points], reverse=req.reverse)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return TrackPreviewResponse(
        lap_length_m=round(spline.lap_length_m, 2),
        polygon_length_m=round(spline.polygon_length_m, 2),
        direction=spline.direction,  # type: ignore[arg-type]
        spline_points=spline.preview_gcj02(num_points=180),
    )


@app.post("/api/coords/check", response_model=CoordinateCheckResponse)
async def check_coords(req: CoordinateCheckRequest) -> CoordinateCheckResponse:
    wgs_lat, wgs_lon = gcj02_to_wgs84(req.lat, req.lon)
    rt_lat, rt_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
    offset_m = haversine_distance(req.lat, req.lon, wgs_lat, wgs_lon)
    rt_err_m = haversine_distance(req.lat, req.lon, rt_lat, rt_lon)
    return CoordinateCheckResponse(
        input_gcj02=[round(req.lat, 7), round(req.lon, 7)],
        output_wgs84=[round(wgs_lat, 7), round(wgs_lon, 7)],
        roundtrip_gcj02=[round(rt_lat, 7), round(rt_lon, 7)],
        offset_meters=round(offset_m, 3),
        roundtrip_error_meters=round(rt_err_m, 6),
    )


@app.get("/api/presets", response_model=list[PresetItem])
async def list_presets() -> list[PresetItem]:
    return preset_store.list_presets()


@app.post("/api/presets", response_model=PresetItem)
async def create_preset(payload: PresetCreate) -> PresetItem:
    try:
        return preset_store.create_preset(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/presets/{preset_id}")
async def delete_preset(preset_id: str) -> dict:
    deleted = preset_store.delete_preset(preset_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="预设不存在")
    return {"ok": True, "id": preset_id}


@app.get("/api/devices/status", response_model=DeviceStatusResponse)
async def get_device_status() -> DeviceStatusResponse:
    return await device_service.inspect_status()


@app.post("/api/devices/start-tunneld")
async def start_tunneld() -> dict:
    ok, message = device_service.launch_tunneld_elevated()
    return {
        "ok": ok,
        "message": message,
        "command": device_service.get_tunneld_command(),
    }


@app.post("/api/devices/clear-location")
async def clear_device_location(udid: Optional[str] = None) -> dict:
    # If currently simulating on a real device, stop the loop first so it doesn't overwrite clear()
    if controller.last_frame.state in ("running", "paused") and not controller.last_frame.dry_run:
        await controller.stop(reason="已触发一键恢复真实定位")
        return {"ok": True, "message": "已停止模拟并恢复设备真实 GPS 定位"}

    try:
        ok, message = await device_service.clear_location_now(udid=udid)
        return {"ok": ok, "message": message}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/simulation/status", response_model=TelemetryFrame)
async def simulation_status() -> TelemetryFrame:
    return controller.last_frame


@app.post("/api/simulation/start", response_model=TelemetryFrame)
async def start_simulation(config: SimulationConfig) -> TelemetryFrame:
    return await controller.start(config)


@app.post("/api/simulation/pause", response_model=TelemetryFrame)
async def pause_simulation() -> TelemetryFrame:
    return await controller.pause()


@app.post("/api/simulation/resume", response_model=TelemetryFrame)
async def resume_simulation() -> TelemetryFrame:
    return await controller.resume()


@app.post("/api/simulation/stop", response_model=TelemetryFrame)
async def stop_simulation() -> TelemetryFrame:
    return await controller.stop()


@app.websocket("/ws/telemetry")
async def telemetry_websocket(ws: WebSocket) -> None:
    await ws_hub.connect(ws)
    try:
        # Immediately push current status snapshot upon connection
        await ws.send_json({"type": "telemetry", "data": controller.last_frame.model_dump()})
        while True:
            # Keep alive and listen for optional ping messages
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        ws_hub.disconnect(ws)
    except Exception:
        ws_hub.disconnect(ws)


if __name__ == "__main__":
    import uvicorn

    # Ensure Ctrl+C cleanly triggers lifespan shutdown -> iOS GPS clear
    signal.signal(signal.SIGINT, signal.default_int_handler)
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8765, reload=False)
