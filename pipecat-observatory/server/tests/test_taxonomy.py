"""分类规则接口返回契约中的配色与匹配表，并允许配置目录覆盖。"""

from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from observatory_server.config import Settings
from observatory_server.main import create_app


EXPECTED_CATEGORIES = {
    "audio_in": ("上行音频", "#38BDF8", "ribbon", True, 70),
    "vad_turn": ("VAD / 轮次", "#A78BFA", "diamond", True, 0),
    "stt": ("语音转写", "#34D399", "pill", True, 0),
    "llm": ("LLM 文本", "#FBBF24", "comet", True, 0),
    "tts": ("TTS 语音/字幕", "#FB923C", "beam", True, 70),
    "control": ("系统/打断/错误", "#F43F5E", "shockwave", True, 0),
    "metrics": ("指标与心跳", "#94A3B8", "dot", False, 0),
    "custom": ("自定义/未分类帧", "#2DD4BF", "hex", True, 0),
}


def test_taxonomy_endpoint_matches_protocol(client):
    response = client.get("/api/v1/taxonomy")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == 1
    assert list(body["categories"]) == list(EXPECTED_CATEGORIES)
    for key, (label, color, shape, visible, window) in EXPECTED_CATEGORIES.items():
        category = body["categories"][key]
        assert category["label"] == label
        assert category["color"] == color
        assert category["shape"] == shape
        assert category["default_visible"] is visible
        assert category["aggregate_window_ms"] == window

    rules = body["rules"]
    control = rules[0]
    assert control["category"] == "control"
    assert "InterruptionFrame" in control["match_exact"]
    assert "BotInterruptionFrame" in control["match_exact"]
    exact = {tuple(rule.get("match_exact", [])): rule["category"] for rule in rules if "match_exact" in rule}
    assert exact[("InterimTranscriptionFrame", "TranscriptionFrame")] == "stt"
    assert exact[("InputAudioRawFrame", "UserAudioRawFrame")] == "audio_in"
    mro = {tuple(rule["match_mro"]): rule["category"] for rule in rules if "match_mro" in rule}
    assert mro[("TextFrame",)] == "llm"
    assert mro[("SystemFrame",)] == "control"
    assert mro[("InputAudioRawFrame",)] == "audio_in"


def test_config_directory_overrides_packaged_taxonomy(tmp_path: Path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "taxonomy.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 7,
                "categories": {
                    "custom": {
                        "label": "覆盖",
                        "color": "#112233",
                        "shape": "hex",
                        "default_visible": True,
                        "aggregate_window_ms": 0,
                    }
                },
                "rules": [{"match_exact": ["MyFrame"], "category": "custom"}],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    settings = Settings(
        data_dir=tmp_path / "data",
        config_dir=config_dir,
        web_dist=tmp_path / "dist",
        health_enabled=False,
    )
    with TestClient(create_app(settings)) as local:
        body = local.get("/api/v1/taxonomy").json()
    assert body["version"] == 7
    assert body["categories"]["custom"]["color"] == "#112233"
    assert body["rules"][0]["match_exact"] == ["MyFrame"]
