#!/usr/bin/env bash
# 启动本机对话页。不启动、不重启模型服务。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
PY="${WEB_PYTHON:-python3.12}"
if ! command -v "$PY" >/dev/null 2>&1; then
  PY="python3"
fi
HOST="${WEB_HOST:-0.0.0.0}"
PORT="${WEB_PORT:-8105}"
mkdir -p "$ROOT/logs"
if [[ -f "$ROOT/web.pid" ]]; then
  old="$(cat "$ROOT/web.pid" || true)"
  if [[ -n "${old}" ]] && kill -0 "${old}" 2>/dev/null; then
    echo "对话页已在运行 pid=${old} url=http://${HOST}:${PORT}"
    exit 0
  fi
fi
if ss -ltn "sport = :${PORT}" | grep -q LISTEN; then
  echo "端口 ${HOST}:${PORT} 已被占用，对话页没有启动" >&2
  exit 1
fi
export WEB_HOST="$HOST"
export WEB_PORT="$PORT"
setsid "$PY" "$ROOT/server.py" >> "$ROOT/logs/web.log" 2>&1 < /dev/null &
echo $! > "$ROOT/web.pid"
echo "web pid=$(cat "$ROOT/web.pid") url=http://${HOST}:${PORT} log=$ROOT/logs/web.log"
