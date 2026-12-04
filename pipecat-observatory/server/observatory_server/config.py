"""端口、存储路径与探活周期。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def observatory_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_data_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "data"


def _env_path(key: str, default: Path) -> Path:
    raw = os.environ.get(key)
    if not raw:
        return default
    return Path(raw)


def _env_flag(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass
class Settings:
    host: str = "0.0.0.0"
    port: int = 8200
    data_dir: Path = field(default_factory=default_data_dir)
    config_dir: Path = field(default_factory=lambda: observatory_root() / "config")
    web_dist: Path = field(default_factory=lambda: observatory_root() / "web" / "dist")
    max_sessions: int = 50
    event_ring_size: int = 2000
    health_enabled: bool = True
    health_interval_s: float = 3.0
    health_timeout_s: float = 1.5

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            host=os.environ.get("OBSERVATORY_HOST", "0.0.0.0"),
            port=int(os.environ.get("OBSERVATORY_PORT", "8200")),
            data_dir=_env_path("OBSERVATORY_DATA_DIR", default_data_dir()),
            config_dir=_env_path("OBSERVATORY_CONFIG_DIR", observatory_root() / "config"),
            web_dist=_env_path("OBSERVATORY_WEB_DIST", observatory_root() / "web" / "dist"),
            max_sessions=int(os.environ.get("OBSERVATORY_MAX_SESSIONS", "50")),
            event_ring_size=int(os.environ.get("OBSERVATORY_EVENT_RING", "2000")),
            health_enabled=_env_flag("OBSERVATORY_HEALTH_ENABLED", True),
            health_interval_s=float(os.environ.get("OBSERVATORY_HEALTH_INTERVAL", "3")),
            health_timeout_s=float(os.environ.get("OBSERVATORY_HEALTH_TIMEOUT", "1.5")),
        )
