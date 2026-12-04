#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
VLLM="$ROOT/.venv/bin/vllm"
if [[ ! -x "$VLLM" ]]; then
  echo "找不到 vLLM-Omni 环境: $VLLM" >&2
  exit 1
fi
mkdir -p "$ROOT/logs" "$ROOT/.cache/huggingface"
if [[ -f "$ROOT/logs/server.pid" ]]; then
  old="$(cat "$ROOT/logs/server.pid" || true)"
  if [[ -n "${old}" ]] && kill -0 "${old}" 2>/dev/null; then
    echo "already running pid ${old}"
    exit 0
  fi
fi
if ss -ltn 'sport = :8091' | grep -q LISTEN; then
  echo "8091 已被占用，Qwen3-TTS Omni 没有启动" >&2
  exit 1
fi
MODEL="${TTS_MODEL_DIR:-/home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/tts-qwen3/models/Qwen3-TTS-12Hz-1.7B-CustomVoice}"
export CUDA_VISIBLE_DEVICES="${CUDA_VISIBLE_DEVICES:-0}"
export PATH="$ROOT/.venv/bin:$PATH"
# Do not point CUDA_HOME at the pip CUDA toolkit. FlashInfer then JIT-compiles
# for sm_120 and the bundled headers do not match nvcc. The sampler falls back.
export VLLM_USE_FLASHINFER_SAMPLER="${VLLM_USE_FLASHINFER_SAMPLER:-0}"
unset CUDA_HOME
export HF_HOME="$ROOT/.cache/huggingface"
export HUGGINGFACE_HUB_CACHE="$ROOT/.cache/huggingface"
export HF_HUB_CACHE="$ROOT/.cache/huggingface"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1
export VLLM_NO_USAGE_STATS=1
export TOKENIZERS_PARALLELISM=false
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
LOG="$ROOT/logs/server.log"
setsid "$VLLM" serve "$MODEL" \
  --omni \
  --host 127.0.0.1 \
  --port 8091 \
  --deploy-config "$ROOT/qwen3_tts.yaml" \
  --trust-remote-code \
  >> "$LOG" 2>&1 < /dev/null &
echo $! > "$ROOT/logs/server.pid"
echo "pid $(cat "$ROOT/logs/server.pid") log $LOG"
