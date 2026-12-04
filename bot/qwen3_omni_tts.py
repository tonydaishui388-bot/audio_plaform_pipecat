"""本机 vLLM-Omni Qwen3-TTS。读取边解码边返回的裸 PCM，不在 bot 进程里加载模型。"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator

import aiohttp
from loguru import logger

from pipecat.frames.frames import ErrorFrame, Frame, TTSStoppedFrame
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService

from config import tts_base_url

_VOICE_ALIASES = {
    "default": "vivian",
    "cosyvoice": "vivian",
    "中文女": "vivian",
    "vivian": "vivian",
    "Vivian": "vivian",
}


def _omni_voice(voice: str | None) -> str:
    name = (voice or "default").strip() or "default"
    return _VOICE_ALIASES.get(name, name)


class Qwen3OmniTTSService(TTSService):
    """向 vLLM-Omni 要 24000 Hz 单声道 s16le。声音固定走 Vivian。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        aiohttp_session: aiohttp.ClientSession | None = None,
        **kwargs,
    ):
        settings = kwargs.pop("settings", None) or TTSSettings(
            model="qwen3-omni",
            voice="default",
            language=None,
        )
        super().__init__(
            sample_rate=24000,
            push_start_frame=True,
            push_stop_frames=True,
            settings=settings,
            **kwargs,
        )
        self._base_url = (base_url or tts_base_url()).rstrip("/")
        self._session = aiohttp_session
        self._owns_session = aiohttp_session is None

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        session = await self._ensure_session()
        voice = _omni_voice(self._settings.voice)
        payload = {
            "input": text,
            "voice": voice,
            "language": "Chinese",
            "speed": 1.0,
            "response_format": "pcm",
            "sample_rate": 24000,
            "stream": True,
            "stream_format": "audio",
            "initial_codec_chunk_frames": 2,
            # 温度 0、top_k -1 会让说话人很快停住，后面补成约 32 秒静音，短句就听不全。
            "extra_params": {"temperature": 0.9, "top_k": 50, "top_p": 1.0},
        }
        started = time.perf_counter()
        logger.info("tts request chars={} voice={} text={!r}", len(text), voice, text[:80])
        try:
            async with session.post(
                self._base_url + "/v1/audio/speech", json=payload
            ) as response:
                if response.status != 200:
                    yield ErrorFrame(error=f"Qwen3-Omni HTTP {response.status}")
                    yield TTSStoppedFrame(context_id=context_id)
                    return
                await self.start_tts_usage_metrics(text)
                first_audio = True
                async for frame in self._stream_audio_frames_from_iterator(
                    response.content.iter_any(),
                    strip_wav_header=False,
                    in_sample_rate=24000,
                    context_id=context_id,
                ):
                    if first_audio:
                        logger.info(
                            "tts first_audio_ms={:.0f} chars={}",
                            (time.perf_counter() - started) * 1000,
                            len(text),
                        )
                        first_audio = False
                    await self.stop_ttfb_metrics()
                    yield frame
        except Exception as exc:
            logger.warning("Qwen3-Omni failed: {}", type(exc).__name__)
            yield ErrorFrame(error=f"Qwen3-Omni failed: {type(exc).__name__}")
        finally:
            await self.stop_ttfb_metrics()

    async def cleanup(self):
        await super().cleanup()
        await self._close_session()

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is not None and not self._session.closed:
            return self._session
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=120)
        self._session = aiohttp.ClientSession(timeout=timeout)
        self._owns_session = True
        return self._session

    async def _close_session(self):
        session = self._session
        self._session = None
        if self._owns_session and session is not None and not session.closed:
            await session.close()
