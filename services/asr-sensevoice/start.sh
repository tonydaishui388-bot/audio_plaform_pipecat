#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
mkdir -p logs cache
PY="/home/gwi-ai/miniconda3/envs/qwen3-asr/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "找不到 Python 3.12: $PY" >&2
  exit 1
fi
if [[ -f "$ROOT/asr.pid" ]]; then
  old="$(cat "$ROOT/asr.pid" || true)"
  if [[ -n "${old}" ]] && kill -0 "${old}" 2>/dev/null; then
    echo "ASR 已在运行 pid=${old}"
    exit 0
  fi
fi
free_mib="$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1 | tr -d ' ')"
if [[ "${free_mib}" -lt 2560 ]]; then
  echo "显存不足：空闲 ${free_mib} MiB，低于 2560 MiB。不结束其他进程。" >&2
  exit 1
fi
export MODELSCOPE_CACHE="$ROOT/cache"
export HF_HOME="$ROOT/cache/huggingface"
export HUGGINGFACE_HUB_CACHE="$ROOT/cache/huggingface"
export XDG_CACHE_HOME="$ROOT/cache"
export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
export PYTHONUNBUFFERED=1
"$PY" - "$ROOT" "$PY" <<'PY'
import os
import sys

root = sys.argv[1]
python = sys.argv[2]
os.chdir(root)
os.makedirs("logs", exist_ok=True)
if os.fork() > 0:
    os._exit(0)
os.setsid()
if os.fork() > 0:
    os._exit(0)
with open("asr.pid", "w", encoding="utf-8") as handle:
    handle.write(str(os.getpid()))
log_fd = os.open("logs/asr.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
os.dup2(log_fd, 1)
os.dup2(log_fd, 2)
devnull = os.open("/dev/null", os.O_RDONLY)
os.dup2(devnull, 0)
os.execv(python, [python, os.path.join(root, "server.py")])
PY
pid="$(cat "$ROOT/asr.pid")"
for _ in $(seq 1 150); do
  if ss -ltn | grep -q '127.0.0.1:8101'; then
    echo "listening pid=${pid} log=${ROOT}/logs/asr.log"
    exit 0
  fi
  if ! kill -0 "${pid}" 2>/dev/null; then
    echo "进程已退出 pid=${pid}" >&2
    tail -n 80 "$ROOT/logs/asr.log" >&2 || true
    exit 1
  fi
  sleep 1
done
echo "启动超时 pid=${pid}" >&2
tail -n 80 "$ROOT/logs/asr.log" >&2 || true
exit 1
