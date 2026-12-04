"""Topology discovery for linear pipelines and nested parallel branches."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import TextFrame
from pipecat.observers.base_observer import FramePushed
from pipecat.pipeline.parallel_pipeline import ParallelPipeline
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from pipecat_observatory_sdk.observer import ObservatoryObserver
from pipecat_observatory_sdk.topology import build_topology, discover_topology
from pipecat_observatory_sdk.transport import IngestTransport


class STTService(FrameProcessor):
    pass


class SenseVoiceSTTService(STTService):
    pass


class LLMService(FrameProcessor):
    pass


class AgentLLMService(LLMService):
    pass


class TTSService(FrameProcessor):
    pass


class QwenTTSService(TTSService):
    pass


class SmallWebRTCInputTransport(FrameProcessor):
    pass


class PlaybackSyncProcessor(FrameProcessor):
    pass


class DynamicToolProcessor(FrameProcessor):
    pass


def test_linear_pipeline_orders_nodes_and_infers_roles():
    incoming = SmallWebRTCInputTransport(name="In")
    stt = SenseVoiceSTTService(name="STT")
    llm = AgentLLMService(name="LLM")
    tts = QwenTTSService(name="TTS")
    sync = PlaybackSyncProcessor(name="Sync")
    pipeline = Pipeline([incoming, stt, llm, tts, sync])

    topology = discover_topology(
        pipeline,
        external_services=[
            {
                "id": "asr-sensevoice",
                "label": "ASR SenseVoice",
                "protocol": "ws",
                "address": "127.0.0.1:8101",
                "health_url": "http://127.0.0.1:8101/health",
                "bind_class_name": "SenseVoiceSTTService",
            }
        ],
    )

    user_nodes = [node["name"] for node in topology["nodes"] if node["name"] in {"In", "STT", "LLM", "TTS", "Sync"}]
    assert user_nodes == ["In", "STT", "LLM", "TTS", "Sync"]
    assert topology["groups"] == []

    roles = {node["name"]: node["role"] for node in topology["nodes"]}
    assert roles["In"] == "transport_in"
    assert roles["STT"] == "stt"
    assert roles["LLM"] == "llm"
    assert roles["TTS"] == "tts"
    assert roles["Sync"] == "sync"

    assert topology["nodes"][0]["class_name"] == "PipelineSource"
    assert topology["nodes"][0]["is_internal"] is True
    assert topology["nodes"][0]["role"] == "internal"
    assert topology["nodes"][-1]["class_name"] == "PipelineSink"
    assert topology["nodes"][-1]["is_internal"] is True

    ids = [node["id"] for node in topology["nodes"]]
    pairs = {(edge["source_id"], edge["target_id"]) for edge in topology["edges"]}
    for source_id, target_id in zip(ids, ids[1:]):
        assert (source_id, target_id) in pairs
    assert all(edge["kind"] == "pipeline" for edge in topology["edges"])

    stt_node = next(node for node in topology["nodes"] if node["name"] == "STT")
    assert stt_node["external_service_id"] == "asr-sensevoice"
    assert stt_node["meta"]["protocol"] == "ws"
    assert stt_node["meta"]["endpoint"] == "127.0.0.1:8101"
    assert topology["external_services"] == [
        {
            "id": "asr-sensevoice",
            "label": "ASR SenseVoice",
            "protocol": "ws",
            "address": "127.0.0.1:8101",
            "health_url": "http://127.0.0.1:8101/health",
        }
    ]


def test_parallel_pipeline_groups_branches_and_nested_fanout():
    before = FrameProcessor(name="Before")
    left_a = FrameProcessor(name="LeftA")
    inner_y = FrameProcessor(name="InnerY")
    inner_z = FrameProcessor(name="InnerZ")
    right = FrameProcessor(name="Right")
    inner = ParallelPipeline([inner_y], [inner_z])
    parallel = ParallelPipeline([left_a, inner], [right])
    pipeline = Pipeline([before, parallel])

    topology = discover_topology(pipeline)
    groups = topology["groups"]
    assert len(groups) == 2
    outer = next(group for group in groups if group["parent_group_id"] is None)
    nested = next(group for group in groups if group["parent_group_id"] == outer["id"])
    assert outer["kind"] == "parallel"
    assert nested["kind"] == "parallel"
    assert outer["label"].startswith("ParallelPipeline#")

    nodes = {node["name"]: node for node in topology["nodes"]}
    assert nodes["Before"]["group_id"] is None
    assert nodes["Before"]["branch_index"] is None
    assert nodes["LeftA"]["group_id"] == outer["id"]
    assert nodes["LeftA"]["branch_index"] == 0
    assert nodes["Right"]["group_id"] == outer["id"]
    assert nodes["Right"]["branch_index"] == 1
    assert nodes["InnerY"]["group_id"] == nested["id"]
    assert nodes["InnerY"]["branch_index"] == 0
    assert nodes["InnerZ"]["group_id"] == nested["id"]
    assert nodes["InnerZ"]["branch_index"] == 1

    internals = [node for node in topology["nodes"] if node["is_internal"]]
    assert internals
    assert {node["class_name"] for node in internals} <= {"PipelineSource", "PipelineSink"}
    assert all(node["role"] == "internal" for node in internals)

    outer_sources = [
        node
        for node in topology["nodes"]
        if node["class_name"] == "PipelineSource" and node["group_id"] == outer["id"]
    ]
    assert {node["branch_index"] for node in outer_sources} == {0, 1}
    for source in outer_sources:
        assert any(
            edge["source_id"] == nodes["Before"]["id"] and edge["target_id"] == source["id"]
            for edge in topology["edges"]
        )

    inner_sources = [
        node
        for node in topology["nodes"]
        if node["class_name"] == "PipelineSource" and node["group_id"] == nested["id"]
    ]
    assert {node["branch_index"] for node in inner_sources} == {0, 1}
    for source in inner_sources:
        assert any(
            edge["source_id"] == nodes["LeftA"]["id"] and edge["target_id"] == source["id"]
            for edge in topology["edges"]
        )

    branch_zero = next(node for node in outer_sources if node["branch_index"] == 0)
    assert any(
        edge["source_id"] == branch_zero["id"] and edge["target_id"] == nodes["LeftA"]["id"]
        for edge in topology["edges"]
    )


def test_runtime_unknown_processor_emits_topology_patch():
    known = FrameProcessor(name="Known")
    pipeline = Pipeline([known])
    graph = build_topology(pipeline)

    async def _hang(_url: str):
        await asyncio.Event().wait()

    async def _run():
        transport = IngestTransport("ws://127.0.0.1:9/api/v1/ingest", connect=_hang)
        observer = ObservatoryObserver(
            transport=transport,
            graph=graph,
            bot_name="bot",
            pipeline_name=pipeline.name,
            session_id="sess_test",
        )
        stranger = DynamicToolProcessor(name="DynamicToolProcessor#0")
        try:
            await observer.on_push_frame(
                FramePushed(
                    source=known,
                    destination=stranger,
                    frame=TextFrame(text="tool"),
                    direction=FrameDirection.DOWNSTREAM,
                    timestamp=0,
                    first_push=True,
                )
            )
            return transport.buffered_events()
        finally:
            await transport.aclose()

    events = asyncio.run(_run())
    patches = [event for event in events if event["type"] == "topology.patch"]
    assert len(patches) == 1
    payload = patches[0]["payload"]
    assert payload["add_groups"] == []
    assert [node["name"] for node in payload["add_nodes"]] == ["DynamicToolProcessor#0"]
    assert payload["add_nodes"][0]["role"] == "tool"
    assert payload["add_edges"][0]["kind"] == "dynamic"
    assert payload["add_edges"][0]["source_id"] == f"proc_{known.id}"
    assert payload["add_edges"][0]["target_id"] == payload["add_nodes"][0]["id"]
    assert patches[0]["v"] == 1
    assert patches[0]["seq"] == 1
