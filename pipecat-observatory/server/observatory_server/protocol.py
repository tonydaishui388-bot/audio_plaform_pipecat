"""Protocol v1 事件信封。"""

from __future__ import annotations

import re
import time
from typing import Any

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
REQUIRED_FIELDS = ("v", "type", "session_id", "seq", "ts_ns", "mono_ms", "payload")


class EnvelopeError(ValueError):
    """上报消息不符合 Protocol v1。"""


def make_envelope(
    event_type: str,
    session_id: str,
    seq: int,
    payload: dict[str, Any],
    *,
    mono_ms: float = 0.0,
    ts_ns: int | None = None,
) -> dict[str, Any]:
    return {
        "v": 1,
        "type": event_type,
        "session_id": session_id,
        "seq": seq,
        "ts_ns": time.time_ns() if ts_ns is None else ts_ns,
        "mono_ms": float(mono_ms),
        "payload": payload,
    }


def validate_envelope(message: Any) -> dict[str, Any]:
    if not isinstance(message, dict):
        raise EnvelopeError("envelope must be an object")
    missing = [field for field in REQUIRED_FIELDS if field not in message]
    if missing:
        raise EnvelopeError(f"missing fields: {', '.join(missing)}")
    if type(message["v"]) is not int or message["v"] != 1:
        raise EnvelopeError("envelope v must be 1")
    if not isinstance(message["type"], str) or not message["type"]:
        raise EnvelopeError("type must be a non-empty string")
    session_id = message["session_id"]
    if not isinstance(session_id, str) or SESSION_ID_RE.fullmatch(session_id) is None:
        raise EnvelopeError("invalid session_id")
    if type(message["seq"]) is not int or message["seq"] < 1:
        raise EnvelopeError("seq must be an integer >= 1")
    if type(message["ts_ns"]) is not int:
        raise EnvelopeError("ts_ns must be an integer")
    mono_ms = message["mono_ms"]
    if isinstance(mono_ms, bool) or not isinstance(mono_ms, (int, float)):
        raise EnvelopeError("mono_ms must be a number")
    if not isinstance(message["payload"], dict):
        raise EnvelopeError("payload must be an object")
    message["mono_ms"] = float(mono_ms)
    return message
