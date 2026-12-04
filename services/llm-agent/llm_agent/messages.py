"""Normalize chat messages before they are sent upstream."""

from __future__ import annotations

from typing import Any

from llm_agent.config import TEXT_SYSTEM_PROMPT, VOICE_SYSTEM_PROMPT
from llm_agent.contracts import OutputMode

ALLOWED_ROLES = {"system", "user", "assistant", "developer", "tool"}


class BadRequest(Exception):
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


def flatten_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def prepare_messages(
    messages: Any,
    *,
    single_system: bool,
    output_mode: OutputMode = "voice",
    rag_context: str | None = None,
) -> list[dict[str, Any]]:
    """Accept system, user, assistant, developer, and tool.

    ``developer`` is sent upstream as ``system``. Voice mode appends the spoken
    no-thinking prompt; text mode appends a prompt that may use Markdown.
    Optional RAG text is merged into that same instruction. Local Qwen only
    allows one system message, at index 0, so those texts are joined into it
    with the instruction last.

    Assistant ``tool_calls`` and tool ``tool_call_id`` / ``name`` are kept.
    """
    if not isinstance(messages, list) or not messages:
        raise BadRequest("messages is required")

    instruction = _instruction(output_mode, rag_context)
    system_texts: list[str] = []
    dialogue: list[dict[str, Any]] = []
    has_systemish = False
    for raw in messages:
        if not isinstance(raw, dict):
            raise BadRequest("message must be an object")
        role = raw.get("role")
        if role not in ALLOWED_ROLES:
            raise BadRequest("unsupported role")
        if role in ("system", "developer"):
            has_systemish = True
            content = flatten_content(raw.get("content"))
            system_texts.append(content)
            dialogue.append({"role": "system", "content": content})
            continue
        dialogue.append(_dialogue_item(raw, role))

    if single_system:
        pieces = [text for text in system_texts if text.strip()]
        pieces.append(instruction)
        others = [item for item in dialogue if item["role"] != "system"]
        return [{"role": "system", "content": "\n\n".join(pieces)}, *others]

    ban = {"role": "system", "content": instruction}
    if not has_systemish:
        return [ban, *dialogue]
    return [*dialogue, ban]


def _instruction(output_mode: OutputMode, rag_context: str | None) -> str:
    base = TEXT_SYSTEM_PROMPT if output_mode == "text" else VOICE_SYSTEM_PROMPT
    extra = rag_context.strip() if isinstance(rag_context, str) else ""
    if not extra:
        return base
    return f"{base}\n\n{extra}"


def _dialogue_item(raw: dict[str, Any], role: str) -> dict[str, Any]:
    tool_calls = raw.get("tool_calls")
    has_tool_calls = role == "assistant" and isinstance(tool_calls, list) and bool(tool_calls)
    if has_tool_calls and raw.get("content") is None:
        content: Any = None
    else:
        content = flatten_content(raw.get("content"))
    item: dict[str, Any] = {"role": role, "content": content}
    if has_tool_calls:
        item["tool_calls"] = tool_calls
    if role == "tool" and isinstance(raw.get("tool_call_id"), str):
        item["tool_call_id"] = raw["tool_call_id"]
    if isinstance(raw.get("name"), str):
        item["name"] = raw["name"]
    return item
