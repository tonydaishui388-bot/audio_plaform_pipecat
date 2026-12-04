"""WS Ingest 写入后，Stream 订阅者应收到快照与后续广播。"""

from __future__ import annotations

from tests.conftest import envelope, hello_payload


def test_new_subscriber_gets_sync_then_live_events(client):
    with client.websocket_connect("/api/v1/stream") as stream:
        stream.send_json({"action": "subscribe", "session_id": "latest", "include_history": True})
        sync = stream.receive_json()
        assert sync["type"] == "stream.sync"
        assert sync["session"] is None
        assert sync["recent_events"] == []

        with client.websocket_connect("/api/v1/ingest") as ingest:
            hello = envelope("session.hello", "sess_a", 1, hello_payload(), mono_ms=0)
            ingest.send_json(hello)
            followed = stream.receive_json()
            assert followed["type"] == "stream.sync"
            assert followed["session"]["session_id"] == "sess_a"
            assert followed["session"]["topology"]["nodes"][0]["id"] == "proc_in"
            assert [item["seq"] for item in followed["recent_events"]] == [1]

            frame = envelope(
                "frame.event",
                "sess_a",
                2,
                {
                    "frame_id": 11,
                    "frame_name": "TranscriptionFrame#1",
                    "frame_class": "TranscriptionFrame",
                    "mro": ["TranscriptionFrame", "TextFrame", "DataFrame", "Frame"],
                    "category": "stt",
                    "direction": "downstream",
                    "source_id": "proc_stt",
                    "dest_id": "proc_user",
                    "first_push": True,
                    "turn_id": 1,
                    "summary": "你好",
                    "fields": {"text": "你好"},
                },
                mono_ms=120,
            )
            ingest.send_json(frame)
            live = stream.receive_json()
            assert live["type"] == "frame.event"
            assert live["session_id"] == "sess_a"
            assert live["seq"] == 2
            assert live["payload"]["summary"] == "你好"


def test_latest_follows_the_newest_session(client):
    with client.websocket_connect("/api/v1/stream") as stream:
        stream.send_json({"action": "subscribe", "session_id": "latest", "include_history": True})
        assert stream.receive_json()["session"] is None

        with client.websocket_connect("/api/v1/ingest") as ingest:
            ingest.send_json(envelope("session.hello", "sess_a", 1, hello_payload("A")))
            assert stream.receive_json()["session"]["session_id"] == "sess_a"

            ingest.send_json(envelope("session.hello", "sess_b", 1, hello_payload("B")))
            switched = stream.receive_json()
            assert switched["type"] == "stream.sync"
            assert switched["session"]["session_id"] == "sess_b"

            ingest.send_json(
                envelope("frame.event", "sess_a", 2, {"category": "custom", "frame_class": "Other", "direction": "downstream"})
            )
            ingest.send_json(
                envelope(
                    "frame.event",
                    "sess_b",
                    2,
                    {"category": "llm", "frame_class": "LLMTextFrame", "direction": "downstream", "summary": "B"},
                )
            )
            nxt = stream.receive_json()
            assert nxt["session_id"] == "sess_b"
            assert nxt["payload"]["summary"] == "B"


def test_specific_subscription_ignores_other_sessions(client):
    with client.websocket_connect("/api/v1/ingest") as ingest:
        ingest.send_json(envelope("session.hello", "sess_a", 1, hello_payload("A")))
        ingest.send_json(envelope("session.hello", "sess_b", 1, hello_payload("B")))

    with client.websocket_connect("/api/v1/stream") as stream:
        stream.send_json({"action": "subscribe", "session_id": "sess_a", "include_history": False})
        sync = stream.receive_json()
        assert sync["type"] == "stream.sync"
        assert sync["session"]["session_id"] == "sess_a"
        assert sync["recent_events"] == []

        with client.websocket_connect("/api/v1/ingest") as ingest:
            ingest.send_json(
                envelope("frame.event", "sess_b", 2, {"category": "llm", "frame_class": "LLMTextFrame", "summary": "nope"})
            )
            ingest.send_json(
                envelope("frame.event", "sess_a", 2, {"category": "stt", "frame_class": "TranscriptionFrame", "summary": "yes"})
            )
            live = stream.receive_json()
            assert live["session_id"] == "sess_a"
            assert live["payload"]["summary"] == "yes"


def test_invalid_envelope_is_rejected_and_not_broadcast(client):
    with client.websocket_connect("/api/v1/stream") as stream:
        stream.send_json({"action": "subscribe", "session_id": "latest", "include_history": True})
        assert stream.receive_json()["type"] == "stream.sync"

        with client.websocket_connect("/api/v1/ingest") as ingest:
            bad = envelope("frame.event", "sess_bad", 1, {"category": "custom"})
            bad["v"] = 2
            ingest.send_json(bad)
            error = ingest.receive_json()
            assert error["type"] == "error"
            assert "v" in error["detail"]

            ingest.send_json(envelope("session.hello", "sess_ok", 1, hello_payload()))
            sync = stream.receive_json()
            assert sync["type"] == "stream.sync"
            assert sync["session"]["session_id"] == "sess_ok"


def test_topology_patch_merges_into_session_snapshot(client):
    with client.websocket_connect("/api/v1/ingest") as ingest:
        ingest.send_json(envelope("session.hello", "sess_patch", 1, hello_payload()))
        ingest.send_json(
            envelope(
                "topology.patch",
                "sess_patch",
                2,
                {
                    "add_groups": [],
                    "add_nodes": [
                        {
                            "id": "proc_999",
                            "name": "DynamicToolProcessor#0",
                            "display_name": "Dynamic Tool",
                            "class_name": "DynamicToolProcessor",
                            "role": "tool",
                            "is_internal": False,
                            "group_id": None,
                            "branch_index": None,
                            "external_service_id": None,
                            "meta": {},
                        }
                    ],
                    "add_edges": [
                        {"id": "edge_in_999", "source_id": "proc_in", "target_id": "proc_999", "kind": "dynamic"}
                    ],
                    "update_nodes": [{"id": "proc_in", "status": "error", "detail": "WebSocket disconnected"}],
                },
            )
        )

    detail = client.get("/api/v1/sessions/sess_patch").json()
    nodes = {node["id"]: node for node in detail["topology"]["nodes"]}
    assert nodes["proc_999"]["role"] == "tool"
    assert nodes["proc_in"]["status"] == "error"
    assert nodes["proc_in"]["detail"] == "WebSocket disconnected"
    assert detail["topology"]["edges"][0]["kind"] == "dynamic"


def test_subscriber_queue_drops_the_oldest_message(tmp_path):
    import asyncio

    from observatory_server.hub import SessionHub, Subscriber
    from observatory_server.store import RecordingStore

    hub = SessionHub(RecordingStore(tmp_path / "data"), ring_size=8)
    subscriber = Subscriber(ws=None, queue=asyncio.Queue(maxsize=1))
    hub.offer(subscriber, {"n": 1})
    hub.offer(subscriber, {"n": 2})
    assert subscriber.dropped == 1
    assert subscriber.queue.get_nowait() == {"n": 2}


def test_two_subscribers_both_receive_the_same_event(client):
    with client.websocket_connect("/api/v1/stream") as first, client.websocket_connect("/api/v1/stream") as second:
        first.send_json({"action": "subscribe", "session_id": "sess_fan", "include_history": True})
        second.send_json({"action": "subscribe", "session_id": "sess_fan", "include_history": True})
        assert first.receive_json()["type"] == "stream.sync"
        assert second.receive_json()["type"] == "stream.sync"
        with client.websocket_connect("/api/v1/ingest") as ingest:
            ingest.send_json(envelope("session.hello", "sess_fan", 1, hello_payload()))
            assert first.receive_json()["type"] == "session.hello"
            assert second.receive_json()["type"] == "session.hello"
