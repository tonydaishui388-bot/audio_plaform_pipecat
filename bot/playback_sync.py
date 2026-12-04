"""每句先攒一段音频再交给播放器，并按已播出的时长露出文字。"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from urllib.parse import quote

from loguru import logger

from pipecat.frames.frames import (
    AggregatedTextFrame,
    CancelFrame,
    Frame,
    InterruptionFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
    TTSTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.utils.text.base_text_aggregator import TextType

# 第一包只有约 0.17 秒，直接播完就会空等下一包。
PREROLL_SECONDS = 0.5
# 中文口语大约这个速度。文字按已经交给播放器的音频往前走，不再跟着大模型 token。
CHARS_PER_SECOND = 4.5
# 大块音频切开，文字才能插在对应的声音后面。
SLICE_SECONDS = 0.25

_state_reporter = None
_state_reporter_ready = False


def _emit_state(processor: PlaybackSyncProcessor, status: str, widgets: list) -> None:
    """观测未接入时只探测一次，之后直接返回。"""
    global _state_reporter, _state_reporter_ready
    if not _state_reporter_ready:
        _state_reporter_ready = True
        try:
            from pipecat_observatory_sdk import emit_processor_state

            _state_reporter = emit_processor_state
        except Exception:
            _state_reporter = None
    if _state_reporter is None:
        return
    _state_reporter(processor, status, widgets)


def _duration_seconds(frame: TTSAudioRawFrame) -> float:
    width = 2 * max(frame.num_channels, 1)
    if not frame.sample_rate or width <= 0 or not frame.audio:
        return 0.0
    return len(frame.audio) / (frame.sample_rate * width)


class PlaybackSyncProcessor(FrameProcessor):
    """放在 TTS 和输出传输之间。

    每句先攒够 ``PREROLL_SECONDS`` 再往下送。文字按送出的音频时长切成小段，
    跟在对应音频后面进入播放队列，所以页面上的字会跟着声音走。
    """

    def __init__(
        self,
        session_id: str | None = None,
        agent_base_url: str | None = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._session_id = session_id or None
        self._agent_base_url = agent_base_url.rstrip("/") if agent_base_url else None
        self._truncate_tasks: set[asyncio.Task] = set()
        self._spoken = ""
        self._reset()

    def _reset(self) -> None:
        self._remaining = ""
        self._spoken = ""
        self._credit = 0.0
        self._holding = False
        self._held: list[TTSAudioRawFrame] = []
        self._held_seconds = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, InterruptionFrame):
            played = self._spoken.strip()
            unfinished = bool(self._remaining) or bool(self._spoken)
            self._reset()
            if unfinished and self._session_id and self._agent_base_url:
                self._schedule_truncate(played)
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, CancelFrame):
            self._reset()
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, AggregatedTextFrame) and not isinstance(frame, TTSTextFrame):
            if frame.will_be_spoken and frame.text.strip():
                await self._flush_hold()
                self._remaining += frame.text
                self._holding = True
                return
        if isinstance(frame, TTSAudioRawFrame):
            await self._take_audio(frame)
            return
        if isinstance(frame, TTSTextFrame):
            await self._flush_hold()
            await self._emit_text(self._remaining)
            self._remaining = ""
            self._credit = 0.0
            self._holding = False
        if isinstance(frame, TTSStoppedFrame):
            await self._flush_hold()
            await self._emit_text(self._remaining)
            self._remaining = ""
            self._credit = 0.0
            self._holding = False
            self._spoken = ""
        await self.push_frame(frame, direction)

    def _schedule_truncate(self, played: str) -> None:
        try:
            task = asyncio.create_task(self._post_truncate(played))
        except Exception as exc:
            logger.warning("打断截断未能发起 session_id={} error={}", self._session_id, exc)
            return
        self._truncate_tasks.add(task)
        task.add_done_callback(self._truncate_tasks.discard)

    async def _post_truncate(self, played: str) -> None:
        session_id = self._session_id
        base = self._agent_base_url
        if not session_id or not base:
            return
        url = f"{base}/v1/sessions/{quote(session_id, safe='')}/truncate"
        body = json.dumps({"played_text": played}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        def _send() -> None:
            with urllib.request.urlopen(request, timeout=2) as response:
                response.read()

        try:
            await asyncio.to_thread(_send)
        except Exception as exc:
            logger.warning("打断截断请求失败 session_id={} error={}", session_id, exc)

    async def _take_audio(self, frame: TTSAudioRawFrame):
        if _is_digital_silence(frame):
            return
        if not self._holding:
            await self._forward_audio(frame)
            self._report_state()
            return
        self._held.append(frame)
        self._held_seconds += _duration_seconds(frame)
        if self._held_seconds < PREROLL_SECONDS:
            self._report_state()
            return
        await self._flush_hold()

    async def _flush_hold(self):
        held = self._held
        self._held = []
        self._held_seconds = 0.0
        self._holding = False
        for frame in held:
            await self._forward_audio(frame)
        self._report_state()

    def _report_state(self) -> None:
        holding = self._holding and self._held_seconds < PREROLL_SECONDS
        _emit_state(
            self,
            "buffering" if holding else "active",
            [
                {
                    "key": "preroll",
                    "label": "预缓冲",
                    "type": "progress_bar",
                    "value": round(self._held_seconds, 3),
                    "max": PREROLL_SECONDS,
                    "unit": "s",
                    "tone": "warn" if holding else "ok",
                },
                {
                    "key": "remaining_chars",
                    "label": "待播字幕",
                    "type": "metric_pill",
                    "value": len(self._remaining),
                    "unit": "字",
                },
            ],
        )

    async def _forward_audio(self, frame: TTSAudioRawFrame):
        for piece in _slices(frame):
            await self.push_frame(piece)
            await self._emit_text(self._chars_for(piece))

    def _chars_for(self, frame: TTSAudioRawFrame) -> str:
        if not self._remaining:
            return ""
        self._credit += _duration_seconds(frame) * CHARS_PER_SECOND
        count = int(self._credit)
        if count <= 0:
            return ""
        count = min(count, len(self._remaining))
        self._credit -= count
        text = self._remaining[:count]
        self._remaining = self._remaining[count:]
        return text

    async def _emit_text(self, text: str):
        if text:
            self._spoken += text
            frame = TTSTextFrame(text, text_type=TextType.SENTENCE)
            frame.append_to_context = False
            frame.will_be_spoken = True
            await self.push_frame(frame)
        self._report_state()


def _is_digital_silence(frame: TTSAudioRawFrame) -> bool:
    """整段都是零的 PCM。TTS 有时会在一句话中间塞几秒这种静音。"""
    audio = frame.audio
    if not audio:
        return True
    limit = len(audio) - 1
    step = 64
    for offset in range(0, limit, step):
        sample = int.from_bytes(audio[offset : offset + 2], "little", signed=True)
        if sample > 32 or sample < -32:
            return False
    return True


def _slices(frame: TTSAudioRawFrame) -> list[TTSAudioRawFrame]:
    duration = _duration_seconds(frame)
    if duration <= SLICE_SECONDS or not frame.sample_rate:
        return [frame]
    width = 2 * max(frame.num_channels, 1)
    step = max(width, int(frame.sample_rate * SLICE_SECONDS) * width)
    pieces: list[TTSAudioRawFrame] = []
    audio = frame.audio
    offset = 0
    while offset < len(audio):
        chunk = audio[offset : offset + step]
        offset += step
        piece = TTSAudioRawFrame(
            audio=chunk,
            sample_rate=frame.sample_rate,
            num_channels=frame.num_channels,
            context_id=frame.context_id,
        )
        piece.transport_destination = frame.transport_destination
        pieces.append(piece)
    return pieces
