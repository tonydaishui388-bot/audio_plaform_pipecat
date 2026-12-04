# 语音对话（Pipecat）

本机服务按 `docs/interface-contract.md` 串起来：SenseVoice 识别、Qwen3-TTS（vLLM-Omni，可用 `TTS_SERVICE` 换成 CosyVoice 或 PyTorch Qwen3）、LangGraph Agent 对话、Pipecat SmallWebRTC、浏览器对话页。Pipecat 只访问本机 Agent（`127.0.0.1:8103`），不持有云端密钥，也不直连 DashScope 或局域网模型。

## 环境要求

- Python 3.12。ASR 用已有 conda 环境 `qwen3-asr`；TTS、LLM Agent、bot 用各自目录里的 `.venv`；对话页用系统 `python3.12`。不要用 Python 3.10。
- 有 NVIDIA GPU。ASR 启动脚本在空闲显存低于 2560 MiB 时会退出，并且不会结束其他进程。
- 根分区很满。2026-12-03 实测 `/` 约 1.8T，可用约 16G，使用率 100%。不要再下载大模型，不要新装一套大依赖。权重已在各服务目录，TTS 权重是硬链接，不要覆盖。
- 不修改 `vendor/pipecat`。

## 环境变量

密钥只放在 `services/llm-agent/.env`。下面是占位示例，对应 `services/llm-agent/.env.example`。不要把真实 Key 写进仓库、日志或本文档。

```bash
# dashscope 或 local
LLM_BACKEND=dashscope
# dashscope 必填。可用 Key 的前缀是 sk-ws；前缀 sk-sp 会返回 401
DASHSCOPE_API_KEY=replace-with-dashscope-key
# local 可选。留空时请求里使用 local
LOCAL_LLM_API_KEY=
# dashscope 必填，例如 qwen-flash。切到 local 时留空，让服务读取上游 GET /v1/models 的 data[0].id
LLM_MODEL=qwen-flash
```

bot 不读这份 `.env`。它的地址都有缺省值，一般不用另设：

| 变量 | 缺省 |
| --- | --- |
| `ASR_BASE_URL` | `http://127.0.0.1:8101` |
| `TTS_SERVICE` | `qwen3-omni`（另有 `cosyvoice`、`qwen3`） |
| `TTS_BASE_URL` | 未设置时随服务：`qwen3-omni` 为 `http://127.0.0.1:8091`，`cosyvoice` 与 `qwen3` 为 `http://127.0.0.1:8102`。设置后覆盖该地址 |
| `LLM_BASE_URL` | `http://127.0.0.1:8103/v1` |
| `LLM_API_KEY` | 字面量 `local`（不是密钥，Agent 不校验） |
| `BOT_HOST` / `BOT_PORT` | `127.0.0.1` / `8104` |
| `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `8105` |

`LLM_BACKEND` 只能是 `dashscope` 或 `local`。`local` 的上游是 `http://192.168.0.131:8088/v1`，由 Agent 自己访问。切到 local 时不要沿用 `qwen-flash`：启动前把 `LLM_MODEL` 留空。`run.py` 用 `load_dotenv`，默认不覆盖已经存在的环境变量，所以留空必须出现在进程环境里（`LLM_MODEL=`），否则 `.env` 里的 `qwen-flash` 仍会生效。

## 启动顺序

已经在对应端口监听的进程不要杀掉重来。ASR、TTS、bot、对话页的启动脚本发现本服务已在跑会直接退出。

在仓库根目录：

```bash
bash services/asr-sensevoice/start.sh
bash services/tts-omni/start.sh
```

默认 TTS 是 8091 上的 vLLM-Omni（`TTS_SERVICE=qwen3-omni`）。要改用旧 CosyVoice 或 PyTorch Qwen3 时，先启动对应服务（两者都曾占用 8102，不能同时听这个端口），再设 `TTS_SERVICE=cosyvoice` 或 `TTS_SERVICE=qwen3`。CosyVoice2 没有 HTTP 服务，不在选择器里。

然后启动 Agent（在 `services/llm-agent`）：

```bash
# 按 .env。当前文件是 dashscope，模型 qwen-flash
PYTHONUNBUFFERED=1 nohup .venv/bin/python run.py >> llm-agent.log 2>&1 &

# 或者改走 local，模型 id 向上游查询。不要带上 qwen-flash
PYTHONUNBUFFERED=1 nohup env LLM_BACKEND=local LLM_MODEL= .venv/bin/python run.py >> llm-agent.log 2>&1 &
```

Agent 就绪后再启动 bot 和对话页：

```bash
bash bot/start.sh
bash web/start.sh
```

bot 启动前会请求 ASR、TTS、Agent 的 `/health`，有一个不是 200 就退出。

停 Agent 时只结束 `services/llm-agent/llm-agent.pid` 里的进程。不要动其他端口。

## 访问地址

对话页和 Pipecat 监听 `0.0.0.0`。在另一台电脑上用这台机器的网卡地址打开，不要用那台电脑自己的 `127.0.0.1`。

| 服务 | 地址 |
| --- | --- |
| 对话页 | http://192.168.0.108:8105 或 http://10.47.9.191:8105 |
| Pipecat bot | 同一主机的 8104，例如 http://192.168.0.108:8104/health |
| ASR | http://127.0.0.1:8101/health |
| TTS（默认 qwen3-omni） | http://127.0.0.1:8091/health |
| LLM Agent | http://127.0.0.1:8103/health ，模型列表 `/v1/models` 只公布 `agent` |

对话页只连接 8104，不访问 8091、8101、8102、8103。

## 已验证结果（2026-12-03）

五个端口当时都已在监听，这次没有重启 ASR、TTS、bot、对话页。为了切换后端，只重启了 Agent。验收结束时 Agent 留在 **local**（PID 3458694，上游模型 `Qwen3.8-27B-FP8`，`LLM_MODEL` 为空）。磁盘上的 `services/llm-agent/.env` 仍是 `dashscope` / `qwen-flash`。不加环境变量再执行 `run.py` 会回到 dashscope。

`GET /health`：8101、8102、8103、8104 均为 `{"status":"ok"}`。http://127.0.0.1:8105/ 返回 200。

`bot/verify.py` 用样例 `services/asr-sensevoice/testdata/zh.wav` 走进程内管道。两次的 LLM 请求都只打到 `http://127.0.0.1:8103/v1/chat/completions`，请求体带 `enable_thinking: false`。原始 SSE 和回复文本都没有 `reasoning_content`，也没有 `<think>` 或 `</think>`。

| 后端 | 转写 | 回复 | 音频 |
| --- | --- | --- | --- |
| dashscope，上游 `qwen-flash`（切换前的进程 1800461） | 开放时间早上9点至下午5点。 | 好的，早上9点到下午5点开放，有需要随时来哦。 | 24000 Hz，237960 字节，峰值 32765 |
| local，上游 `Qwen3.8-27B-FP8` | 开放时间早上9点至下午5点。 | 好的，我记下来了：开放时间是早上9点到下午5点。 | 24000 Hz，203966 字节，峰值 32767 |

local 就绪后，又直接向本机 Agent 发了两条短请求（仍不经过云端）：

- `stream: false`，HTTP 200，`model` 为 `agent`，`message` 只有 `role` 和 `content`。回复：`行，那记得早上9点开门，下午5点就关门啦。`
- `stream: true`，`Content-Type: text/event-stream`。回复：`哦，它早上九点开门，下午五点关门，记住别去太晚哦。`

两条响应正文都没有 `reasoning_content`、`<think>`、`</think>`。

`bot/logs/verify-result.json` 保留的是最后一次，也就是 local 那次管道结果。

## 已知限制

- 无头环境没有麦克风权限，也没有做扬声器耳听确认。此前用样例音频在对话页上看到过转写和助手回复，播放器走到 0:12。
- CosyVoice 的 wetext 数字读法资源没有下载成功。普通中文可以合成，含数字的句子不会做专门的读法归一化。
- 另一台电脑要访问时，用本机网卡地址 `192.168.0.108` 或 `10.47.9.191`。`127.0.0.1` 只在这台服务器自己的浏览器里有效。ASR、TTS、Agent 仍只监听 `127.0.0.1`。
- DashScope Key 前缀 `sk-sp` 不可用（HTTP 401）。可用前缀是 `sk-ws`。这里不记录密钥本身。
- 磁盘紧张（根分区使用率约 100%，可用约 16G）。不要下载模型或大依赖。
- local 依赖 `192.168.0.131:8088`。这次是通的；若以后不通，Agent 的 `/health` 会是 503，bot 不会改去直连该地址。
