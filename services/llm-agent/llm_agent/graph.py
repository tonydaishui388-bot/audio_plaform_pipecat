"""Compatibility shim for a single model turn.

New conversations go through AgentOrchestrator. This graph remains so an
older call site can still request one completion. It emits READY and the
terminal None because it does not run a tool loop.
"""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from llm_agent.upstream import Upstream


class ChatState(TypedDict, total=False):
    messages: list
    reply: str


def build_graph(upstream: Upstream) -> Any:
    async def chat(state: ChatState, config: RunnableConfig) -> dict[str, str]:
        bus = None
        if isinstance(config, dict):
            configurable = config.get("configurable")
            if isinstance(configurable, dict):
                bus = configurable.get("bus")
        try:
            response = await upstream.generate(
                state.get("messages") or [],
                bus,
                emit_lifecycle=bus is not None,
            )
        except Exception as exc:
            if bus is not None:
                bus.put(exc)
            raise
        return {"reply": response.content}

    builder = StateGraph(ChatState)
    builder.add_node("chat", chat)
    builder.add_edge(START, "chat")
    builder.add_edge("chat", END)
    return builder.compile()
