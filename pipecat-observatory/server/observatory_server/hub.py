"""多会话注册表、环形事件缓冲，以及 Stream 订阅广播。"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from observatory_server.protocol import SESSION_ID_RE, make_envelope, validate_envelope
from observatory_server.store import RecordingStore

logger = logging.getLogger(__name__)

EMPTY_TOPOLOGY: dict[str, Any] = {"groups": [], "nodes": [], "edges": [], "external_services": []}
SUBSCRIBER_QUEUE_SIZE = 1024


@dataclass
class SessionState:
    session_id: str
    ring_size: int
    status: str = "active"
    bot_name: str = ""
    bot_instance: str = ""
    pipeline_name: str = ""
    tags: dict[str, Any] = field(default_factory=dict)
    started_at_ns: int | None = None
    ended_at_ns: int | None = None
    duration_ms: float | None = None
    topology: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(EMPTY_TOPOLOGY))
    processor_states: dict[str, Any] = field(default_factory=dict)
    turns: dict[int, dict[str, Any]] = field(default_factory=dict)
    events: deque[dict[str, Any]] = field(init=False)
    event_count: int = 0
    frame_count: int = 0
    last_seq: int = 0
    dropped_telemetry: int = 0
    bye: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self.events = deque(maxlen=self.ring_size)

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "status": self.status,
            "bot_name": self.bot_name,
            "bot_instance": self.bot_instance,
            "pipeline_name": self.pipeline_name,
            "tags": self.tags,
            "started_at_ns": self.started_at_ns,
            "ended_at_ns": self.ended_at_ns,
            "duration_ms": self.duration_ms,
            "topology": self.topology,
            "processor_states": self.processor_states,
            "turns": [self.turns[turn_id] for turn_id in sorted(self.turns)],
            "stats": {
                "event_count": self.event_count,
                "last_seq": self.last_seq,
                "total_frames": self.frame_count,
                "total_turns": len(self.turns),
                "dropped_telemetry": self.dropped_telemetry,
            },
            "bye": self.bye,
        }


@dataclass
class Subscriber:
    ws: WebSocket | None
    queue: asyncio.Queue[dict[str, Any]]
    mode: str = "session"
    target: str | None = None
    include_history: bool = True
    closed: bool = False
    dropped: int = 0
    task: asyncio.Task[None] | None = None


class SessionHub:
    def __init__(self, store: RecordingStore, ring_size: int = 2000) -> None:
        self.store = store
        self.ring_size = ring_size
        self._sessions: dict[str, SessionState] = {}
        self._subs: list[Subscriber] = []
        self._latest_id: str | None = None
        self._health_seq = 0
        self.global_events: list[dict[str, Any]] = []

    def active_count(self) -> int:
        return sum(1 for session in self._sessions.values() if session.status == "active")

    def iter_active(self) -> list[SessionState]:
        return [session for session in self._sessions.values() if session.status == "active"]

    async def ingest(self, raw: Any) -> dict[str, Any]:
        event = copy.deepcopy(validate_envelope(raw))
        session = self._sessions.get(event["session_id"])
        if session is None:
            session = SessionState(session_id=event["session_id"], ring_size=self.ring_size)
            self._sessions[event["session_id"]] = session
        self._apply(session, event)
        deleted = self.store.commit_event(session.snapshot(), event)
        if deleted:
            for session_id in deleted:
                self._sessions.pop(session_id, None)
            self._refresh_latest()
            for sub in list(self._subs):
                if sub.mode == "latest" and sub.target not in self._sessions:
                    sub.target = self._latest_id
                    self._send_sync(sub)
        self._broadcast(event)
        return event

    def register(self, ws: WebSocket) -> Subscriber:
        sub = Subscriber(ws=ws, queue=asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE))
        self._subs.append(sub)
        sub.task = asyncio.create_task(self._writer(sub), name="observatory-stream")
        return sub

    async def unregister(self, sub: Subscriber) -> None:
        sub.closed = True
        if sub in self._subs:
            self._subs.remove(sub)
        task = sub.task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def close(self) -> None:
        for sub in list(self._subs):
            await self.unregister(sub)

    def handle_client(self, sub: Subscriber, message: Any) -> None:
        if not isinstance(message, dict) or message.get("action") != "subscribe":
            self.offer(sub, {"type": "error", "detail": "unsupported action"})
            return
        session_id = message.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            self.offer(sub, {"type": "error", "detail": "session_id is required"})
            return
        sub.include_history = bool(message.get("include_history", True))
        if session_id == "latest":
            sub.mode = "latest"
            sub.target = self._latest_id
        elif SESSION_ID_RE.fullmatch(session_id) is None:
            self.offer(sub, {"type": "error", "detail": "invalid session_id"})
            return
        else:
            sub.mode = "session"
            sub.target = session_id
        self._send_sync(sub)

    def publish_health(self, services: list[dict[str, Any]]) -> dict[str, Any]:
        self._health_seq += 1
        event = make_envelope("service.health", "__global__", self._health_seq, {"services": services})
        self.global_events.append(event)
        for sub in list(self._subs):
            self.offer(sub, event)
        return event

    def offer(self, sub: Subscriber, message: dict[str, Any]) -> None:
        if sub.closed:
            return
        if sub.queue.full():
            try:
                sub.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            sub.dropped += 1
        try:
            sub.queue.put_nowait(message)
        except asyncio.QueueFull:
            sub.dropped += 1

    def _send_sync(self, sub: Subscriber) -> None:
        session = self._sessions.get(sub.target) if sub.target else None
        recent = list(session.events) if session is not None and sub.include_history else []
        body = {
            "type": "stream.sync",
            "session": None if session is None else session.snapshot(),
            "recent_events": recent,
        }
        self.offer(sub, copy.deepcopy(body))

    def _broadcast(self, event: dict[str, Any]) -> None:
        session_id = event["session_id"]
        retarget = event["type"] == "session.hello"
        if retarget:
            self._latest_id = session_id
        for sub in list(self._subs):
            if sub.mode == "latest" and retarget and sub.target != session_id:
                sub.target = session_id
                self._send_sync(sub)
                if not sub.include_history:
                    self.offer(sub, event)
                continue
            if sub.target == session_id:
                self.offer(sub, event)

    def _refresh_latest(self) -> None:
        if self._latest_id in self._sessions:
            return
        newest_id = None
        newest_ts = -1
        for session in self._sessions.values():
            started = session.started_at_ns or 0
            if newest_id is None or started >= newest_ts:
                newest_id = session.session_id
                newest_ts = started
        self._latest_id = newest_id

    async def _writer(self, sub: Subscriber) -> None:
        try:
            while not sub.closed:
                message = await sub.queue.get()
                if sub.closed or sub.ws is None:
                    break
                await sub.ws.send_json(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("stream subscriber closed", exc_info=True)
        finally:
            sub.closed = True
            if sub in self._subs:
                self._subs.remove(sub)

    def _apply(self, session: SessionState, event: dict[str, Any]) -> None:
        if session.started_at_ns is None:
            session.started_at_ns = event["ts_ns"]
        payload = event["payload"]
        event_type = event["type"]
        if event_type == "session.hello":
            session.status = "active"
            session.bot_name = str(payload.get("bot_name") or session.bot_name)
            session.bot_instance = str(payload.get("bot_instance") or session.bot_instance)
            session.pipeline_name = str(payload.get("pipeline_name") or session.pipeline_name)
            if isinstance(payload.get("tags"), dict):
                session.tags = copy.deepcopy(payload["tags"])
            if isinstance(payload.get("topology"), dict):
                session.topology = copy.deepcopy(payload["topology"])
        elif event_type == "topology.patch":
            session.topology = apply_topology_patch(session.topology, payload)
        elif event_type == "processor.state":
            processor_id = payload.get("processor_id")
            if isinstance(processor_id, str) and processor_id:
                session.processor_states[processor_id] = copy.deepcopy(payload)
        elif event_type == "turn.event":
            apply_turn(session, payload)
        elif event_type == "session.bye":
            session.status = "ended"
            session.ended_at_ns = event["ts_ns"]
            session.bye = copy.deepcopy(payload)
            if isinstance(payload.get("duration_ms"), (int, float)) and not isinstance(payload.get("duration_ms"), bool):
                session.duration_ms = float(payload["duration_ms"])
            elif session.started_at_ns is not None:
                session.duration_ms = (event["ts_ns"] - session.started_at_ns) / 1_000_000
            dropped = payload.get("dropped_telemetry")
            if isinstance(dropped, int) and not isinstance(dropped, bool):
                session.dropped_telemetry = dropped
        if event_type == "frame.event":
            session.frame_count += 1
        elif event_type == "frame.batch":
            count = payload.get("count")
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                session.frame_count += count
        session.event_count += 1
        session.last_seq = max(session.last_seq, event["seq"])
        session.events.append(event)


def apply_topology_patch(topology: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    current = copy.deepcopy(topology) if topology else copy.deepcopy(EMPTY_TOPOLOGY)
    for key in ("groups", "nodes", "edges", "external_services"):
        if not isinstance(current.get(key), list):
            current[key] = []
    groups = {item["id"]: item for item in current["groups"] if isinstance(item, dict) and "id" in item}
    for item in patch.get("add_groups") or []:
        if isinstance(item, dict) and item.get("id"):
            groups[item["id"]] = item
    nodes = {item["id"]: item for item in current["nodes"] if isinstance(item, dict) and "id" in item}
    for item in patch.get("add_nodes") or []:
        if isinstance(item, dict) and item.get("id"):
            nodes[item["id"]] = item
    for item in patch.get("update_nodes") or []:
        if not isinstance(item, dict) or not item.get("id") or item["id"] not in nodes:
            continue
        for key, value in item.items():
            if key != "id":
                nodes[item["id"]][key] = value
    edges = {item["id"]: item for item in current["edges"] if isinstance(item, dict) and "id" in item}
    for item in patch.get("add_edges") or []:
        if isinstance(item, dict) and item.get("id"):
            edges[item["id"]] = item
    current["groups"] = list(groups.values())
    current["nodes"] = list(nodes.values())
    current["edges"] = list(edges.values())
    return current


def apply_turn(session: SessionState, payload: dict[str, Any]) -> None:
    turn_id = payload.get("turn_id")
    if not isinstance(turn_id, int) or isinstance(turn_id, bool):
        return
    turn = session.turns.setdefault(
        turn_id,
        {
            "turn_id": turn_id,
            "phase": "user_speaking",
            "user_interim": "",
            "user_final": "",
            "llm_text": "",
            "tts_text": "",
            "interrupted": False,
            "milestones_ms": {},
        },
    )
    phase = payload.get("phase")
    if isinstance(phase, str) and phase:
        turn["phase"] = phase
    interim = payload.get("user_interim")
    if isinstance(interim, str) and interim:
        turn["user_interim"] = interim
    final = payload.get("user_final")
    if isinstance(final, str) and final:
        turn["user_final"] = final
    llm_delta = payload.get("llm_text_delta")
    if isinstance(llm_delta, str) and llm_delta:
        turn["llm_text"] += llm_delta
    tts_delta = payload.get("tts_spoken_delta")
    if isinstance(tts_delta, str) and tts_delta:
        turn["tts_text"] += tts_delta
    if payload.get("interrupted"):
        turn["interrupted"] = True
    milestones = payload.get("milestones_ms")
    if isinstance(milestones, dict):
        stored = turn["milestones_ms"]
        for key, value in milestones.items():
            if value is not None or key not in stored:
                stored[key] = value
