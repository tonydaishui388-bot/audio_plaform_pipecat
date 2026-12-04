"""Observatory observer and the ``attach_observatory`` entrypoint."""

from __future__ import annotations

import logging
import time
from typing import Any

from pipecat.observers.base_observer import BaseObserver

from .aggregator import DEFAULT_WINDOW_MS, AudioAggregator
from .protocol import (
    FRAME_BATCH,
    FRAME_EVENT,
    METRICS_EVENT,
    PROCESSOR_STATE,
    SESSION_BYE,
    SESSION_HELLO,
    TOPOLOGY_PATCH,
    TURN_EVENT,
    EventClock,
    bot_instance_name,
    new_session_id,
)
from .reporter import set_active_handle
from .serializer import describe_frame, direction_name, sanitize, should_aggregate
from .turn_audio import TurnAudio
from .topology import (
    TopologyGraph,
    build_topology,
    make_node_payload,
    processor_node_id,
)
from .transport import IngestTransport

logger = logging.getLogger("pipecat_observatory_sdk.observer")

# 这些帧每秒几十到上百次，对排障没有增量，却会把浏览器事件环撑爆。
_QUIET_FRAMES = frozenset(
    {
        "BotSpeakingFrame",
        "UserSpeakingFrame",
        "OutputTransportMessageFrame",
        "OutputTransportMessageUrgentFrame",
        "InputTransportMessageFrame",
        "InputTransportMessageUrgentFrame",
    }
)


class _TurnTracker:
    def __init__(self) -> None:
        self.turn_id = 0
        self.open = False
        self.phase = "completed"
        self.user_interim = ""
        self.user_final = ""
        self.interrupted = False
        self.milestones: dict[str, float | None] = {}
        self.total_turns = 0

    def observe(self, frame: Any, mono_ms: float, first_push: bool) -> dict | None:
        if not first_push:
            return None
        kind = type(frame).__name__
        text = getattr(frame, "text", "")
        text = text if isinstance(text, str) else ""
        llm_delta = ""
        tts_delta = ""

        if kind == "VADUserStartedSpeakingFrame":
            if not self.open:
                self._open()
            self.phase = "user_speaking"
            self.milestones["vad_start"] = mono_ms
        elif kind == "UserStartedSpeakingFrame":
            if self.phase in {"assistant_speaking", "synthesizing"}:
                self.interrupted = True
                self.phase = "interrupted"
                self.milestones["turn_end"] = mono_ms
                self.open = False
                return self._payload("", "")
            if not self.open:
                self._open()
            self.phase = "user_speaking"
        elif kind == "VADUserStoppedSpeakingFrame":
            self.milestones["vad_stop"] = mono_ms
            self.phase = "transcribing"
        elif kind == "UserStoppedSpeakingFrame":
            self.phase = "thinking" if self.user_final else "transcribing"
        elif kind == "InterimTranscriptionFrame":
            self.user_interim = text
            self.phase = "transcribing"
        elif kind == "TranscriptionFrame":
            if not self.open:
                self._open()
            self.user_final = text
            self.milestones["stt_final"] = mono_ms
            self.phase = "thinking"
        elif kind == "LLMFullResponseStartFrame":
            # 文字输入没有 VAD，轮次从这里开始，否则瀑布和录音都不会出现。
            if not self.open:
                self._open()
            self.phase = "thinking"
        elif kind == "LLMTextFrame":
            if not self.open:
                self._open()
            llm_delta = text
            self.milestones.setdefault("llm_first_token", mono_ms)
            self.phase = "thinking"
        elif kind == "TTSStartedFrame":
            if not self.open:
                self._open()
            self.phase = "synthesizing"
        elif kind == "TTSTextFrame":
            tts_delta = text
            self.phase = "synthesizing" if self.phase != "assistant_speaking" else self.phase
        elif kind == "TTSAudioRawFrame":
            self.milestones.setdefault("tts_first_audio", mono_ms)
            self.phase = "assistant_speaking"
        elif kind == "BotStartedSpeakingFrame":
            self.milestones["playback_start"] = mono_ms
            self.phase = "assistant_speaking"
        elif kind == "TTSStoppedFrame":
            if self.turn_id <= 0:
                return None
            return self._payload("", "")
        elif kind == "BotStoppedSpeakingFrame":
            self.milestones["turn_end"] = mono_ms
            self.phase = "completed"
            self.open = False
        elif kind in {"InterruptionFrame", "BotInterruptionFrame"}:
            self.interrupted = True
            self.phase = "interrupted"
            self.milestones["turn_end"] = mono_ms
            self.open = False
        else:
            return None

        if self.turn_id <= 0:
            return None
        return self._payload(llm_delta, tts_delta)

    def _open(self) -> None:
        self.turn_id += 1
        self.total_turns += 1
        self.open = True
        self.phase = "user_speaking"
        self.user_interim = ""
        self.user_final = ""
        self.interrupted = False
        self.milestones = {}

    def _payload(self, llm_delta: str, tts_delta: str) -> dict:
        keys = (
            "vad_start",
            "vad_stop",
            "stt_final",
            "llm_first_token",
            "tts_first_audio",
            "playback_start",
            "turn_end",
        )
        return {
            "turn_id": self.turn_id,
            "phase": self.phase,
            "user_interim": self.user_interim,
            "user_final": self.user_final,
            "llm_text_delta": llm_delta,
            "tts_spoken_delta": tts_delta,
            "interrupted": self.interrupted,
            "milestones_ms": {key: self.milestones.get(key) for key in keys},
        }


class ObservatoryObserver(BaseObserver):
    """Read-only pipeline observer. Callbacks never await the network."""

    def __init__(
        self,
        *,
        transport: IngestTransport,
        graph: TopologyGraph,
        bot_name: str,
        pipeline_name: str,
        session_id: str,
        tags: dict | None = None,
        **kwargs: Any,
    ):
        super().__init__(observe_every_push=True, **kwargs)
        self.transport = transport
        self.graph = graph
        self.bot_name = bot_name
        self.pipeline_name = pipeline_name
        self.session_id = session_id
        self.tags = dict(tags or {})
        self.clock = EventClock(session_id)
        self.aggregator = AudioAggregator(DEFAULT_WINDOW_MS)
        self.turns = _TurnTracker()
        self.turn_audio = TurnAudio(transport.url, session_id)
        self.total_frames = 0
        self._bye_sent = False

    async def on_push_frame(self, data: Any) -> None:
        try:
            self._handle_push(data)
        except Exception:
            logger.debug("observatory on_push_frame failed", exc_info=True)

    async def on_process_frame(self, data: Any) -> None:
        try:
            self.transport.ensure_started()
        except Exception:
            logger.debug("observatory on_process_frame failed", exc_info=True)

    async def on_processor_setup(self, data: Any) -> None:
        try:
            started = int(data.started_at_ns)
            finished = int(data.finished_at_ns)
            processor = data.processor
            self._emit(
                METRICS_EVENT,
                {
                    "processor_id": processor_node_id(processor),
                    "turn_id": self.turns.turn_id or None,
                    "kind": "setup_ms",
                    "value": round((finished - started) / 1_000_000, 3),
                    "unit": "ms",
                    "extra": {},
                },
            )
        except Exception:
            logger.debug("observatory on_processor_setup failed", exc_info=True)

    async def on_pipeline_started(self) -> None:
        try:
            self.transport.ensure_started()
            self._flush_aggregates()
        except Exception:
            logger.debug("observatory on_pipeline_started failed", exc_info=True)

    def emit_hello(self) -> None:
        self._emit(
            SESSION_HELLO,
            {
                "bot_name": self.bot_name,
                "bot_instance": bot_instance_name(),
                "pipeline_name": self.pipeline_name,
                "tags": dict(self.tags),
                "topology": self.graph.to_payload(),
            },
        )

    def emit_bye(self, reason: str = "client_disconnected") -> None:
        if self._bye_sent:
            return
        self._flush_aggregates()
        self.turn_audio.flush()
        self._bye_sent = True
        self._emit(
            SESSION_BYE,
            {
                "reason": reason,
                "duration_ms": self.clock.elapsed_ms(),
                "total_turns": self.turns.total_turns,
                "total_frames": self.total_frames,
                "dropped_telemetry": self.transport.dropped_telemetry,
            },
        )

    def emit_processor_state(self, processor: Any, status: str, widgets: list | None) -> None:
        if isinstance(processor, str):
            processor_id = processor
        else:
            processor_id = processor_node_id(processor)
        safe_widgets = []
        for widget in widgets or []:
            if isinstance(widget, dict):
                safe_widgets.append(sanitize(widget))
        self._emit(
            PROCESSOR_STATE,
            {
                "processor_id": processor_id,
                "status": str(status),
                "widgets": safe_widgets,
            },
        )

    def _handle_push(self, data: Any) -> None:
        self.transport.ensure_started()
        source = data.source
        destination = data.destination
        frame = data.frame
        if type(frame).__name__ in _QUIET_FRAMES:
            return
        self.total_frames += 1
        direction = direction_name(data.direction)
        patch = self._patch_for(source, destination, frame, direction)
        if patch is not None:
            self._emit(TOPOLOGY_PATCH, patch)

        described = describe_frame(frame)
        category = described["category"]
        source_id = processor_node_id(source)
        dest_id = processor_node_id(destination)
        turn_id = self.turns.turn_id or None
        now_ms = time.monotonic() * 1000.0
        mono_ms = self.clock.elapsed_ms()

        if should_aggregate(frame, category):
            audio = getattr(frame, "audio", b"")
            if not isinstance(audio, (bytes, bytearray, memoryview)):
                audio = b""
            batches = self.aggregator.add(
                source_id=source_id,
                dest_id=dest_id,
                direction=direction,
                frame_class=described["frame_class"],
                frame_id=int(described["frame_id"] or 0),
                audio=audio,
                sample_rate=int(getattr(frame, "sample_rate", 0) or 0),
                num_channels=int(getattr(frame, "num_channels", 0) or 0),
                category=category,
                first_push=bool(data.first_push),
                turn_id=turn_id,
                now_ms=now_ms,
            )
            for batch in batches:
                self._emit(FRAME_BATCH, batch)
        else:
            self._emit(
                FRAME_EVENT,
                {
                    "frame_id": described["frame_id"],
                    "frame_name": described["frame_name"],
                    "frame_class": described["frame_class"],
                    "mro": described["mro"],
                    "category": category,
                    "direction": direction,
                    "source_id": source_id,
                    "dest_id": dest_id,
                    "first_push": bool(data.first_push),
                    "turn_id": turn_id,
                    "pts_ns": described["pts_ns"],
                    "interruptible": described["interruptible"],
                    "summary": described["summary"],
                    "fields": described["fields"],
                },
            )
            if category == "metrics" and data.first_push:
                for metric in _metrics_payloads(frame, source_id, turn_id):
                    self._emit(METRICS_EVENT, metric)

        turn_payload = self.turns.observe(frame, mono_ms, bool(data.first_push))
        self.turn_audio.note(source, destination, frame, self.turns.turn_id or None)
        if turn_payload is not None:
            self._emit(TURN_EVENT, turn_payload)
            if turn_payload.get("phase") in {"completed", "interrupted"} or type(frame).__name__ == "TTSStoppedFrame":
                self.turn_audio.flush()

    def _flush_aggregates(self) -> None:
        for batch in self.aggregator.flush(now_ms=time.monotonic() * 1000.0):
            self._emit(FRAME_BATCH, batch)

    def _emit(self, event_type: str, payload: dict) -> None:
        self.transport.publish(self.clock.envelope(event_type, payload))

    def _patch_for(self, source: Any, destination: Any, frame: Any, direction: str = "downstream") -> dict | None:
        add_nodes: list[dict] = []
        add_edges: list[dict] = []
        update_nodes: list[dict] = []
        for processor in (source, destination):
            node = self._ensure_node(processor)
            if node is not None:
                add_nodes.append(node)
        source_id = processor_node_id(source)
        dest_id = processor_node_id(destination)
        # 上行帧走已有双轨的下轨，不再加一条反向边，否则布局会出现环。
        if (
            direction != "upstream"
            and source_id in self.graph.node_ids
            and dest_id in self.graph.node_ids
            and (source_id, dest_id) not in self.graph.edge_keys
        ):
            edge = {
                "id": f"edge_{source_id[5:]}_{dest_id[5:]}",
                "source_id": source_id,
                "target_id": dest_id,
                "kind": "dynamic",
            }
            self.graph.edge_keys.add((source_id, dest_id))
            self.graph.edges.append(edge)
            add_edges.append(edge)
        if type(frame).__name__ == "ErrorFrame":
            owner = getattr(frame, "processor", None) or source
            if getattr(owner, "id", None) is not None:
                detail = str(getattr(frame, "error", ""))[:512]
                update_nodes.append(
                    {"id": processor_node_id(owner), "status": "error", "detail": detail}
                )
        if not add_nodes and not add_edges and not update_nodes:
            return None
        return {
            "add_groups": [],
            "add_nodes": add_nodes,
            "add_edges": add_edges,
            "update_nodes": update_nodes,
        }

    def _ensure_node(self, processor: Any) -> dict | None:
        processor_id = getattr(processor, "id", None)
        if processor_id is None:
            return None
        node_id = processor_node_id(processor)
        if node_id in self.graph.node_ids or node_id in self.graph.container_ids:
            return None
        if processor_id in self.graph.known_processor_ids:
            return None
        node = make_node_payload(processor, group_id=None, branch_index=None)
        self.graph.nodes.append(node)
        self.graph.node_ids.add(node_id)
        self.graph.known_processor_ids.add(processor_id)
        return node


def _metrics_payloads(frame: Any, processor_id: str, turn_id: int | None) -> list[dict]:
    data = getattr(frame, "data", None)
    if not isinstance(data, list):
        return []
    events = []
    for item in data:
        kind_name = type(item).__name__
        model = getattr(item, "model", None)
        extra = {"model": model} if model else {}
        if kind_name == "TTFBMetricsData":
            events.append(_metric(processor_id, turn_id, "ttfb", float(item.value) * 1000.0, "ms", extra))
        elif kind_name == "ProcessingMetricsData":
            events.append(
                _metric(processor_id, turn_id, "processing_ms", float(item.value) * 1000.0, "ms", extra)
            )
        elif kind_name == "LLMUsageMetricsData":
            usage = item.value
            extra = {
                **extra,
                "prompt_tokens": getattr(usage, "prompt_tokens", None),
                "completion_tokens": getattr(usage, "completion_tokens", None),
            }
            events.append(
                _metric(processor_id, turn_id, "llm_tokens", getattr(usage, "total_tokens", 0), "tokens", extra)
            )
        elif kind_name == "TTSUsageMetricsData":
            events.append(_metric(processor_id, turn_id, "tts_chars", item.value, "chars", extra))
        elif kind_name in {"TurnMetricsData", "SmartTurnMetricsData"}:
            events.append(
                _metric(
                    processor_id,
                    turn_id,
                    "e2e_latency_ms",
                    getattr(item, "e2e_processing_time_ms", 0.0),
                    "ms",
                    extra,
                )
            )
    return events


def _metric(processor_id: str, turn_id: int | None, kind: str, value: Any, unit: str, extra: dict) -> dict:
    return {
        "processor_id": processor_id,
        "turn_id": turn_id,
        "kind": kind,
        "value": value,
        "unit": unit,
        "extra": extra,
    }


class ObservatoryHandle:
    """Live handle returned by :func:`attach_observatory`.

    Pass ``handle.observer`` to ``PipelineWorker(observers=[...])``.
    """

    def __init__(self, *, observer: ObservatoryObserver, transport: IngestTransport, session_id: str):
        self.observer = observer
        self.transport = transport
        self.session_id = session_id
        self._closed = False

    def emit_processor_state(self, processor: Any, status: str, widgets: list | None) -> None:
        self.observer.emit_processor_state(processor, status, widgets)

    def close(self, reason: str = "client_disconnected") -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.observer.emit_bye(reason)
        except Exception:
            logger.debug("observatory bye failed", exc_info=True)
        try:
            loop = __import__("asyncio").get_running_loop()
        except RuntimeError:
            self.transport.stop_nowait()
            return
        loop.create_task(self.transport.aclose())

    async def aclose(self, reason: str = "client_disconnected") -> None:
        if not self._closed:
            self._closed = True
            try:
                self.observer.emit_bye(reason)
            except Exception:
                logger.debug("observatory bye failed", exc_info=True)
        await self.transport.aclose()


def attach_observatory(
    pipeline: Any,
    *,
    url: str,
    bot_name: str,
    external_services: list | None = None,
) -> ObservatoryHandle:
    """Attach observatory collection to a Pipecat pipeline.

    The returned handle's observer is what ``PipelineWorker`` should receive.
    Network IO never runs on the caller's stack.
    """
    graph = build_topology(pipeline, external_services)
    session_id = new_session_id()
    transport = IngestTransport(url)
    pipeline_name = getattr(pipeline, "name", None) or type(pipeline).__name__
    observer = ObservatoryObserver(
        transport=transport,
        graph=graph,
        bot_name=bot_name,
        pipeline_name=pipeline_name,
        session_id=session_id,
    )
    handle = ObservatoryHandle(observer=observer, transport=transport, session_id=session_id)
    set_active_handle(handle)
    try:
        observer.emit_hello()
        transport.ensure_started()
    except Exception:
        logger.debug("observatory attach failed to queue hello", exc_info=True)
    return handle
