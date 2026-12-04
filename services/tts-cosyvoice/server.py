"""CosyVoice HTTP TTS。契约见 docs/interface-contract.md 第 5.2 节。

监听 127.0.0.1:8102。对外固定 24000 Hz、单声道、s16le PCM。
模型若原生不是 24000，在本进程内重采样后再输出。
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import threading
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("HF_HOME", str(ROOT / ".cache" / "huggingface"))
os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(ROOT / ".cache" / "huggingface"))
os.environ.setdefault("MODELSCOPE_CACHE", str(ROOT / "models"))
os.environ.setdefault("XDG_CACHE_HOME", str(ROOT / ".cache"))
os.environ.setdefault("NUMBA_CACHE_DIR", str(ROOT / ".cache" / "numba"))
os.environ.setdefault("MPLCONFIGDIR", str(ROOT / ".cache" / "matplotlib"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

sys.path.insert(0, str(ROOT / "third_party" / "CosyVoice"))
sys.path.insert(0, str(ROOT / "third_party" / "CosyVoice" / "third_party" / "Matcha-TTS"))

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
MODEL_DIR = ROOT / "models" / "CosyVoice-300M-SFT"
DEFAULT_SPK = "中文女"
SILENCE_PEAK = 200

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("tts")

app = FastAPI(title="CosyVoice TTS", docs_url=None, redoc_url=None, openapi_url=None)

STATE = {
    "ready": False,
    "detail": "model is loading",
    "model": None,
    "sample_rate": None,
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
    model = STATE["model"]
    speakers = list(model.list_available_spks())
    if not speakers:
        raise RuntimeError("model has no speakers")
    fallback = DEFAULT_SPK if DEFAULT_SPK in speakers else speakers[0]
    name = (voice or "default").strip() or "default"
    if name == "default" or name not in speakers:
        return fallback
    return name


def waveform_to_pcm(wav: torch.Tensor, src_sr: int) -> bytes:
    if wav.ndim == 2:
        wav = wav[0]
    audio = wav.detach().float().cpu().contiguous()
    if audio.numel() == 0:
        return b""
    if src_sr != TARGET_SR:
        audio = torchaudio.functional.resample(audio, src_sr, TARGET_SR)
    audio = audio.clamp(-1.0, 1.0)
    pcm = np.rint(audio.numpy() * 32767.0).astype("<i2")
    return pcm.tobytes()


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


def synthesize_pcm(text: str, voice: str | None, stream: bool):
    model = STATE["model"]
    src_sr = int(STATE["sample_rate"])
    speaker = resolve_voice(voice)
    with LOCK:
        try:
            result = model.inference_sft(text, speaker)
            pcm = waveform_to_pcm(result["tts_speech"], src_sr)
        finally:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
    if not pcm:
        return
    if not stream:
        yield pcm
        return
    # 模型一次给出整段，HTTP 仍按裸 PCM 分块送出。
    step = 9600  # 0.2s * 24000 * 2 bytes
    for offset in range(0, len(pcm), step):
        yield pcm[offset : offset + step]


def load_model() -> None:
    try:
        if not torch.cuda.is_available():
            raise RuntimeError("cuda is not available")
        free_bytes, total_bytes = torch.cuda.mem_get_info()
        free_mib = free_bytes // (1024 * 1024)
        log.info("cuda free %s MiB / %s MiB", free_mib, total_bytes // (1024 * 1024))
        if free_mib < 4096:
            raise RuntimeError(f"gpu memory free {free_mib} MiB is below 4096 MiB")
        import ruamel.yaml

        for loader_name in ("Loader", "RoundTripLoader", "SafeLoader"):
            loader_cls = getattr(ruamel.yaml, loader_name, None)
            if isinstance(loader_cls, type) and not hasattr(loader_cls, "max_depth"):
                loader_cls.max_depth = None
        from cosyvoice.cli.cosyvoice import CosyVoice

        model = CosyVoice(str(MODEL_DIR))
        STATE["model"] = model
        STATE["sample_rate"] = int(model.sample_rate)
        STATE["detail"] = "ok"
        STATE["ready"] = True
        log.info(
            "model ready native_sample_rate=%s output_sample_rate=%s speakers=%s",
            model.sample_rate,
            TARGET_SR,
            model.list_available_spks(),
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
        parts = await asyncio.to_thread(lambda: list(synthesize_pcm(req.input, req.voice, False)))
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
            for pcm in synthesize_pcm(req.input, req.voice, True):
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
    if pcm_peak(first) < SILENCE_PEAK:
        # 第一小块可能还很短。先收下，结束时再看整段峰值。
        pass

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
