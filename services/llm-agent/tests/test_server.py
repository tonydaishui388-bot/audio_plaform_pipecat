"""HTTP compatibility and the agent management endpoints."""

from __future__ import annotations

import asyncio
import os

os.environ.setdefault("LLM_BACKEND", "local")
os.environ.setdefault("LLM_MODEL", "test-model")

import httpx
import pytest

from llm_agent.config import Settings
from llm_agent.contracts import LLMResponse
from llm_agent.memory import SQLiteMemoryStore
from llm_agent.messages import BadRequest
from llm_agent.server import QueueBus, Runtime, create_app
from llm_agent.tools import build_default_registry
from llm_agent.upstream import READY, ThinkingRejected


class ListRetriever:
    def __init__(self) -> None:
        self.reloads = 0

    async def search(self, query: str, *, top_k: int = 3, timeout_s: float = 0.35):
        return []

    async def reload(self) -> int:
        self.reloads += 1
        return 4


class RecordingOrchestrator:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.hang = False
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def run_turn(
        self,
        session_id,
        incoming_messages,
        output_mode="voice",
        bus=None,
        enable_rag=None,
        enable_tools=None,
        max_tokens=None,
    ):
        self.calls.append(
            {
                "session_id": session_id,
                "messages": incoming_messages,
                "output_mode": output_mode,
                "enable_rag": enable_rag,
                "enable_tools": enable_tools,
            }
        )
        if self.hang:
            self.started.set()
            try:
                if bus is not None:
                    bus.put(READY)
                    bus.put("嗯")
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        if isinstance(self.calls[-1].get("_raise"), Exception):
            raise self.calls[-1]["_raise"]
        if bus is None:
            return LLMResponse("好")
        bus.put(READY)
        bus.put("好")
        bus.put(None)
        return LLMResponse("好")


def _runtime() -> Runtime:
    settings = Settings(
        backend="local",
        base_url="http://127.0.0.1:9/v1",
        api_key="local",
        model="test-model",
        single_system=True,
        thinking_bodies=({"enable_thinking": False},),
        memory_db=":memory:",
        rag_knowledge_dir="knowledge",
        rag_enabled=True,
        tools_enabled=True,
    )
    runtime = Runtime(settings)
    runtime.model = "test-model"
    runtime.thinking_ok = True
    runtime.detail = ""
    runtime.memory = SQLiteMemoryStore(":memory:")
    runtime.retriever = ListRetriever()
    runtime.tools = build_default_registry()
    runtime.orchestrator = RecordingOrchestrator()
    return runtime


def _client(runtime: Runtime) -> httpx.AsyncClient:
    app = create_app(runtime)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    )


def test_chat_completions_stay_compatible_and_read_session_from_header_or_body():
    async def scenario():
        runtime = _runtime()
        async with _client(runtime) as client:
            stateless = await client.post(
                "/v1/chat/completions",
                json={"messages": [{"role": "user", "content": "在吗"}]},
            )
            headed = await client.post(
                "/v1/chat/completions",
                headers={"X-Session-Id": "s-header", "X-Output-Mode": "text"},
                json={
                    "messages": [{"role": "user", "content": "正文"}],
                    "session_id": "s-body",
                    "output_mode": "voice",
                },
            )
            bodied = await client.post(
                "/v1/chat/completions",
                json={
                    "messages": [{"role": "user", "content": "走记忆"}],
                    "session_id": "s-body",
                    "output_mode": "text",
                    "stream": False,
                },
            )
            invalid = await client.post(
                "/v1/chat/completions",
                json={"messages": [{"role": "user", "content": "x"}], "output_mode": "audio"},
            )
            models = await client.get("/v1/models")
        runtime.memory.close()
        return stateless, headed, bodied, invalid, models, runtime.orchestrator.calls

    stateless, headed, bodied, invalid, models, calls = asyncio.run(scenario())

    assert stateless.status_code == 200
    body = stateless.json()
    assert body["model"] == "agent"
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "好"}
    assert body["choices"][0]["finish_reason"] == "stop"
    assert calls[0]["session_id"] is None
    assert calls[0]["output_mode"] == "voice"
    assert calls[1]["session_id"] == "s-header"
    assert calls[1]["output_mode"] == "text"
    assert calls[2]["session_id"] == "s-body"
    assert calls[2]["output_mode"] == "text"
    assert invalid.status_code == 400
    assert models.json()["data"][0]["id"] == "agent"


def test_stream_emits_one_done_and_disconnect_cancels_the_orchestrator():
    async def scenario():
        runtime = _runtime()
        orchestrator = runtime.orchestrator
        assert isinstance(orchestrator, RecordingOrchestrator)
        async with _client(runtime) as client:
            chunks: list[str] = []
            async with client.stream(
                "POST",
                "/v1/chat/completions",
                json={"messages": [{"role": "user", "content": "在吗"}], "stream": True},
            ) as response:
                assert response.status_code == 200
                async for line in response.aiter_lines():
                    if line:
                        chunks.append(line)
        await _disconnect_after_first_chunk(runtime)
        runtime.memory.close()
        return chunks, orchestrator.cancelled.is_set()

    chunks, cancelled = asyncio.run(scenario())
    payload = "\n".join(chunks)
    assert payload.count("data: [DONE]") == 1
    assert "好" in payload
    assert "<think>" not in payload
    assert cancelled is True


async def _disconnect_after_first_chunk(runtime: Runtime) -> None:
    """Starlette cancels the SSE generator when the ASGI client disconnects.

    httpx's ASGI transport buffers the whole body, so it cannot deliver a
    mid-stream disconnect. Drive the app directly instead.
    """
    orchestrator = runtime.orchestrator
    assert isinstance(orchestrator, RecordingOrchestrator)
    orchestrator.hang = True
    app = create_app(runtime)
    payload = '{"messages":[{"role":"user","content":"别挂"}],"stream":true}'.encode()
    request_sent = False
    disconnect = asyncio.Event()
    saw_body = asyncio.Event()

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            saw_body.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"host", b"test")],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
        "root_path": "",
    }
    app_task = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait_for(saw_body.wait(), timeout=1)
    disconnect.set()
    await asyncio.wait_for(app_task, timeout=1)
    assert orchestrator.cancelled.is_set()


def test_management_endpoints_read_memory_reload_rag_and_list_tools():
    async def scenario():
        runtime = _runtime()
        await runtime.memory.append_turn("s1", "你好", "我在，后面还有很多字")
        async with _client(runtime) as client:
            listed = await client.get("/v1/sessions/s1")
            truncated = await client.post(
                "/v1/sessions/s1/truncate",
                json={"played_text": "我在"},
            )
            after = await client.get("/v1/sessions/s1")
            removed = await client.delete("/v1/sessions/s1")
            empty = await client.get("/v1/sessions/s1")
            reloaded = await client.post("/v1/rag/reload")
            tools = await client.get("/v1/tools")
            missing = await client.post("/v1/sessions/s1/truncate", content=b"")
        runtime.memory.close()
        return listed, truncated, after, removed, empty, reloaded, tools, missing

    listed, truncated, after, removed, empty, reloaded, tools, missing = asyncio.run(scenario())

    assert listed.status_code == 200
    assert listed.json()["messages"][0] == {"role": "user", "content": "你好"}
    assert truncated.json() == {"truncated": True}
    assert after.json()["messages"][1]["content"] == "我在"
    assert removed.json() == {"deleted": True}
    assert empty.json()["messages"] == []
    assert reloaded.json() == {"status": "ok", "chunks": 4}
    names = [item["function"]["name"] for item in tools.json()["tools"]]
    assert names == ["get_current_time", "get_weather"]
    assert missing.status_code == 400


def test_chat_maps_bad_request_and_thinking_rejection():
    async def scenario():
        runtime = _runtime()

        class Raising:
            def __init__(self) -> None:
                self.exc: Exception = BadRequest("messages is required")

            async def run_turn(self, *args, **kwargs):
                raise self.exc

        raising = Raising()
        runtime.orchestrator = raising
        async with _client(runtime) as client:
            bad = await client.post("/v1/chat/completions", json={"messages": []})
            raising.exc = ThinkingRejected()
            rejected = await client.post(
                "/v1/chat/completions",
                json={"messages": [{"role": "user", "content": "在吗"}]},
            )
        runtime.memory.close()
        return bad, rejected, runtime

    bad, rejected, runtime = asyncio.run(scenario())
    assert bad.status_code == 400
    assert bad.json()["error"]["type"] == "invalid_request_error"
    assert rejected.status_code == 502
    assert runtime.thinking_rejected is True


def test_server_module_imports():
    import llm_agent.server as server

    assert server.app is not None
    assert isinstance(server.runtime, Runtime)


def test_startup_probe_disables_rag_and_tools(monkeypatch: pytest.MonkeyPatch, tmp_path):
    captured: dict = {}

    async def fake_generate(
        self,
        messages,
        bus=None,
        max_tokens=None,
        tools=None,
        output_mode="voice",
        emit_lifecycle=False,
        rag_context=None,
    ):
        captured["messages"] = messages
        captured["tools"] = tools
        captured["rag_context"] = rag_context
        self.last_clean = True
        return LLMResponse("好")

    async def fake_reload(self) -> int:
        captured["reloaded"] = True
        return 0

    monkeypatch.setattr("llm_agent.upstream.Upstream.generate", fake_generate)
    monkeypatch.setattr("llm_agent.rag.HybridRetriever.reload", fake_reload)

    settings = Settings(
        backend="local",
        base_url="http://127.0.0.1:9/v1",
        api_key="local",
        model="probe-model",
        single_system=True,
        thinking_bodies=({"enable_thinking": False},),
        memory_db=":memory:",
        rag_knowledge_dir=str(tmp_path),
        rag_cache_file=str(tmp_path / "cache.json"),
        rag_enabled=True,
        tools_enabled=True,
    )
    runtime = Runtime(settings)

    async def forbid_search(*_args, **_kwargs):
        raise AssertionError("startup probe must not search")

    runtime.retriever.search = forbid_search  # type: ignore[method-assign]

    async def scenario():
        await runtime.startup()
        await runtime.close()

    asyncio.run(scenario())
    assert runtime.thinking_ok is True
    assert captured["reloaded"] is True
    assert captured["messages"] == [{"role": "user", "content": "只回答一个字：好"}]
    assert captured["tools"] is None
    assert captured["rag_context"] in (None, "")
    assert runtime.orchestrator is not None


def test_queue_bus_is_available_for_streaming():
    bus = QueueBus()
    bus.put(READY)
    assert bus.queue.qsize() == 1
