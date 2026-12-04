"""One-turn agent loop: memory, fast RAG, tools, and a single SSE stream."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from llm_agent.config import Settings
from llm_agent.contracts import LLMResponse, OutputMode, RetrievedChunk, ToolCall, ToolResult, TurnMetrics
from llm_agent.messages import BadRequest, flatten_content, prepare_messages
from llm_agent.upstream import READY, STREAM_OPEN

logger = logging.getLogger("llm_agent.orchestrator")

_RAG_PREAMBLE = (
    "参考资料：仅在参考资料与用户问题直接相关时使用，口语化自然转述，不要念出文件名或编号。"
)


class _LiveBus:
    """Forward visible text and collapse stream-open markers into one READY."""

    def __init__(self, outer: Any, started: float) -> None:
        self.outer = outer
        self.started = started
        self.ready = False
        self.saw_text = False
        self.ttft_ms = 0.0

    def ensure_ready(self) -> None:
        if not self.ready:
            self.ready = True
            self.outer.put(READY)

    def put(self, item: object) -> None:
        if item is READY or item is STREAM_OPEN:
            self.ensure_ready()
            return
        if item is None:
            return
        if isinstance(item, str):
            if not item:
                return
            if not self.saw_text:
                self.saw_text = True
                self.ttft_ms = (time.perf_counter() - self.started) * 1000
            self.ensure_ready()
            self.outer.put(item)
            return
        self.outer.put(item)


class AgentOrchestrator:
    """Run one user turn through memory, retrieval, the model, and tools."""

    def __init__(self, upstream: Any, memory: Any, retriever: Any, tools: Any, settings: Settings) -> None:
        self.upstream = upstream
        self.memory = memory
        self.retriever = retriever
        self.tools = tools
        self.settings = settings

    async def run_turn(
        self,
        session_id: str | None,
        incoming_messages: Any,
        output_mode: OutputMode = "voice",
        bus: Any = None,
        *,
        enable_rag: bool | None = None,
        enable_tools: bool | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        rag_on = self.settings.rag_enabled if enable_rag is None else enable_rag
        tools_on = self.settings.tools_enabled if enable_tools is None else enable_tools
        started = time.perf_counter()
        live: _LiveBus | None = None
        inflight: list[asyncio.Task] = []
        rag_ms = 0.0
        rag_hits = 0
        tool_ms = 0.0
        tools_used: list[str] = []
        cancelled = False
        error: str | None = None
        try:
            messages, user_query = await self._build_messages(session_id, incoming_messages)
            prepare_messages(
                messages,
                single_system=self.settings.single_system,
                output_mode=output_mode,
            )
            rag_context, rag_ms, rag_hits = await self._retrieve(user_query, rag_on)
            if bus is not None:
                live = _LiveBus(bus, started)
            schemas = _schemas(self.tools, tools_on)
            response = LLMResponse("")
            model_parts: list[str] = []
            max_rounds = self.settings.max_tool_rounds
            for round_index in range(max_rounds + 1):
                allow_tools = schemas is not None and round_index < max_rounds
                response = await self.upstream.generate(
                    messages,
                    bus=live,
                    max_tokens=max_tokens,
                    tools=schemas if allow_tools else None,
                    output_mode=output_mode,
                    emit_lifecycle=False,
                    rag_context=rag_context,
                )
                if response.content:
                    model_parts.append(response.content)
                if not response.tool_calls or not allow_tools:
                    break
                calls = _with_ids(response.tool_calls, round_index)
                if live is not None and output_mode == "voice" and not live.saw_text:
                    filler = _fillers(self.tools, calls)
                    if filler:
                        live.put(filler)
                tool_started = time.perf_counter()
                results = await self._execute_tools(calls, inflight)
                tool_ms += (time.perf_counter() - tool_started) * 1000
                tools_used.extend(call.name for call in calls)
                messages.append(_assistant_tool_message(response.content, calls))
                for result in results:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": result.tool_call_id,
                            "name": result.name,
                            "content": result.content,
                        }
                    )
            final_text = "".join(model_parts).strip()
            if session_id and final_text:
                await self.memory.append_turn(session_id, user_query, final_text)
            return LLMResponse(final_text, [], response.finish_reason or "stop")
        except asyncio.CancelledError:
            cancelled = True
            await _cancel_tasks(inflight)
            raise
        except Exception as exc:
            error = type(exc).__name__
            if bus is not None:
                bus.put(exc)
            raise
        finally:
            total_ms = (time.perf_counter() - started) * 1000
            _log_metrics(
                TurnMetrics(
                    session_id=session_id,
                    output_mode=output_mode,
                    rag_ms=rag_ms,
                    rag_hits=rag_hits,
                    ttft_ms=live.ttft_ms if live is not None and live.saw_text else 0.0,
                    tool_ms=tool_ms,
                    tools_used=list(tools_used),
                    total_ms=total_ms,
                    cancelled=cancelled,
                    error=error,
                )
            )
            if live is not None and live.ready and bus is not None:
                bus.put(None)

    async def _build_messages(self, session_id: str | None, incoming: Any) -> tuple[list, str]:
        if session_id:
            if not isinstance(incoming, list) or not incoming:
                raise BadRequest("messages is required")
            user_query = _last_user_text(incoming)
            if not user_query.strip():
                raise BadRequest("user message is required")
            history = await self.memory.get_history(session_id)
            return [*history, {"role": "user", "content": user_query}], user_query
        user_query = _last_user_text(incoming if isinstance(incoming, list) else [])
        messages = list(incoming) if isinstance(incoming, list) else incoming
        return messages, user_query

    async def _retrieve(self, query: str, enabled: bool) -> tuple[str | None, float, int]:
        if not enabled or self.retriever is None or not query.strip():
            return None, 0.0, 0
        timeout_s = self.settings.rag_timeout_ms / 1000
        started = time.perf_counter()
        try:
            chunks = await asyncio.wait_for(
                self.retriever.search(
                    query,
                    top_k=self.settings.rag_top_k,
                    timeout_s=timeout_s,
                ),
                timeout=timeout_s if timeout_s > 0 else 0.001,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("knowledge search failed")
            chunks = []
        elapsed = (time.perf_counter() - started) * 1000
        if not isinstance(chunks, list) or not chunks:
            return None, elapsed, 0
        text = format_rag_context(chunks)
        return (text or None), elapsed, len(chunks)

    async def _execute_tools(self, calls: list[ToolCall], inflight: list[asyncio.Task]) -> list[ToolResult]:
        tasks = [
            asyncio.create_task(self.tools.execute(call, timeout_s=self.settings.tool_timeout_s))
            for call in calls
        ]
        inflight.extend(tasks)
        try:
            results = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if task.done() and task in inflight:
                    inflight.remove(task)
        return list(results)


def format_rag_context(chunks: list[RetrievedChunk]) -> str:
    """Pack retrieved text into the system instruction without citing sources."""
    lines = [_RAG_PREAMBLE]
    for chunk in chunks:
        text = chunk.content.strip()
        if text:
            lines.append(text)
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def _schemas(tools: Any, enabled: bool) -> list[dict] | None:
    if not enabled or tools is None:
        return None
    schemas = tools.list_openai_schemas()
    if not schemas:
        return None
    return schemas


def _with_ids(calls: list[ToolCall], round_index: int) -> list[ToolCall]:
    normalized: list[ToolCall] = []
    for index, call in enumerate(calls):
        if call.id:
            normalized.append(call)
            continue
        normalized.append(ToolCall(f"call_{round_index}_{index}", call.name, call.arguments))
    return normalized


def _fillers(tools: Any, calls: list[ToolCall]) -> str:
    if tools is None:
        return ""
    parts: list[str] = []
    for call in calls:
        filler = tools.get_filler(call.name)
        if isinstance(filler, str) and filler and filler not in parts:
            parts.append(filler)
    return "".join(parts)


def _assistant_tool_message(content: str, calls: list[ToolCall]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in calls
        ],
    }


def _last_user_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            return flatten_content(message.get("content"))
    return ""


def _log_metrics(metrics: TurnMetrics) -> None:
    logger.info(
        "TurnMetrics session_id=%s output_mode=%s rag_ms=%.1f ttft_ms=%.1f tool_ms=%.1f "
        "total_ms=%.1f rag_hits=%d tools_used=%s cancelled=%s error=%s",
        metrics.session_id,
        metrics.output_mode,
        metrics.rag_ms,
        metrics.ttft_ms,
        metrics.tool_ms,
        metrics.total_ms,
        metrics.rag_hits,
        ",".join(metrics.tools_used),
        str(metrics.cancelled).lower(),
        metrics.error or "",
    )


async def _cancel_tasks(tasks: list[asyncio.Task]) -> None:
    pending = [task for task in tasks if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
