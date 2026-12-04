"""Frame summaries, MRO taxonomy, and secret redaction.

Raw PCM bytes are never copied into the emitted document.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from typing import Any

SUMMARY_LIMIT = 120
FIELD_LIMIT = 512
_OMIT = object()

# Protocol taxonomy.yaml, applied in order: exact class, then MRO.
TAXONOMY_RULES: list[dict] = [
    {
        "match_exact": [
            "InterruptionFrame",
            "CancelFrame",
            "ErrorFrame",
            "StartFrame",
            "EndFrame",
            "StopFrame",
            "BotInterruptionFrame",
        ],
        "category": "control",
    },
    {
        "match_exact": ["MetricsFrame", "HeartbeatFrame", "BotSpeakingFrame", "UserSpeakingFrame"],
        "category": "metrics",
    },
    {
        "match_exact": [
            "VADUserStartedSpeakingFrame",
            "VADUserStoppedSpeakingFrame",
            "UserStartedSpeakingFrame",
            "UserStoppedSpeakingFrame",
            "UserIdleTimeoutUpdateFrame",
        ],
        "category": "vad_turn",
    },
    {
        "match_exact": ["InterimTranscriptionFrame", "TranscriptionFrame"],
        "category": "stt",
    },
    {
        "match_exact": [
            "TTSStartedFrame",
            "TTSStoppedFrame",
            "TTSTextFrame",
            "TTSAudioRawFrame",
            "OutputAudioRawFrame",
        ],
        "category": "tts",
    },
    {
        "match_exact": ["InputAudioRawFrame", "UserAudioRawFrame"],
        "category": "audio_in",
    },
    {
        "match_exact": [
            "LLMContextFrame",
            "LLMFullResponseStartFrame",
            "LLMFullResponseEndFrame",
            "LLMTextFrame",
            "AggregatedTextFrame",
            "OpenAILLMContextFrame",
            "FunctionCallInProgressFrame",
            "FunctionCallResultFrame",
        ],
        "category": "llm",
    },
    {"match_mro": ["SystemFrame"], "category": "control"},
    {"match_mro": ["OutputAudioRawFrame"], "category": "tts"},
    {"match_mro": ["InputAudioRawFrame"], "category": "audio_in"},
    {"match_mro": ["TextFrame"], "category": "llm"},
    {"match_mro": ["ControlFrame"], "category": "control"},
]

AGGREGATE_WINDOW_MS = {
    "audio_in": 70.0,
    "tts": 70.0,
}

_SKIP_FIELDS = frozenset(
    {
        "audio",
        "image",
        "images",
        "pcm",
        "waveform",
        "exception",
        "processor",
        "result_callback",
        "callback",
    }
)
_SENSITIVE = re.compile(
    r"(authorization|api[_-]?key|secret|token|password|credential|(^|[_-])key($|[_-]))",
    re.IGNORECASE,
)


def mro_names(obj: Any) -> list[str]:
    """Class names from the concrete type through every base except ``object``."""
    names: list[str] = []
    for cls in type(obj).__mro__:
        if cls is object:
            break
        names.append(cls.__name__)
    return names


def classify_frame(frame: Any) -> str:
    """Classify a frame by exact class name, then by MRO parent names."""
    leaf = type(frame).__name__
    names = mro_names(frame)
    for rule in TAXONOMY_RULES:
        exact = rule.get("match_exact")
        if exact is not None:
            if leaf in exact:
                return rule["category"]
            continue
        parents = rule.get("match_mro") or []
        if any(name in parents for name in names):
            return rule["category"]
    return "custom"


def aggregate_window_ms(category: str) -> float:
    return AGGREGATE_WINDOW_MS.get(category, 0.0)


def should_aggregate(frame: Any, category: str | None = None) -> bool:
    """Aggregate only audio-bearing frames whose category opts into a window."""
    resolved = category if category is not None else classify_frame(frame)
    if aggregate_window_ms(resolved) <= 0:
        return False
    return "AudioRawFrame" in mro_names(frame)


def direction_name(direction: Any) -> str:
    name = getattr(direction, "name", None)
    if isinstance(name, str) and name.lower() in {"downstream", "upstream"}:
        return name.lower()
    text = str(direction).lower()
    if "upstream" in text:
        return "upstream"
    return "downstream"


def describe_frame(frame: Any) -> dict:
    """Safe frame document: mro, category, summary, and redacted fields."""
    names = mro_names(frame)
    category = classify_frame(frame)
    return {
        "frame_id": getattr(frame, "id", None),
        "frame_name": str(getattr(frame, "name", type(frame).__name__)),
        "frame_class": type(frame).__name__,
        "mro": names,
        "category": category,
        "pts_ns": getattr(frame, "pts", None),
        "interruptible": bool(getattr(frame, "interruptible", True)),
        "summary": _summary(frame, names),
        "fields": _frame_fields(frame),
    }


def sanitize(value: Any, *, depth: int = 0) -> Any:
    """Convert a value into JSON-safe data, omitting raw binary."""
    sanitized = _sanitize(value, depth)
    if sanitized is _OMIT:
        return None
    return sanitized


def _summary(frame: Any, names: list[str]) -> str:
    text = getattr(frame, "text", None)
    if isinstance(text, str) and text:
        return _clip(text.replace("\n", " "), SUMMARY_LIMIT)
    if "AudioRawFrame" in names:
        audio = getattr(frame, "audio", b"") or b""
        size = len(audio) if isinstance(audio, (bytes, bytearray, memoryview)) else 0
        rate = getattr(frame, "sample_rate", 0)
        channels = getattr(frame, "num_channels", 0)
        return _clip(f"{size} bytes, {rate} Hz, {channels} ch", SUMMARY_LIMIT)
    error = getattr(frame, "error", None)
    if isinstance(error, str) and error:
        return _clip(error.replace("\n", " "), SUMMARY_LIMIT)
    return type(frame).__name__


def _frame_fields(frame: Any) -> dict:
    if dataclasses.is_dataclass(frame):
        raw_fields = [item.name for item in dataclasses.fields(frame)]
    else:
        raw_fields = [key for key in getattr(frame, "__dict__", {}) if not str(key).startswith("_")]
    payload: dict[str, Any] = {}
    for name in raw_fields:
        if name in _SKIP_FIELDS or str(name).startswith("_"):
            continue
        try:
            value = getattr(frame, name)
        except Exception:
            continue
        if _is_sensitive(str(name)):
            payload[name] = "***"
            continue
        sanitized = _sanitize(value, 0)
        if sanitized is _OMIT:
            continue
        payload[name] = sanitized
    return payload


def _sanitize(value: Any, depth: int) -> Any:
    if depth > 4:
        return _clip(str(value), FIELD_LIMIT)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return _clip(value, FIELD_LIMIT)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return _OMIT
    if isinstance(value, enum.Enum):
        return _sanitize(value.value, depth + 1)
    if isinstance(value, dict):
        output: dict[str, Any] = {}
        for key, item in list(value.items())[:32]:
            name = str(key)
            if _is_sensitive(name):
                output[name] = "***"
                continue
            sanitized = _sanitize(item, depth + 1)
            if sanitized is _OMIT:
                continue
            output[name] = sanitized
        return output
    if isinstance(value, (list, tuple)):
        items = []
        for item in list(value)[:32]:
            sanitized = _sanitize(item, depth + 1)
            if sanitized is _OMIT:
                continue
            items.append(sanitized)
        return items
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _frame_fields(value)
    if callable(value):
        return _OMIT
    return _clip(str(value), FIELD_LIMIT)


def _is_sensitive(name: str) -> bool:
    return _SENSITIVE.search(name) is not None


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit]
