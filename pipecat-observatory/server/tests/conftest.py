"""观测后端测试夹具。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from observatory_server.config import Settings
from observatory_server.main import create_app


def envelope(
    event_type: str,
    session_id: str,
    seq: int,
    payload: dict,
    *,
    mono_ms: float = 0.0,
    ts_ns: int | None = None,
) -> dict:
    return {
        "v": 1,
        "type": event_type,
        "session_id": session_id,
        "seq": seq,
        "ts_ns": 1_700_000_000_000_000_000 + seq if ts_ns is None else ts_ns,
        "mono_ms": mono_ms,
        "payload": payload,
    }


def hello_payload(name: str = "SmallWebRTC-Voice-Pipeline") -> dict:
    return {
        "bot_name": "audio-platform-bot",
        "bot_instance": "127.0.0.1:8104",
        "pipeline_name": name,
        "tags": {"tts_service": "qwen3-omni", "llm_model": "agent"},
        "topology": {
            "groups": [],
            "nodes": [
                {
                    "id": "proc_in",
                    "name": "SmallWebRTCInputTransport#0",
                    "display_name": "WebRTC Input",
                    "class_name": "SmallWebRTCInputTransport",
                    "role": "transport_in",
                    "is_internal": False,
                    "group_id": None,
                    "branch_index": None,
                    "external_service_id": None,
                    "meta": {},
                }
            ],
            "edges": [],
            "external_services": [
                {
                    "id": "custom-probe",
                    "label": "Custom Probe",
                    "protocol": "http",
                    "address": "127.0.0.1:9",
                    "health_url": "http://127.0.0.1:9/health",
                }
            ],
        },
    }


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8200,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        web_dist=tmp_path / "missing-dist",
        max_sessions=50,
        event_ring_size=2000,
        health_enabled=False,
        health_interval_s=3.0,
        health_timeout_s=1.5,
    )


@pytest.fixture
def app(settings: Settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client
