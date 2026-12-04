"""JSONL 录制、过滤回放，以及历史会话上限清理。"""

from __future__ import annotations

from tests.conftest import envelope, hello_payload


def _ingest_script(client, session_id: str, *, ts0: int = 1_700_000_000_000_000_000):
    events = [
        envelope("session.hello", session_id, 1, hello_payload(), mono_ms=0, ts_ns=ts0),
        envelope(
            "frame.event",
            session_id,
            2,
            {"frame_class": "TranscriptionFrame", "category": "stt", "direction": "downstream", "turn_id": 1, "summary": "甲"},
            mono_ms=10,
            ts_ns=ts0 + 1,
        ),
        envelope(
            "frame.event",
            session_id,
            3,
            {"frame_class": "LLMTextFrame", "category": "llm", "direction": "downstream", "turn_id": 1, "summary": "乙"},
            mono_ms=20,
            ts_ns=ts0 + 2,
        ),
        envelope(
            "turn.event",
            session_id,
            4,
            {
                "turn_id": 1,
                "phase": "completed",
                "user_final": "甲",
                "llm_text_delta": "乙",
                "tts_spoken_delta": "",
                "interrupted": False,
                "milestones_ms": {"turn_end": 20},
            },
            mono_ms=30,
            ts_ns=ts0 + 3,
        ),
        envelope(
            "frame.event",
            session_id,
            5,
            {"frame_class": "TranscriptionFrame", "category": "stt", "direction": "downstream", "turn_id": 2, "summary": "丙"},
            mono_ms=40,
            ts_ns=ts0 + 4,
        ),
        envelope(
            "session.bye",
            session_id,
            6,
            {"reason": "client_disconnected", "duration_ms": 40, "total_turns": 2, "total_frames": 3, "dropped_telemetry": 0},
            mono_ms=40,
            ts_ns=ts0 + 5,
        ),
    ]
    with client.websocket_connect("/api/v1/ingest") as ingest:
        for event in events:
            ingest.send_json(event)


def test_jsonl_replay_filters_and_pagination(client, settings):
    _ingest_script(client, "sess_replay")

    jsonl = settings.data_dir / "sessions" / "sess_replay.jsonl"
    assert jsonl.is_file()
    lines = [line for line in jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 6

    listed = client.get("/api/v1/sessions", params={"status": "ended", "limit": 10, "offset": 0})
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    assert body["items"][0]["session_id"] == "sess_replay"
    assert body["items"][0]["status"] == "ended"
    assert body["items"][0]["event_count"] == 6

    detail = client.get("/api/v1/sessions/sess_replay").json()
    assert detail["turns"][0]["user_final"] == "甲"
    assert detail["turns"][0]["llm_text"] == "乙"
    assert detail["stats"]["total_frames"] == 3
    assert detail["bye"]["reason"] == "client_disconnected"

    page = client.get("/api/v1/sessions/sess_replay/events", params={"from_seq": 2, "limit": 2}).json()
    assert [event["seq"] for event in page["events"]] == [2, 3]
    assert page["has_more"] is True
    assert page["next_seq"] == 4

    rest = client.get("/api/v1/sessions/sess_replay/events", params={"from_seq": page["next_seq"], "limit": 10}).json()
    assert [event["seq"] for event in rest["events"]] == [4, 5, 6]
    assert rest["has_more"] is False

    stt = client.get("/api/v1/sessions/sess_replay/events", params={"categories": "stt", "limit": 50}).json()
    assert [event["seq"] for event in stt["events"]] == [2, 5]

    turn2 = client.get("/api/v1/sessions/sess_replay/events", params={"turn_id": 2, "limit": 50}).json()
    assert [event["seq"] for event in turn2["events"]] == [5]

    missing = client.get("/api/v1/sessions/does-not-exist")
    assert missing.status_code == 404


def test_ring_buffer_does_not_limit_jsonl_replay(tmp_path):
    from fastapi.testclient import TestClient

    from observatory_server.config import Settings
    from observatory_server.main import create_app

    settings = Settings(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        web_dist=tmp_path / "dist",
        event_ring_size=3,
        health_enabled=False,
    )
    app = create_app(settings)
    with TestClient(app) as local:
        with local.websocket_connect("/api/v1/ingest") as ingest:
            ingest.send_json(envelope("session.hello", "sess_ring", 1, hello_payload()))
            for seq in range(2, 8):
                ingest.send_json(
                    envelope(
                        "frame.event",
                        "sess_ring",
                        seq,
                        {"frame_class": "HeartbeatFrame", "category": "metrics", "direction": "downstream"},
                    )
                )
        with local.websocket_connect("/api/v1/stream") as stream:
            stream.send_json({"action": "subscribe", "session_id": "sess_ring", "include_history": True})
            sync = stream.receive_json()
            assert [event["seq"] for event in sync["recent_events"]] == [5, 6, 7]

        replay = local.get("/api/v1/sessions/sess_ring/events", params={"limit": 20}).json()
        assert [event["seq"] for event in replay["events"]] == [1, 2, 3, 4, 5, 6, 7]


def test_retention_keeps_only_the_newest_historical_sessions(tmp_path):
    from fastapi.testclient import TestClient

    from observatory_server.config import Settings
    from observatory_server.main import create_app

    settings = Settings(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        web_dist=tmp_path / "dist",
        max_sessions=3,
        health_enabled=False,
    )
    app = create_app(settings)
    with TestClient(app) as local:
        base = 1_700_000_000_000_000_000
        for index in range(4):
            session_id = f"sess_old_{index}"
            with local.websocket_connect("/api/v1/ingest") as ingest:
                ingest.send_json(
                    envelope("session.hello", session_id, 1, hello_payload(), ts_ns=base + index * 10)
                )
                ingest.send_json(
                    envelope(
                        "session.bye",
                        session_id,
                        2,
                        {"reason": "done", "duration_ms": 1, "total_turns": 0, "total_frames": 0, "dropped_telemetry": 0},
                        ts_ns=base + index * 10 + 1,
                    )
                )

        listed = local.get("/api/v1/sessions", params={"limit": 20}).json()
        kept = [item["session_id"] for item in listed["items"]]
        assert listed["total"] == 3
        assert "sess_old_0" not in kept
        assert kept == ["sess_old_3", "sess_old_2", "sess_old_1"]
        assert not (settings.data_dir / "sessions" / "sess_old_0.jsonl").exists()
        assert local.get("/api/v1/sessions/sess_old_0").status_code == 404
        assert (settings.data_dir / "sessions" / "sess_old_3.jsonl").is_file()


def test_restart_closes_orphaned_active_sessions(tmp_path):
    from fastapi.testclient import TestClient

    from observatory_server.config import Settings
    from observatory_server.main import create_app

    settings = Settings(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        web_dist=tmp_path / "dist",
        health_enabled=False,
    )
    with TestClient(create_app(settings)) as local:
        with local.websocket_connect("/api/v1/ingest") as ingest:
            ingest.send_json(envelope("session.hello", "sess_orphan", 1, hello_payload(), ts_ns=1_900_000_000_000_000_000))
        assert local.get("/api/v1/health").json()["active_sessions"] == 1

    with TestClient(create_app(settings)) as restarted:
        detail = restarted.get("/api/v1/sessions/sess_orphan").json()
        assert detail["status"] == "ended"
        assert detail["bye"]["reason"] == "server_restart"
        assert restarted.get("/api/v1/health").json()["active_sessions"] == 0


def test_active_sessions_are_not_pruned(tmp_path):
    from fastapi.testclient import TestClient

    from observatory_server.config import Settings
    from observatory_server.main import create_app

    settings = Settings(
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        web_dist=tmp_path / "dist",
        max_sessions=3,
        health_enabled=False,
    )
    with TestClient(create_app(settings)) as local:
        base = 1_800_000_000_000_000_000
        with local.websocket_connect("/api/v1/ingest") as ingest:
            ingest.send_json(envelope("session.hello", "sess_live_a", 1, hello_payload(), ts_ns=base))
            ingest.send_json(envelope("session.hello", "sess_live_b", 1, hello_payload(), ts_ns=base + 10))
            ingest.send_json(envelope("session.hello", "sess_ended_old", 1, hello_payload(), ts_ns=base + 20))
            ingest.send_json(
                envelope(
                    "session.bye",
                    "sess_ended_old",
                    2,
                    {"reason": "done", "duration_ms": 1, "total_turns": 0, "total_frames": 0, "dropped_telemetry": 0},
                    ts_ns=base + 21,
                )
            )
            ingest.send_json(envelope("session.hello", "sess_ended_new", 1, hello_payload(), ts_ns=base + 30))
            ingest.send_json(
                envelope(
                    "session.bye",
                    "sess_ended_new",
                    2,
                    {"reason": "done", "duration_ms": 1, "total_turns": 0, "total_frames": 0, "dropped_telemetry": 0},
                    ts_ns=base + 31,
                )
            )

        kept = [item["session_id"] for item in local.get("/api/v1/sessions").json()["items"]]
        assert "sess_live_a" in kept
        assert "sess_live_b" in kept
        assert "sess_ended_new" in kept
        assert "sess_ended_old" not in kept
        health = local.get("/api/v1/health").json()
        assert health == {"status": "ok", "active_sessions": 2}
