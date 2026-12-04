"""仿真通话应覆盖 8 节点管线、并行分支，以及打断冲击波。"""

from __future__ import annotations

from observatory_server.demo_generator import build_demo_events


def _interruptions(events: list[dict]) -> list[dict]:
    return [
        event
        for event in events
        if event["type"] == "frame.event" and event["payload"].get("frame_class") == "InterruptionFrame"
    ]


def _assert_common_call_shape(events: list[dict]) -> None:
    assert events[0]["type"] == "session.hello"
    assert events[-1]["type"] == "session.bye"
    assert events[-1]["mono_ms"] == 20000
    assert events[-1]["payload"]["duration_ms"] == 20000
    seqs = [event["seq"] for event in events]
    assert seqs == list(range(1, len(events) + 1))
    assert all(event["v"] == 1 for event in events)
    assert len({event["session_id"] for event in events}) == 1

    completed = {
        event["payload"]["turn_id"]
        for event in events
        if event["type"] == "turn.event" and event["payload"]["phase"] == "completed"
    }
    interrupted = {
        event["payload"]["turn_id"]
        for event in events
        if event["type"] == "turn.event" and event["payload"]["phase"] == "interrupted"
    }
    assert completed == {1, 3}
    assert interrupted == {2}

    interims = [
        event["payload"]["fields"]["text"]
        for event in events
        if event["type"] == "frame.event" and event["payload"].get("frame_class") == "InterimTranscriptionFrame"
    ]
    finals = [
        event["payload"]["fields"]["text"]
        for event in events
        if event["type"] == "frame.event" and event["payload"].get("frame_class") == "TranscriptionFrame"
    ]
    assert len(interims) >= 4
    assert any(text and text != finals[0] for text in interims)
    assert "明天北京天气怎么样？" in finals

    llm_frames = [
        event
        for event in events
        if event["type"] == "frame.event" and event["payload"].get("frame_class") == "LLMTextFrame"
    ]
    assert len(llm_frames) >= 8
    assert all(event["payload"]["category"] == "llm" for event in llm_frames)

    rms_values = [
        event["payload"]["rms"]
        for event in events
        if event["type"] == "frame.batch" and event["payload"].get("frame_class") == "InputAudioRawFrame"
    ]
    assert len(rms_values) >= 12
    assert max(rms_values) - min(rms_values) > 0.3
    assert all(0 < value <= 1 for value in rms_values)
    assert all("audio" not in event["payload"] for event in events if event["type"] == "frame.batch")

    prerolls = []
    remaining = []
    for event in events:
        if event["type"] != "processor.state" or event["payload"]["processor_id"] != "proc_sync":
            continue
        widgets = {widget["key"]: widget for widget in event["payload"]["widgets"]}
        prerolls.append(widgets["preroll"]["value"])
        remaining.append(widgets["remaining_chars"]["value"])
        assert widgets["preroll"]["max"] == 0.5
        assert widgets["preroll"]["type"] == "progress_bar"
        assert widgets["preroll"]["unit"] == "s"
    assert 0.5 in prerolls
    assert any(value < 0.5 for value in prerolls)
    assert prerolls[-1] == 0 or 0 in prerolls[prerolls.index(0.5) :]
    assert any(value > 0 for value in remaining)

    hops = _interruptions(events)
    assert hops
    frame_ids = {hop["payload"]["frame_id"] for hop in hops}
    assert len(frame_ids) == 1
    assert all(hop["payload"]["direction"] == "upstream" for hop in hops)
    assert all(hop["payload"]["category"] == "control" for hop in hops)
    assert hops[0]["payload"]["first_push"] is True
    assert any(hop["payload"]["first_push"] is False for hop in hops[1:])
    assert "proc_sync" in {hops[0]["payload"]["source_id"], *{hop["payload"]["dest_id"] for hop in hops}}


def test_linear_demo_matches_project_pipeline():
    events = build_demo_events(topology_mode="linear", session_id="sess_demo_linear")
    _assert_common_call_shape(events)
    hello = events[0]["payload"]
    assert hello["bot_name"] == "audio-platform-bot"
    assert hello["pipeline_name"] == "SmallWebRTC-Voice-Pipeline"
    assert hello["topology"]["groups"] == []
    nodes = hello["topology"]["nodes"]
    assert [node["class_name"] for node in nodes] == [
        "SmallWebRTCInputTransport",
        "SenseVoiceSTTService",
        "LLMUserAggregator",
        "OpenAILLMService",
        "Qwen3OmniTTSService",
        "PlaybackSyncProcessor",
        "SmallWebRTCOutputTransport",
        "LLMAssistantAggregator",
    ]
    assert [node["role"] for node in nodes] == [
        "transport_in",
        "stt",
        "aggregator",
        "llm",
        "tts",
        "sync",
        "transport_out",
        "aggregator",
    ]
    assert all(node["is_internal"] is False for node in nodes)
    ids = [node["id"] for node in nodes]
    expected = [(dst, src) for src, dst in zip(ids, ids[1:])]
    expected.reverse()
    actual = [(hop["payload"]["source_id"], hop["payload"]["dest_id"]) for hop in _interruptions(events)]
    assert actual == expected
    services = {item["id"]: item for item in hello["topology"]["external_services"]}
    assert services["asr-sensevoice"]["health_url"] == "http://127.0.0.1:8101/health"
    assert services["llm-agent"]["address"] == "127.0.0.1:8103"
    assert services["tts-omni"]["address"] == "127.0.0.1:8091"


def test_parallel_demo_adds_a_branch_without_dropping_the_spine():
    events = build_demo_events(topology_mode="parallel", session_id="sess_demo_parallel")
    _assert_common_call_shape(events)
    topology = events[0]["payload"]["topology"]
    assert topology["groups"][0]["kind"] == "parallel"
    assert topology["groups"][0]["label"] == "ParallelPipeline#0"
    classes = {node["class_name"] for node in topology["nodes"]}
    assert "PlaybackSyncProcessor" in classes
    assert "PipelineSource" in classes
    assert "PipelineSink" in classes
    emotion = next(node for node in topology["nodes"] if node["id"] == "proc_emotion")
    assert emotion["branch_index"] == 1
    assert emotion["group_id"] == "grp_parallel_1"
    assert emotion["role"] == "custom"
    internals = [node for node in topology["nodes"] if node["is_internal"]]
    assert internals
    assert all(node["role"] == "internal" for node in internals)
    hops = _interruptions(events)
    touched = {hop["payload"]["source_id"] for hop in hops} | {hop["payload"]["dest_id"] for hop in hops}
    assert "proc_emotion" in touched
    assert "proc_sync" in touched
    branch_frames = [
        event
        for event in events
        if event["type"] == "frame.event" and event["payload"].get("source_id") == "proc_emotion"
    ]
    assert branch_frames
    assert branch_frames[0]["payload"]["category"] == "custom"


def test_demo_endpoint_persists_a_finished_call(client):
    started = client.post("/api/v1/demo/start", json={"topology_mode": "parallel", "speed": 0})
    assert started.status_code == 200
    body = started.json()
    assert body["status"] == "finished"
    assert body["topology_mode"] == "parallel"
    session_id = body["session_id"]

    detail = client.get(f"/api/v1/sessions/{session_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "ended"
    assert detail.json()["topology"]["groups"][0]["kind"] == "parallel"
    replay = client.get(f"/api/v1/sessions/{session_id}/events", params={"limit": 5000}).json()
    assert replay["events"][0]["type"] == "session.hello"
    assert replay["events"][-1]["type"] == "session.bye"
    assert any(
        event["type"] == "frame.event" and event["payload"].get("frame_class") == "InterruptionFrame"
        for event in replay["events"]
    )

    linear = client.post("/api/v1/demo/start", json={"topology_mode": "linear", "speed": 0})
    assert linear.status_code == 200
    rejected = client.post("/api/v1/demo/start", json={"topology_mode": "mesh"})
    assert rejected.status_code == 422


def test_rms_pulse_is_not_a_flat_line():
    events = build_demo_events(topology_mode="linear", session_id="sess_rms")
    series = [
        event["payload"]["rms"]
        for event in events
        if event["type"] == "frame.batch" and event["payload"]["category"] == "audio_in"
    ]
    deltas = [abs(right - left) for left, right in zip(series, series[1:])]
    assert max(deltas) > 0.05
