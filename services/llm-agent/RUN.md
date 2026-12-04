# LLM agent

监听 `127.0.0.1:8103`。对外模型 id 固定为 `agent`。

## 当前进程

- PID：1800461
- 日志：`services/llm-agent/llm-agent.log`
- 后端：`dashscope`
- 上游模型：`qwen-flash`
- 关闭推理：JSON 顶层 `enable_thinking: false`（OpenAI SDK 的 `extra_body`）

同一 PID 也写在 `services/llm-agent/llm-agent.pid`。

## 启动

在 `services/llm-agent` 目录：

```bash
.venv/bin/python run.py
```

虚拟环境是 Python 3.12，依赖列在 `requirements.txt`。`run.py` 读取同目录 `.env`。`LLM_BACKEND` 只能是 `dashscope` 或 `local`，否则进程以非 0 退出，日志只有「LLM_BACKEND 必须是 dashscope 或 local」。

当前 `.env` 是 dashscope，模型 `qwen-flash`。密钥只放在 `.env`。

后台启动：

```bash
PYTHONUNBUFFERED=1 nohup .venv/bin/python run.py >> llm-agent.log 2>&1 &
```

## 切换到 local

不要把 dashscope 的 `LLM_MODEL=qwen-flash` 带给 local。`LLM_MODEL` 留空时，服务请求上游 `GET /v1/models`，使用 `data[0].id`。本次读到的 id 是 `Qwen3.8-27B-FP8`。

```bash
env LLM_BACKEND=local LLM_MODEL= .venv/bin/python run.py
```

local 关闭推理的请求体：

```json
{"enable_thinking": false, "chat_template_kwargs": {"enable_thinking": false}}
```

如果上游以未知字段返回 HTTP 400，再依次尝试只带 `enable_thinking`，以及只带 `chat_template_kwargs`。

local 只允许第一条消息是 system。服务会把已有 system / developer 文本和禁推理提示并进这一条。

## 停止

只结束上面的 PID，或 `llm-agent.pid` 里的进程。不要结束其他服务。

## 检查

```bash
curl -sS http://127.0.0.1:8103/health
curl -sS http://127.0.0.1:8103/v1/models
```
