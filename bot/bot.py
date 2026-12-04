"""SmallWebRTC 语音 bot：SenseVoice、本机 LangGraph Agent、可切换的 TTS。

监听 0.0.0.0:8104，局域网可通过网卡地址访问。LLM 只访问本机 8103，不持有云端密钥。
"""

from __future__ import annotations

import contextvars
import os
import subprocess
import sys
import uuid
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "vendor" / "pipecat" / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_BOT = Path(__file__).resolve().parent
if str(_BOT) not in sys.path:
    sys.path.insert(0, str(_BOT))

from loguru import logger

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.tts_service import TTSService
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

from config import (
    DEFAULT_BOT_HOST,
    DEFAULT_BOT_PORT,
    NO_THINKING_SYSTEM_PROMPT,
    WEB_ORIGIN,
    UnknownTTSServiceError,
    agent_base_url,
    asr_base_url,
    dependency_failures,
    health_url,
    llm_api_key,
    llm_base_url,
    tts_base_url,
    tts_service_name,
)
from qwen3_omni_tts import Qwen3OmniTTSService
from playback_sync import PlaybackSyncProcessor
from sensevoice_stt import SenseVoiceSTTService
from speech_stream_tts import SpeechStreamTTSService

_peer_ip: contextvars.ContextVar[str] = contextvars.ContextVar("peer_ip", default="")


def build_stt() -> SenseVoiceSTTService:
    return SenseVoiceSTTService()


def build_llm(session_id: str | None = None) -> OpenAILLMService:
    headers = None
    if session_id:
        headers = {
            "X-Session-Id": session_id,
            "X-Output-Mode": "voice",
        }
    return OpenAILLMService(
        api_key=llm_api_key(),
        base_url=llm_base_url(),
        default_headers=headers,
        settings=OpenAILLMService.Settings(
            model="agent",
            system_instruction=NO_THINKING_SYSTEM_PROMPT,
            extra={"extra_body": {"enable_thinking": False}},
        ),
    )


def build_tts() -> TTSService:
    name = tts_service_name()
    if name == "qwen3-omni":
        return Qwen3OmniTTSService()
    if name == "cosyvoice":
        return SpeechStreamTTSService(label="cosyvoice", model="cosyvoice")
    if name == "cosyvoice2":
        return SpeechStreamTTSService(label="cosyvoice2", model="cosyvoice2")
    if name == "qwen3":
        return SpeechStreamTTSService(label="qwen3", model="qwen3-tts")
    raise UnknownTTSServiceError(f"未知 TTS_SERVICE={name!r}")


def build_aggregators(context: LLMContext) -> LLMContextAggregatorPair:
    # SenseVoice 的 final 可能比默认 5 秒的回合超时晚到，放宽等待。
    return LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(),
            user_turn_stop_timeout=20.0,
        ),
    )


def build_pipeline(transport: BaseTransport) -> tuple[Pipeline, LLMContext]:
    session_id = f"voice-{uuid.uuid4().hex[:12]}"
    logger.info("session_id={}", session_id)
    context = LLMContext()
    user_aggregator, assistant_aggregator = build_aggregators(context)
    pipeline = Pipeline(
        [
            transport.input(),
            build_stt(),
            user_aggregator,
            build_llm(session_id),
            build_tts(),
            PlaybackSyncProcessor(session_id=session_id, agent_base_url=agent_base_url()),
            transport.output(),
            assistant_aggregator,
        ]
    )
    return pipeline, context


def _observatory_services() -> list[dict]:
    """把本机 ASR / LLM / TTS 挂到对应处理器上。地址跟 config 走。"""
    from urllib.parse import urlparse

    def hostport(base_url: str) -> str:
        parsed = urlparse(base_url if "://" in base_url else f"http://{base_url}")
        if not parsed.hostname:
            return base_url
        if parsed.port:
            return f"{parsed.hostname}:{parsed.port}"
        return parsed.hostname

    name = tts_service_name()
    if name == "qwen3-omni":
        tts_class = "Qwen3OmniTTSService"
        tts_id = "tts-omni"
    else:
        tts_class = "SpeechStreamTTSService"
        tts_id = f"tts-{name}"
    return [
        {
            "id": "asr-sensevoice",
            "label": "ASR SenseVoice",
            "protocol": "ws",
            "address": hostport(asr_base_url()),
            "health_url": health_url(asr_base_url()),
            "bind_class_name": "SenseVoiceSTTService",
        },
        {
            "id": "llm-agent",
            "label": "LLM Agent",
            "protocol": "http",
            "address": hostport(llm_base_url()),
            "health_url": health_url(llm_base_url()),
            "bind_class_name": "OpenAILLMService",
        },
        {
            "id": tts_id,
            "label": f"TTS {name}",
            "protocol": "http",
            "address": hostport(tts_base_url()),
            "health_url": health_url(tts_base_url()),
            "bind_class_name": tts_class,
        },
    ]


def _attach_observatory(pipeline: Pipeline, url: str):
    sdk = Path(__file__).resolve().parents[1] / "pipecat-observatory" / "sdk"
    if sdk.is_dir() and str(sdk) not in sys.path:
        sys.path.insert(0, str(sdk))
    from pipecat_observatory_sdk import attach_observatory

    return attach_observatory(
        pipeline,
        url=url,
        bot_name="audio-platform-bot",
        external_services=_observatory_services(),
    )


async def run_bot(transport: BaseTransport, runner_args: RunnerArguments):
    pipeline, _context = build_pipeline(transport)
    handle = None
    url = os.environ.get("OBSERVATORY_URL", "").strip()
    if url:
        try:
            handle = _attach_observatory(pipeline, url)
            logger.info("Observatory ingest {}", url)
        except Exception:
            logger.exception("Observatory 接入失败，通话继续且不上报")
            handle = None
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        processor_unusable_policy=ProcessorUnusablePolicy.END,
        observers=[handle.observer] if handle is not None else None,
    )
    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info("Client connected")

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Client disconnected")
        await runner.cancel()

    try:
        await runner.run()
    finally:
        if handle is not None:
            try:
                await handle.aclose()
            except Exception:
                logger.exception("Observatory 关闭失败")


async def bot(runner_args: RunnerArguments):
    webrtc_connection: SmallWebRTCConnection = runner_args.webrtc_connection
    transport = SmallWebRTCTransport(
        webrtc_connection=webrtc_connection,
        params=TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
        ),
    )
    await run_bot(transport, runner_args)


def _force_dtls_12() -> None:
    """把 aiortc 的 DTLS 固定在 1.2。

    本机 OpenSSL 3.5 用 DTLS_METHOD 时会走出 DTLS 1.3，当前 aiortc 握不上手，
    连接会停在 connecting。WebRTC 使用 DTLS 1.2。0xFEFD 是 DTLS1_2_VERSION。
    """
    from aiortc.rtcdtlstransport import RTCCertificate

    if getattr(RTCCertificate._create_ssl_context, "_dtls12", False):
        return
    original = RTCCertificate._create_ssl_context

    def patched(self, srtp_profiles):
        ctx = original(self, srtp_profiles)
        ctx.set_min_proto_version(0xFEFD)
        ctx.set_max_proto_version(0xFEFD)
        return ctx

    patched._dtls12 = True
    RTCCertificate._create_ssl_context = patched
    logger.info("WebRTC DTLS 固定为 1.2")


def _lan_ipv4s() -> list[str]:
    """实体网卡上的 IPv4。不包含回环和 Docker 网桥。"""
    import ipaddress
    import subprocess

    result = subprocess.run(
        ["ip", "-4", "-o", "addr", "show", "scope", "global"],
        capture_output=True,
        text=True,
        check=False,
    )
    found: list[str] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        ifname = parts[1]
        if ifname == "docker0" or ifname.startswith(("br-", "veth", "virbr")):
            continue
        ip = parts[3].split("/")[0]
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_loopback or addr.is_link_local or ip in found:
            continue
        found.append(ip)
    return found


def _route_source(dest: str) -> str:
    """内核发往 dest 时使用的本机 IPv4。"""
    if not dest or dest.startswith("127."):
        return ""
    result = subprocess.run(
        ["ip", "-4", "route", "get", dest],
        capture_output=True,
        text=True,
        check=False,
    )
    parts = result.stdout.split()
    if "src" not in parts:
        return ""
    return parts[parts.index("src") + 1]


def _limit_ice_to_lan_ipv4() -> None:
    """只公布能到达当前浏览器的那块网卡。

    同时公布有线网和无线网时，SDP 的默认端口会落在另一块网卡上，
    浏览器把同一网段的候选丢掉，ICE 就会一直停在 checking。
    """
    import aioice.ice as ice

    def only_reachable(*, use_ipv4: bool, use_ipv6: bool) -> list[str]:
        if not use_ipv4:
            return []
        peer = _peer_ip.get()
        src = _route_source(peer) or _route_source("8.8.8.8")
        if src and not src.startswith("127."):
            logger.info("WebRTC 对 {} 使用本机地址 {}", peer or "默认路由", src)
            return [src]
        found = _lan_ipv4s()
        return found[:1]

    ice.get_host_addresses = only_reachable


class _PeerIPMiddleware:
    """在同一次请求里记下浏览器 IP，供 ICE 选网卡。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            client = scope.get("client") or ("", 0)
            token = _peer_ip.set(client[0] or "")
            try:
                await self.app(scope, receive, send)
            finally:
                _peer_ip.reset(token)
            return
        await self.app(scope, receive, send)


def _install_health_route(app) -> None:
    from fastapi.responses import JSONResponse

    @app.get("/health")
    def health():
        failures = dependency_failures()
        if failures:
            return JSONResponse(
                status_code=503,
                content={"status": "error", "detail": "; ".join(failures)},
            )
        return {"status": "ok"}


def main() -> None:
    try:
        selected_tts = tts_service_name()
    except UnknownTTSServiceError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1)
    logger.info("TTS service={}", selected_tts)
    failures = dependency_failures()
    if failures:
        print("依赖健康检查失败，bot 退出：", file=sys.stderr)
        for item in failures:
            print(item, file=sys.stderr)
        raise SystemExit(1)

    os.environ.setdefault("PIPECAT_ALLOWED_ORIGINS", WEB_ORIGIN)

    import pipecat.runner.run as runner_mod

    runner_mod.RUNNER_HOST = os.environ.get("BOT_HOST", DEFAULT_BOT_HOST)
    runner_mod.RUNNER_PORT = int(os.environ.get("BOT_PORT", str(DEFAULT_BOT_PORT)))
    runner_mod.app.add_middleware(_PeerIPMiddleware)
    _force_dtls_12()
    _limit_ice_to_lan_ipv4()
    _install_health_route(runner_mod.app)
    runner_mod.main()


if __name__ == "__main__":
    main()
