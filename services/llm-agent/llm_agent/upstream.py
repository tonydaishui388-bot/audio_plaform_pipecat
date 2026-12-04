"""Call one upstream chat model with thinking disabled."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI

from llm_agent.config import Settings, describe_thinking
from llm_agent.contracts import LLMResponse, OutputMode, ToolCall
from llm_agent.filter import ThinkFilter, response_has_thinking, visible_text
from llm_agent.messages import flatten_content, prepare_messages

logger = logging.getLogger("llm_agent.upstream")

_UNKNOWN_HINTS = (
    "unknown",
    "unexpected",
    "unrecognized",
    "additional properties",
    "extra inputs are not permitted",
    "not allowed",
    "not supported",
    "does not support",
    "unsupported",
    "not support",
    "invalid parameter",
    "invalid field",
)

T = TypeVar("T")


class UpstreamError(Exception):
    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class ThinkingRejected(Exception):
    pass


class _ToolsUnsupported(Exception):
    """The upstream 400 named the tools field; retry once without it."""


class Upstream:
    def __init__(self, settings: Settings, model: str) -> None:
        self.settings = settings
        self.model = model
        self.last_clean = False
        self.active_body: dict = dict(settings.thinking_bodies[0])
        self.client = AsyncOpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            max_retries=0,
            timeout=60.0,
        )

    async def aclose(self) -> None:
        await self.client.close()

    async def generate(
        self,
        messages: Any,
        bus: Any = None,
        max_tokens: int | None = None,
        tools: list[dict] | None = None,
        output_mode: OutputMode = "voice",
        emit_lifecycle: bool = False,
        rag_context: str | None = None,
    ) -> LLMResponse:
        prepared = prepare_messages(
            messages,
            single_system=self.settings.single_system,
            output_mode=output_mode,
            rag_context=rag_context,
        )
        if bus is None:
            return await self._complete(prepared, max_tokens, tools)
        return await self._stream(
            prepared,
            bus,
            max_tokens,
            tools,
            emit_lifecycle=emit_lifecycle,
        )

    async def list_model_ids(self, timeout: float = 8.0) -> list[str] | None:
        """Return model ids, or None when the models endpoint cannot be read."""
        status, payload = await self._get_models(timeout)
        if status != 200 or not isinstance(payload, dict):
            return None
        data = payload.get("data")
        if not isinstance(data, list):
            return None
        ids: list[str] = []
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
                ids.append(item["id"])
        return ids

    async def models_status(self, timeout: float = 5.0) -> tuple[int, str]:
        status, _payload = await self._get_models(timeout)
        if status == 200:
            return status, ""
        if status in (401, 403):
            return status, "upstream auth failed"
        if status == 0:
            return status, "upstream unreachable"
        return status, "upstream error"

    async def _get_models(self, timeout: float) -> tuple[int, object]:
        url = self.settings.base_url.rstrip("/") + "/models"
        headers = {"Authorization": f"Bearer {self.settings.api_key}"}
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=min(3.0, timeout)),
                follow_redirects=False,
            ) as http:
                response = await http.get(url, headers=headers)
        except httpx.HTTPError:
            logger.warning("upstream models connection failed")
            return 0, None
        if response.status_code != 200:
            logger.warning("upstream models status %s", response.status_code)
            return response.status_code, None
        try:
            return response.status_code, response.json()
        except json.JSONDecodeError:
            return response.status_code, None

    async def _complete(
        self,
        prepared: list[dict[str, Any]],
        max_tokens: int | None,
        tools: list[dict] | None,
    ) -> LLMResponse:
        raw = await self._open_json(prepared, max_tokens, tools)
        try:
            try:
                payload = json.loads(raw.text)
            except json.JSONDecodeError as exc:
                raise UpstreamError("upstream error") from exc
        finally:
            response = getattr(raw, "http_response", None)
            if response is not None and not response.is_closed:
                await response.aclose()
        if not isinstance(payload, dict):
            raise UpstreamError("upstream error")
        self.last_clean = not response_has_thinking(payload)
        tool_calls = _message_tool_calls(payload)
        finish = _finish_reason(payload) or ("tool_calls" if tool_calls else "stop")
        return LLMResponse(visible_text(_message_content(payload)), tool_calls, finish)

    async def _stream(
        self,
        prepared: list[dict[str, Any]],
        bus: Any,
        max_tokens: int | None,
        tools: list[dict] | None,
        *,
        emit_lifecycle: bool,
    ) -> LLMResponse:
        manager, response = await self._open_stream(prepared, max_tokens, tools)
        cleaner = ThinkFilter()
        parts: list[str] = []
        partial: dict[int, dict[str, str]] = {}
        finish = "stop"
        dirty = False
        try:
            # The orchestrator owns READY and the terminal None so a tool
            # round can keep streaming into the same SSE response.
            bus.put(READY if emit_lifecycle else STREAM_OPEN)
            async for line in response.iter_lines():
                data = _sse_data(line)
                if data is None:
                    continue
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if response_has_thinking(obj):
                    dirty = True
                _merge_tool_deltas(obj, partial)
                reason = _finish_reason(obj)
                if reason:
                    finish = reason
                piece = cleaner.feed(_delta_content(obj))
                if piece:
                    parts.append(piece)
                    bus.put(piece)
            tail = cleaner.finish()
            if tail:
                parts.append(tail)
                bus.put(tail)
            self.last_clean = not dirty
            if emit_lifecycle:
                bus.put(None)
            tool_calls = _finalize_tool_calls(partial)
            if tool_calls and finish == "stop":
                finish = "tool_calls"
            return LLMResponse("".join(parts), tool_calls, finish)
        finally:
            await manager.__aexit__(None, None, None)

    async def _open_json(
        self,
        prepared: list[dict[str, Any]],
        max_tokens: int | None,
        tools: list[dict] | None,
    ) -> Any:
        async def opener(active_tools: list[dict] | None) -> Any:
            return await self._open_json_bodies(prepared, max_tokens, active_tools)

        return await self._with_tool_fallback(opener, tools)

    async def _open_stream(
        self,
        prepared: list[dict[str, Any]],
        max_tokens: int | None,
        tools: list[dict] | None,
    ) -> tuple[Any, Any]:
        async def opener(active_tools: list[dict] | None) -> tuple[Any, Any]:
            return await self._open_stream_bodies(prepared, max_tokens, active_tools)

        return await self._with_tool_fallback(opener, tools)

    async def _with_tool_fallback(
        self,
        opener: Callable[[list[dict] | None], Awaitable[T]],
        tools: list[dict] | None,
    ) -> T:
        try:
            return await opener(tools)
        except _ToolsUnsupported:
            logger.warning("upstream rejected tools parameter, retrying without tools")
            return await opener(None)
        except ThinkingRejected:
            # A generic 400 ("unsupported" / "unknown") can be the tools field
            # rather than enable_thinking. One retry without tools keeps chat alive.
            if not tools:
                raise
            logger.warning("upstream rejected tools parameter, retrying without tools")
            return await opener(None)

    async def _open_json_bodies(
        self,
        prepared: list[dict[str, Any]],
        max_tokens: int | None,
        tools: list[dict] | None,
    ) -> Any:
        for index, extra in enumerate(self.settings.thinking_bodies):
            try:
                raw = await self.client.chat.completions.with_raw_response.create(
                    **self._kwargs(prepared, extra, stream=False, max_tokens=max_tokens, tools=tools)
                )
            except APIStatusError as exc:
                if tools and _tools_parameter_rejected(exc.status_code, _status_text(exc)):
                    raise _ToolsUnsupported() from exc
                self._raise_status(exc, index)
                continue
            except (APIConnectionError, APITimeoutError) as exc:
                logger.warning("upstream connection failed: %s", type(exc).__name__)
                raise UpstreamError("upstream unreachable") from exc
            self.active_body = dict(extra)
            return raw
        raise ThinkingRejected()

    async def _open_stream_bodies(
        self,
        prepared: list[dict[str, Any]],
        max_tokens: int | None,
        tools: list[dict] | None,
    ) -> tuple[Any, Any]:
        for index, extra in enumerate(self.settings.thinking_bodies):
            manager = self.client.chat.completions.with_streaming_response.create(
                **self._kwargs(prepared, extra, stream=True, max_tokens=max_tokens, tools=tools)
            )
            try:
                response = await manager.__aenter__()
            except APIStatusError as exc:
                if tools and _tools_parameter_rejected(exc.status_code, _status_text(exc)):
                    raise _ToolsUnsupported() from exc
                self._raise_status(exc, index)
                continue
            except (APIConnectionError, APITimeoutError) as exc:
                logger.warning("upstream connection failed: %s", type(exc).__name__)
                raise UpstreamError("upstream unreachable") from exc
            self.active_body = dict(extra)
            return manager, response
        raise ThinkingRejected()

    def _raise_status(self, exc: APIStatusError, index: int) -> None:
        logger.warning("upstream status %s", exc.status_code)
        unknown = _unknown_field(exc.status_code, _status_text(exc))
        if unknown and index < len(self.settings.thinking_bodies) - 1:
            logger.info("thinking body rejected, trying next")
            return
        if unknown:
            raise ThinkingRejected() from exc
        if exc.status_code in (401, 403):
            raise UpstreamError("upstream auth failed") from exc
        raise UpstreamError("upstream error") from exc

    def _kwargs(
        self,
        prepared: list[dict[str, Any]],
        extra: dict,
        *,
        stream: bool,
        max_tokens: int | None,
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": prepared,
            "extra_body": extra,
            "stream": stream,
            "timeout": 60.0,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        return kwargs

    def thinking_label(self) -> str:
        return describe_thinking(self.active_body)


READY = object()
# Internal: the HTTP stream is open. The orchestrator turns the first one into READY.
STREAM_OPEN = object()


def _message_content(payload: dict) -> str:
    choice = _choice(payload)
    if choice is None:
        return ""
    message = choice.get("message")
    if not isinstance(message, dict):
        return ""
    return flatten_content(message.get("content"))


def _message_tool_calls(payload: object) -> list[ToolCall]:
    choice = _choice(payload)
    if choice is None:
        return []
    message = choice.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("tool_calls"), list):
        return []
    calls: list[ToolCall] = []
    for item in message["tool_calls"]:
        if isinstance(item, dict):
            calls.append(_tool_call_from_item(item))
    return calls


def _tool_call_from_item(item: dict) -> ToolCall:
    function = item.get("function")
    if not isinstance(function, dict):
        function = {}
    call_id = item.get("id")
    name = function.get("name")
    return ToolCall(
        id=call_id if isinstance(call_id, str) else "",
        name=name if isinstance(name, str) else "",
        arguments=_coerce_arguments(function.get("arguments")),
    )


def _coerce_arguments(value: object) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except TypeError:
        return ""


def _merge_tool_deltas(payload: object, calls: dict[int, dict[str, str]]) -> None:
    raw = _delta(payload).get("tool_calls")
    if not isinstance(raw, list):
        return
    for item in raw:
        if not isinstance(item, dict):
            continue
        index = item.get("index", 0)
        if not isinstance(index, int):
            continue
        slot = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
        call_id = item.get("id")
        if isinstance(call_id, str):
            slot["id"] += call_id
        function = item.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if isinstance(name, str):
            slot["name"] += name
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            slot["arguments"] += arguments


def _finalize_tool_calls(calls: dict[int, dict[str, str]]) -> list[ToolCall]:
    result: list[ToolCall] = []
    for index in sorted(calls):
        slot = calls[index]
        if not slot["id"] and not slot["name"] and not slot["arguments"]:
            continue
        result.append(ToolCall(slot["id"], slot["name"], slot["arguments"]))
    return result


def _choice(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    return choices[0]


def _finish_reason(payload: object) -> str | None:
    choice = _choice(payload)
    if choice is None:
        return None
    reason = choice.get("finish_reason")
    if isinstance(reason, str) and reason:
        return reason
    return None


def _delta(payload: object) -> dict:
    choice = _choice(payload)
    if choice is None:
        return {}
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        return {}
    return delta


def _delta_content(payload: object) -> str:
    return flatten_content(_delta(payload).get("content"))


def _sse_data(line: str) -> str | None:
    text = line.strip()
    if not text.startswith("data:"):
        return None
    return text[5:].strip()


def _status_text(exc: APIStatusError) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, str):
        rendered = body
    elif body is None:
        rendered = ""
    else:
        try:
            rendered = json.dumps(body, ensure_ascii=False)
        except TypeError:
            rendered = ""
    message = getattr(exc, "message", "")
    if not isinstance(message, str):
        message = ""
    return rendered + "\n" + message


def _unknown_field(status: int, text: str) -> bool:
    if status != 400:
        return False
    lowered = text.lower()
    return any(hint in lowered for hint in _UNKNOWN_HINTS)


def _tools_parameter_rejected(status: int, text: str) -> bool:
    if status != 400 or "tool" not in text.lower():
        return False
    return _unknown_field(status, text)
