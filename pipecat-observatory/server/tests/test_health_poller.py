"""外部服务探活：周期与超时配置、异常降级，以及全局广播。"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from observatory_server.config import Settings
from observatory_server.health_poller import HealthPoller, default_fetch
from observatory_server.hub import SessionHub
from observatory_server.store import RecordingStore


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "OBSERVATORY_HOST",
        "OBSERVATORY_PORT",
        "OBSERVATORY_DATA_DIR",
        "OBSERVATORY_CONFIG_DIR",
        "OBSERVATORY_MAX_SESSIONS",
        "OBSERVATORY_HEALTH_INTERVAL",
        "OBSERVATORY_HEALTH_TIMEOUT",
        "OBSERVATORY_EVENT_RING",
        "OBSERVATORY_HEALTH_ENABLED",
        "OBSERVATORY_WEB_DIST",
    ):
        monkeypatch.delenv(key, raising=False)
    settings = Settings.from_env()
    assert settings.host == "0.0.0.0"
    assert settings.port == 8200
    assert settings.max_sessions == 50
    assert settings.event_ring_size == 2000
    assert settings.health_interval_s == 3
    assert settings.health_timeout_s == 1.5


def test_probe_degrades_exceptions_without_dropping_siblings(tmp_path):
    async def scenario():
        store = RecordingStore(tmp_path / "data", max_sessions=50)
        store.open()
        hub = SessionHub(store, ring_size=20)
        seen: list[float] = []

        async def fetch(url: str, timeout: float) -> int:
            seen.append(timeout)
            if url.endswith("/ok"):
                return 200
            if url.endswith("/slow"):
                raise TimeoutError("probe timed out")
            raise httpx.ConnectError("connection refused")

        poller = HealthPoller(
            hub,
            interval_s=3,
            timeout_s=1.5,
            services=[
                {"id": "ok-svc", "label": "OK", "address": "127.0.0.1:1", "health_url": "http://svc/ok"},
                {"id": "slow-svc", "label": "Slow", "address": "127.0.0.1:2", "health_url": "http://svc/slow"},
                {"id": "down-svc", "label": "Down", "address": "127.0.0.1:3", "health_url": "http://svc/down"},
            ],
            fetch=fetch,
        )
        results = await poller.probe_once()
        store.close()
        return results

    results = {item["id"]: item for item in asyncio.run(scenario())}
    assert set(results) == {"ok-svc", "slow-svc", "down-svc"}
    assert results["ok-svc"]["status"] == "ok"
    assert results["ok-svc"]["http_status"] == 200
    assert results["ok-svc"]["latency_ms"] >= 0
    assert results["slow-svc"]["status"] == "error"
    assert results["slow-svc"]["http_status"] is None
    assert "TimeoutError" in results["slow-svc"]["detail"] or "timed out" in results["slow-svc"]["detail"]
    assert results["down-svc"]["status"] == "error"
    assert results["down-svc"]["detail"]


def test_default_fetch_timeout_and_connection_error():
    async def scenario():
        async def hang(reader, writer):
            try:
                await reader.read(65536)
                await reader.read(65536)
            finally:
                writer.close()

        server = await asyncio.start_server(hang, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            with pytest.raises(httpx.TimeoutException):
                await default_fetch(f"http://127.0.0.1:{port}/health", 0.3)
            with pytest.raises(httpx.HTTPError):
                await default_fetch("http://127.0.0.1:1/health", 1.5)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_poller_publishes_service_health_and_keeps_running(tmp_path):
    async def scenario():
        store = RecordingStore(tmp_path / "data", max_sessions=50)
        store.open()
        hub = SessionHub(store, ring_size=20)
        calls = {"n": 0}

        async def fetch(url: str, timeout: float) -> int:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return 204

        poller = HealthPoller(
            hub,
            interval_s=0.02,
            timeout_s=1.5,
            services=[{"id": "asr-sensevoice", "label": "ASR SenseVoice", "address": "127.0.0.1:8101", "health_url": "http://127.0.0.1:8101/health"}],
            fetch=fetch,
        )
        task = asyncio.create_task(poller.run())
        for _ in range(50):
            if len(hub.global_events) >= 2:
                break
            await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        store.close()
        return list(hub.global_events)

    events = asyncio.run(scenario())
    assert len(events) >= 2
    assert events[0]["type"] == "service.health"
    assert events[0]["session_id"] == "__global__"
    assert events[0]["v"] == 1
    assert events[0]["payload"]["services"][0]["status"] == "error"
    assert events[1]["payload"]["services"][0]["status"] == "ok"
    assert events[1]["payload"]["services"][0]["http_status"] == 204
    assert events[1]["seq"] == events[0]["seq"] + 1


def test_active_session_health_urls_are_probed(tmp_path):
    async def scenario():
        store = RecordingStore(tmp_path / "data", max_sessions=50)
        store.open()
        hub = SessionHub(store, ring_size=20)
        await hub.ingest(
            {
                "v": 1,
                "type": "session.hello",
                "session_id": "sess_health",
                "seq": 1,
                "ts_ns": 10,
                "mono_ms": 0,
                "payload": {
                    "bot_name": "audio-platform-bot",
                    "bot_instance": "127.0.0.1:8104",
                    "pipeline_name": "SmallWebRTC-Voice-Pipeline",
                    "tags": {},
                    "topology": {
                        "groups": [],
                        "nodes": [],
                        "edges": [],
                        "external_services": [
                            {
                                "id": "extra-tool",
                                "label": "Extra Tool",
                                "protocol": "http",
                                "address": "10.0.0.8:9000",
                                "health_url": "http://10.0.0.8:9000/health",
                            }
                        ],
                    },
                },
            }
        )
        seen: list[str] = []

        async def fetch(url: str, timeout: float) -> int:
            seen.append(url)
            return 200

        poller = HealthPoller(hub, interval_s=3, timeout_s=1.5, services=[], fetch=fetch)
        results = await poller.probe_once()
        store.close()
        return seen, results

    seen, results = asyncio.run(scenario())
    assert seen == ["http://10.0.0.8:9000/health"]
    assert results[0]["id"] == "extra-tool"
    assert results[0]["status"] == "ok"
    assert results[0]["address"] == "10.0.0.8:9000"
