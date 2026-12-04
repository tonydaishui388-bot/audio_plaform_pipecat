"""Qwen3-TTS HTTP 服务。契约见 docs/interface-contract.md 第 5.2 节。

监听 127.0.0.1:8102。bot 只有在 TTS_SERVICE=qwen3 时才连接，默认不连。
对外固定 24000 Hz、单声道、s16le PCM。
使用 Qwen3-TTS-12Hz-1.7B-CustomVoice，文本按模型的流式输入方式送入。
官方 qwen-tts 0.1.1 要等 codec 序列生成完才给出码本；本服务随后按窗口解码，
每解出一块就把 PCM 送出，不再等整段波形拼完。
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("HF_HOME", str(ROOT / ".cache" / "huggingface"))
os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(ROOT / ".cache" / "huggingface"))
os.environ.setdefault("MODELSCOPE_CACHE", str(ROOT / "models"))
os.environ.setdefault("XDG_CACHE_HOME", str(ROOT / ".cache"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import numpy as np
import torch
import torchaudio
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

HOST = "127.0.0.1"
PORT = 8102
TARGET_SR = 24000
MODEL_DIR = ROOT / "models" / "Qwen3-TTS-12Hz-1.7B-CustomVoice"
DEFAULT_SPEAKER = "Vivian"
SPEAKER_ALIASES = {
    "default": DEFAULT_SPEAKER,
    "中文女": DEFAULT_SPEAKER,
    "cosyvoice": DEFAULT_SPEAKER,
}
DECODE_CODES = 24
DECODE_CONTEXT = 25
SILENCE_PEAK = 200

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("tts")

app = FastAPI(title="Qwen3-TTS", docs_url=None, redoc_url=None, openapi_url=None)

STATE = {
    "ready": False,
    "detail": "model is loading",
    "model": None,
    "sample_rate": TARGET_SR,
    "speakers": [],
}
LOCK = threading.Lock()


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    input: str | None = None
    voice: str | None = None
    response_format: str | None = None
    sample_rate: int | None = None


def invalid(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": "invalid_request_error"}},
    )


def not_ready() -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"status": "error", "detail": STATE["detail"]},
    )


def validate(req: SpeechRequest, response_format: str) -> JSONResponse | None:
    text = (req.input or "").strip()
    if not text:
        return invalid("input is empty")
    if req.response_format is None:
        req.response_format = response_format
    if req.response_format != response_format:
        return invalid(f"response_format must be {response_format}")
    if req.sample_rate is None:
        req.sample_rate = TARGET_SR
    if req.sample_rate != TARGET_SR:
        return invalid("sample_rate must be 24000")
    req.input = text
    return None


def resolve_voice(voice: str | None) -> str:
    speakers = STATE["speakers"]
    name = (voice or "default").strip() or "default"
    mapped = SPEAKER_ALIASES.get(name, name)
    by_lower = {item.lower(): item for item in speakers}
    if mapped.lower() in by_lower:
        return by_lower[mapped.lower()]
    if DEFAULT_SPEAKER.lower() in by_lower:
        return by_lower[DEFAULT_SPEAKER.lower()]
    if speakers:
        return speakers[0]
    raise RuntimeError("model has no speakers")


def waveform_to_pcm(wav: np.ndarray, src_sr: int) -> bytes:
    audio = np.asarray(wav, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        return b""
    if src_sr != TARGET_SR:
        tensor = torch.from_numpy(audio).unsqueeze(0)
        tensor = torchaudio.functional.resample(tensor, src_sr, TARGET_SR)
        audio = tensor.squeeze(0).numpy()
    audio = np.clip(audio, -1.0, 1.0)
    return (audio * 32767.0).astype("<i2").tobytes()


def pcm_peak(pcm: bytes) -> int:
    if len(pcm) < 2:
        return 0
    samples = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2")
    if samples.size == 0:
        return 0
    return int(np.max(np.abs(samples)))


def pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(TARGET_SR)
        handle.writeframes(pcm)
    return buf.getvalue()


def iter_pcm(text: str, voice: str | None):
    """生成 codec，再按窗口解码并逐块交出 24000 Hz PCM。"""
    model = STATE["model"]
    speaker = resolve_voice(voice)
    started = time.perf_counter()
    with LOCK, torch.inference_mode():
        codes = _talker_codes(model, text, speaker)
        talker_ms = (time.perf_counter() - started) * 1000
        code_len = int(codes.shape[0] if getattr(codes, "ndim", 0) >= 1 else 0)
        log.info(
            "stage talker_ms=%.0f chars=%s speaker=%s codes=%s",
            talker_ms,
            len(text),
            speaker,
            code_len,
        )
        first = True
        pcm_bytes = 0
        decode_started = time.perf_counter()
        for pcm in _decode_codes(model, codes):
            if first:
                log.info(
                    "stage first_pcm_ms=%.0f talker_ms=%.0f chars=%s",
                    (time.perf_counter() - started) * 1000,
                    talker_ms,
                    len(text),
                )
                first = False
            pcm_bytes += len(pcm)
            yield pcm
        log.info(
            "stage done total_ms=%.0f talker_ms=%.0f decode_ms=%.0f pcm_bytes=%s chars=%s",
            (time.perf_counter() - started) * 1000,
            talker_ms,
            (time.perf_counter() - decode_started) * 1000,
            pcm_bytes,
            len(text),
        )


def _talker_codes(model, text: str, speaker: str):
    languages = ["Auto"]
    instructs = [""]
    input_ids = model._tokenize_texts([model._build_assistant_text(text)])
    instruct_ids = [None]
    gen_kwargs = model._merge_generate_kwargs()
    talker_codes_list, _ = model.model.generate(
        input_ids=input_ids,
        instruct_ids=instruct_ids,
        languages=languages,
        speakers=[speaker],
        non_streaming_mode=False,
        **gen_kwargs,
    )
    if not talker_codes_list:
        raise RuntimeError("talker returned no codes")
    return talker_codes_list[0]


def _decode_codes(model, codes: torch.Tensor):
    tokenizer = model.model.speech_tokenizer
    sample_rate = int(tokenizer.get_output_sample_rate())
    decoder = tokenizer.model.decoder
    upsample = int(decoder.total_upsample)
    tensor = codes.detach()
    if tensor.ndim == 2:
        tensor = tensor.unsqueeze(0)
    tensor = torch.clamp(tensor, min=0)
    # decoder 吃 (batch, quantizers, time)
    frames = tensor.transpose(1, 2)
    total = int(frames.shape[-1])
    start = 0
    emitted = 0
    limit = total * upsample
    while start < total:
        end = min(start + DECODE_CODES, total)
        context = DECODE_CONTEXT if start > DECODE_CONTEXT else start
        chunk = frames[..., start - context : end]
        wav = decoder(chunk)
        piece = wav[..., context * decoder.total_upsample :]
        audio = piece.squeeze().detach().float().cpu().numpy()
        pcm = waveform_to_pcm(audio, sample_rate)
        emitted += len(pcm) // 2
        if emitted > limit and pcm:
            overflow = (emitted - limit) * 2
            if overflow < len(pcm):
                pcm = pcm[:-overflow]
            else:
                pcm = b""
        if pcm:
            yield pcm
        start = end


def load_model() -> None:
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("cuda is not available")
        free_bytes, total_bytes = torch.cuda.mem_get_info()
        free_mib = free_bytes // (1024 * 1024)
        log.info("cuda free %s MiB / %s MiB", free_mib, total_bytes // (1024 * 1024))
        if free_mib < 7000:
            raise RuntimeError(f"gpu memory free {free_mib} MiB is below 7000 MiB")
        from qwen_tts import Qwen3TTSModel

        model = Qwen3TTSModel.from_pretrained(
            str(MODEL_DIR),
            device_map="cuda:0",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        speakers = list(model.get_supported_speakers() or [])
        STATE["model"] = model
        STATE["speakers"] = speakers
        STATE["sample_rate"] = int(model.model.speech_tokenizer.get_output_sample_rate())
        STATE["detail"] = "ok"
        STATE["ready"] = True
        log.info(
            "model ready native_sample_rate=%s speakers=%s",
            STATE["sample_rate"],
            speakers,
        )
    except Exception as exc:
        STATE["ready"] = False
        STATE["detail"] = f"model load failed: {exc}"[:300]
        log.exception("model load failed")


@app.get("/health")
def health():
    if STATE["ready"]:
        return {"status": "ok"}
    return JSONResponse(status_code=503, content={"status": "error", "detail": STATE["detail"]})


@app.post("/v1/audio/speech")
async def speech(req: SpeechRequest):
    bad = validate(req, "wav")
    if bad is not None:
        return bad
    if not STATE["ready"]:
        return not_ready()
    try:
        parts = await asyncio.to_thread(lambda: list(iter_pcm(req.input, req.voice)))
    except Exception:
        log.exception("synthesis failed")
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "synthesis failed", "type": "server_error"}},
        )
    pcm = b"".join(parts)
    if pcm_peak(pcm) < SILENCE_PEAK:
        log.error("synthesis produced silence bytes=%s", len(pcm))
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "synthesis produced no audio", "type": "server_error"}},
        )
    return Response(content=pcm_to_wav(pcm), media_type="audio/wav")


@app.post("/v1/audio/speech/stream")
async def speech_stream(req: SpeechRequest):
    bad = validate(req, "pcm")
    if bad is not None:
        return bad
    if not STATE["ready"]:
        return not_ready()

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=8)
    done = object()
    error: dict = {}

    def worker() -> None:
        try:
            for pcm in iter_pcm(req.input, req.voice):
                asyncio.run_coroutine_threadsafe(queue.put(pcm), loop).result()
        except Exception as exc:
            error["exc"] = exc
            log.exception("stream synthesis failed")
        finally:
            asyncio.run_coroutine_threadsafe(queue.put(done), loop).result()

    threading.Thread(target=worker, daemon=True).start()
    first = await queue.get()
    if first is done:
        log.error("stream produced no audio: %s", error.get("exc"))
        return JSONResponse(
            status_code=500,
            content={"error": {"message": "synthesis produced no audio", "type": "server_error"}},
        )

    async def generate():
        yield first
        while True:
            item = await queue.get()
            if item is done:
                return
            yield item

    return StreamingResponse(generate(), media_type="application/octet-stream")


def main() -> None:
    if not MODEL_DIR.is_dir():
        STATE["detail"] = f"model dir missing: {MODEL_DIR.name}"
        log.error(STATE["detail"])
    else:
        threading.Thread(target=load_model, daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
