"""OpenAI-compatible HTTP API in front of the agent orchestrator."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from llm_agent.config import PUBLIC_MODEL_ID, Settings, load_settings
from llm_agent.contracts import OutputMode
from llm_agent.filter import visible_text
from llm_agent.memory import SQLiteMemoryStore
from llm_agent.messages import BadRequest
from llm_agent.orchestrator import AgentOrchestrator
from llm_agent.rag import HybridRetriever
from llm_agent.tools import build_default_registry
from llm_agent.upstream import READY, ThinkingRejected, Upstream, UpstreamError

logger = logging.getLogger("llm_agent")


class QueueBus:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[object] = asyncio.Queue()

    def put(self, item: object) -> None:
        self.queue.put_nowait(item)


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.model
        self.upstream: Upstream | None = None
        self.orchestrator: AgentOrchestrator | None = None
        self.thinking_ok = False
        self.thinking_rejected = False
        self.detail = "starting"
        self.memory = SQLiteMemoryStore(
            settings.memory_db,
            max_turns=settings.max_history_turns,
            max_chars=settings.max_history_chars,
        )
        self.retriever = HybridRetriever(
            settings.rag_knowledge_dir,
            cache_file=settings.rag_cache_file,
            min_score=settings.rag_min_score,
            embedding_model=settings.rag_embedding_model,
            api_key=settings.api_key,
            base_url=settings.base_url,
        )
        self.tools = build_default_registry()

    async def startup(self) -> None:
        try:
            await self._startup()
        except Exception as exc:
            logger.warning("startup failed: %s", type(exc).__name__)
            self.thinking_ok = False
            if self.detail == "starting":
                self.detail = "upstream unreachable"
        if not self.thinking_ok:
            logger.info("not ready detail=%s", self.detail)

    async def _startup(self) -> None:
        probe: Upstream | None = None
        try:
            if self.model is None:
                probe = Upstream(self.settings, "pending")
                ids = await probe.list_model_ids()
                if ids is None:
                    self.detail = "upstream unreachable"
                    self.thinking_ok = False
                    return
                if not ids:
                    self.detail = "model unresolved"
                    self.thinking_ok = False
                    return
                self.model = ids[0]
            self.upstream = Upstream(self.settings, self.model)
            try:
                count = await self.retriever.reload()
                logger.info("knowledge reloaded chunks=%s", count)
            except Exception as exc:
                logger.warning("knowledge reload failed: %s", type(exc).__name__)
            self.orchestrator = AgentOrchestrator(
                self.upstream,
                self.memory,
                self.retriever,
                self.tools,
                self.settings,
            )
            try:
                # The probe only checks that thinking stays off. RAG and tools
                # would change the reply and hide a thinking leak.
                result = await self.orchestrator.run_turn(
                    None,
                    [{"role": "user", "content": "只回答一个字：好"}],
                    "voice",
                    None,
                    enable_rag=False,
                    enable_tools=False,
                )
            except ThinkingRejected:
                self.thinking_rejected = True
                self.thinking_ok = False
                self.detail = "thinking disable rejected"
                return
            except UpstreamError as exc:
                self.thinking_ok = False
                self.detail = exc.detail
                return
            text = result.content
            if not self.upstream.last_clean:
                self.thinking_rejected = True
                self.thinking_ok = False
                self.detail = "thinking disable rejected"
                return
            if not str(text).strip():
                self.thinking_ok = False
                self.detail = "upstream error"
                return
            self.thinking_ok = True
            self.detail = ""
            logger.info(
                "ready backend=%s model=%s thinking=%s",
                self.settings.backend,
                self.model,
                self.upstream.thinking_label(),
            )
        finally:
            if probe is not None:
                await probe.aclose()

    async def close(self) -> None:
        if self.upstream is not None:
            await self.upstream.aclose()
        self.memory.close()

    async def health(self) -> tuple[int, dict]:
        if self.thinking_rejected or not self.thinking_ok or self.upstream is None or not self.model:
            return 503, {"status": "error", "detail": self.detail or "upstream unreachable"}
        try:
            _status, detail = await self.upstream.models_status()
        except Exception:
            logger.warning("health check failed")
            return 503, {"status": "error", "detail": "upstream unreachable"}
        if detail:
            return 503, {"status": "error", "detail": detail}
        return 200, {"status": "ok"}


def create_app(runtime: Runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.startup()
        yield
        await runtime.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime

    @app.get("/health")
    async def health() -> JSONResponse:
        status, body = await runtime.health()
        return JSONResponse(status_code=status, content=body)

    @app.get("/v1/models")
    async def models() -> dict:
        return {
            "object": "list",
            "data": [
                {
                    "id": PUBLIC_MODEL_ID,
                    "object": "model",
                    "created": 0,
                    "owned_by": "langgraph",
                }
            ],
        }

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: str) -> dict:
        messages = await runtime.memory.get_history(session_id)
        return {"session_id": session_id, "messages": messages}

    @app.post("/v1/sessions/{session_id}/truncate", response_model=None)
    async def truncate_session(session_id: str, request: Request):
        try:
            payload = await request.json()
        except Exception:
            return _error("invalid json", "invalid_request_error", 400)
        if not isinstance(payload, dict) or not isinstance(payload.get("played_text"), str):
            return _error("played_text is required", "invalid_request_error", 400)
        truncated = await runtime.memory.truncate_last_assistant(session_id, payload["played_text"])
        return {"truncated": truncated}

    @app.delete("/v1/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict:
        await runtime.memory.clear(session_id)
        return {"deleted": True}

    @app.post("/v1/rag/reload")
    async def reload_rag() -> dict:
        chunks = await runtime.retriever.reload()
        return {"status": "ok", "chunks": chunks}

    @app.get("/v1/tools")
    async def list_tools() -> dict:
        return {"tools": runtime.tools.list_openai_schemas()}

    @app.post("/v1/chat/completions", response_model=None)
    async def chat(request: Request):
        try:
            payload = await request.json()
        except Exception:
            return _error("invalid json", "invalid_request_error", 400)
        if not isinstance(payload, dict):
            return _error("invalid json", "invalid_request_error", 400)
        if runtime.thinking_rejected:
            return _error(
                "upstream rejected thinking disable flag",
                "upstream_error",
                502,
            )
        orchestrator = runtime.orchestrator
        if orchestrator is None or not runtime.model:
            return _error("upstream error", "upstream_error", 502)
        try:
            session_id = _session_id(request, payload)
            output_mode = _output_mode(request, payload)
        except BadRequest as exc:
            return _error(exc.message, "invalid_request_error", 400)
        messages = payload.get("messages")
        stream = payload.get("stream") is True
        if not stream:
            return await _complete(runtime, orchestrator, session_id, messages, output_mode)
        return await _stream(runtime, orchestrator, session_id, messages, output_mode)

    return app


def _session_id(request: Request, payload: dict) -> str | None:
    if "x-session-id" in request.headers:
        return _optional_text(request.headers.get("x-session-id"), "session_id")
    if "session_id" in payload:
        return _optional_text(payload.get("session_id"), "session_id")
    return None


def _output_mode(request: Request, payload: dict) -> OutputMode:
    if "x-output-mode" in request.headers:
        raw: object = request.headers.get("x-output-mode")
    elif "output_mode" in payload:
        raw = payload.get("output_mode")
    else:
        return "voice"
    if raw is None:
        return "voice"
    if not isinstance(raw, str):
        raise BadRequest("output_mode must be voice or text")
    mode = raw.strip().lower()
    if not mode:
        return "voice"
    if mode not in ("voice", "text"):
        raise BadRequest("output_mode must be voice or text")
    return mode  # type: ignore[return-value]


def _optional_text(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BadRequest(f"{field} must be a string")
    text = value.strip()
    return text or None


async def _complete(
    runtime: Runtime,
    orchestrator: AgentOrchestrator,
    session_id: str | None,
    messages: object,
    output_mode: OutputMode,
) -> JSONResponse:
    try:
        result = await orchestrator.run_turn(session_id, messages, output_mode)
    except BadRequest as exc:
        return _error(exc.message, "invalid_request_error", 400)
    except ThinkingRejected:
        runtime.thinking_rejected = True
        runtime.thinking_ok = False
        runtime.detail = "thinking disable rejected"
        return _error("upstream rejected thinking disable flag", "upstream_error", 502)
    except UpstreamError:
        return _error("upstream error", "upstream_error", 502)
    return JSONResponse(content=_completion(visible_text(result.content)))


async def _stream(
    runtime: Runtime,
    orchestrator: AgentOrchestrator,
    session_id: str | None,
    messages: object,
    output_mode: OutputMode,
) -> JSONResponse | StreamingResponse:
    bus = QueueBus()
    task = asyncio.create_task(
        orchestrator.run_turn(session_id, messages, output_mode, bus)
    )
    first = await _first_item(bus, task)
    if isinstance(first, BadRequest):
        await _settle(task)
        return _error(first.message, "invalid_request_error", 400)
    if isinstance(first, ThinkingRejected):
        runtime.thinking_rejected = True
        runtime.thinking_ok = False
        runtime.detail = "thinking disable rejected"
        await _settle(task)
        return _error("upstream rejected thinking disable flag", "upstream_error", 502)
    if isinstance(first, Exception) or first is not READY:
        await _settle(task)
        return _error("upstream error", "upstream_error", 502)

    async def events():
        created = int(time.time())
        sent_role = False
        try:
            while True:
                item = await bus.queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    logger.warning("stream aborted: %s", type(item).__name__)
                    break
                if not isinstance(item, str) or not item:
                    continue
                if _forbidden(item):
                    continue
                yield _sse(_chunk(item, created, include_role=not sent_role))
                sent_role = True
            yield _sse(_chunk(None, created, finish="stop"))
            yield "data: [DONE]\n\n"
        finally:
            # Closing the generator (client disconnect) cancels the turn so
            # in-flight tools stop and a partial reply is not stored.
            await _settle(task)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _first_item(bus: QueueBus, task: asyncio.Task) -> object:
    getter = asyncio.create_task(bus.queue.get())
    done, _pending = await asyncio.wait(
        {getter, task},
        timeout=70,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if getter in done:
        return getter.result()
    getter.cancel()
    if task in done:
        exc = task.exception()
        if exc is not None:
            return exc
        return UpstreamError("upstream error")
    task.cancel()
    return UpstreamError("upstream unreachable")


async def _settle(task: asyncio.Task) -> None:
    if not task.done():
        task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        return


def _completion(text: str) -> dict:
    return {
        "id": "chatcmpl-local",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": PUBLIC_MODEL_ID,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
    }


def _chunk(content: str | None, created: int, *, include_role: bool = False, finish: str | None = None) -> dict:
    delta: dict[str, str] = {}
    if include_role:
        delta["role"] = "assistant"
    if content is not None:
        delta["content"] = content
    return {
        "id": "chatcmpl-local",
        "object": "chat.completion.chunk",
        "created": created,
        "model": PUBLIC_MODEL_ID,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def _sse(payload: dict) -> str:
    import json

    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _error(message: str, error_type: str, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": error_type}},
    )


def _forbidden(text: str) -> bool:
    return "reasoning_content" in text or "<think>" in text or "</think>" in text


settings = load_settings()
runtime = Runtime(settings)
app = create_app(runtime)
