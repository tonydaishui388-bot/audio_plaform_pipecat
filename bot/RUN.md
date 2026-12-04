# Pipecat bot

SmallWebRTC 语音管道。STT 连本机 SenseVoice，LLM 只连本机 LangGraph Agent。TTS 由 `TTS_SERVICE` 选择，默认 `qwen3-omni`（vLLM-Omni，8091）；另有 `cosyvoice` 与 `qwen3`（未设置 `TTS_BASE_URL` 时都是 8102）。进程不读取 `services/llm-agent/.env`，也不保存云端密钥。未设置 `LLM_API_KEY` 时请求里用字面量 `local`。

## 当前进程

- PID：2445499
- 监听：`127.0.0.1:8104`
- 日志：`bot/logs/bot.log`
- PID 文件：`bot/bot.pid`
- Python：3.12（`bot/.venv`）

同一份日志前面有一次启动失败：当时缺 `python-multipart`，进程已退出。23:23 这次启动成功，Uvicorn 打出 `Uvicorn running on http://127.0.0.1:8104`。日志里的 `No module named 'pipecat_ai_prebuilt'` 只表示没有挂官方预置页面，`/health` 和 `/api/offer` 不受影响。对话页不在这里。

## 启动

在仓库根目录：

```bash
bash bot/start.sh
```

脚本使用 `bot/.venv/bin/python`，把 `vendor/pipecat/src` 放进 `PYTHONPATH`，并在虚拟环境里补一份 `pipecat-ai` 的版本元数据（不改 `vendor/pipecat`）。默认：

- `BOT_HOST=127.0.0.1`
- `BOT_PORT=8104`
- `ASR_BASE_URL=http://127.0.0.1:8101`
- `TTS_SERVICE=qwen3-omni`
- `TTS_BASE_URL` 未设置时：`qwen3-omni` 为 `http://127.0.0.1:8091`，`cosyvoice` 与 `qwen3` 为 `http://127.0.0.1:8102`
- `LLM_BASE_URL=http://127.0.0.1:8103/v1`
- CORS 允许 `http://127.0.0.1:8105`

启动前会请求三个依赖的 `/health`。有一个不是 200，进程退出，并在标准错误写出哪一个失败。

依赖装在 `bot/.venv`，用 Python 3.12 和阿里云镜像，不要装进 ASR 或 llm-agent 的环境：

```bash
python3.12 -m venv bot/.venv
# 使用只指向 https://mirrors.aliyun.com/pypi/simple 的 pip 配置，避免额外索引
bot/.venv/bin/pip install -r bot/requirements.txt
```

## 验证

2026-12-02 用 `bot/.venv/bin/python bot/verify.py` 跑通进程内管道。样例是 `services/asr-sensevoice/testdata/zh.wav`。

- 转写：`开放时间早上9点至下午5点。`
- 该文本进入 `http://127.0.0.1:8103/v1/chat/completions`，模型 `agent`。请求体带 `enable_thinking: false`。原始 SSE 里没有 `reasoning_content`，也没有 `<think>` 或 `</think>`。
- 回复：`好的，早上9点到下午5点开放，有需要随时来哦。`
- CosyVoice 音频：24000 Hz，单声道 s16le，230158 字节，峰值 32767，不是静音。

结果原文在 `bot/logs/verify-result.json`。

当时还向正在监听的 bot 发了一个真实 SDP offer。`POST /api/offer` 返回 200 和 answer，管道完成启动（SenseVoice WebSocket 已连上，TTS 采样率 24000）。对端没有完成 ICE，约 60 秒后会话自己关闭，8104 上的 HTTP 服务还在。

再查：

```bash
curl -sS http://127.0.0.1:8104/health
```

应返回 `{"status":"ok"}`。空的 `POST /api/offer` 会 422，说明路由在；来源 `http://127.0.0.1:8105` 的预检会带上对应的 `Access-Control-Allow-Origin`。

重复跑管道：

```bash
cd bot
PYTHONPATH=../vendor/pipecat/src .venv/bin/python verify.py
```
