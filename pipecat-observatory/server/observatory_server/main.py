"""FastAPI 入口。默认监听 0.0.0.0:8200，并在 web/dist 存在时托管大屏。"""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.responses import Response

from observatory_server.config import Settings
from observatory_server.demo_generator import new_session_id, run_demo
from observatory_server.health_poller import HealthPoller, load_service_catalog
from observatory_server.hub import SessionHub
from observatory_server.protocol import EnvelopeError
from observatory_server.store import RecordingStore
from observatory_server.taxonomy import Taxonomy

logger = logging.getLogger(__name__)

_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_AUDIO_STAGES = {"tts", "played"}
_MAX_TURN_AUDIO = 8_000_000


def _turn_audio_path(settings: Settings, session_id: str, turn_id: int, stage: str):
    if not _SESSION_ID.fullmatch(session_id) or stage not in _AUDIO_STAGES or turn_id < 1:
        raise HTTPException(status_code=422, detail="invalid turn audio path")
    return settings.data_dir / "turn-audio" / session_id / f"{turn_id}-{stage}.wav"


class DemoStartBody(BaseModel):
    topology_mode: Literal["linear", "parallel"] = "linear"
    speed: float = Field(default=1.0, ge=0)


class SpaStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: dict[str, Any]) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or path == "index.html":
                raise
            return await super().get_response("index.html", scope)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = RecordingStore(settings.data_dir, max_sessions=settings.max_sessions)
    hub = SessionHub(store, ring_size=settings.event_ring_size)
    taxonomy = Taxonomy(settings.config_dir)
    poller = HealthPoller(
        hub,
        interval_s=settings.health_interval_s,
        timeout_s=settings.health_timeout_s,
        services=load_service_catalog(settings.config_dir),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.open()
        poll_task = asyncio.create_task(poller.run(), name="observatory-health") if settings.health_enabled else None
        try:
            yield
        finally:
            if poll_task is not None:
                poll_task.cancel()
                await asyncio.gather(poll_task, return_exceptions=True)
            pending = [task for task in list(app.state.demo_tasks) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await hub.close()
            store.close()

    app = FastAPI(title="Pipecat Observatory", version="1", lifespan=lifespan)
    app.state.settings = settings
    app.state.hub = hub
    app.state.store = store
    app.state.poller = poller
    app.state.demo_tasks = set()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.websocket("/api/v1/ingest")
    async def ingest(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                try:
                    raw = await websocket.receive_json()
                except WebSocketDisconnect:
                    raise
                except Exception as exc:
                    await websocket.send_json({"v": 1, "type": "error", "detail": f"invalid json: {exc}"})
                    continue
                try:
                    await hub.ingest(raw)
                except EnvelopeError as exc:
                    await websocket.send_json({"v": 1, "type": "error", "detail": str(exc)})
        except WebSocketDisconnect:
            return

    @app.websocket("/api/v1/stream")
    async def stream(websocket: WebSocket) -> None:
        await websocket.accept()
        subscriber = hub.register(websocket)
        try:
            while True:
                message = await websocket.receive_json()
                hub.handle_client(subscriber, message)
        except WebSocketDisconnect:
            await hub.unregister(subscriber)
        except Exception:
            await hub.unregister(subscriber)
            raise

    @app.get("/api/v1/sessions")
    def list_sessions(
        status: str = Query(default="all"),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        if status not in {"all", "active", "ended"}:
            raise HTTPException(status_code=422, detail="invalid status")
        return store.list_sessions(status=status, limit=limit, offset=offset)

    @app.get("/api/v1/sessions/{session_id}")
    def get_session(session_id: str) -> dict[str, Any]:
        detail = store.load_detail(session_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="session not found")
        return detail

    @app.get("/api/v1/sessions/{session_id}/events")
    def get_events(
        session_id: str,
        from_seq: int = Query(default=1, ge=1),
        limit: int = Query(default=200, ge=1, le=5000),
        turn_id: int | None = None,
        categories: str | None = None,
    ) -> dict[str, Any]:
        parsed = None
        if categories and categories.strip():
            parsed = {part.strip() for part in categories.split(",") if part.strip()} or None
        page = store.read_events(
            session_id,
            from_seq=from_seq,
            limit=limit,
            turn_id=turn_id,
            categories=parsed,
        )
        if page is None:
            raise HTTPException(status_code=404, detail="session not found")
        return page

    @app.post("/api/v1/sessions/{session_id}/turns/{turn_id}/audio")
    async def put_turn_audio(
        session_id: str,
        turn_id: int,
        request: Request,
        stage: str = Query(...),
    ) -> dict[str, Any]:
        path = _turn_audio_path(settings, session_id, turn_id, stage)
        body = await request.body()
        if not body or len(body) > _MAX_TURN_AUDIO:
            raise HTTPException(status_code=413, detail="turn audio is empty or too large")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return {"status": "ok", "bytes": len(body)}

    @app.get("/api/v1/sessions/{session_id}/turns/{turn_id}/audio")
    def get_turn_audio(session_id: str, turn_id: int, stage: str = Query(...)) -> FileResponse:
        path = _turn_audio_path(settings, session_id, turn_id, stage)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="turn audio not found")
        return FileResponse(
            path,
            media_type="audio/wav",
            filename=f"turn-{turn_id}-{stage}.wav",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/taxonomy")
    def get_taxonomy() -> dict[str, Any]:
        return taxonomy.document()

    @app.get("/api/v1/health")
    def get_health() -> dict[str, Any]:
        return {"status": "ok", "active_sessions": hub.active_count()}

    @app.post("/api/v1/demo/start")
    async def start_demo(body: DemoStartBody | None = None) -> dict[str, Any]:
        spec = body or DemoStartBody()
        session_id = new_session_id()
        if spec.speed <= 0:
            await run_demo(hub, topology_mode=spec.topology_mode, speed=0, session_id=session_id)
            status = "finished"
        else:
            task = asyncio.create_task(
                run_demo(hub, topology_mode=spec.topology_mode, speed=spec.speed, session_id=session_id),
                name=f"demo-{session_id}",
            )
            app.state.demo_tasks.add(task)

            def _finish_demo(done: asyncio.Task[None]) -> None:
                app.state.demo_tasks.discard(done)
                if done.cancelled():
                    return
                error = done.exception()
                if error is not None:
                    logger.error("demo session failed", exc_info=error)

            task.add_done_callback(_finish_demo)
            status = "started"
        return {"session_id": session_id, "status": status, "topology_mode": spec.topology_mode}

    index = settings.web_dist / "index.html"
    if index.is_file():
        app.mount("/", SpaStaticFiles(directory=str(settings.web_dist), html=True), name="dashboard")
    return app


app = create_app()


def main() -> None:
    settings = app.state.settings
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(app, host=settings.host, port=settings.port)
