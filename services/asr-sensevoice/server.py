import asyncio
import io
import json
import logging
import os
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.websockets import WebSocket, WebSocketDisconnect

ROOT = Path(__file__).resolve().parent
os.environ["MODELSCOPE_CACHE"] = str(ROOT / "cache")
os.environ["HF_HOME"] = str(ROOT / "cache" / "huggingface")
os.environ["HUGGINGFACE_HUB_CACHE"] = str(ROOT / "cache" / "huggingface")
os.environ["XDG_CACHE_HOME"] = str(ROOT / "cache")

HOST = "127.0.0.1"
PORT = 8101
MODEL_DIR = Path(os.environ.get("ASR_MODEL_DIR", ROOT / "models" / "SenseVoiceSmall"))
MIN_FREE_BYTES = 2560 * 1024 * 1024
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
INTERIM_SECONDS = 0.8
LANGS = {"zh", "en", "ja", "ko", "yue", "auto"}
MODEL_FILES = (
    "model.pt",
    "config.yaml",
    "configuration.json",
    "am.mvn",
    "tokens.json",
    "chn_jpn_yue_eng_ko_spectok.bpe.model",
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("asr-sensevoice")

MODEL = None
MODEL_LOCK = threading.Lock()
app = FastAPI()


def fail(message: str) -> None:
    log.error(message)
    print(f"ASR_START_FAILED {message}", file=sys.stderr, flush=True)
    sys.exit(1)


def normalize_language(value: str | None, default: str = "zh") -> str:
    if value is None:
        return default
    text = value.strip().lower()
    if text == "":
        return default
    code = text.split("-")[0]
    if code in LANGS:
        return code
    return "auto"


def pcm_to_float(pcm: bytes, sample_rate: int, channels: int) -> np.ndarray:
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return np.zeros(0, dtype=np.float32)
    audio = np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float32)
    if channels > 1:
        frames = audio.size // channels
        if frames <= 0:
            return np.zeros(0, dtype=np.float32)
        audio = audio[: frames * channels].reshape(frames, channels).mean(axis=1)
    if sample_rate != 16000:
        n_out = int(round(audio.size * 16000 / sample_rate))
        if n_out <= 0:
            return np.zeros(0, dtype=np.float32)
        if audio.size == 1:
            audio = np.full(n_out, audio[0], dtype=np.float32)
        else:
            x_old = np.linspace(0.0, 1.0, num=audio.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
            audio = np.interp(x_new, x_old, audio).astype(np.float32)
    return np.ascontiguousarray(audio / 32768.0, dtype=np.float32)


class UnsupportedAudio(Exception):
    pass


def wav_to_float(data: bytes) -> np.ndarray:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise UnsupportedAudio()
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getcomptype() != "NONE":
                raise UnsupportedAudio()
            channels = wf.getnchannels()
            rate = wf.getframerate()
            pcm = wf.readframes(wf.getnframes())
    except UnsupportedAudio:
        raise
    except Exception as exc:
        raise UnsupportedAudio() from exc
    if channels < 1 or rate < 1:
        raise UnsupportedAudio()
    return pcm_to_float(pcm, rate, channels)


def decode_result(result, language: str) -> tuple[str, str]:
    raw = ""
    if isinstance(result, list) and result and isinstance(result[0], dict):
        raw = str(result[0].get("text") or "")
    import re

    match = re.search(r"<\|(zh|en|ja|ko|yue)\|>", raw)
    detected = match.group(1) if match else None
    out_lang = language if language != "auto" else (detected or "auto")
    if "<|nospeech|>" in raw or not raw.strip():
        return "", out_lang
    from funasr.utils.postprocess_utils import rich_transcription_postprocess

    try:
        text = rich_transcription_postprocess(raw).strip()
    except Exception:
        log.exception("postprocess failed")
        text = ""
    if text == "❓":
        text = ""
    return text, out_lang


def transcribe_samples(samples: np.ndarray, language: str) -> tuple[str, str]:
    if MODEL is None:
        raise RuntimeError("model not ready")
    if samples.size == 0:
        return "", language if language != "auto" else "auto"
    started = time.perf_counter()
    with MODEL_LOCK:
        result = MODEL.generate(
            input=samples,
            cache={},
            language=language,
            use_itn=True,
        )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    text, out_lang = decode_result(result, language)
    log.info("inference ms=%.1f samples=%d chars=%d", elapsed_ms, int(samples.size), len(text))
    return text, out_lang


def transcribe_pcm(pcm: bytes, sample_rate: int, channels: int, language: str) -> tuple[str, str]:
    return transcribe_samples(pcm_to_float(pcm, sample_rate, channels), language)


def error_body(message: str, error_type: str = "invalid_request_error") -> dict:
    return {"error": {"message": message, "type": error_type}}


@app.get("/health")
def health():
    if MODEL is None:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "detail": "model not ready"},
        )
    return {"status": "ok"}


@app.post("/v1/audio/transcriptions")
async def transcriptions(request: Request):
    if MODEL is None:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "detail": "model not ready"},
        )
    form = await request.form()
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        return JSONResponse(status_code=400, content=error_body("file is required"))
    response_format = str(form.get("response_format") or "json")
    if response_format not in {"json", "text"}:
        return JSONResponse(status_code=400, content=error_body("unsupported response_format"))
    language_value = form.get("language")
    language = normalize_language(None if language_value is None else str(language_value))
    raw = await upload.read()
    if len(raw) > MAX_UPLOAD_BYTES:
        return JSONResponse(status_code=400, content=error_body("file too large"))
    try:
        samples = wav_to_float(raw)
    except UnsupportedAudio:
        return JSONResponse(
            status_code=415,
            content=error_body("unsupported audio format"),
        )
    try:
        text, _lang = await asyncio.to_thread(transcribe_samples, samples, language)
    except Exception:
        log.exception("http transcription failed")
        return JSONResponse(
            status_code=500,
            content=error_body("transcription failed", "server_error"),
        )
    if response_format == "text":
        return Response(content=text, media_type="text/plain; charset=utf-8")
    return JSONResponse(content={"text": text})


async def send_json(websocket: WebSocket, payload: dict) -> None:
    await websocket.send_text(json.dumps(payload, ensure_ascii=False))


@app.websocket("/v1/audio/transcriptions/stream")
async def stream(websocket: WebSocket) -> None:
    await websocket.accept()
    if MODEL is None:
        await send_json(websocket, {"type": "error", "message": "model not ready"})
        await websocket.close()
        return

    started = False
    language = "zh"
    sample_rate = 16000
    channels = 1
    buffer = bytearray()
    since_interim = 0
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            text_msg = message.get("text")
            binary = message.get("bytes")
            if text_msg is not None:
                try:
                    payload = json.loads(text_msg)
                except json.JSONDecodeError:
                    await send_json(websocket, {"type": "error", "message": "invalid json"})
                    await websocket.close()
                    return
                if not isinstance(payload, dict):
                    await send_json(websocket, {"type": "error", "message": "invalid json"})
                    await websocket.close()
                    return
                kind = payload.get("type")
                if kind == "start":
                    if payload.get("format", "pcm_s16le") != "pcm_s16le":
                        await send_json(
                            websocket,
                            {"type": "error", "message": "unsupported audio format"},
                        )
                        await websocket.close()
                        return
                    try:
                        sample_rate = int(payload.get("sample_rate", 16000))
                        channels = int(payload.get("channels", 1))
                    except (TypeError, ValueError):
                        await send_json(websocket, {"type": "error", "message": "invalid audio params"})
                        await websocket.close()
                        return
                    if sample_rate < 8000 or sample_rate > 48000 or channels < 1 or channels > 8:
                        await send_json(websocket, {"type": "error", "message": "invalid audio params"})
                        await websocket.close()
                        return
                    language = normalize_language(
                        None if payload.get("language") is None else str(payload.get("language"))
                    )
                    buffer.clear()
                    since_interim = 0
                    started = True
                elif kind == "finalize":
                    if not started:
                        await send_json(websocket, {"type": "error", "message": "expected start"})
                        await websocket.close()
                        return
                    text_out, lang_out = await asyncio.to_thread(
                        transcribe_pcm, bytes(buffer), sample_rate, channels, language
                    )
                    await send_json(
                        websocket,
                        {
                            "type": "transcript",
                            "text": text_out,
                            "is_final": True,
                            "language": lang_out,
                        },
                    )
                    buffer.clear()
                    since_interim = 0
                else:
                    await send_json(websocket, {"type": "error", "message": "unknown message type"})
                    await websocket.close()
                    return
            elif binary is not None:
                if not started:
                    await send_json(websocket, {"type": "error", "message": "expected start"})
                    await websocket.close()
                    return
                buffer.extend(binary)
                since_interim += len(binary)
                threshold = int(sample_rate * channels * 2 * INTERIM_SECONDS)
                if threshold > 0 and since_interim >= threshold:
                    text_out, lang_out = await asyncio.to_thread(
                        transcribe_pcm, bytes(buffer), sample_rate, channels, language
                    )
                    since_interim = 0
                    if text_out:
                        await send_json(
                            websocket,
                            {
                                "type": "transcript",
                                "text": text_out,
                                "is_final": False,
                                "language": lang_out,
                            },
                        )
    except WebSocketDisconnect:
        return
    except Exception:
        log.exception("websocket failed")
        try:
            await send_json(websocket, {"type": "error", "message": "transcription failed"})
            await websocket.close()
        except Exception:
            return


def load_model() -> None:
    global MODEL
    import torch
    from funasr import AutoModel

    if not torch.cuda.is_available():
        fail("没有可用的 CUDA 设备")
    free, total = torch.cuda.mem_get_info()
    log.info("gpu free_mib=%.0f total_mib=%.0f", free / 1048576, total / 1048576)
    if free < MIN_FREE_BYTES:
        fail(
            f"显存不足：空闲 {free / 1048576:.0f} MiB，需要至少 2560 MiB。没有结束其他进程。"
        )
    missing = [name for name in MODEL_FILES if not (MODEL_DIR / name).is_file()]
    if missing:
        fail("模型文件不完整，缺少 " + ",".join(missing))
    try:
        MODEL = AutoModel(model=str(MODEL_DIR), device="cuda:0", disable_update=True)
    except Exception as exc:
        log.exception("model load failed")
        if "out of memory" in str(exc).lower():
            fail("显存不足，模型加载失败。没有结束其他进程。")
        fail("模型加载失败")
    log.info("model loaded from %s", MODEL_DIR)


def main() -> None:
    load_model()
    log.info("ASR ready")
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
