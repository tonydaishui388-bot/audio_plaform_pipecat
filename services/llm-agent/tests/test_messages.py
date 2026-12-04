"""Message preparation: output mode, RAG merge, and tool-call passthrough."""

from __future__ import annotations

import pytest

from llm_agent.config import TEXT_SYSTEM_PROMPT, VOICE_SYSTEM_PROMPT
from llm_agent.messages import BadRequest, prepare_messages


def test_voice_is_the_default_and_merges_rag_into_the_only_system_message():
    prepared = prepare_messages(
        [
            {"role": "system", "content": "客户人设"},
            {"role": "user", "content": "营业到几点"},
        ],
        single_system=True,
        rag_context="营业时间是九点到六点",
    )

    assert prepared[0]["role"] == "system"
    assert prepared[0]["content"].startswith("客户人设")
    assert VOICE_SYSTEM_PROMPT in prepared[0]["content"]
    assert "营业时间是九点到六点" in prepared[0]["content"]
    assert "Markdown" not in prepared[0]["content"]
    assert [item["role"] for item in prepared] == ["system", "user"]
    assert sum(item["role"] == "system" for item in prepared) == 1


def test_text_mode_allows_markdown_and_appends_rag_when_multiple_systems_are_allowed():
    prepared = prepare_messages(
        [
            {"role": "developer", "content": "调试人设"},
            {"role": "user", "content": "列一下步骤"},
        ],
        single_system=False,
        output_mode="text",
        rag_context="  步骤写在手册第三节  ",
    )

    systems = [item for item in prepared if item["role"] == "system"]
    assert systems[0]["content"] == "调试人设"
    assert TEXT_SYSTEM_PROMPT in systems[-1]["content"]
    assert "步骤写在手册第三节" in systems[-1]["content"]
    assert "口语" not in systems[-1]["content"]
    assert prepared[-2]["role"] == "user"


def test_blank_rag_context_does_not_change_the_voice_prompt():
    prepared = prepare_messages(
        [{"role": "user", "content": "在吗"}],
        single_system=True,
        output_mode="voice",
        rag_context="  \n",
    )

    assert prepared[0]["content"] == VOICE_SYSTEM_PROMPT


def test_assistant_tool_calls_and_tool_results_survive_single_system_merge():
    tool_calls = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city":"北京"}'},
        }
    ]
    prepared = prepare_messages(
        [
            {"role": "system", "content": "人设"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": tool_calls,
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "name": "get_weather",
                "content": [{"type": "text", "text": "晴"}],
            },
            {"role": "user", "content": "再说一遍"},
        ],
        single_system=True,
        output_mode="voice",
    )

    assert [item["role"] for item in prepared] == ["system", "assistant", "tool", "user"]
    assistant = prepared[1]
    assert assistant["content"] is None
    assert assistant["tool_calls"] == tool_calls
    assert assistant["tool_calls"][0]["function"]["name"] == "get_weather"
    tool = prepared[2]
    assert tool["tool_call_id"] == "call_1"
    assert tool["name"] == "get_weather"
    assert tool["content"] == "晴"


def test_prepare_messages_still_rejects_empty_or_unknown_roles():
    with pytest.raises(BadRequest):
        prepare_messages([], single_system=True)
    with pytest.raises(BadRequest):
        prepare_messages([{"role": "narrator", "content": "旁白"}], single_system=False)
