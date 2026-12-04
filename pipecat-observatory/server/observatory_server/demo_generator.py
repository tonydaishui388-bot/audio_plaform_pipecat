"""无 GPU 时的仿真通话。时间轴约 20 秒：两轮完整对话，加一轮 UPSTREAM 打断。"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from dataclasses import dataclass
from typing import Any

EXTERNAL_SERVICES = [
    {
        "id": "asr-sensevoice",
        "label": "ASR SenseVoice",
        "protocol": "ws",
        "address": "127.0.0.1:8101",
        "health_url": "http://127.0.0.1:8101/health",
    },
    {
        "id": "llm-agent",
        "label": "LLM Agent",
        "protocol": "http",
        "address": "127.0.0.1:8103",
        "health_url": "http://127.0.0.1:8103/health",
    },
    {
        "id": "tts-omni",
        "label": "TTS Omni",
        "protocol": "http",
        "address": "127.0.0.1:8091",
        "health_url": "http://127.0.0.1:8091/health",
    },
]

TURNS = [
    {
        "id": 1,
        "t0": 300,
        "interims": ["明天", "明天北京天气"],
        "final": "明天北京天气怎么样？",
        "tokens": ["明天", "北京", "晴转", "多云，", "气温", "舒适。"],
        "spoken": ["明天北京", "晴转多云，", "气温舒适。"],
        "interrupt": False,
        "phase": 0.2,
    },
    {
        "id": 2,
        "t0": 7200,
        "interims": ["那后天", "那后天也会"],
        "final": "那后天也会下雨吗？",
        "tokens": ["后天", "有小雨，"],
        "spoken": ["后天"],
        "interrupt": True,
        "phase": 1.4,
    },
    {
        "id": 3,
        "t0": 12000,
        "interims": ["帮我", "帮我设一个"],
        "final": "帮我设一个明早七点的闹钟。",
        "tokens": ["好的，", "已经帮你", "设好", "明早七点的闹钟。"],
        "spoken": ["好的，", "已经帮你设好", "明早七点的闹钟。"],
        "interrupt": False,
        "phase": 2.6,
    },
]


def new_session_id() -> str:
    stamp = time.strftime("%Y%m%d", time.localtime())
    return f"sess_{stamp}_{uuid.uuid4().hex[:6]}"


def build_demo_events(
    *,
    topology_mode: str = "linear",
    session_id: str | None = None,
    start_ns: int | None = None,
) -> list[dict[str, Any]]:
    if topology_mode not in {"linear", "parallel"}:
        raise ValueError(f"unsupported topology_mode: {topology_mode}")
    layout = build_layout(topology_mode)
    builder = ScriptBuilder(
        session_id=session_id or new_session_id(),
        start_ns=time.time_ns() if start_ns is None else start_ns,
        layout=layout,
    )
    builder.emit(
        0,
        "session.hello",
        {
            "bot_name": "audio-platform-bot",
            "bot_instance": "127.0.0.1:8104",
            "pipeline_name": layout.pipeline_name,
            "tags": {
                "tts_service": "qwen3-omni",
                "llm_model": "agent",
                "demo": True,
                "topology_mode": topology_mode,
            },
            "topology": {
                "groups": layout.groups,
                "nodes": layout.nodes,
                "edges": layout.edges,
                "external_services": [dict(item) for item in EXTERNAL_SERVICES],
            },
        },
    )
    for turn in TURNS:
        render_turn(builder, turn)
    builder.emit(
        20000,
        "session.bye",
        {
            "reason": "client_disconnected",
            "duration_ms": 20000,
            "total_turns": 3,
            "total_frames": _frame_total(builder.events),
            "dropped_telemetry": 0,
        },
    )
    builder.events[-1]["payload"]["total_frames"] = _frame_total(builder.events[:-1])
    return builder.events


async def run_demo(
    hub: Any,
    *,
    topology_mode: str = "linear",
    speed: float = 1.0,
    session_id: str | None = None,
) -> str:
    """把仿真事件按脚本时钟注入 Hub。speed 为 0 时不睡眠，立即灌完。"""
    session_id = session_id or new_session_id()
    events = build_demo_events(topology_mode=topology_mode, session_id=session_id)
    previous = 0.0
    for event in events:
        delta_ms = max(0.0, float(event["mono_ms"]) - previous)
        previous = float(event["mono_ms"])
        if speed > 0 and delta_ms > 0:
            await asyncio.sleep(delta_ms / 1000.0 / speed)
        await hub.ingest(event)
    return session_id


@dataclass(frozen=True)
class Layout:
    mode: str
    pipeline_name: str
    nodes: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    chain: list[str]
    extra_upstream: tuple[tuple[str, str], ...]
    audio_edge: tuple[str, str]
    stt_edge: tuple[str, str]
    llm_edge: tuple[str, str]
    tts_edge: tuple[str, str]


class ScriptBuilder:
    def __init__(self, *, session_id: str, start_ns: int, layout: Layout) -> None:
        self.session_id = session_id
        self.start_ns = start_ns
        self.layout = layout
        self.events: list[dict[str, Any]] = []
        self.seq = 0
        self._frame_id = 1000

    def next_id(self) -> int:
        self._frame_id += 1
        return self._frame_id

    def emit(self, mono_ms: float, event_type: str, payload: dict[str, Any]) -> None:
        self.seq += 1
        mono = float(mono_ms)
        self.events.append(
            {
                "v": 1,
                "type": event_type,
                "session_id": self.session_id,
                "seq": self.seq,
                "ts_ns": self.start_ns + int(round(mono * 1_000_000)),
                "mono_ms": mono,
                "payload": payload,
            }
        )

    def emit_audio(
        self,
        start: float,
        duration: float,
        edge: tuple[str, str],
        frame_class: str,
        category: str,
        sample_rate: int,
        turn_id: int,
        phase: float,
    ) -> None:
        source_id, dest_id = edge
        steps = int(duration // 70)
        for index in range(steps):
            amplitude = 0.5 + 0.5 * math.sin(index * 0.9 + phase)
            rms = round(0.12 + 0.62 * amplitude, 3)
            peak = round(min(0.98, rms + 0.27), 3)
            self.emit(
                start + (index + 1) * 70,
                "frame.batch",
                {
                    "frame_class": frame_class,
                    "category": category,
                    "direction": "downstream",
                    "source_id": source_id,
                    "dest_id": dest_id,
                    "first_push": True,
                    "turn_id": turn_id,
                    "window_ms": 70.0,
                    "count": 4,
                    "sample_rate": sample_rate,
                    "num_channels": 1,
                    "total_bytes": int(sample_rate * 0.07 * 2),
                    "audio_duration_ms": 70.0,
                    "rms": rms,
                    "peak": peak,
                    "sample_frame_ids": [self.next_id() for _ in range(4)],
                },
            )

    def shockwave(self, start: float, turn_id: int) -> None:
        hops = upstream_hops(self.layout.chain) + list(self.layout.extra_upstream)
        frame_id = self.next_id()
        for index, (source_id, dest_id) in enumerate(hops):
            self.emit(
                start + index * 4,
                "frame.event",
                _frame(
                    frame_id=frame_id,
                    frame_class="InterruptionFrame",
                    mro=["InterruptionFrame", "SystemFrame", "Frame"],
                    category="control",
                    source_id=source_id,
                    dest_id=dest_id,
                    turn_id=turn_id,
                    summary="用户插话，打断当前播报",
                    fields={"reason": "barge_in"},
                    direction="upstream",
                    first_push=index == 0,
                    interruptible=False,
                ),
            )


def build_layout(mode: str) -> Layout:
    if mode == "linear":
        nodes = [
            _node("proc_in", "SmallWebRTCInputTransport#0", "WebRTC Input", "SmallWebRTCInputTransport", "transport_in", meta={"sample_rate": 16000}),
            _node("proc_stt", "SenseVoiceSTTService#0", "SenseVoice STT", "SenseVoiceSTTService", "stt", service="asr-sensevoice", meta={"protocol": "ws", "endpoint": "ws://127.0.0.1:8101"}),
            _node("proc_user", "LLMUserAggregator#0", "User Aggregator", "LLMUserAggregator", "aggregator", meta={"vad": "silero"}),
            _node("proc_llm", "OpenAILLMService#0", "LLM Agent", "OpenAILLMService", "llm", service="llm-agent", meta={"model": "agent"}),
            _node("proc_tts", "Qwen3OmniTTSService#0", "Qwen3 Omni TTS", "Qwen3OmniTTSService", "tts", service="tts-omni", meta={"sample_rate": 24000}),
            _node("proc_sync", "PlaybackSyncProcessor#0", "Playback Sync", "PlaybackSyncProcessor", "sync", meta={"preroll_s": 0.5}),
            _node("proc_out", "SmallWebRTCOutputTransport#0", "WebRTC Output", "SmallWebRTCOutputTransport", "transport_out", meta={"sample_rate": 24000}),
            _node("proc_asst", "LLMAssistantAggregator#0", "Assistant Aggregator", "LLMAssistantAggregator", "aggregator"),
        ]
        chain = [node["id"] for node in nodes]
        return Layout(
            mode=mode,
            pipeline_name="SmallWebRTC-Voice-Pipeline",
            nodes=nodes,
            groups=[],
            edges=_edges(list(zip(chain, chain[1:]))),
            chain=chain,
            extra_upstream=(),
            audio_edge=("proc_in", "proc_stt"),
            stt_edge=("proc_stt", "proc_user"),
            llm_edge=("proc_llm", "proc_tts"),
            tts_edge=("proc_tts", "proc_sync"),
        )

    group = "grp_parallel_1"
    nodes = [
        _node("proc_in", "SmallWebRTCInputTransport#0", "WebRTC Input", "SmallWebRTCInputTransport", "transport_in", meta={"sample_rate": 16000}),
        _node("proc_stt", "SenseVoiceSTTService#0", "SenseVoice STT", "SenseVoiceSTTService", "stt", service="asr-sensevoice", meta={"protocol": "ws", "endpoint": "ws://127.0.0.1:8101"}),
        _node("proc_psrc", "PipelineSource#0", "Parallel Source", "PipelineSource", "internal", internal=True, group=group),
        _node("proc_user", "LLMUserAggregator#0", "User Aggregator", "LLMUserAggregator", "aggregator", group=group, branch=0, meta={"vad": "silero"}),
        _node("proc_llm", "OpenAILLMService#0", "LLM Agent", "OpenAILLMService", "llm", service="llm-agent", group=group, branch=0, meta={"model": "agent"}),
        _node("proc_tts", "Qwen3OmniTTSService#0", "Qwen3 Omni TTS", "Qwen3OmniTTSService", "tts", service="tts-omni", group=group, branch=0, meta={"sample_rate": 24000}),
        _node("proc_emotion", "EmotionClassifier#0", "Emotion Classifier", "EmotionClassifier", "custom", group=group, branch=1),
        _node("proc_psink", "PipelineSink#0", "Parallel Sink", "PipelineSink", "internal", internal=True, group=group),
        _node("proc_sync", "PlaybackSyncProcessor#0", "Playback Sync", "PlaybackSyncProcessor", "sync", meta={"preroll_s": 0.5}),
        _node("proc_out", "SmallWebRTCOutputTransport#0", "WebRTC Output", "SmallWebRTCOutputTransport", "transport_out", meta={"sample_rate": 24000}),
        _node("proc_asst", "LLMAssistantAggregator#0", "Assistant Aggregator", "LLMAssistantAggregator", "aggregator"),
    ]
    chain = [
        "proc_in",
        "proc_stt",
        "proc_psrc",
        "proc_user",
        "proc_llm",
        "proc_tts",
        "proc_psink",
        "proc_sync",
        "proc_out",
        "proc_asst",
    ]
    pairs = list(zip(chain, chain[1:])) + [("proc_psrc", "proc_emotion"), ("proc_emotion", "proc_psink")]
    return Layout(
        mode=mode,
        pipeline_name="SmallWebRTC-Parallel-Voice-Pipeline",
        nodes=nodes,
        groups=[
            {
                "id": group,
                "label": "ParallelPipeline#0",
                "kind": "parallel",
                "parent_group_id": None,
            }
        ],
        edges=_edges(pairs),
        chain=chain,
        extra_upstream=(("proc_psink", "proc_emotion"), ("proc_emotion", "proc_psrc")),
        audio_edge=("proc_in", "proc_stt"),
        stt_edge=("proc_stt", "proc_psrc"),
        llm_edge=("proc_llm", "proc_tts"),
        tts_edge=("proc_tts", "proc_psink"),
    )


def render_turn(builder: ScriptBuilder, turn: dict[str, Any]) -> None:
    layout = builder.layout
    t0 = float(turn["t0"])
    turn_id = int(turn["id"])
    builder.emit(t0, "turn.event", _turn(turn_id, "user_speaking", milestones={"vad_start": t0}))
    builder.emit(t0 + 20, "frame.event", _vad("VADUserStartedSpeakingFrame", turn_id, builder.next_id()))
    builder.emit_audio(t0 + 40, 840, layout.audio_edge, "InputAudioRawFrame", "audio_in", 16000, turn_id, turn["phase"])
    builder.emit(t0 + 300, "frame.event", _transcript("InterimTranscriptionFrame", turn["interims"][0], layout, turn_id, builder.next_id()))
    builder.emit(t0 + 600, "frame.event", _transcript("InterimTranscriptionFrame", turn["interims"][1], layout, turn_id, builder.next_id()))
    builder.emit(t0 + 900, "frame.event", _vad("VADUserStoppedSpeakingFrame", turn_id, builder.next_id()))
    builder.emit(
        t0 + 1040,
        "turn.event",
        _turn(turn_id, "transcribing", user_interim=turn["interims"][1], milestones={"vad_stop": t0 + 900}),
    )
    builder.emit(t0 + 1120, "frame.event", _transcript("TranscriptionFrame", turn["final"], layout, turn_id, builder.next_id()))
    builder.emit(
        t0 + 1160,
        "metrics.event",
        {"processor_id": "proc_stt", "turn_id": turn_id, "kind": "processing_ms", "value": 148.0, "unit": "ms", "extra": {}},
    )
    builder.emit(
        t0 + 1160,
        "turn.event",
        _turn(turn_id, "transcribing", user_final=turn["final"], milestones={"stt_final": t0 + 1120}),
    )
    if layout.mode == "parallel":
        builder.emit(t0 + 1200, "frame.event", _emotion(turn_id, builder.next_id()))

    llm_start = t0 + 1300
    builder.emit(llm_start, "frame.event", _llm_boundary("LLMFullResponseStartFrame", layout, turn_id, builder.next_id()))
    builder.emit(
        llm_start,
        "metrics.event",
        {
            "processor_id": "proc_llm",
            "turn_id": turn_id,
            "kind": "ttfb",
            "value": 186.0,
            "unit": "ms",
            "extra": {"model": "agent"},
        },
    )
    builder.emit(llm_start, "turn.event", _turn(turn_id, "thinking", milestones={"llm_first_token": llm_start + 80}))
    for index, token in enumerate(turn["tokens"]):
        at = llm_start + 80 + index * 100
        builder.emit(at, "frame.event", _llm_token(token, layout, turn_id, builder.next_id()))
        builder.emit(at, "turn.event", _turn(turn_id, "thinking", llm_delta=token))
    llm_end = llm_start + 80 + len(turn["tokens"]) * 100 + 40
    builder.emit(llm_end, "frame.event", _llm_boundary("LLMFullResponseEndFrame", layout, turn_id, builder.next_id()))

    tts_start = llm_end + 80
    builder.emit(tts_start, "frame.event", _tts_boundary("TTSStartedFrame", layout, turn_id, builder.next_id(), "TTS 开始合成"))
    builder.emit(
        tts_start,
        "metrics.event",
        {"processor_id": "proc_tts", "turn_id": turn_id, "kind": "ttfb", "value": 96.0, "unit": "ms", "extra": {}},
    )
    builder.emit(tts_start, "turn.event", _turn(turn_id, "synthesizing", milestones={"tts_first_audio": tts_start + 120}))
    levels = [0.12, 0.28, 0.41, 0.5] if not turn["interrupt"] else [0.16, 0.34]
    for index, level in enumerate(levels):
        remaining = max(0, 18 - index * 4)
        tone = "warn" if level < 0.5 else "ok"
        status = "buffering" if level < 0.5 else "active"
        builder.emit(tts_start + 40 + index * 120, "processor.state", _sync_state(status, level, remaining, tone))

    if turn["interrupt"]:
        shock_at = tts_start + 40 + len(levels) * 120 + 60
        builder.emit(shock_at, "frame.event", _vad("VADUserStartedSpeakingFrame", turn_id, builder.next_id()))
        builder.shockwave(shock_at + 20, turn_id)
        done_at = shock_at + 20 + 4 * (len(upstream_hops(layout.chain)) + len(layout.extra_upstream)) + 30
        builder.emit(done_at, "processor.state", _sync_state("idle", 0, 0, "neutral"))
        builder.emit(done_at + 20, "turn.event", _turn(turn_id, "interrupted", interrupted=True, milestones={"turn_end": None}))
        return

    play = tts_start + 40 + len(levels) * 120 + 40
    builder.emit(play, "turn.event", _turn(turn_id, "assistant_speaking", milestones={"playback_start": play}))
    builder.emit_audio(play, 1400, layout.tts_edge, "TTSAudioRawFrame", "tts", 24000, turn_id, turn["phase"] + 0.5)
    for index, chunk in enumerate(turn["spoken"]):
        at = play + 160 + index * 320
        builder.emit(at, "frame.event", _tts_text(chunk, turn_id, builder.next_id()))
        builder.emit(at, "turn.event", _turn(turn_id, "assistant_speaking", tts_delta=chunk))
        builder.emit(at + 20, "processor.state", _sync_state("active", 0.5, max(0, 12 - (index + 1) * 4), "ok"))
    end = play + 1680
    builder.emit(end, "frame.event", _tts_boundary("TTSStoppedFrame", layout, turn_id, builder.next_id(), "TTS 合成结束"))
    builder.emit(end + 20, "processor.state", _sync_state("idle", 0, 0, "neutral"))
    builder.emit(end + 40, "turn.event", _turn(turn_id, "completed", milestones={"turn_end": end + 40}))
    builder.emit(
        end + 40,
        "metrics.event",
        {
            "processor_id": "proc_sync",
            "turn_id": turn_id,
            "kind": "e2e_latency_ms",
            "value": round(play - (t0 + 900), 1),
            "unit": "ms",
            "extra": {},
        },
    )


def upstream_hops(chain: list[str]) -> list[tuple[str, str]]:
    forward = list(zip(chain, chain[1:]))
    return [(dest, source) for source, dest in reversed(forward)]


def _node(
    node_id: str,
    name: str,
    display_name: str,
    class_name: str,
    role: str,
    *,
    internal: bool = False,
    group: str | None = None,
    branch: int | None = None,
    service: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": node_id,
        "name": name,
        "display_name": display_name,
        "class_name": class_name,
        "role": role,
        "is_internal": internal,
        "group_id": group,
        "branch_index": branch,
        "external_service_id": service,
        "meta": meta or {},
    }


def _edges(pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    return [
        {"id": f"edge_{source}_{dest}", "source_id": source, "target_id": dest, "kind": "pipeline"}
        for source, dest in pairs
    ]


def _turn(
    turn_id: int,
    phase: str,
    *,
    user_interim: str = "",
    user_final: str = "",
    llm_delta: str = "",
    tts_delta: str = "",
    interrupted: bool = False,
    milestones: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "phase": phase,
        "user_interim": user_interim,
        "user_final": user_final,
        "llm_text_delta": llm_delta,
        "tts_spoken_delta": tts_delta,
        "interrupted": interrupted,
        "milestones_ms": milestones or {},
    }


def _sync_state(status: str, preroll: float, remaining: int, tone: str) -> dict[str, Any]:
    return {
        "processor_id": "proc_sync",
        "status": status,
        "widgets": [
            {
                "key": "preroll",
                "label": "预缓冲",
                "type": "progress_bar",
                "value": preroll,
                "max": 0.5,
                "unit": "s",
                "tone": tone,
            },
            {
                "key": "remaining_chars",
                "label": "待播字幕",
                "type": "metric_pill",
                "value": remaining,
                "unit": "字",
                "tone": "info" if remaining else "neutral",
            },
        ],
    }


def _frame(
    *,
    frame_id: int,
    frame_class: str,
    mro: list[str],
    category: str,
    source_id: str,
    dest_id: str,
    turn_id: int,
    summary: str,
    fields: dict[str, Any],
    direction: str = "downstream",
    first_push: bool = True,
    interruptible: bool = True,
) -> dict[str, Any]:
    return {
        "frame_id": frame_id,
        "frame_name": f"{frame_class}#1",
        "frame_class": frame_class,
        "mro": mro,
        "category": category,
        "direction": direction,
        "source_id": source_id,
        "dest_id": dest_id,
        "first_push": first_push,
        "turn_id": turn_id,
        "pts_ns": None,
        "interruptible": interruptible,
        "queue_wait_ms": 0.35,
        "summary": summary[:120],
        "fields": fields,
    }


def _vad(frame_class: str, turn_id: int, frame_id: int) -> dict[str, Any]:
    label = "用户开始说话" if "Started" in frame_class else "用户停止说话"
    return _frame(
        frame_id=frame_id,
        frame_class=frame_class,
        mro=[frame_class, "SystemFrame", "Frame"],
        category="vad_turn",
        source_id="proc_user",
        dest_id="proc_llm",
        turn_id=turn_id,
        summary=label,
        fields={"start_secs": 0.2} if "Started" in frame_class else {"stop_secs": 0.8},
    )


def _transcript(frame_class: str, text: str, layout: Layout, turn_id: int, frame_id: int) -> dict[str, Any]:
    source_id, dest_id = layout.stt_edge
    return _frame(
        frame_id=frame_id,
        frame_class=frame_class,
        mro=[frame_class, "TextFrame", "DataFrame", "Frame"],
        category="stt",
        source_id=source_id,
        dest_id=dest_id,
        turn_id=turn_id,
        summary=text,
        fields={"text": text, "language": "zh", "user_id": ""},
    )


def _llm_boundary(frame_class: str, layout: Layout, turn_id: int, frame_id: int) -> dict[str, Any]:
    source_id, dest_id = layout.llm_edge
    return _frame(
        frame_id=frame_id,
        frame_class=frame_class,
        mro=[frame_class, "ControlFrame", "Frame"],
        category="llm",
        source_id=source_id,
        dest_id=dest_id,
        turn_id=turn_id,
        summary="LLM 开始" if "Start" in frame_class else "LLM 结束",
        fields={},
    )


def _llm_token(token: str, layout: Layout, turn_id: int, frame_id: int) -> dict[str, Any]:
    source_id, dest_id = layout.llm_edge
    return _frame(
        frame_id=frame_id,
        frame_class="LLMTextFrame",
        mro=["LLMTextFrame", "TextFrame", "DataFrame", "Frame"],
        category="llm",
        source_id=source_id,
        dest_id=dest_id,
        turn_id=turn_id,
        summary=token,
        fields={"text": token},
    )


def _tts_boundary(frame_class: str, layout: Layout, turn_id: int, frame_id: int, summary: str) -> dict[str, Any]:
    source_id, dest_id = layout.tts_edge
    return _frame(
        frame_id=frame_id,
        frame_class=frame_class,
        mro=[frame_class, "SystemFrame", "Frame"],
        category="tts",
        source_id=source_id,
        dest_id=dest_id,
        turn_id=turn_id,
        summary=summary,
        fields={},
    )


def _tts_text(text: str, turn_id: int, frame_id: int) -> dict[str, Any]:
    return _frame(
        frame_id=frame_id,
        frame_class="TTSTextFrame",
        mro=["TTSTextFrame", "TextFrame", "DataFrame", "Frame"],
        category="tts",
        source_id="proc_sync",
        dest_id="proc_out",
        turn_id=turn_id,
        summary=text,
        fields={"text": text},
    )


def _emotion(turn_id: int, frame_id: int) -> dict[str, Any]:
    return _frame(
        frame_id=frame_id,
        frame_class="EmotionScoreFrame",
        mro=["EmotionScoreFrame", "Frame"],
        category="custom",
        source_id="proc_emotion",
        dest_id="proc_psink",
        turn_id=turn_id,
        summary="emotion=neutral",
        fields={"label": "neutral", "score": 0.62},
    )


def _frame_total(events: list[dict[str, Any]]) -> int:
    total = 0
    for event in events:
        if event["type"] == "frame.event":
            total += 1
        elif event["type"] == "frame.batch":
            total += int(event["payload"].get("count") or 0)
    return total
