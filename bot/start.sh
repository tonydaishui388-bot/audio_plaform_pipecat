#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "找不到 bot 虚拟环境: $PY" >&2
  exit 1
fi
# Pipecat 从 vendor 源码导入。包初始化会读已安装的 pipecat-ai 版本，
# 这里只补元数据，不把源码装进 site-packages，也不改 vendor。
SITE="$("$PY" -c 'import site; print(site.getsitepackages()[0])')"
META="$SITE/pipecat_ai-1.17.0.dist-info"
if [[ ! -f "$META/METADATA" ]]; then
  mkdir -p "$META"
  cat > "$META/METADATA" <<'EOF'
Metadata-Version: 2.1
Name: pipecat-ai
Version: 1.17.0+vendor
EOF
fi
mkdir -p "$ROOT/logs"
if [[ -f "$ROOT/bot.pid" ]]; then
  old="$(cat "$ROOT/bot.pid" || true)"
  if [[ -n "${old}" ]] && kill -0 "${old}" 2>/dev/null; then
    echo "bot 已在运行 pid=${old}"
    exit 0
  fi
fi
export PYTHONPATH="$ROOT/../vendor/pipecat/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUNBUFFERED=1
export BOT_HOST="${BOT_HOST:-0.0.0.0}"
export BOT_PORT="${BOT_PORT:-8104}"
if [[ -z "${PIPECAT_ALLOWED_ORIGINS:-}" ]]; then
  web_port="${WEB_PORT:-8105}"
  origins="http://127.0.0.1:${web_port},http://localhost:${web_port}"
  while read -r ip; do
    [[ -z "${ip}" ]] && continue
    origins="${origins},http://${ip}:${web_port}"
  done < <(ip -4 -o addr show scope global | awk '$2 !~ /^(docker0|br-|veth|virbr)/ && $3 == "inet" { split($4, a, "/"); print a[1] }')
  export PIPECAT_ALLOWED_ORIGINS="$origins"
fi
LOG="$ROOT/logs/bot.log"
IFS=',' read -r -a origin_args <<< "$PIPECAT_ALLOWED_ORIGINS"
setsid "$PY" "$ROOT/bot.py" \
  --host "$BOT_HOST" \
  --port "$BOT_PORT" \
  -t webrtc \
  --allowed-origins "${origin_args[@]}" \
  >> "$LOG" 2>&1 < /dev/null &
echo $! > "$ROOT/bot.pid"
echo "bot pid=$(cat "$ROOT/bot.pid") log=$LOG"
