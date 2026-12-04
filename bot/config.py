"""Bot 读取的地址和禁推理提示。不读取、不记录云端密钥。"""

from __future__ import annotations

import os
import urllib.error
import urllib.request

NO_THINKING_SYSTEM_PROMPT = (
    "你是语音对话助手。直接用口语回答用户的最后一句话。"
    "不要输出思考过程，不要输出 reasoning，不要使用 <think> 或 </think> 标签，不要列提纲。"
)

DEFAULT_ASR_BASE_URL = "http://127.0.0.1:8101"
DEFAULT_TTS_SERVICE = "cosyvoice2"
# 未设置 TTS_BASE_URL 时按服务取地址。cosyvoice 与 qwen3 历史上都听 8102。
DEFAULT_TTS_BASE_URLS = {
    "qwen3-omni": "http://127.0.0.1:8091",
    "cosyvoice": "http://127.0.0.1:8102",
    "cosyvoice2": "http://127.0.0.1:8112",
    "qwen3": "http://127.0.0.1:8102",
}
DEFAULT_LLM_BASE_URL = "http://127.0.0.1:8103/v1"
DEFAULT_BOT_HOST = "0.0.0.0"
DEFAULT_BOT_PORT = 8104
WEB_ORIGIN = "http://127.0.0.1:8105"


class UnknownTTSServiceError(ValueError):
    """TTS_SERVICE 不在可选列表里。"""


def asr_base_url() -> str:
    return os.environ.get("ASR_BASE_URL", DEFAULT_ASR_BASE_URL).rstrip("/")


def tts_service_name() -> str:
    raw = os.environ.get("TTS_SERVICE", DEFAULT_TTS_SERVICE).strip()
    name = raw or DEFAULT_TTS_SERVICE
    if name not in DEFAULT_TTS_BASE_URLS:
        choices = ", ".join(DEFAULT_TTS_BASE_URLS)
        raise UnknownTTSServiceError(f"未知 TTS_SERVICE={name!r}。可选：{choices}")
    return name


def tts_base_url() -> str:
    override = os.environ.get("TTS_BASE_URL", "").strip()
    if override:
        return override.rstrip("/")
    return DEFAULT_TTS_BASE_URLS[tts_service_name()]


def llm_base_url() -> str:
    return os.environ.get("LLM_BASE_URL", DEFAULT_LLM_BASE_URL).rstrip("/")


def agent_base_url() -> str:
    """Agent 根地址。由 llm_base_url() 去掉尾部 /v1 得到。"""
    url = llm_base_url()
    if url.endswith("/v1"):
        return url[: -len("/v1")]
    return url


def llm_api_key() -> str:
    """Agent 不校验这个值。未设置时用字面量 local，这不是密钥。"""
    return os.environ.get("LLM_API_KEY", "local")


def asr_websocket_url() -> str:
    base = asr_base_url()
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://") :]
    else:
        ws_base = base
    return ws_base + "/v1/audio/transcriptions/stream"


def tts_stream_url() -> str:
    path = "/v1/audio/speech" if tts_service_name() == "qwen3-omni" else "/v1/audio/speech/stream"
    return tts_base_url() + path


def health_url(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    return url + "/health"


def dependency_targets() -> list[tuple[str, str]]:
    return [
        ("ASR", health_url(asr_base_url())),
        ("TTS", health_url(tts_base_url())),
        ("LLM", health_url(llm_base_url())),
    ]


def dependency_failures() -> list[str]:
    """返回未就绪的依赖。不包含响应体里的密钥或上游地址。"""
    failures: list[str] = []
    for name, url in dependency_targets():
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                status = getattr(response, "status", 200)
                if status != 200:
                    failures.append(f"{name} {url} HTTP {status}")
        except urllib.error.HTTPError as exc:
            failures.append(f"{name} {url} HTTP {exc.code}")
        except Exception as exc:
            failures.append(f"{name} {url} {type(exc).__name__}")
    return failures
