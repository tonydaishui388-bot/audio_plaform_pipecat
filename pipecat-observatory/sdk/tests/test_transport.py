"""Backpressure must not block, and disconnects must not escape the sender."""

from __future__ import annotations

import asyncio
import json
import time

from pipecat.frames.frames import TextFrame
from pipecat.observers.base_observer import FramePushed
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from pipecat_observatory_sdk import attach_observatory, emit_processor_state
from pipecat_observatory_sdk.observer import ObservatoryObserver
from pipecat_observatory_sdk.topology import build_topology
from pipecat_observatory_sdk.transport import IngestTransport


def test_full_queue_drops_without_blocking():
    transport = IngestTransport("ws://127.0.0.1:9/api/v1/ingest", maxsize=8)
    started = time.perf_counter()
    for index in range(1000):
        transport.publish({"i": index})
    elapsed = time.perf_counter() - started

    assert elapsed < 0.1
    assert transport.dropped_telemetry == 992
    assert len(transport.buffered_events()) == 8
    assert transport.buffered_events()[0]["i"] == 0
    assert transport.buffered_events()[-1]["i"] == 7


def test_connect_and_send_failures_retry_without_leaking():
    async def _run():
        script = _ScriptedSocket()
        transport = IngestTransport(
            "ws://observatory.invalid/api/v1/ingest",
            connect=script.connect,
            backoff_initial=0.01,
            backoff_max=0.02,
        )
        transport.ensure_started()
        event = {"v": 1, "type": "session.hello", "payload": {"bot_name": "bot"}}
        assert transport.publish(event) is True
        deadline = time.perf_counter() + 2.0
        while not script.sent and time.perf_counter() < deadline:
            await asyncio.sleep(0.01)
        task = transport._task
        await transport.aclose()
        assert script.connect_attempts >= 3
        assert script.sent == [json.dumps(event, separators=(",", ":"))]
        assert task is not None
        assert task.cancelled() or task.exception() is None

    asyncio.run(_run())


def test_observer_push_drops_on_full_queue_without_blocking():
    async def _run():
        gate = asyncio.Event()

        async def _blocked(_url: str):
            await gate.wait()
            raise ConnectionError("stopped")

        transport = IngestTransport(
            "ws://127.0.0.1:9/api/v1/ingest",
            maxsize=1,
            connect=_blocked,
            backoff_initial=0.01,
            backoff_max=0.02,
        )
        pipeline = Pipeline([FrameProcessor(name="Only")])
        observer = ObservatoryObserver(
            transport=transport,
            graph=build_topology(pipeline),
            bot_name="bot",
            pipeline_name="pipe",
            session_id="sess_queue",
        )
        transport.ensure_started()
        assert transport.publish({"pad": True}) is True
        started = time.perf_counter()
        await observer.on_push_frame(
            FramePushed(
                source=FrameProcessor(name="Src"),
                destination=FrameProcessor(name="Dst"),
                frame=TextFrame(text="hello"),
                direction=FrameDirection.DOWNSTREAM,
                timestamp=0,
                first_push=True,
            )
        )
        elapsed = time.perf_counter() - started
        dropped = transport.dropped_telemetry
        gate.set()
        await transport.aclose()
        assert elapsed < 0.1
        assert dropped >= 1

    asyncio.run(_run())


def test_attach_observatory_queues_hello_and_processor_state():
    processor = FrameProcessor(name="Playback")
    pipeline = Pipeline([processor])
    handle = attach_observatory(
        pipeline,
        url="ws://127.0.0.1:9/api/v1/ingest",
        bot_name="audio-platform-bot",
    )
    try:
        emit_processor_state(
            processor,
            "buffering",
            [
                {
                    "key": "preroll",
                    "label": "预缓冲",
                    "type": "progress_bar",
                    "value": 0.34,
                    "max": 0.5,
                    "unit": "s",
                    "tone": "warn",
                }
            ],
        )
        events = handle.transport.buffered_events()
        assert events[0]["type"] == "session.hello"
        assert events[0]["v"] == 1
        assert events[0]["seq"] == 1
        assert events[0]["payload"]["bot_name"] == "audio-platform-bot"
        assert any(node["name"] == "Playback" for node in events[0]["payload"]["topology"]["nodes"])
        assert events[1]["type"] == "processor.state"
        assert events[1]["payload"]["processor_id"] == f"proc_{processor.id}"
        assert events[1]["payload"]["status"] == "buffering"
        assert events[1]["payload"]["widgets"][0]["label"] == "预缓冲"
        assert events[1]["payload"]["widgets"][0]["value"] == 0.34
    finally:
        handle.close()


class _ScriptedSocket:
    def __init__(self) -> None:
        self.connect_attempts = 0
        self.sent: list[str] = []

    async def connect(self, _url: str):
        self.connect_attempts += 1
        if self.connect_attempts == 1:
            raise ConnectionError("down")
        if self.connect_attempts == 2:
            return _ResetOnce(self)
        return _RecordingSocket(self)


class _ResetOnce:
    def __init__(self, script: _ScriptedSocket):
        self._script = script
        self._failed = False

    async def send(self, _data: str) -> None:
        if not self._failed:
            self._failed = True
            raise ConnectionError("reset")
        self._script.sent.append(_data)

    async def close(self) -> None:
        return None


class _RecordingSocket:
    def __init__(self, script: _ScriptedSocket):
        self._script = script

    async def send(self, data: str) -> None:
        self._script.sent.append(data)

    async def close(self) -> None:
        return None
