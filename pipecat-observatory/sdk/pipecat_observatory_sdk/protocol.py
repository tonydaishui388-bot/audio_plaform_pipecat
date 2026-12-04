"""Protocol v1 envelopes shared by the observatory SDK."""

from __future__ import annotations

import socket
import time
import uuid
from datetime import datetime, timezone

PROTOCOL_VERSION = 1

SESSION_HELLO = "session.hello"
TOPOLOGY_PATCH = "topology.patch"
FRAME_EVENT = "frame.event"
FRAME_BATCH = "frame.batch"
PROCESSOR_STATE = "processor.state"
METRICS_EVENT = "metrics.event"
TURN_EVENT = "turn.event"
SESSION_BYE = "session.bye"

PROCESSOR_STATUSES = ("idle", "active", "buffering", "warn", "error")
WIDGET_TYPES = ("progress_bar", "metric_pill", "badge", "sparkline")
WIDGET_TONES = ("neutral", "info", "ok", "warn", "danger")


def new_session_id(now: datetime | None = None) -> str:
    """Build a session id like ``sess_20261203_a1b2c3``."""
    current = now or datetime.now(timezone.utc)
    return f"sess_{current.strftime('%Y%m%d')}_{uuid.uuid4().hex[:6]}"


def bot_instance_name() -> str:
    try:
        return socket.gethostname()
    except Exception:
        return "unknown"


class EventClock:
    """Monotonic session clock and per-session sequence numbers."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._seq = 0
        self._t0 = time.monotonic_ns()

    def envelope(self, event_type: str, payload: dict) -> dict:
        self._seq += 1
        mono_ms = (time.monotonic_ns() - self._t0) / 1_000_000
        return {
            "v": PROTOCOL_VERSION,
            "type": event_type,
            "session_id": self.session_id,
            "seq": self._seq,
            "ts_ns": time.time_ns(),
            "mono_ms": round(mono_ms, 2),
            "payload": payload,
        }

    def elapsed_ms(self) -> float:
        return round((time.monotonic_ns() - self._t0) / 1_000_000, 2)
