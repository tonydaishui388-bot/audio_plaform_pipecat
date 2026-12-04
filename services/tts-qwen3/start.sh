#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
PY="${TTS_PYTHON:-/home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/tts-cosyvoice/.venv/bin/python}"
if [[ ! -x "$PY" ]]; then
  echo "找不到已有的 CUDA Python: $PY" >&2
  exit 1
fi
mkdir -p logs .cache/huggingface outputs
if [[ -f logs/server.pid ]]; then
  pid="$(cat logs/server.pid)"
  if [[ -d "/proc/${pid}" ]] && tr '\0' ' ' < "/proc/${pid}/cmdline" | grep -q 'tts-qwen3/server.py'; then
    echo "already running pid ${pid}"
    exit 0
  fi
fi
if ss -ltn 'sport = :8102' | grep -q LISTEN; then
  echo "8102 已被占用，Qwen3-TTS 没有启动" >&2
  exit 1
fi
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
export CUDA_VISIBLE_DEVICES=0
export HF_HOME="${PWD}/.cache/huggingface"
export HUGGINGFACE_HUB_CACHE="${PWD}/.cache/huggingface"
export MODELSCOPE_CACHE="${PWD}/models"
export XDG_CACHE_HOME="${PWD}/.cache"
export HF_HUB_DISABLE_TELEMETRY=1
nohup "$PY" "$PWD/server.py" >> logs/server.log 2>&1 &
echo $! > logs/server.pid
echo "pid $(cat logs/server.pid)"
