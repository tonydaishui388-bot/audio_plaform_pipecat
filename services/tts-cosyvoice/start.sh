#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs .cache/huggingface outputs
if [[ -f logs/server.pid ]]; then
  pid="$(cat logs/server.pid)"
  if [[ -d "/proc/${pid}" ]] && tr '\0' ' ' < "/proc/${pid}/cmdline" | grep -q 'server.py'; then
    echo "already running pid ${pid}"
    exit 0
  fi
fi
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
export CUDA_VISIBLE_DEVICES=0
export HF_HOME="${PWD}/.cache/huggingface"
export HUGGINGFACE_HUB_CACHE="${PWD}/.cache/huggingface"
export MODELSCOPE_CACHE="${PWD}/models"
export XDG_CACHE_HOME="${PWD}/.cache"
export NUMBA_CACHE_DIR="${PWD}/.cache/numba"
export HF_HUB_DISABLE_TELEMETRY=1
export MPLCONFIGDIR="${PWD}/.cache/matplotlib"
nohup .venv/bin/python server.py >> logs/server.log 2>&1 &
echo $! > logs/server.pid
echo "pid $(cat logs/server.pid)"
