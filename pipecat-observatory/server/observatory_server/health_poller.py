"""外部服务异步探活。单次失败降级为 error，不中断轮询。"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import yaml

from observatory_server.hub import SessionHub

logger = logging.getLogger(__name__)

PACKAGED_SERVICES = Path(__file__).resolve().parent / "defaults" / "external_services.yaml"
Fetch = Callable[[str, float], Awaitable[int]]


async def default_fetch(url: str, timeout: float) -> int:
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
        response = await client.get(url)
        return response.status_code


def normalize_services(data: Any) -> list[dict[str, str]]:
    if data is None:
        return []
    items: list[Any]
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("services"), list):
        items = data["services"]
    elif isinstance(data, dict) and isinstance(data.get("services"), dict):
        items = [{"id": key, **value} for key, value in data["services"].items() if isinstance(value, dict)]
    elif isinstance(data, dict):
        items = []
        for key, value in data.items():
            if isinstance(value, dict) and any(field in value for field in ("health_url", "health", "url", "address")):
                items.append({"id": key, **value})
    else:
        return []

    normalized: list[dict[str, str]] = []
    for item in items:
        target = service_target(item)
        if target is not None:
            normalized.append(target)
    return normalized


def service_target(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    service_id = item.get("id") or item.get("name")
    health_url = item.get("health_url") or item.get("health") or item.get("url")
    if not service_id or not health_url:
        return None
    return {
        "id": str(service_id),
        "label": str(item.get("label") or service_id),
        "address": str(item.get("address") or ""),
        "health_url": str(health_url),
    }


def load_service_catalog(config_dir: Path | None) -> list[dict[str, str]]:
    path = PACKAGED_SERVICES
    if config_dir is not None:
        candidate = config_dir / "external_services.yaml"
        if candidate.is_file():
            path = candidate
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return normalize_services(data)


class HealthPoller:
    def __init__(
        self,
        hub: SessionHub,
        *,
        interval_s: float = 3.0,
        timeout_s: float = 1.5,
        services: list[dict[str, Any]] | None = None,
        fetch: Fetch | None = None,
    ) -> None:
        self.hub = hub
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.services = list(services or [])
        self._fetch = fetch or default_fetch

    def collect_targets(self) -> list[dict[str, str]]:
        merged: dict[str, dict[str, str]] = {}
        for item in self.services:
            target = service_target(item)
            if target is not None:
                merged[target["id"]] = target
        for session in self.hub.iter_active():
            for item in session.topology.get("external_services") or []:
                target = service_target(item)
                if target is not None:
                    merged[target["id"]] = target
        return list(merged.values())

    async def probe_once(self) -> list[dict[str, Any]]:
        targets = self.collect_targets()
        if not targets:
            return []
        results = await asyncio.gather(*(self.probe_one(target) for target in targets))
        return list(results)

    async def probe_one(self, target: dict[str, str]) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            status_code = await self._fetch(target["health_url"], self.timeout_s)
        except Exception as exc:
            logger.debug("health probe failed for %s", target["id"], exc_info=True)
            return {
                "id": target["id"],
                "label": target["label"],
                "address": target["address"],
                "status": "error",
                "http_status": None,
                "latency_ms": None,
                "detail": f"{type(exc).__name__}: {exc}",
            }
        latency_ms = round((time.perf_counter() - started) * 1000, 1)
        ok = 200 <= int(status_code) < 300
        return {
            "id": target["id"],
            "label": target["label"],
            "address": target["address"],
            "status": "ok" if ok else "error",
            "http_status": int(status_code),
            "latency_ms": latency_ms,
            "detail": "" if ok else f"HTTP {status_code}",
        }

    async def run(self) -> None:
        while True:
            try:
                services = await self.probe_once()
            except Exception:
                logger.exception("health probe loop failed")
                services = []
            try:
                self.hub.publish_health(services)
            except Exception:
                logger.exception("health broadcast failed")
            await asyncio.sleep(self.interval_s)
