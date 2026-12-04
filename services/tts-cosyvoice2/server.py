"""CosyVoice2 HTTP TTS。

监听 127.0.0.1:8112。整句走 bistream，以 24000 Hz 单声道 s16le PCM 返回。
参考音频裁到和参考文本对齐，避免把「还好哟」读进每一句。
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CV = ROOT / "third_party" / "CosyVoice"
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
sys.path.insert(0, str(CV))
sys.path.insert(0, str(CV / "third_party" / "Matcha-TTS"))

import numpy as np
import torch
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

HOST = "127.0.0.1"
PORT = 8112
TARGET_SR = 24000
MODEL_DIR = ROOT / "models" / "CosyVoice2-0.5B"
PROMPT_WAV = ROOT / "prompt_aligned.wav"
PROMPT_TEXT = "希望你以后能够做。"
SILENCE_PEAK = 200

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cosyvoice2")

app = FastAPI(title="CosyVoice2 TTS", docs_url=None, redoc_url=None, openapi_url=None)
STATE = {
    "ready": False,
    "detail": "model is loading",
    "model": None,
    "sample_rate": None,
    "pad_pieces": 0,
}
LOCK = threading.Lock()


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    input: str | None = None
    voice: str | None = None
    response_format: str | None = None
    sample_rate: int | None = None


def invalid(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"error": {"message": message, "type": "invalid_request_error"}},
    )


def not_ready() -> JSONResponse:
    return JSONResponse(status_code=503, content={"status": "error", "detail": STATE["detail"]})


def waveform_to_pcm(wav: torch.Tensor, src_sr: int) -> bytes:
    if wav.ndim == 2:
        wav = wav[0]
    audio = wav.detach().float().cpu().contiguous()
    if audio.numel() == 0:
        return b""
    if src_sr != TARGET_SR:
        audio = torch.nn.functional.interpolate(
            audio.view(1, 1, -1),
            size=max(1, int(audio.shape[-1] * TARGET_SR / src_sr)),
            mode="linear",
            align_corners=False,
        ).view(-1)
    audio = audio.clamp(-1.0, 1.0)
    return np.rint(audio.numpy() * 32767.0).astype("<i2").tobytes()


def prompt_pad_count(model) -> int:
    """参考语音比参考文本长时，bistream 会把没消耗完的句尾读出来。"""
    frontend = model.frontend
    prompt = frontend.text_normalize(PROMPT_TEXT, split=False, text_frontend=True)
    if isinstance(prompt, list):
        prompt = prompt[0] if prompt else PROMPT_TEXT
    text_token, _ = frontend._extract_text_token(prompt)
    speech_token, _ = frontend._extract_speech_token(str(PROMPT_WAV))
    speech_feat, _ = frontend._extract_speech_feat(str(PROMPT_WAV))
    n_text = int(text_token.shape[1])
    n_speech = min(int(speech_feat.shape[1] / 2), int(speech_token.shape[1]))
    need = ((n_speech + 14) // 15) * 5
    # 多出来的文本 token 会被当成正文读出来，所以这里不补字。
    log.info("prompt text_tokens=%s speech_tokens=%s uncovered_text=%s", n_text, n_speech, max(0, need - n_text))
    return 0


def synthesize(text: str):
    model = STATE["model"]
    src_sr = int(STATE["sample_rate"])
    def pieces():
        yield text

    with LOCK:
        # 必须走 bistream。整句 llm.inference 会把采样打满，出来的是噪音。
        for output in model.inference_zero_shot(pieces(), PROMPT_TEXT, str(PROMPT_WAV), stream=False):
            pcm = waveform_to_pcm(output["tts_speech"], src_sr)
            if pcm:
                yield pcm
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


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
        import soundfile as sf
        import cosyvoice.cli.frontend as frontend
        import cosyvoice.utils.file_utils as file_utils

        def load_wav(wav, target_sr, min_sr=16000):
            audio, sr = sf.read(str(wav), dtype="float32", always_2d=False)
            if getattr(audio, "ndim", 1) > 1:
                audio = audio.mean(axis=1)
            speech = torch.from_numpy(audio).unsqueeze(0)
            if sr != target_sr:
                speech = torch.nn.functional.interpolate(
                    speech.unsqueeze(0),
                    size=max(1, int(speech.shape[-1] * target_sr / sr)),
                    mode="linear",
                    align_corners=False,
                ).squeeze(0)
            return speech

        file_utils.load_wav = load_wav
        frontend.load_wav = load_wav
        from cosyvoice.cli.cosyvoice import CosyVoice2

        model = CosyVoice2(str(MODEL_DIR), load_jit=False, load_trt=False, load_vllm=False, fp16=False)
        STATE["model"] = model
        STATE["sample_rate"] = int(model.sample_rate)
        STATE["pad_pieces"] = prompt_pad_count(model)
        STATE["detail"] = "ok"
        STATE["ready"] = True
        log.info("model ready sample_rate=%s", model.sample_rate)
    except Exception as exc:
        STATE["ready"] = False
        STATE["detail"] = f"model load failed: {exc}"[:300]
        log.exception("model load failed")


@app.on_event("startup")
def startup() -> None:
    threading.Thread(target=load_model, name="cosyvoice2-load", daemon=True).start()


@app.get("/health")
def health():
    if STATE["ready"]:
        return {"status": "ok", "model": "cosyvoice2", "sample_rate": STATE["sample_rate"]}
    return not_ready()


@app.post("/v1/audio/speech/stream")
async def speech_stream(req: SpeechRequest):
    text = (req.input or "").strip()
    if not text:
        return invalid("input is empty")
    if req.sample_rate not in (None, TARGET_SR):
        return invalid("sample_rate must be 24000")
    if not STATE["ready"]:
        return not_ready()

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()

    def produce() -> None:
        try:
            for chunk in synthesize(text):
                loop.call_soon_threadsafe(queue.put_nowait, chunk)
        except BaseException as exc:  # noqa: BLE001 - surface inference failures to the response
            loop.call_soon_threadsafe(queue.put_nowait, exc)
        else:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=produce, name="cosyvoice2-synth", daemon=True).start()

    async def body():
        while True:
            item = await queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                log.exception("synthesis failed", exc_info=item)
                return
            yield item

    return StreamingResponse(body(), media_type="application/octet-stream")


def main() -> None:
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
