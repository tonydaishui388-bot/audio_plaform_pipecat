"""Tool registry: schemas, execution, timeout, and cancellation."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from llm_agent.contracts import ToolCall
from llm_agent.tools import ToolRegistry, build_default_registry


def _run(coro):
    return asyncio.run(coro)


def test_list_openai_schemas_and_fillers():
    registry = build_default_registry()
    schemas = registry.list_openai_schemas()

    assert [item["function"]["name"] for item in schemas] == [
        "get_current_time",
        "get_weather",
    ]
    for item in schemas:
        assert item["type"] == "function"
        function = item["function"]
        assert function["description"]
        assert function["parameters"]["type"] == "object"
        assert "properties" in function["parameters"]

    weather = schemas[1]["function"]["parameters"]
    assert weather["required"] == ["city"]
    assert "city" in weather["properties"]

    assert registry.get_filler("get_weather") == "好的，我帮您查一下天气，稍等。"
    assert registry.get_filler("get_current_time") is None
    assert registry.get_filler("missing_tool") is None


def test_execute_get_current_time():
    registry = build_default_registry()
    result = _run(
        registry.execute(
            ToolCall(
                id="call-time",
                name="get_current_time",
                arguments='{"timezone": "Asia/Shanghai"}',
            )
        )
    )

    assert result.ok is True
    assert result.tool_call_id == "call-time"
    assert result.name == "get_current_time"
    assert "Asia/Shanghai" in result.content
    assert "星期" in result.content
    assert result.latency_ms >= 0


def test_execute_invalid_json_arguments():
    registry = build_default_registry()
    result = _run(
        registry.execute(
            ToolCall(id="call-bad", name="get_weather", arguments="{city: 北京}")
        )
    )

    assert result.ok is False
    assert result.tool_call_id == "call-bad"
    assert result.name == "get_weather"
    assert result.content.startswith("工具调用失败：")
    assert result.latency_ms >= 0


def test_execute_handler_exception_is_contained():
    registry = ToolRegistry()

    @registry.register(
        name="boom",
        description="总是失败",
        parameters={"type": "object", "properties": {}},
    )
    async def boom() -> str:
        raise RuntimeError("下游故障")

    result = _run(
        registry.execute(ToolCall(id="call-boom", name="boom", arguments="{}"))
    )

    assert result.ok is False
    assert "工具调用失败：" in result.content
    assert "下游故障" in result.content
    assert result.latency_ms >= 0


def test_execute_timeout_returns_failure():
    registry = ToolRegistry()

    @registry.register(
        name="slow_tool",
        description="睡很久",
        parameters={"type": "object", "properties": {}},
    )
    async def slow_tool() -> str:
        await asyncio.sleep(5)
        return "done"

    result = _run(
        registry.execute(
            ToolCall(id="call-slow", name="slow_tool", arguments="{}"),
            timeout_s=0.05,
        )
    )

    assert result.ok is False
    assert result.tool_call_id == "call-slow"
    assert "工具调用失败：" in result.content
    assert result.latency_ms >= 40


def test_execute_propagates_cancelled_error():
    registry = ToolRegistry()
    started = asyncio.Event()

    @registry.register(
        name="slow_tool",
        description="睡很久",
        parameters={"type": "object", "properties": {}},
    )
    async def slow_tool() -> str:
        started.set()
        await asyncio.sleep(30)
        return "done"

    async def scenario() -> None:
        task = asyncio.create_task(
            registry.execute(
                ToolCall(id="call-cancel", name="slow_tool", arguments="{}"),
                timeout_s=5.0,
            )
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _run(scenario())


def test_get_weather_falls_back_when_network_fails(monkeypatch):
    class OfflineClient:
        def __init__(self, *args, **kwargs):
            self.timeout = kwargs.get("timeout", args[0] if args else None)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr("llm_agent.tools.httpx.AsyncClient", OfflineClient)
    registry = build_default_registry()
    result = _run(
        registry.execute(
            ToolCall(
                id="call-weather",
                name="get_weather",
                arguments='{"city": "上海"}',
            )
        )
    )

    assert result.ok is True
    assert result.name == "get_weather"
    assert "上海" in result.content
    assert "本地演示数据" in result.content
