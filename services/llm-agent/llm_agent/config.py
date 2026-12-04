"""Runtime settings. Secrets stay in the environment."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


HOST = "127.0.0.1"
PORT = 8103
PUBLIC_MODEL_ID = "agent"

DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
LOCAL_BASE_URL = "http://192.168.0.131:8088/v1"

# DashScope compatible-mode: a top-level JSON field via the OpenAI SDK extra_body.
# Verified on qwen-flash: enable_thinking true returns reasoning_content; false does not.
DASHSCOPE_THINKING_BODY: dict = {"enable_thinking": False}

# Local Qwen3.8 accepts the first body and returns plain text.
# The later bodies are only used when the previous one is an HTTP 400 for an unknown field.
LOCAL_THINKING_BODIES: tuple[dict, ...] = (
    {"enable_thinking": False, "chat_template_kwargs": {"enable_thinking": False}},
    {"enable_thinking": False},
    {"chat_template_kwargs": {"enable_thinking": False}},
)

SYSTEM_PROMPT = (
    "你是语音对话助手。直接用口语回答用户的最后一句话。"
    "不要输出思考过程，不要输出 reasoning，不要使用 <think> 或 </think> 标签，不要列提纲。"
)

# Voice mode keeps the original spoken prompt. Text mode may use Markdown.
VOICE_SYSTEM_PROMPT = SYSTEM_PROMPT
TEXT_SYSTEM_PROMPT = (
    "你是文本对话助手。用准确、完整的文字回答用户的最后一句话。"
    "需要分点、步骤或示例时可以使用 Markdown。"
    "不要输出思考过程，不要输出 reasoning，不要使用 <think> 或 </think> 标签。"
)

_SERVICE_ROOT = Path(__file__).resolve().parent.parent
_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


def _resolve_service_path(value: str) -> str:
    """Resolve a service-relative path. SQLite's ``:memory:`` stays literal."""
    if value == ":memory:":
        return value
    path = Path(value)
    if path.is_absolute():
        return str(path)
    return str((_SERVICE_ROOT / path).resolve())


def _env_text(name: str) -> str | None:
    if name not in os.environ:
        return None
    text = os.environ[name].strip()
    if not text:
        return None
    return text


def _env_bool(name: str, default: bool) -> bool:
    text = _env_text(name)
    if text is None:
        return default
    lowered = text.lower()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    sys.stderr.write(f"{name} 必须是 true 或 false\n")
    raise SystemExit(1)


def _env_int(name: str, default: int, *, minimum: int) -> int:
    text = _env_text(name)
    if text is None:
        return default
    try:
        value = int(text)
    except ValueError:
        sys.stderr.write(f"{name} 必须是整数\n")
        raise SystemExit(1)
    if value < minimum:
        sys.stderr.write(f"{name} 不能小于 {minimum}\n")
        raise SystemExit(1)
    return value


def _env_float(name: str, default: float, *, minimum: float) -> float:
    text = _env_text(name)
    if text is None:
        return default
    try:
        value = float(text)
    except ValueError:
        sys.stderr.write(f"{name} 必须是数字\n")
        raise SystemExit(1)
    if value < minimum:
        sys.stderr.write(f"{name} 不能小于 {minimum}\n")
        raise SystemExit(1)
    return value


@dataclass(frozen=True)
class Settings:
    backend: str
    base_url: str
    api_key: str
    model: str | None
    single_system: bool
    thinking_bodies: tuple[dict, ...]
    memory_db: str = str((_SERVICE_ROOT / "data" / "memory.db").resolve())
    max_history_turns: int = 10
    max_history_chars: int = 6000
    rag_enabled: bool = True
    rag_knowledge_dir: str = str((_SERVICE_ROOT / "knowledge").resolve())
    rag_cache_file: str = str((_SERVICE_ROOT / "data" / "rag_cache.json").resolve())
    rag_top_k: int = 3
    rag_timeout_ms: int = 350
    rag_min_score: float = 0.15
    rag_embedding_model: str | None = None
    tools_enabled: bool = True
    tool_timeout_s: float = 5.0
    max_tool_rounds: int = 2


def load_settings() -> Settings:
    backend = os.environ.get("LLM_BACKEND", "").strip()
    if backend not in ("dashscope", "local"):
        sys.stderr.write("LLM_BACKEND 必须是 dashscope 或 local\n")
        raise SystemExit(1)

    model = os.environ.get("LLM_MODEL", "").strip() or None
    if backend == "dashscope":
        api_key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
        if not api_key:
            sys.stderr.write("DASHSCOPE_API_KEY 缺失\n")
            raise SystemExit(1)
        if model is None:
            sys.stderr.write("LLM_MODEL 缺失\n")
            raise SystemExit(1)
        base_url = DASHSCOPE_BASE_URL
        single_system = False
        thinking_bodies: tuple[dict, ...] = (DASHSCOPE_THINKING_BODY,)
    else:
        api_key = os.environ.get("LOCAL_LLM_API_KEY", "").strip() or "local"
        base_url = LOCAL_BASE_URL
        single_system = True
        thinking_bodies = LOCAL_THINKING_BODIES

    return Settings(
        backend=backend,
        base_url=base_url,
        api_key=api_key,
        model=model,
        single_system=single_system,
        thinking_bodies=thinking_bodies,
        memory_db=_resolve_service_path(_env_text("AGENT_MEMORY_DB") or "data/memory.db"),
        max_history_turns=_env_int("AGENT_MAX_HISTORY_TURNS", 10, minimum=0),
        max_history_chars=_env_int("AGENT_MAX_HISTORY_CHARS", 6000, minimum=0),
        rag_enabled=_env_bool("RAG_ENABLED", True),
        rag_knowledge_dir=_resolve_service_path(_env_text("RAG_KNOWLEDGE_DIR") or "knowledge"),
        rag_cache_file=_resolve_service_path(_env_text("RAG_CACHE_FILE") or "data/rag_cache.json"),
        rag_top_k=_env_int("RAG_TOP_K", 3, minimum=0),
        rag_timeout_ms=_env_int("RAG_TIMEOUT_MS", 350, minimum=0),
        rag_min_score=_env_float("RAG_MIN_SCORE", 0.15, minimum=0.0),
        rag_embedding_model=_env_text("RAG_EMBEDDING_MODEL"),
        tools_enabled=_env_bool("TOOLS_ENABLED", True),
        tool_timeout_s=_env_float("TOOL_TIMEOUT_S", 5.0, minimum=0.0),
        max_tool_rounds=_env_int("MAX_TOOL_ROUNDS", 2, minimum=0),
    )


def describe_thinking(body: dict) -> str:
    parts: list[str] = []
    if "enable_thinking" in body:
        parts.append(f"enable_thinking={str(bool(body['enable_thinking'])).lower()}")
    nested = body.get("chat_template_kwargs")
    if isinstance(nested, dict) and "enable_thinking" in nested:
        parts.append(
            "chat_template_kwargs.enable_thinking="
            f"{str(bool(nested['enable_thinking'])).lower()}"
        )
    return ", ".join(parts)
