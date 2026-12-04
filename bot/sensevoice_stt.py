"""SenseVoice 流式 STT。音频发给本机 ASR，不在 bot 进程里加载模型。"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator

from loguru import logger
from websockets.protocol import State

from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    InterimTranscriptionFrame,
    TranscriptionFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessorSetup
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import WebsocketSTTService
from pipecat.transcriptions.language import Language
from pipecat.utils.time import time_now_iso8601

from config import asr_websocket_url

_LANGUAGE_CODES = {"zh", "en", "ja", "ko", "yue", "auto"}


def _language_code(language: object) -> str:
    value = getattr(language, "value", language)
    text = str(value or "zh")
    return text if text in _LANGUAGE_CODES else "zh"


def _frame_language(value: object) -> Language | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return Language(value)
    except ValueError:
        return None


class SenseVoiceSTTService(WebsocketSTTService):
    """把 16 kHz 16-bit PCM 发到 ASR WebSocket，并把转写推回管道。"""

    def __init__(self, *, url: str | None = None, **kwargs):
        settings = kwargs.pop("settings", None) or STTSettings(model="sensevoice", language="zh")
        # SenseVoice 是整段推理，final 可能比默认 1 秒的 TTFS 慢。
        kwargs.setdefault("ttfs_p99_latency", 8.0)
        super().__init__(sample_rate=16000, settings=settings, **kwargs)
        self._receive_task = None
        self._url = url or asr_websocket_url()

    def can_generate_metrics(self) -> bool:
        return True

    async def setup(self, setup: FrameProcessorSetup):
        await super().setup(setup)
        await self._connect()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStoppedSpeakingFrame):
            await self._send_finalize()

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        websocket = self._websocket
        if websocket and websocket.state is State.OPEN:
            try:
                await websocket.send(audio)
            except Exception as exc:
                yield ErrorFrame(error=f"SenseVoice STT send failed: {type(exc).__name__}")
                return
        yield None

    async def _connect(self):
        await self._connect_websocket()
        await super()._connect()
        if not self._receive_task:
            self._receive_task = self.create_task(self._receive_task_handler(self._report_error))

    async def _disconnect(self):
        await super()._disconnect()
        if self._receive_task:
            await self.cancel_task(self._receive_task)
            self._receive_task = None
        await self._disconnect_websocket()

    async def _connect_websocket(self):
        try:
            if self._websocket and self._websocket.state is State.OPEN:
                return
            logger.debug("Connecting to SenseVoice STT")
            self._websocket = await self._websocket_connect(self._url)
            await self._websocket.send(
                json.dumps(
                    {
                        "type": "start",
                        "format": "pcm_s16le",
                        "sample_rate": 16000,
                        "channels": 1,
                        "language": _language_code(self._settings.language),
                    }
                )
            )
            await self._call_event_handler("on_connected")
            logger.debug("Connected to SenseVoice STT")
        except Exception as exc:
            await self.push_error(
                error_msg=f"SenseVoice STT connection error: {type(exc).__name__}",
                exception=exc,
            )
            self._websocket = None
            await self._call_event_handler("on_connection_error", f"{type(exc).__name__}")

    async def _disconnect_websocket(self):
        try:
            websocket = self._websocket
            if websocket and websocket.state is State.OPEN:
                logger.debug("Disconnecting from SenseVoice STT")
                await websocket.close()
        except Exception as exc:
            logger.warning("SenseVoice STT close failed: {}", type(exc).__name__)
        finally:
            self._websocket = None
            await self._call_event_handler("on_disconnected")

    async def _receive_messages(self):
        websocket = self._websocket
        if websocket is None:
            raise ConnectionError("SenseVoice STT websocket is not connected")
        async for message in websocket:
            if isinstance(message, bytes):
                continue
            try:
                payload = json.loads(message)
            except json.JSONDecodeError:
                logger.warning("SenseVoice STT received non-JSON text")
                continue
            if isinstance(payload, dict):
                await self._handle_server_message(payload)

    async def _handle_server_message(self, payload: dict):
        kind = payload.get("type")
        if kind == "error":
            message = str(payload.get("message") or "transcription failed")
            await self.push_error_frame(ErrorFrame(error=f"SenseVoice STT error: {message}"))
            return
        if kind != "transcript":
            return

        text = str(payload.get("text") or "")
        language = _frame_language(payload.get("language"))
        timestamp = time_now_iso8601()
        if payload.get("is_final"):
            self.confirm_finalize()
            await self.push_frame(
                TranscriptionFrame(
                    text,
                    self._user_id,
                    timestamp,
                    language,
                    result=payload,
                )
            )
            return
        if text:
            await self.push_frame(
                InterimTranscriptionFrame(
                    text,
                    self._user_id,
                    timestamp,
                    language,
                    result=payload,
                )
            )

    async def _send_finalize(self):
        websocket = self._websocket
        if not websocket or websocket.state is not State.OPEN:
            return
        self.request_finalize()
        try:
            await websocket.send(json.dumps({"type": "finalize"}))
        except Exception as exc:
            logger.warning("SenseVoice STT finalize failed: {}", type(exc).__name__)
