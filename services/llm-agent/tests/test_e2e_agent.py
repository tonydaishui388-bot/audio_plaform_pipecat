"""端到端验收：真实 FastAPI 大脑 + 进程内 Mock Upstream，离线且不需要密钥。

Agent 与上游都通过 httpx 的 ASGITransport 调用（FastAPI TestClient 的异步形式），
不打开真实套接字，也不读取 DASHSCOPE_API_KEY。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

os.environ.setdefault("LLM_BACKEND", "local")
os.environ.setdefault("LLM_MODEL", "test-model")

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from openai import AsyncOpenAI

from llm_agent.config import PUBLIC_MODEL_ID, Settings
from llm_agent.orchestrator import AgentOrchestrator
from llm_agent.server import Runtime, create_app
from llm_agent.upstream import Upstream

KNOWLEDGE_DIR = SERVICE_ROOT / "knowledge"
FAQ_FILE = KNOWLEDGE_DIR / "demo_faq.md"
WEATHER_FILLER = "好的，我帮您查一下天气，稍等。"
FORBIDDEN = ("<think>", "</think>", "reasoning_content")


class MockUpstream:
    """记录每次 chat/completions，并按脚本返回 JSON 或 SSE。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._queue: list[dict[str, Any]] = []
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

        @self.app.post("/v1/chat/completions", response_model=None)
        async def completions(request: Request) -> JSONResponse | StreamingResponse:
            payload = await request.json()
            self.calls.append(payload)
            if not self._queue:
                return JSONResponse(status_code=500, content={"error": "mock upstream script exhausted"})
            item = self._queue.pop(0)
            wants_stream = payload.get("stream") is True
            if wants_stream != (item["kind"] == "stream"):
                return JSONResponse(
                    status_code=500,
                    content={"error": "stream flag mismatch", "stream": wants_stream, "kind": item["kind"]},
                )
            if item["kind"] == "json":
                return JSONResponse(content=item["body"])
            return StreamingResponse(_sse(item["events"]), media_type="text/event-stream")

    def add_completion(self, content: str, *, leak_thinking: bool = False) -> None:
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if leak_thinking:
            message["content"] = f"<think>隐藏</think>{content}"
            message["reasoning_content"] = "不应出现在下游"
        self._queue.append(
            {
                "kind": "json",
                "body": {
                    "id": "chatcmpl-mock",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                },
            }
        )

    def add_text_stream(self, content: str, *, leak_thinking: bool = False) -> None:
        delta: dict[str, Any] = {"content": f"<think>隐藏</think>{content}" if leak_thinking else content}
        if leak_thinking:
            delta["reasoning_content"] = "不应出现在下游"
        self.add_stream(
            [
                {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
        )

    def add_tool_stream(self, name: str, arguments: str, call_id: str = "call_weather") -> None:
        self.add_stream(
            [
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": call_id,
                                        "type": "function",
                                        "function": {"name": name, "arguments": arguments},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                },
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            ]
        )

    def add_stream(self, events: list[dict[str, Any]]) -> None:
        self._queue.append({"kind": "stream", "events": events})


async def _offline_weather(city: str) -> dict[str, Any]:
    """让天气工具立刻走本地演示数据，不访问 wttr.in。"""
    raise httpx.ConnectError(f"offline:{city}")


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        backend="local",
        base_url="http://mock/v1",
        api_key="local",
        model="test-model",
        single_system=True,
        thinking_bodies=({"enable_thinking": False},),
        memory_db=":memory:",
        rag_knowledge_dir=str(KNOWLEDGE_DIR),
        rag_cache_file=str(tmp_path / "rag_cache.json"),
        rag_enabled=True,
        rag_embedding_model=None,
        tools_enabled=True,
    )


class _Harness:
    def __init__(self, client: httpx.AsyncClient, runtime: Runtime, original: AsyncOpenAI) -> None:
        self.client = client
        self.runtime = runtime
        self.original = original

    async def aclose(self) -> None:
        await self.client.aclose()
        await self.runtime.close()
        await self.original.close()


async def _open(tmp_path: Path, mock: MockUpstream) -> _Harness:
    settings = _settings(tmp_path)
    runtime = Runtime(settings)
    runtime.model = "test-model"
    runtime.thinking_ok = True
    runtime.detail = ""
    runtime.upstream = Upstream(settings, "test-model")
    original = runtime.upstream.client
    runtime.upstream.client = AsyncOpenAI(
        api_key="local",
        base_url="http://mock/v1",
        http_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock.app),
            base_url="http://mock",
        ),
        max_retries=0,
        timeout=30.0,
    )
    runtime.orchestrator = AgentOrchestrator(
        runtime.upstream,
        runtime.memory,
        runtime.retriever,
        runtime.tools,
        settings,
    )
    app = create_app(runtime)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://agent",
    )
    return _Harness(client, runtime, original)


def _chat(content: str, *, stream: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {"messages": [{"role": "user", "content": content}]}
    if stream:
        payload["stream"] = True
    return payload


def _dialogue(payload: dict[str, Any]) -> list[dict[str, str]]:
    messages = []
    for message in payload["messages"]:
        if message["role"] not in {"user", "assistant"} or "tool_calls" in message:
            continue
        messages.append({"role": message["role"], "content": message["content"]})
    return messages


def _assert_no_thinking(text: str) -> None:
    for token in FORBIDDEN:
        assert token not in text


def _parse_sse(raw: str) -> tuple[list[dict[str, Any]], int]:
    events: list[dict[str, Any]] = []
    done = 0
    for line in raw.splitlines():
        if not line.startswith("data: "):
            continue
        data = line.removeprefix("data: ").strip()
        if data == "[DONE]":
            done += 1
            continue
        events.append(json.loads(data))
    return events, done


def _assert_completion(body: dict[str, Any], content: str) -> None:
    assert body["id"]
    assert body["object"] == "chat.completion"
    assert isinstance(body["created"], int)
    assert body["model"] == PUBLIC_MODEL_ID
    assert body["choices"][0]["index"] == 0
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": content}
    _assert_no_thinking(json.dumps(body, ensure_ascii=False))


def _assert_chunk_stream(raw: str, content: str) -> list[str]:
    assert raw.count("data: [DONE]") == 1
    _assert_no_thinking(raw)
    events, done = _parse_sse(raw)
    assert done == 1
    pieces: list[str] = []
    saw_role = False
    finish: str | None = None
    for event in events:
        assert event["object"] == "chat.completion.chunk"
        assert event["model"] == PUBLIC_MODEL_ID
        assert event["id"]
        choice = event["choices"][0]
        assert choice["index"] == 0
        delta = choice["delta"]
        if delta.get("role"):
            assert delta["role"] == "assistant"
            saw_role = True
        if "content" in delta:
            pieces.append(delta["content"])
        if choice["finish_reason"] is not None:
            finish = choice["finish_reason"]
    assert saw_role
    assert finish == "stop"
    assert "".join(pieces) == content
    return pieces


async def _sse(events: list[dict[str, Any]]) -> AsyncIterator[str]:
    for event in events:
        yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
    yield "data: [DONE]\n\n"


def test_stateless_chat_completions_match_openai_and_hide_thinking(tmp_path: Path) -> None:
    """不传 session_id：流式与非流式都是 OpenAI 协议，且不泄漏思考字段。"""

    async def scenario() -> None:
        mock = MockUpstream()
        mock.add_completion("在的", leak_thinking=True)
        mock.add_text_stream("好的", leak_thinking=True)
        harness = await _open(tmp_path, mock)
        try:
            stateless = await harness.client.post("/v1/chat/completions", json=_chat("在吗"))
            async with harness.client.stream(
                "POST",
                "/v1/chat/completions",
                json=_chat("再问一次", stream=True),
            ) as streamed:
                assert streamed.status_code == 200
                assert "text/event-stream" in streamed.headers["content-type"]
                raw = (await streamed.aread()).decode()
        finally:
            await harness.aclose()
        assert stateless.status_code == 200
        _assert_completion(stateless.json(), "在的")
        _assert_chunk_stream(raw, "好的")
        assert _dialogue(mock.calls[0]) == [{"role": "user", "content": "在吗"}]
        assert _dialogue(mock.calls[1]) == [{"role": "user", "content": "再问一次"}]

    asyncio.run(scenario())


def test_session_header_replays_the_first_turn_on_the_second_request(tmp_path: Path) -> None:
    """X-Session-Id 连续两轮：第二轮上游消息含第一轮历史，且会话接口能查到。"""

    async def scenario() -> None:
        mock = MockUpstream()
        mock.add_completion("记住了，小明")
        mock.add_completion("你是小明")
        harness = await _open(tmp_path, mock)
        try:
            headers = {"X-Session-Id": "s1"}
            first = await harness.client.post(
                "/v1/chat/completions",
                headers=headers,
                json=_chat("我叫小明"),
            )
            second = await harness.client.post(
                "/v1/chat/completions",
                headers=headers,
                json=_chat("我是谁"),
            )
            listed = await harness.client.get("/v1/sessions/s1")
        finally:
            await harness.aclose()
        assert first.status_code == 200
        assert second.status_code == 200
        assert _dialogue(mock.calls[0]) == [{"role": "user", "content": "我叫小明"}]
        assert _dialogue(mock.calls[1]) == [
            {"role": "user", "content": "我叫小明"},
            {"role": "assistant", "content": "记住了，小明"},
            {"role": "user", "content": "我是谁"},
        ]
        assert listed.status_code == 200
        assert listed.json() == {
            "session_id": "s1",
            "messages": [
                {"role": "user", "content": "我叫小明"},
                {"role": "assistant", "content": "记住了，小明"},
                {"role": "user", "content": "我是谁"},
                {"role": "assistant", "content": "你是小明"},
            ],
        }

    asyncio.run(scenario())


def test_truncate_replaces_the_previous_assistant_text_for_the_next_turn(tmp_path: Path) -> None:
    """打断截断后，下一轮发给上游的上一条助手历史被精确替换成已播文本。"""

    spoken = "前十个字"
    full = "前十个字后面还有很多没播完的内容"

    async def scenario() -> None:
        mock = MockUpstream()
        mock.add_completion(full)
        mock.add_completion("就说到这")
        harness = await _open(tmp_path, mock)
        try:
            headers = {"X-Session-Id": "s1"}
            created = await harness.client.post(
                "/v1/chat/completions",
                headers=headers,
                json=_chat("讲一句"),
            )
            before = await harness.client.get("/v1/sessions/s1")
            truncated = await harness.client.post(
                "/v1/sessions/s1/truncate",
                json={"played_text": spoken},
            )
            after = await harness.client.get("/v1/sessions/s1")
            followed = await harness.client.post(
                "/v1/chat/completions",
                headers=headers,
                json=_chat("接着说"),
            )
        finally:
            await harness.aclose()
        assert created.status_code == 200
        assert before.json()["messages"][1]["content"] == full
        assert truncated.status_code == 200
        assert truncated.json() == {"truncated": True}
        assert after.json()["messages"][1]["content"] == spoken
        assert followed.status_code == 200
        assert _dialogue(mock.calls[1]) == [
            {"role": "user", "content": "讲一句"},
            {"role": "assistant", "content": spoken},
            {"role": "user", "content": "接着说"},
        ]
        assert full not in json.dumps(mock.calls[1]["messages"], ensure_ascii=False)

    asyncio.run(scenario())


def test_rag_reload_injects_demo_faq_into_the_upstream_prompt(tmp_path: Path) -> None:
    """命中 demo_faq.md 时，上游 prompt 含对应知识片段，reload 的 chunk 数大于 0。"""

    async def scenario() -> None:
        mock = MockUpstream()
        mock.add_completion("工作时间可以打热线")
        harness = await _open(tmp_path, mock)
        try:
            reloaded = await harness.client.post("/v1/rag/reload")
            asked = await harness.client.post(
                "/v1/chat/completions",
                json=_chat("如何联系客服？"),
            )
        finally:
            await harness.aclose()
        assert reloaded.status_code == 200
        body = reloaded.json()
        assert body["status"] == "ok"
        assert body["chunks"] > 0
        assert asked.status_code == 200
        faq = FAQ_FILE.read_text(encoding="utf-8")
        system = mock.calls[0]["messages"][0]
        assert system["role"] == "system"
        assert "support@audio-helper.example" in faq
        assert "support@audio-helper.example" in system["content"]
        assert "400-800-2026" in system["content"]
        assert "不要念出文件名或编号" in system["content"]
        assert _dialogue(mock.calls[0]) == [{"role": "user", "content": "如何联系客服？"}]

    asyncio.run(scenario())


def test_weather_tool_speaks_filler_then_the_answer_in_one_sse_stream(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """同一次 SSE：先垫话，再给出最终天气回答，并且只发送一次 [DONE]。"""

    answer = "北京今天晴，大约十八度。"

    async def scenario() -> None:
        mock = MockUpstream()
        mock.add_tool_stream("get_weather", '{"city":"北京"}')
        mock.add_text_stream(answer)
        monkeypatch.setattr("llm_agent.tools._fetch_weather", _offline_weather)
        harness = await _open(tmp_path, mock)
        try:
            filler = harness.runtime.tools.get_filler("get_weather")
            async with harness.client.stream(
                "POST",
                "/v1/chat/completions",
                json=_chat("北京天气怎么样", stream=True),
            ) as streamed:
                assert streamed.status_code == 200
                raw = (await streamed.aread()).decode()
        finally:
            await harness.aclose()
        assert filler == WEATHER_FILLER
        pieces = _assert_chunk_stream(raw, filler + answer)
        assert raw.index(filler) < raw.index(answer)
        assert pieces[0] == filler
        assert answer in "".join(pieces[1:])
        tool_calls = [
            message
            for message in mock.calls[1]["messages"]
            if message["role"] == "assistant" and message.get("tool_calls")
        ]
        tool_results = [message for message in mock.calls[1]["messages"] if message["role"] == "tool"]
        assert tool_calls[0]["tool_calls"][0]["function"]["name"] == "get_weather"
        assert tool_results[0]["name"] == "get_weather"
        assert "北京" in tool_results[0]["content"]

    asyncio.run(scenario())


def test_tools_endpoint_lists_the_registered_tools(tmp_path: Path) -> None:
    async def scenario() -> None:
        harness = await _open(tmp_path, MockUpstream())
        try:
            listed = await harness.client.get("/v1/tools")
        finally:
            await harness.aclose()
        assert listed.status_code == 200
        tools = listed.json()["tools"]
        assert [item["function"]["name"] for item in tools] == ["get_current_time", "get_weather"]
        for item in tools:
            assert item["type"] == "function"
            function = item["function"]
            assert function["description"]
            assert function["parameters"]["type"] == "object"
        weather = tools[1]["function"]["parameters"]["properties"]
        assert "city" in weather

    asyncio.run(scenario())
