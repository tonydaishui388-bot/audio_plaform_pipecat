"""把一轮对话里的 TTS 输出和播放队列各自拼成一条 wav。

PCM 不进事件环。轮次结束时用单独的 HTTP 请求交给监测服务。
"""

from __future__ import annotations

import io
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
import wave

logger = logging.getLogger("pipecat_observatory_sdk.turn_audio")

MAX_SECONDS = 90
_AUDIO_FRAMES = frozenset({"TTSAudioRawFrame", "OutputAudioRawFrame"})


def http_origin(ingest_url: str) -> str:
    parsed = urllib.parse.urlparse(ingest_url)
    if parsed.scheme not in {"ws", "wss", "http", "https"} or not parsed.netloc:
        return ""
    scheme = "https" if parsed.scheme in {"wss", "https"} else "http"
    return f"{scheme}://{parsed.netloc}"


def audio_stage(source_name: str, dest_name: str) -> str | None:
    """只收两处：TTS 交给预缓冲的原始包，以及预缓冲送出去的播放包。"""
    if "Playback" in source_name:
        return "played"
    if "TTS" in source_name and "Playback" in dest_name:
        return "tts"
    return None


def pcm_to_wav(pcm: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate or 24000)
        handle.writeframes(pcm)
    return buf.getvalue()


class TurnAudio:
    def __init__(self, ingest_url: str, session_id: str):
        self.origin = http_origin(ingest_url)
        self.session_id = session_id
        self.turn_id = 0
        self.sample_rate = 24000
        self._tts = bytearray()
        self._played = bytearray()
        self._limit = 24000 * 2 * MAX_SECONDS

    def note(self, source: object, destination: object, frame: object, turn_id: int | None) -> None:
        if turn_id is None or turn_id <= 0:
            return
        stage = audio_stage(type(source).__name__, type(destination).__name__)
        if stage is None or type(frame).__name__ not in _AUDIO_FRAMES:
            return
        audio = getattr(frame, "audio", b"")
        if not isinstance(audio, (bytes, bytearray, memoryview)) or not audio:
            return
        if self.turn_id != turn_id:
            self.flush()
            self.turn_id = turn_id
            self._tts.clear()
            self._played.clear()
        rate = int(getattr(frame, "sample_rate", 0) or 0)
        if rate > 0:
            self.sample_rate = rate
            self._limit = rate * 2 * MAX_SECONDS
        bucket = self._tts if stage == "tts" else self._played
        if len(bucket) >= self._limit:
            return
        room = self._limit - len(bucket)
        bucket.extend(bytes(audio)[:room])

    def flush(self) -> None:
        if self.turn_id <= 0 or not self.origin:
            return
        turn_id = self.turn_id
        rate = self.sample_rate
        payloads = []
        if self._tts:
            payloads.append(("tts", pcm_to_wav(bytes(self._tts), rate)))
        if self._played:
            payloads.append(("played", pcm_to_wav(bytes(self._played), rate)))
        for stage, wav in payloads:
            threading.Thread(
                target=_upload,
                args=(self.origin, self.session_id, turn_id, stage, wav),
                name=f"obs-audio-{turn_id}-{stage}",
                daemon=True,
            ).start()


def _upload(origin: str, session_id: str, turn_id: int, stage: str, wav: bytes) -> None:
    url = (
        f"{origin}/api/v1/sessions/{urllib.parse.quote(session_id)}"
        f"/turns/{turn_id}/audio?stage={stage}"
    )
    req = urllib.request.Request(url, data=wav, method="POST", headers={"Content-Type": "audio/wav"})
    try:
        with urllib.request.urlopen(req, timeout=5):
            return
    except (urllib.error.URLError, TimeoutError, OSError):
        logger.debug("turn audio upload failed", exc_info=True)
