"""One-turn orchestration: memory, RAG, tool fillers, cancel, and metrics."""

from __future__ import annotations

import asyncio
import logging

import pytest

from llm_agent.config import Settings
from llm_agent.contracts import LLMResponse, RetrievedChunk, ToolCall, ToolResult
from llm_agent.memory import SQLiteMemoryStore
from llm_agent.messages import BadRequest
from llm_agent.orchestrator import AgentOrchestrator
from llm_agent.upstream import STREAM_OPEN, UpstreamError


class ListBus:
    def __init__(self) -> None:
        self.items: list[object] = []

    def put(self, item: object) -> None:
        self.items.append(item)


class ScriptUpstream:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.last_clean = True

    async def generate(
        self,
        messages,
        bus=None,
        max_tokens=None,
        tools=None,
        output_mode="voice",
        emit_lifecycle=False,
        rag_context=None,
    ):
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "output_mode": output_mode,
                "emit_lifecycle": emit_lifecycle,
                "rag_context": rag_context,
            }
        )
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, LLMResponse)
        if bus is not None:
            bus.put(STREAM_OPEN)
            if outcome.content:
                bus.put(outcome.content)
        return outcome


class ScriptRetriever:
    def __init__(self, chunks: list[RetrievedChunk] | None = None, delay: float = 0) -> None:
        self.chunks = list(chunks or [])
        self.delay = delay
        self.calls: list[tuple] = []

    async def search(self, query: str, *, top_k: int = 3, timeout_s: float = 0.35):
        self.calls.append((query, top_k, timeout_s))
        if self.delay:
            await asyncio.sleep(self.delay)
        return list(self.chunks)

    async def reload(self) -> int:
        return len(self.chunks)


class ScriptTools:
    def __init__(self, fillers: dict[str, str | None] | None = None, delay: float = 0) -> None:
        self.fillers = fillers or {}
        self.delay = delay
        self.executed: list[ToolCall] = []
        self.order: list[str] = []
        self.bus_at_start: list[object] | None = None
        self.watch_bus: ListBus | None = None
        self.started = asyncio.Event()
        self.block = False

    def list_openai_schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": name,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name in self.fillers
        ]

    def get_filler(self, name: str) -> str | None:
        return self.fillers.get(name)

    async def execute(self, tool_call: ToolCall, timeout_s: float = 5.0) -> ToolResult:
        self.started.set()
        if self.watch_bus is not None and self.bus_at_start is None:
            self.bus_at_start = list(self.watch_bus.items)
        self.order.append(f"start:{tool_call.name}")
        try:
            if self.block:
                await asyncio.sleep(30)
            elif self.delay:
                await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.order.append(f"cancel:{tool_call.name}")
            raise
        self.order.append(f"end:{tool_call.name}")
        self.executed.append(tool_call)
        return ToolResult(
            tool_call_id=tool_call.id,
            name=tool_call.name,
            content=f"{tool_call.name}-ok",
            ok=True,
            latency_ms=1,
        )


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "backend": "local",
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "local",
        "model": "test-model",
        "single_system": True,
        "thinking_bodies": ({"enable_thinking": False},),
        "memory_db": ":memory:",
        "rag_enabled": True,
        "rag_top_k": 3,
        "rag_timeout_ms": 350,
        "tools_enabled": True,
        "tool_timeout_s": 5.0,
        "max_tool_rounds": 2,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _weather_call(call_id: str = "call_w") -> ToolCall:
    return ToolCall(call_id, "get_weather", '{"city":"北京"}')


def _texts(bus: ListBus) -> str:
    return "".join(item for item in bus.items if isinstance(item, str))


def test_session_memory_is_reused_and_stateless_mode_ignores_the_store():
    async def scenario():
        memory = SQLiteMemoryStore(":memory:")
        await memory.append_turn("s1", "我叫小明", "记住了")
        upstream = ScriptUpstream([LLMResponse("你是小明"), LLMResponse("无状态回复")])
        orchestrator = AgentOrchestrator(
            upstream, memory, ScriptRetriever(), ScriptTools(), _settings()
        )
        first = await orchestrator.run_turn(
            "s1",
            [{"role": "user", "content": "我是谁"}],
            "voice",
        )
        history = await memory.get_history("s1")
        second = await orchestrator.run_turn(
            None,
            [{"role": "user", "content": "只看这一句"}],
            "text",
        )
        memory.close()
        return first, second, history, upstream.calls

    first, second, history, calls = asyncio.run(scenario())

    assert first.content == "你是小明"
    assert calls[0]["messages"] == [
        {"role": "user", "content": "我叫小明"},
        {"role": "assistant", "content": "记住了"},
        {"role": "user", "content": "我是谁"},
    ]
    assert calls[0]["output_mode"] == "voice"
    assert calls[0]["emit_lifecycle"] is False
    assert history[-2:] == [
        {"role": "user", "content": "我是谁"},
        {"role": "assistant", "content": "你是小明"},
    ]
    assert second.content == "无状态回复"
    assert calls[1]["messages"] == [{"role": "user", "content": "只看这一句"}]
    assert calls[1]["output_mode"] == "text"


def test_voice_stream_speaks_filler_then_final_answer_on_the_same_bus(caplog: pytest.LogCaptureFixture):
    chunk = RetrievedChunk("faq#0", "demo_faq.md", "门店上午九点开门", 0.9)

    async def scenario():
        memory = SQLiteMemoryStore(":memory:")
        upstream = ScriptUpstream(
            [
                LLMResponse("", [_weather_call()]),
                LLMResponse("北京今天是晴天"),
            ]
        )
        tools = ScriptTools({"get_weather": "好的，我帮您查一下天气，稍等。", "get_current_time": None})
        bus = ListBus()
        tools.watch_bus = bus
        orchestrator = AgentOrchestrator(
            upstream,
            memory,
            ScriptRetriever([chunk]),
            tools,
            _settings(),
        )
        with caplog.at_level(logging.INFO, logger="llm_agent.orchestrator"):
            result = await orchestrator.run_turn(
                "s1",
                [{"role": "user", "content": "北京天气"}],
                "voice",
                bus,
            )
        stored = await memory.get_history("s1")
        memory.close()
        return result, bus, upstream.calls, tools, stored

    result, bus, calls, tools, stored = asyncio.run(scenario())

    assert result.content == "北京今天是晴天"
    assert "稍等" not in result.content
    assert bus.items[0].__class__.__name__ == "object" or bus.items[0] is not None
    from llm_agent.upstream import READY

    assert bus.items[0] is READY
    assert _texts(bus).index("稍等") < _texts(bus).index("晴天")
    assert sum(item is None for item in bus.items) == 1
    assert sum(item is READY for item in bus.items) == 1
    assert bus.items[-1] is None
    assert tools.bus_at_start is not None
    assert any(isinstance(item, str) and "稍等" in item for item in tools.bus_at_start)
    assert [call.name for call in tools.executed] == ["get_weather"]
    assert calls[0]["rag_context"]
    assert "门店上午九点开门" in calls[0]["rag_context"]
    assert "不要念出文件名或编号" in calls[0]["rag_context"]
    assert calls[0]["tools"]
    assert calls[1]["messages"][-2]["role"] == "assistant"
    assert calls[1]["messages"][-2]["tool_calls"][0]["function"]["name"] == "get_weather"
    assert calls[1]["messages"][-1]["role"] == "tool"
    assert calls[1]["messages"][-1]["content"] == "get_weather-ok"
    assert stored[-1]["content"] == "北京今天是晴天"
    assert "稍等" not in stored[-1]["content"]
    logged = "\n".join(record.message for record in caplog.records)
    for key in ("rag_ms=", "ttft_ms=", "tool_ms=", "total_ms=", "rag_hits=1", "tools_used=get_weather", "cancelled=false"):
        assert key in logged


def test_text_mode_and_existing_speech_do_not_emit_filler():
    async def scenario():
        upstream = ScriptUpstream(
            [
                LLMResponse("我先看一下", [_weather_call()]),
                LLMResponse("晴天"),
            ]
        )
        tools = ScriptTools({"get_weather": "好的，我帮您查一下天气，稍等。"})
        bus = ListBus()
        orchestrator = AgentOrchestrator(
            upstream,
            SQLiteMemoryStore(":memory:"),
            ScriptRetriever(),
            tools,
            _settings(),
        )
        await orchestrator.run_turn(None, [{"role": "user", "content": "天气"}], "text", bus)
        text_items = list(bus.items)
        bus_voice = ListBus()
        upstream.responses = [
            LLMResponse("我先看一下", [_weather_call("call_2")]),
            LLMResponse("晴天"),
        ]
        await orchestrator.run_turn(None, [{"role": "user", "content": "天气"}], "voice", bus_voice)
        return text_items, bus_voice.items

    text_items, voice_items = asyncio.run(scenario())
    assert "稍等" not in _texts(ListBus())
    assert "稍等" not in "".join(item for item in text_items if isinstance(item, str))
    assert "稍等" not in "".join(item for item in voice_items if isinstance(item, str))
    assert "我先看一下" in "".join(item for item in voice_items if isinstance(item, str))


def test_parallel_tools_overlap_and_stop_after_max_rounds():
    async def scenario():
        upstream = ScriptUpstream(
            [
                LLMResponse(
                    "",
                    [ToolCall("a", "alpha", "{}"), ToolCall("b", "beta", "{}")],
                ),
                LLMResponse("", [ToolCall("c", "alpha", "{}")]),
            ]
        )
        tools = ScriptTools({"alpha": None, "beta": "查一下。"}, delay=0.05)
        orchestrator = AgentOrchestrator(
            upstream,
            SQLiteMemoryStore(":memory:"),
            ScriptRetriever(),
            tools,
            _settings(max_tool_rounds=1),
        )
        result = await orchestrator.run_turn(
            None,
            [{"role": "user", "content": "一起查"}],
            "voice",
        )
        return result, upstream.calls, tools

    result, calls, tools = asyncio.run(scenario())

    assert result.content == ""
    assert len(calls) == 2
    assert calls[0]["tools"]
    assert calls[1]["tools"] is None
    assert [call.name for call in tools.executed] == ["alpha", "beta"]
    assert tools.order.index("start:alpha") < tools.order.index("end:beta")
    assert tools.order.index("start:beta") < tools.order.index("end:alpha")


def test_rag_timeout_does_not_block_the_turn():
    async def scenario():
        upstream = ScriptUpstream([LLMResponse("继续说")])
        retriever = ScriptRetriever(delay=2)
        orchestrator = AgentOrchestrator(
            upstream,
            SQLiteMemoryStore(":memory:"),
            retriever,
            ScriptTools(),
            _settings(rag_timeout_ms=200),
        )
        started = asyncio.get_running_loop().time()
        result = await orchestrator.run_turn(None, [{"role": "user", "content": "问题"}], "voice")
        elapsed = asyncio.get_running_loop().time() - started
        return result, upstream.calls, elapsed

    result, calls, elapsed = asyncio.run(scenario())

    assert result.content == "继续说"
    assert calls[0]["rag_context"] in (None, "")
    assert elapsed < 1.0


def test_disabled_rag_and_tools_are_not_used():
    async def scenario():
        upstream = ScriptUpstream([LLMResponse("好")])
        retriever = ScriptRetriever([RetrievedChunk("a", "a.md", "资料", 1)])
        tools = ScriptTools({"get_weather": "稍等"})
        orchestrator = AgentOrchestrator(
            upstream,
            SQLiteMemoryStore(":memory:"),
            retriever,
            tools,
            _settings(rag_enabled=True, tools_enabled=True),
        )
        await orchestrator.run_turn(
            None,
            [{"role": "user", "content": "只回答一个字：好"}],
            "voice",
            enable_rag=False,
            enable_tools=False,
        )
        return upstream.calls, retriever.calls, tools.executed

    calls, searches, executed = asyncio.run(scenario())
    assert searches == []
    assert calls[0]["tools"] is None
    assert calls[0]["rag_context"] in (None, "")
    assert executed == []


def test_upstream_failure_before_open_does_not_emit_ready():
    async def scenario():
        upstream = ScriptUpstream([UpstreamError("upstream unreachable")])
        bus = ListBus()
        orchestrator = AgentOrchestrator(
            upstream,
            SQLiteMemoryStore(":memory:"),
            ScriptRetriever(),
            ScriptTools(),
            _settings(),
        )
        with pytest.raises(UpstreamError):
            await orchestrator.run_turn(
                None,
                [{"role": "user", "content": "在吗"}],
                "voice",
                bus,
            )
        return bus.items

    items = asyncio.run(scenario())
    from llm_agent.upstream import READY

    assert all(item is not READY for item in items)
    assert all(item is not None for item in items)
    assert any(isinstance(item, UpstreamError) for item in items)


def test_cancel_aborts_tools_and_does_not_store_a_partial_reply(caplog: pytest.LogCaptureFixture):
    async def scenario():
        memory = SQLiteMemoryStore(":memory:")
        upstream = ScriptUpstream([LLMResponse("半句", [_weather_call()])])
        tools = ScriptTools({"get_weather": None}, delay=0)
        tools.block = True
        orchestrator = AgentOrchestrator(
            upstream,
            memory,
            ScriptRetriever(),
            tools,
            _settings(),
        )
        bus = ListBus()

        async def turn():
            with caplog.at_level(logging.INFO, logger="llm_agent.orchestrator"):
                await orchestrator.run_turn(
                    "s1",
                    [{"role": "user", "content": "北京天气"}],
                    "voice",
                    bus,
                )

        task = asyncio.create_task(turn())
        await asyncio.wait_for(tools.started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        history = await memory.get_history("s1")
        memory.close()
        return history, tools.order

    history, order = asyncio.run(scenario())
    assert history == []
    assert any(item.startswith("cancel:") for item in order)
    logged = "\n".join(record.message for record in caplog.records)
    assert "cancelled=true" in logged


def test_bad_messages_raise_before_any_model_call():
    async def scenario():
        upstream = ScriptUpstream([LLMResponse("不会被调用")])
        orchestrator = AgentOrchestrator(
            upstream,
            SQLiteMemoryStore(":memory:"),
            ScriptRetriever(),
            ScriptTools(),
            _settings(),
        )
        with pytest.raises(BadRequest):
            await orchestrator.run_turn("s1", [], "voice")
        return upstream.calls

    calls = asyncio.run(scenario())
    assert calls == []
