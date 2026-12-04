"""Upstream tool-call assembly, thinking fallback, and tools degradation."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from openai import APIStatusError

from llm_agent.config import TEXT_SYSTEM_PROMPT, Settings
from llm_agent.contracts import LLMResponse
from llm_agent.upstream import READY, STREAM_OPEN, Upstream


class ListBus:
    def __init__(self) -> None:
        self.items: list[object] = []

    def put(self, item: object) -> None:
        self.items.append(item)


class RawResponse:
    def __init__(self, payload: dict) -> None:
        self.text = json.dumps(payload, ensure_ascii=False)
        self.http_response = None


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "backend": "local",
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "local",
        "model": "test-model",
        "single_system": True,
        "thinking_bodies": ({"enable_thinking": False},),
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _status_error(message: str, status: int = 400) -> APIStatusError:
    request = httpx.Request("POST", "http://example.test/v1/chat/completions")
    response = httpx.Response(status, request=request, text=message)
    return APIStatusError(message, response=response, body=message)


class _RawAPI:
    def __init__(self, script: list[object]) -> None:
        self.script = script
        self.calls: list[dict] = []

    async def create(self, **kwargs: object) -> RawResponse:
        self.calls.append(kwargs)
        outcome = self.script.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, dict)
        return RawResponse(outcome)


class _StreamManager:
    def __init__(self, outcome: object) -> None:
        self.outcome = outcome

    async def __aenter__(self) -> object:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    async def __aexit__(self, *_args: object) -> bool:
        return False


class _LineResponse:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def iter_lines(self):
        for line in self._lines:
            yield line


class _StreamAPI:
    def __init__(self, script: list[object]) -> None:
        self.script = script
        self.calls: list[dict] = []

    def create(self, **kwargs: object) -> _StreamManager:
        self.calls.append(kwargs)
        return _StreamManager(self.script.pop(0))


class _Client:
    def __init__(self, raw: _RawAPI | None = None, stream: _StreamAPI | None = None) -> None:
        self.chat = self
        self.completions = self
        self.with_raw_response = raw
        self.with_streaming_response = stream

    async def close(self) -> None:
        return None


def _install(upstream: Upstream, client: _Client) -> None:
    real = upstream.client
    upstream.client = client  # type: ignore[assignment]
    upstream._real_client = real  # type: ignore[attr-defined]


async def _close(upstream: Upstream) -> None:
    real = getattr(upstream, "_real_client", None)
    if real is not None:
        await real.close()


def _run(coro):
    import asyncio

    return asyncio.run(coro)


WEATHER_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询天气",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        },
    }
]


def test_complete_returns_visible_text_and_tool_calls():
    async def scenario():
        upstream = Upstream(_settings(), "test-model")
        raw = _RawAPI(
            [
                {
                    "choices": [
                        {
                            "message": {
                                "content": "<think>隐藏</think>好",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "get_current_time",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                }
            ]
        )
        _install(upstream, _Client(raw=raw))
        try:
            result = await upstream.generate(
                [{"role": "user", "content": "现在几点"}],
                tools=WEATHER_TOOLS,
                output_mode="text",
                rag_context="时钟以北京时间为准",
            )
        finally:
            await _close(upstream)
        return result, raw.calls

    result, calls = _run(scenario())

    assert isinstance(result, LLMResponse)
    assert result.content == "好"
    assert result.finish_reason == "tool_calls"
    assert result.tool_calls[0].id == "call_1"
    assert result.tool_calls[0].name == "get_current_time"
    assert result.tool_calls[0].arguments == "{}"
    sent = calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert TEXT_SYSTEM_PROMPT in sent[0]["content"]
    assert "时钟以北京时间为准" in sent[0]["content"]
    assert calls[0]["tools"] == WEATHER_TOOLS
    assert calls[0]["tool_choice"] == "auto"
    assert calls[0]["extra_body"] == {"enable_thinking": False}


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False)


def test_stream_assembles_tool_deltas_and_hides_think_text_without_closing_the_bus():
    lines = [
        _sse(
            {
                "choices": [
                    {
                        "delta": {"content": "<think>隐藏</think>北京"},
                        "finish_reason": None,
                    }
                ]
            }
        ),
        _sse(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_a",
                                    "type": "function",
                                    "function": {"name": "get_", "arguments": ""},
                                },
                                {
                                    "index": 1,
                                    "id": "call_b",
                                    "type": "function",
                                    "function": {"name": "get_weather", "arguments": '{"ci'},
                                },
                            ]
                        }
                    }
                ]
            }
        ),
        _sse(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"name": "time", "arguments": "{}"}},
                                {"index": 1, "function": {"arguments": 'ty":"深圳"}'}},
                            ]
                        }
                    }
                ]
            }
        ),
        _sse({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
        "data: [DONE]",
    ]

    async def scenario():
        upstream = Upstream(_settings(), "test-model")
        stream = _StreamAPI([_LineResponse(lines)])
        _install(upstream, _Client(stream=stream))
        bus = ListBus()
        try:
            result = await upstream.generate(
                [{"role": "user", "content": "深圳天气"}],
                bus=bus,
                tools=WEATHER_TOOLS,
                emit_lifecycle=False,
            )
        finally:
            await _close(upstream)
        return result, bus

    result, bus = _run(scenario())

    assert result.content == "北京"
    assert result.finish_reason == "tool_calls"
    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_a", "get_time", "{}"),
        ("call_b", "get_weather", '{"city":"深圳"}'),
    ]
    assert [item for item in bus.items if isinstance(item, str)] == ["北京"]
    assert STREAM_OPEN in bus.items
    assert READY not in bus.items
    assert None not in bus.items
    assert "<think>" not in result.content


def test_emit_lifecycle_still_sends_ready_and_the_end_sentinel():
    lines = [
        'data: {"choices":[{"delta":{"content":"好"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]

    async def scenario():
        upstream = Upstream(_settings(), "test-model")
        _install(upstream, _Client(stream=_StreamAPI([_LineResponse(lines)])))
        bus = ListBus()
        try:
            await upstream.generate(
                [{"role": "user", "content": "在吗"}],
                bus=bus,
                emit_lifecycle=True,
            )
        finally:
            await _close(upstream)
        return bus.items

    items = _run(scenario())
    assert items[0] is READY
    assert items[-1] is None
    assert "好" in items


def test_unknown_tools_parameter_retries_once_without_tools(caplog: pytest.LogCaptureFixture):
    async def scenario():
        upstream = Upstream(_settings(), "test-model")
        raw = _RawAPI(
            [
                _status_error('{"error":"unknown parameter tools is unsupported"}'),
                {
                    "choices": [
                        {"message": {"content": "好"}, "finish_reason": "stop"}
                    ]
                },
            ]
        )
        _install(upstream, _Client(raw=raw))
        try:
            with caplog.at_level(logging.WARNING, logger="llm_agent.upstream"):
                result = await upstream.generate(
                    [{"role": "user", "content": "在吗"}],
                    tools=WEATHER_TOOLS,
                )
        finally:
            await _close(upstream)
        return result, raw.calls

    result, calls = _run(scenario())

    assert result.content == "好"
    assert len(calls) == 2
    assert calls[0]["tools"] == WEATHER_TOOLS
    assert "tools" not in calls[1]
    assert "tool_choice" not in calls[1]
    assert any("retrying without tools" in record.message for record in caplog.records)


def test_generic_unsupported_retries_once_without_tools(caplog: pytest.LogCaptureFixture):
    async def scenario():
        upstream = Upstream(_settings(), "test-model")
        raw = _RawAPI(
            [
                _status_error("unsupported"),
                {"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}]},
            ]
        )
        _install(upstream, _Client(raw=raw))
        try:
            with caplog.at_level(logging.WARNING, logger="llm_agent.upstream"):
                result = await upstream.generate(
                    [{"role": "user", "content": "在吗"}],
                    tools=WEATHER_TOOLS,
                )
        finally:
            await _close(upstream)
        return result, raw.calls

    result, calls = _run(scenario())

    assert result.content == "好"
    assert len(calls) == 2
    assert "tools" not in calls[1]
    assert any("retrying without tools" in record.message for record in caplog.records)


def test_thinking_field_fallback_keeps_tools():
    async def scenario():
        upstream = Upstream(
            _settings(
                thinking_bodies=(
                    {"enable_thinking": False, "chat_template_kwargs": {"enable_thinking": False}},
                    {"enable_thinking": False},
                )
            ),
            "test-model",
        )
        raw = _RawAPI(
            [
                _status_error("unknown field chat_template_kwargs enable_thinking"),
                {"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}]},
            ]
        )
        _install(upstream, _Client(raw=raw))
        try:
            result = await upstream.generate(
                [{"role": "user", "content": "在吗"}],
                tools=WEATHER_TOOLS,
            )
        finally:
            await _close(upstream)
        return result, raw.calls

    result, calls = _run(scenario())

    assert result.content == "好"
    assert len(calls) == 2
    assert calls[0]["tools"] == WEATHER_TOOLS
    assert calls[1]["tools"] == WEATHER_TOOLS
    assert calls[1]["extra_body"] == {"enable_thinking": False}


def test_stream_retries_once_when_tools_are_rejected():
    lines = [
        'data: {"choices":[{"delta":{"content":"好"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]

    async def scenario():
        upstream = Upstream(_settings(), "test-model")
        stream = _StreamAPI(
            [
                _status_error("tools are not supported by this model"),
                _LineResponse(lines),
            ]
        )
        _install(upstream, _Client(stream=stream))
        bus = ListBus()
        try:
            result = await upstream.generate(
                [{"role": "user", "content": "在吗"}],
                bus=bus,
                tools=WEATHER_TOOLS,
                emit_lifecycle=False,
            )
        finally:
            await _close(upstream)
        return result, stream.calls, bus.items

    result, calls, items = _run(scenario())

    assert result.content == "好"
    assert len(calls) == 2
    assert calls[0]["tools"] == WEATHER_TOOLS
    assert "tools" not in calls[1]
    assert STREAM_OPEN in items
    assert READY not in items
    assert None not in items
