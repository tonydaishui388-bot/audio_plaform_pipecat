"""Tool registry and built-in demo tools."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from llm_agent.contracts import ToolCall, ToolResult

logger = logging.getLogger(__name__)

_WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_WEATHER_FILLER = "好的，我帮您查一下天气，稍等。"
_DEMO_WEATHER: dict[str, tuple[str, int, str]] = {
    "北京": ("晴", 18, "3级"),
    "上海": ("多云", 22, "4级"),
    "深圳": ("小雨", 27, "3级"),
}


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    filler: str | None = None


class ToolRegistry:
    """Register async tools and expose them as OpenAI function schemas."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        filler: str | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self._tools[name] = ToolSpec(
                name=name,
                description=description,
                parameters=parameters,
                handler=handler,
                filler=filler,
            )
            return handler

        return decorator

    def list_openai_schemas(self) -> list[dict]:
        schemas: list[dict] = []
        for spec in self._tools.values():
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.parameters,
                    },
                }
            )
        return schemas

    def get_filler(self, name: str) -> str | None:
        spec = self._tools.get(name)
        if spec is None:
            return None
        return spec.filler

    async def execute(self, tool_call: ToolCall, timeout_s: float = 5.0) -> ToolResult:
        started = asyncio.get_running_loop().time()

        def failed(message: str) -> ToolResult:
            return ToolResult(
                tool_call_id=tool_call.id,
                name=tool_call.name,
                content=f"工具调用失败：{message}",
                ok=False,
                latency_ms=_elapsed_ms(started),
            )

        spec = self._tools.get(tool_call.name)
        if spec is None:
            return failed(f"未注册的工具 {tool_call.name}")

        try:
            arguments = _parse_arguments(tool_call.arguments)
        except ValueError as exc:
            return failed(str(exc))

        try:
            content = await asyncio.wait_for(
                _invoke(spec.handler, arguments),
                timeout=timeout_s,
            )
        except asyncio.CancelledError:
            # 用户打断时必须立刻终止工具，不能包装成普通失败结果。
            raise
        except TimeoutError:
            return failed(f"执行超过 {timeout_s:g} 秒")
        except Exception as exc:
            detail = str(exc).strip() or exc.__class__.__name__
            return failed(detail)

        text = content if isinstance(content, str) else str(content)
        return ToolResult(
            tool_call_id=tool_call.id,
            name=tool_call.name,
            content=text,
            ok=True,
            latency_ms=_elapsed_ms(started),
        )


def build_default_registry() -> ToolRegistry:
    """Time is local; weather uses wttr.in and falls back to demo data offline."""
    registry = ToolRegistry()

    @registry.register(
        name="get_current_time",
        description="查询当前日期、星期和时间",
        parameters={
            "type": "object",
            "properties": {
                "timezone": {
                    "type": "string",
                    "description": "IANA 时区名，例如 Asia/Shanghai。不填则使用北京时间。",
                }
            },
        },
    )
    async def get_current_time(timezone: str = "Asia/Shanghai") -> str:
        try:
            zone = ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"未知时区：{timezone}") from exc
        now = datetime.now(zone)
        return f"{now:%Y年%m月%d日}{_WEEKDAYS[now.weekday()]} {now:%H:%M:%S}（{timezone}）"

    @registry.register(
        name="get_weather",
        description="查询指定城市的当前天气、温度和风力情况",
        parameters={
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "城市名称，例如 北京、上海、深圳",
                }
            },
            "required": ["city"],
        },
        filler=_WEATHER_FILLER,
    )
    async def get_weather(city: str) -> str:
        name = city.strip()
        if not name:
            raise ValueError("城市名称不能为空")
        try:
            payload = await _fetch_weather(name)
            return _format_live_weather(name, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("天气接口不可用，改用本地演示数据 city=%s err=%s", name, exc)
            return _demo_weather(name)

    return registry


async def _invoke(handler: Callable[..., Any], arguments: dict[str, Any]) -> Any:
    outcome = handler(**arguments)
    if isinstance(outcome, Awaitable):
        return await outcome
    return outcome


def _parse_arguments(raw: str) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise ValueError("参数必须是 JSON 字符串")
    text = raw.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"参数不是合法 JSON（{exc.msg}）") from exc
    if not isinstance(parsed, dict):
        raise ValueError("参数必须是 JSON 对象")
    return parsed


def _elapsed_ms(started: float) -> float:
    return (asyncio.get_running_loop().time() - started) * 1000


async def _fetch_weather(city: str) -> dict[str, Any]:
    url = f"https://wttr.in/{quote(city, safe='')}?format=j1"
    async with httpx.AsyncClient(timeout=2.5) as client:
        response = await client.get(
            url,
            headers={"User-Agent": "llm-agent/1.0", "Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("天气接口返回了非对象数据")
    return payload


def _format_live_weather(city: str, payload: dict[str, Any]) -> str:
    conditions = payload.get("current_condition")
    if not isinstance(conditions, list) or not conditions or not isinstance(conditions[0], dict):
        raise ValueError("天气接口没有当前实况")
    current = conditions[0]
    descriptions = current.get("weatherDesc")
    description = ""
    if isinstance(descriptions, list) and descriptions and isinstance(descriptions[0], dict):
        description = str(descriptions[0].get("value") or "").strip()
    temp = current.get("temp_C")
    if temp is None or not description:
        raise ValueError("天气接口缺少温度或天气描述")
    wind = current.get("windspeedKmph") or "未知"
    return f"{city}当前{description}，气温 {temp} 摄氏度，风速约 {wind} 公里每小时。"


def _demo_weather(city: str) -> str:
    summary, temp, wind = _DEMO_WEATHER.get(city, ("多云", 24, "3级"))
    return (
        f"{city}当前{summary}，气温约 {temp} 摄氏度，风力 {wind}。"
        "（本地演示数据：公开天气接口不可达或超时，以上为离线模拟结果。）"
    )
