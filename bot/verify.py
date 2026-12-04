"""用真实 ASR、本机 Agent、当前 TTS_SERVICE 跑一遍进程内管道。"""

from __future__ import annotations

import asyncio
import json
import sys
import wave
from pathlib import Path

_BOT = Path(__file__).resolve().parent
if str(_BOT) not in sys.path:
    sys.path.insert(0, str(_BOT))
_SRC = _BOT.parent / "vendor" / "pipecat" / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import httpx2
from loguru import logger

from pipecat.frames.frames import (
    EndFrame,
    ErrorFrame,
    InputAudioRawFrame,
    InterimTranscriptionFrame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.workers.runner import WorkerRunner

from bot import build_aggregators, build_llm, build_stt, build_tts
from config import UnknownTTSServiceError, dependency_failures, llm_base_url

WAV_PATH = _BOT.parent / "services" / "asr-sensevoice" / "testdata" / "zh.wav"
RESULT_PATH = _BOT / "logs" / "verify-result.json"
TIMEOUT_SECS = 180


def _acceptable_transcript(text: str) -> bool:
    compact = (
        text.replace(" ", "")
        .replace("，", "")
        .replace("。", "")
        .replace(".", "")
        .replace("到", "至")
    )
    has_hours = "开放时间" in compact
    has_morning = "早上" in compact or "上午" in compact
    has_afternoon = "下午" in compact
    has_nine = "9" in compact or "九" in compact
    has_five = "5" in compact or "五" in compact
    return has_hours and has_morning and has_afternoon and has_nine and has_five


def _pcm_peak(pcm: bytes) -> int:
    peak = 0
    usable = pcm[: len(pcm) // 2 * 2]
    for index in range(0, len(usable), 2):
        sample = int.from_bytes(usable[index : index + 2], "little", signed=True)
        magnitude = abs(sample)
        if magnitude > peak:
            peak = magnitude
    return peak


def _load_wav(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        width = handle.getsampwidth()
        pcm = handle.readframes(handle.getnframes())
    if channels != 1 or width != 2:
        raise RuntimeError(f"unexpected wav layout channels={channels} width={width}")
    return pcm, rate


class Capture(BaseObserver):
    def __init__(self):
        super().__init__(observe_every_push=False)
        self.final_texts: list[str] = []
        self.interim_texts: list[str] = []
        self.llm_parts: list[str] = []
        self.audio = bytearray()
        self.sample_rates: set[int] = set()
        self.errors: list[str] = []
        self.frame_names: list[str] = []
        self.tts_stopped = asyncio.Event()
        self.llm_ended = asyncio.Event()

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        if len(self.frame_names) < 80:
            self.frame_names.append(type(frame).__name__)
        if isinstance(frame, ErrorFrame):
            self.errors.append(str(frame.error))
        elif isinstance(frame, TranscriptionFrame):
            if frame.text:
                self.final_texts.append(frame.text)
        elif isinstance(frame, InterimTranscriptionFrame):
            if frame.text:
                self.interim_texts.append(frame.text)
        elif isinstance(frame, LLMTextFrame):
            self.llm_parts.append(frame.text)
        elif isinstance(frame, LLMFullResponseEndFrame):
            self.llm_ended.set()
        elif isinstance(frame, TTSAudioRawFrame):
            self.audio.extend(frame.audio)
            self.sample_rates.add(frame.sample_rate)
        elif isinstance(frame, TTSStoppedFrame) and self.audio:
            self.tts_stopped.set()


def _install_http_capture(requests: list[str], responses: list[str], urls: list[str]):
    original = httpx2.AsyncClient.send

    async def send(self, request, *args, **kwargs):
        url = str(request.url)
        if "chat/completions" in url:
            urls.append(url)
            try:
                body = request.content
            except Exception:
                body = b""
            if isinstance(body, bytes) and body:
                requests.append(body.decode("utf-8", errors="replace"))
        response = await original(self, request, *args, **kwargs)
        stream = getattr(response, "stream", None)
        if "chat/completions" in url and stream is not None:
            sink = bytearray()

            class Tee(httpx2.AsyncByteStream):
                async def __aiter__(self):
                    try:
                        async for chunk in stream:
                            sink.extend(chunk)
                            yield chunk
                    finally:
                        responses.append(sink.decode("utf-8", errors="replace"))

                async def aclose(self):
                    await stream.aclose()

            response.stream = Tee()
        return response

    httpx2.AsyncClient.send = send


async def _run_pipeline() -> dict:
    pcm, sample_rate = _load_wav(WAV_PATH)
    # 样例末尾已有静音。再补一段会让 SenseVoice 把「开放」听成「开饭」。
    audio = pcm
    chunk_bytes = int(sample_rate * 0.02) * 2

    requests: list[str] = []
    responses: list[str] = []
    urls: list[str] = []
    _install_http_capture(requests, responses, urls)

    stt = build_stt()
    llm = build_llm()
    tts = build_tts()
    context = LLMContext()
    user_aggregator, assistant_aggregator = build_aggregators(context)
    capture = Capture()
    pipeline = Pipeline([stt, user_aggregator, llm, tts, assistant_aggregator])
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
        ),
        observers=[capture],
        enable_rtvi=False,
        cancel_on_idle_timeout=False,
    )
    started = asyncio.Event()

    @worker.event_handler("on_pipeline_started")
    async def on_pipeline_started(_worker, _frame):
        started.set()

    async def feed():
        await asyncio.wait_for(started.wait(), timeout=30)
        for offset in range(0, len(audio), chunk_bytes):
            piece = audio[offset : offset + chunk_bytes]
            await worker.queue_frame(
                InputAudioRawFrame(audio=piece, sample_rate=sample_rate, num_channels=1)
            )
        try:
            await asyncio.wait_for(capture.tts_stopped.wait(), timeout=TIMEOUT_SECS)
        except TimeoutError:
            pass
        await worker.queue_frame(EndFrame())

    runner = WorkerRunner()
    await runner.add_workers(worker)
    await asyncio.gather(runner.run(), feed())

    transcript = "".join(capture.final_texts) or (capture.interim_texts[-1] if capture.interim_texts else "")
    reply = "".join(capture.llm_parts).strip()
    raw = "\n".join(responses)
    request_body = "\n".join(requests)
    peak = _pcm_peak(bytes(capture.audio))
    sample_rates = sorted(capture.sample_rates)
    forbidden = ["reasoning_content", "<think>", "</think>"]
    raw_hits = [item for item in forbidden if item in raw or item in reply]
    llm_host_ok = bool(urls) and all("127.0.0.1:8103" in url for url in urls)
    compact_request = request_body.replace(" ", "")
    thinking_off = '"enable_thinking":false' in compact_request
    return {
        "transcript": transcript,
        "transcript_ok": _acceptable_transcript(transcript),
        "interim_count": len(capture.interim_texts),
        "final_count": len(capture.final_texts),
        "llm_reply": reply,
        "llm_reply_ok": bool(reply) and not raw_hits,
        "raw_response_present": bool(raw),
        "raw_forbidden_hits": raw_hits,
        "thinking_disabled_in_request": thinking_off,
        "llm_urls": urls,
        "llm_host_ok": llm_host_ok,
        "audio_bytes": len(capture.audio),
        "audio_sample_rates": sample_rates,
        "audio_peak": peak,
        "audio_ok": bool(capture.audio) and sample_rates == [24000] and peak >= 200,
        "errors": capture.errors[:10],
        "frame_names": capture.frame_names,
        "llm_base_url": llm_base_url(),
    }


def main() -> int:
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    try:
        failures = dependency_failures()
    except UnknownTTSServiceError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    if failures:
        print(json.dumps({"ok": False, "dependency_failures": failures}, ensure_ascii=False))
        return 1
    result = asyncio.run(_run_pipeline())
    result["ok"] = bool(
        result["transcript_ok"]
        and result["llm_reply_ok"]
        and result["raw_response_present"]
        and not result["raw_forbidden_hits"]
        and result["thinking_disabled_in_request"]
        and result["llm_host_ok"]
        and result["audio_ok"]
    )
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    printable = dict(result)
    reply = printable.get("llm_reply") or ""
    if len(reply) > 180:
        printable["llm_reply"] = reply[:180] + "…"
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
