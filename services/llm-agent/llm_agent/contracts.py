"""Core data models and plugin protocols for the agent brain."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

OutputMode = Literal["voice", "text"]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # 原始 JSON 字符串


@dataclass
class ToolResult:
    tool_call_id: str
    name: str
    content: str
    ok: bool = True
    latency_ms: float = 0.0


@dataclass
class RetrievedChunk:
    chunk_id: str
    source: str  # 文件名，如 "company_faq.md"
    content: str
    score: float


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"


@dataclass
class TurnMetrics:
    session_id: str | None
    output_mode: OutputMode
    rag_ms: float = 0.0
    rag_hits: int = 0
    ttft_ms: float = 0.0  # 首字吐出耗时
    tool_ms: float = 0.0
    tools_used: list[str] = field(default_factory=list)
    total_ms: float = 0.0
    cancelled: bool = False
    error: str | None = None


class MemoryStore(Protocol):
    async def get_history(self, session_id: str, max_turns: int | None = None) -> list[dict[str, Any]]: ...
    async def append_turn(self, session_id: str, user_text: str, assistant_text: str) -> None: ...
    async def truncate_last_assistant(self, session_id: str, played_text: str) -> bool: ...
    async def clear(self, session_id: str) -> None: ...


class Retriever(Protocol):
    async def search(self, query: str, *, top_k: int = 3, timeout_s: float = 0.35) -> list[RetrievedChunk]: ...
    async def reload(self) -> int: ...


class SlowTaskExecutor(Protocol):
    """二期快慢脑预留接口：用于 >5s 异步后台长任务。"""

    async def submit(self, session_id: str, turn_id: str, task_name: str, payload: dict[str, Any]) -> str: ...
    async def cancel_session_tasks(self, session_id: str) -> int: ...
