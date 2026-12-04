"""CosyVoice 与 PyTorch Qwen3 共用的 HTTP 客户端。

两个服务的流式接口相同，见 services/tts-cosyvoice/server.py 与
services/tts-qwen3/server.py：POST /v1/audio/speech/stream，JSON 含
input、voice、response_format=pcm、sample_rate=24000，响应是 24000 Hz
单声道 s16le 裸 PCM。音色由服务端解析，这里不改写 voice。
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator

import aiohttp
from loguru import logger

from pipecat.frames.frames import ErrorFrame, Frame, TTSStoppedFrame
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService

from config import tts_base_url


class SpeechStreamTTSService(TTSService):
    """读取 /v1/audio/speech/stream 的裸 PCM。"""

    def __init__(
        self,
        *,
        label: str,
        model: str,
        base_url: str | None = None,
        aiohttp_session: aiohttp.ClientSession | None = None,
        **kwargs,
    ):
        settings = kwargs.pop("settings", None) or TTSSettings(
            model=model,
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
        self._label = label
        self._model_name = model
        self._base_url = (base_url or tts_base_url()).rstrip("/")
        self._session = aiohttp_session
        self._owns_session = aiohttp_session is None

    def can_generate_metrics(self) -> bool:
        return True

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        session = await self._ensure_session()
        voice = (self._settings.voice or "default").strip() or "default"
        payload = {
            "model": self._model_name,
            "input": text,
            "voice": voice,
            "response_format": "pcm",
            "sample_rate": 24000,
        }
        started = time.perf_counter()
        logger.info(
            "tts request service={} chars={} voice={} text={!r}",
            self._label,
            len(text),
            voice,
            text[:80],
        )
        try:
            async with session.post(
                self._base_url + "/v1/audio/speech/stream", json=payload
            ) as response:
                if response.status != 200:
                    yield ErrorFrame(error=f"{self._label} HTTP {response.status}")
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
            logger.warning("{} failed: {}", self._label, type(exc).__name__)
            yield ErrorFrame(error=f"{self._label} failed: {type(exc).__name__}")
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
