# 接口契约

本文件是后续实现的固定契约。勘察日期：2026-12-02。工作区当时为空，没有已有业务代码。上游仓库只读，路径 `vendor/pipecat`，禁止在该目录改代码或提交。

相对任务给出的默认契约，端口、服务职责、Whisper 兼容路径、chat completions、`/v1/models`、`/health`、禁止推理，都没有改。下面补上的是默认契约没有写死、但实现必须有的路径、字段、采样率和类名。原因写在对应小节。

## 1. 环境勘察

命令与结果（本机实跑，不是估计）：

| 项 | 命令 | 结果 |
| --- | --- | --- |
| 默认 Python | `python3 --version` | Python 3.13.9，路径 `/home/gwi-ai/miniconda3/bin/python3` |
| Python 3.10 | `python3.10 --version` | Python 3.10.19，`/home/gwi-ai/.local/bin/python3.10`。低于 Pipecat 要求，不要用 |
| Python 3.11 | `python3.11 --version` | 命令不存在。`/usr/bin/python3.11` 与 `/usr/local/bin/python3.11` 都不存在。`nvidia-smi` 里出现的 `/usr/local/bin/python3.11` 是当时某个进程的路径，宿主机上没有这个文件 |
| Python 3.12 | `python3.12 --version` | Python 3.12.3，`/usr/bin/python3.12` |
| Python 3.13 | `python3.13 --version` | Python 3.13.9，`/home/gwi-ai/miniconda3/bin/python3.13` |
| GPU | `nvidia-smi`；`nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free,driver_version --format=csv,noheader` | 有 GPU。NVIDIA GeForce RTX 5090 D。驱动 580.178.04，CUDA 13.0。显存 32607 MiB，已用 14528 MiB，空闲 17573 MiB |
| Docker 版本 | `docker --version` | Docker version 28.5.2, build ecc6942 |
| Docker 是否可用 | `docker info`、`docker ps` | 可用，没有权限错误。Server Version 28.5.2，Storage Driver overlay2，Cgroup systemd v2。`docker info` 显示 Containers 117、Running 56、Images 99。`docker ps` 能列出正在运行的容器 |
| 磁盘 | `df -h /home/gwi-ai/dengkaihang/audio_plaform_pipecat` | 文件系统 `/dev/nvme0n1p2`，大小 1.8T，已用 1.7T，可用 28G，已用 99%，挂载点 `/` |
| 端口 | `ss -ltn 'sport = :8101'` 到 `8105`，以及 `lsof -nP -iTCP:<port> -sTCP:LISTEN` | 8101、8102、8103、8104、8105 都没有监听，保持默认端口 |

后续 Python 用 3.12 或 3.13。Pipecat `pyproject.toml` 的 `requires-python` 是 `>=3.11`，分类器包含 3.11、3.12、3.13、3.14。

磁盘只剩 28G。本条不下载模型。后续放 SenseVoice / CosyVoice 权重时要先再看 `df -h`，空间不够就停，不要把权重写进仓库。

## 2. Pipecat 版本与仓库

- 远程：`https://github.com/pipecat-ai/pipecat.git`
- 本地：`vendor/pipecat`
- 分支：`main`，跟踪 `origin/main`
- 完整 clone：`git rev-parse --is-shallow-repository` 为 `false`
- HEAD：`84d6b4bc3ba2702599aeb5b01026ca33d08a9a59`
- 提交说明：`Merge pull request #7089 from Pranesh-2005/fix/numbers-grouped-above-cutoff`
- 提交时间：2026-12-01 23:56:03 -0800
- `git describe --tags`：`v1.17.0-238-g84d6b4bc3b`
- 最近 tag：`v1.17.0`（`CHANGELOG.md` 日期 2026-11-22）。工作区 HEAD 比这个 tag 超前 238 个提交
- 包名：`pipecat-ai`。版本是 setuptools_scm 动态字段（`pyproject.toml` 里 `dynamic = ["version"]`），未安装时不要读 `pipecat.__version__`
- 仓库体积：约 485M
- `vendor/pipecat` 工作区干净，本任务没有改其中任何文件

后续 bot 以这个 clone 为库（把 `vendor/pipecat/src` 放进 `PYTHONPATH`，或可编辑安装）。不要改上游源码。WebRTC 需要可选依赖 `webrtc`：`aiortc>=1.17.0,<2`（`pyproject.toml` 的 `[project.optional-dependencies] webrtc`）。

## 3. 推荐传输：SmallWebRTC

推荐 `SmallWebRTCTransport`，对话页走浏览器 WebRTC，不依赖 Daily。

| 角色 | 符号 | 路径 |
| --- | --- | --- |
| 传输 | `SmallWebRTCTransport` | `vendor/pipecat/src/pipecat/transports/smallwebrtc/transport.py` |
| 连接 | `SmallWebRTCConnection` | `vendor/pipecat/src/pipecat/transports/smallwebrtc/connection.py` |
| 信令请求 | `SmallWebRTCRequest`、`SmallWebRTCPatchRequest`、`SmallWebRTCRequestHandler` | `vendor/pipecat/src/pipecat/transports/smallwebrtc/request_handler.py` |
| runner 参数 | `SmallWebRTCRunnerArguments` | `vendor/pipecat/src/pipecat/runner/types.py` |
| 官方示例 | `bot()` 里构造 `SmallWebRTCTransport` | `vendor/pipecat/examples/transports/transports-small-webrtc.py` |
| runner 路由 | `POST /api/offer`、`PATCH /api/offer` | `vendor/pipecat/src/pipecat/runner/run.py` |

选它的原因：

- 示例是完整的浏览器对话：`transport.input()` → STT → user aggregator → LLM → TTS → `transport.output()` → assistant aggregator。
- 信令已经由 runner 实现，对话页只发 SDP，不用自己定义音频帧协议。
- 音频是 WebRTC 媒体轨道。输入到管线的帧是 `InputAudioRawFrame`（`vendor/pipecat/src/pipecat/frames/frames.py`）。SmallWebRTC 不带 Daily/LiveKit 那种 `user_id`，STT 里 `user_id` 为空字符串。
- 自带 WebSocket 传输可用，但不作为本项目的对话页传输。类是 `FastAPIWebsocketTransport`（`vendor/pipecat/src/pipecat/transports/websocket/fastapi.py`）。runner 用 `--transport websocket`，路径是 `/ws-client`（`vendor/pipecat/src/pipecat/runner/run.py`）。`WebsocketServerTransport` 从 1.4.0 起废弃，替代类是 `SingleClientWebsocketServerTransport`（`vendor/pipecat/src/pipecat/transports/websocket/server.py`）。`examples/` 下没有对应的 bot 示例，而且必须自备 `FrameSerializer`（`vendor/pipecat/src/pipecat/serializers/base_serializer.py`，常见实现 `ProtobufFrameSerializer`）。浏览器页要自己实现这套帧，比 SmallWebRTC 多一层协议。

runner 默认端口是 7860（`RUNNER_PORT`）。本项目 bot 必须改成 **8104**。

对话页信令（只打 bot，不打 ASR/TTS/LLM）：

1. `POST http://127.0.0.1:8104/api/offer`
   - 请求 JSON：`{"sdp": "<offer sdp>", "type": "offer"}`。可选 `pc_id`、`restart_pc`、`request_data`。字段与 `SmallWebRTCRequest` 一致。
   - 响应 JSON：`{"sdp": "<answer sdp>", "type": "answer", "pc_id": "<id>"}`。来自 `SmallWebRTCConnection.get_answer()`。
2. `PATCH http://127.0.0.1:8104/api/offer`
   - 请求 JSON：`{"pc_id": "<id>", "candidates": [{"candidate": "<a=candidate 行>", "sdp_mid": "0", "sdp_mline_index": 0}]}`。
   - 成功响应：`{"status": "success"}`。
3. bot 必须允许来源 `http://127.0.0.1:8105` 的 CORS，否则页面拿不到 answer。
4. 页面不调用 8101、8102、8103。

管线采样率用 `PipelineParams` 默认值（`vendor/pipecat/src/pipecat/pipeline/worker.py`）：`audio_in_sample_rate=16000`，`audio_out_sample_rate=24000`。任务类用 `PipelineWorker`，不要用已废弃的 `PipelineTask`（1.3.0 起废弃）。VAD 用示例里的 `SileroVADAnalyzer`，挂在 `LLMUserAggregatorParams`。

示例里的组装顺序后续照抄，只把 STT/LLM/TTS 换成第 4 节的三个服务：

```python
pipeline = Pipeline([
    transport.input(),
    stt,
    user_aggregator,
    llm,
    tts,
    transport.output(),
    assistant_aggregator,
])
```

## 4. Pipecat 接入点

### 4.1 自定义 STT

基类：`WebsocketSTTService`（`vendor/pipecat/src/pipecat/services/stt_service.py`）。它继承 `STTService`。

必须实现的方法：

- `run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]`：`STTService` 的抽象方法。`process_audio_frame` 会先把 `InputAudioRawFrame` 重采样到 `send_sample_rate`，再把 **16-bit 小端 PCM** 字节传进来。流式实现把字节发给 ASR WebSocket，`yield None`。转写由接收循环主动 `push_frame`，不要在 `run_stt` 里等整句。对照：`SmallestSTTService.run_stt`（`vendor/pipecat/src/pipecat/services/smallest/stt.py`）只 `send(audio)` 然后 `yield None`。
- 连接与接收：覆盖 `_connect` / `_disconnect`，用 `websockets` 连 ASR。收到文本消息后推帧。
- 帧类型：
  - 输入：`InputAudioRawFrame`。`audio` 是 PCM，`sample_rate`、`num_channels`。`num_frames = len(audio) / (num_channels * 2)`，所以必须是 16-bit。
  - 中间结果：`InterimTranscriptionFrame(text, user_id, timestamp, language)`。
  - 最终结果：`TranscriptionFrame(text, user_id, timestamp, language)`。`user_id` 用 `self._user_id`（SmallWebRTC 下为空字符串）。`timestamp` 用 `pipecat.utils.time.time_now_iso8601`。

`send_sample_rate` 默认等于 `sample_rate`。后续类固定 `sample_rate=16000`，让进入 `run_stt` 的音频已是 16 kHz。

不要把 SenseVoice 嵌进 bot 进程。上游已有进程内实现 `FunASRSTTService`（`vendor/pipecat/src/pipecat/services/funasr/stt.py`），它继承的是 `SegmentedSTTService`：等 VAD 停了才把整段交给模型，`wants_wav_segments=False`，`segment_sample_rate=16000`，模型名默认 `iic/SenseVoiceSmall`。那是整段识别，不是本契约的实时流。它只用来确认 SenseVoice 读 **16 kHz、16-bit PCM**。本项目的 bot 侧类（本任务不创建文件）应是：

- 类名：`SenseVoiceSTTService(WebsocketSTTService)`
- 连接：`ws://127.0.0.1:8101/v1/audio/transcriptions/stream`

`SegmentedSTTService` 不作为 bot 的主路径。SenseVoice 模型本身是非自回归整段识别；实时性由 ASR 服务对滑动窗口出 interim、收到 `finalize` 出 final 来实现。

### 4.2 OpenAI 兼容 LLM

直接用 `OpenAILLMService`（`vendor/pipecat/src/pipecat/services/openai/llm.py`）。它的父类 `BaseOpenAILLMService`（`vendor/pipecat/src/pipecat/services/openai/base_llm.py`）持有 `AsyncOpenAI`。

- `base_url` 传给 `OpenAILLMService(base_url=...)`，再进 `create_client()` 的 `AsyncOpenAI(base_url=base_url)`。本项目的值是 `http://127.0.0.1:8103/v1`，也就是 LangGraph agent，不是 DashScope，也不是 `192.168.0.131`。
- `stream` 不需要调用方打开。`build_chat_completion_params` 写死 `"stream": True` 和 `"stream_options": {"include_usage": True}`。
- 关闭 thinking：不要把 `enable_thinking` 当成 `chat.completions.create` 的顶层关键字，OpenAI SDK 会拒绝未知参数。放进 settings 的 `extra`，键必须是 `extra_body`。`build_chat_completion_params` 执行 `params.update(self._settings.extra)`，SDK 再把 `extra_body` 合并进 JSON 体。对照测试：`vendor/pipecat/tests/test_openai_compatible_extra_body.py`。
- `BaseOpenAILLMService._requires_api_key` 默认 `False`，但 `AsyncOpenAI` 在没有 key、也没有 `OPENAI_API_KEY` 时会报错。bot 传环境变量 `LLM_API_KEY`；agent 不校验它。未设置时用字面量 `local`（这不是密钥）。不要把真实密钥写进代码、日志或本文档。
- 读取回复时只使用 `chunk.choices[0].delta.content`（`base_llm.py` 里推 `LLMTextFrame` 的分支）。因此 agent 必须保证思考文本不会出现在 `content` 里。`reasoning_content` 即使出现在 JSON 里，这个版本也不会把它送去 TTS，但契约仍然禁止它出现。

bot 侧构造（后续实现，本任务不写代码）：

```python
llm = OpenAILLMService(
    api_key=os.environ.get("LLM_API_KEY", "local"),
    base_url=os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8103/v1"),
    settings=OpenAILLMService.Settings(
        model="agent",
        system_instruction=NO_THINKING_SYSTEM_PROMPT,
        extra={"extra_body": {"enable_thinking": False}},
    ),
)
```

`NO_THINKING_SYSTEM_PROMPT` 的原文见第 5.3 节。`model` 固定为 `agent`，与 agent 的 `GET /v1/models` 一致。

Pipecat 还会发 `developer` 角色（`supports_developer_role` 默认 `True`）。agent 必须接受 `system`、`user`、`assistant`、`developer`、`tool`。发给上游前把 `developer` 改成 `system`。

本阶段 bot 不注册 tools。agent 收到 `tools` 时忽略，只返回文本。

### 4.3 自定义 TTS

基类：`TTSService`（`vendor/pipecat/src/pipecat/services/tts_service.py`）。不要用 `WebsocketTTSService` 作为 TTS 的主路径。

必须实现：

- `run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]`
- 用 HTTP chunked 读 PCM，再交给已有的 `_stream_audio_frames_from_iterator(iterator, in_sample_rate=24000, context_id=context_id)`。该方法把偶数对齐的字节包成 `TTSAudioRawFrame(audio, sample_rate, 1, context_id=context_id)`。`1` 表示单声道。16-bit：`chunk_size` 的注释写明 `2 bytes/sample`。
- 对照：`PiperHttpTTSService.run_tts`（`vendor/pipecat/src/pipecat/services/piper/tts.py`）对 HTTP 响应做 `iter_chunked`，再调用 `_stream_audio_frames_from_iterator`。那个例子剥 WAV 头；本契约的流式接口没有 WAV 头，所以 `strip_wav_header=False`，并显式传 `in_sample_rate=24000`。

输出帧：`TTSAudioRawFrame`（`OutputAudioRawFrame` 的子类）。管线若发现帧的采样率不是 `audio_out_sample_rate`（默认 24000）会重采样。服务侧直接出 24000，避免多一次重采样。

管道按环境变量 `TTS_SERVICE` 选类，默认 `qwen3-omni`，类名 `Qwen3OmniTTSService`。该项请求 `POST {TTS_BASE_URL}/v1/audio/speech`，JSON 含 `stream=true`、`stream_format=audio`、`response_format=pcm`、`sample_rate=24000`。`cosyvoice` 与 `qwen3` 请求 `POST {TTS_BASE_URL}/v1/audio/speech/stream`，见 5.2。采样率都是 24000。未知 `TTS_SERVICE` 时进程退出并列出可选项。

## 5. 服务契约

全部绑定 `127.0.0.1`。bot 用环境变量读地址，缺省就是下面的默认值。

| 服务 | 环境变量 | 默认值 |
| --- | --- | --- |
| ASR | `ASR_BASE_URL` | `http://127.0.0.1:8101` |
| ASR WebSocket | 由 `ASR_BASE_URL` 把 `http` 换成 `ws` | `ws://127.0.0.1:8101/v1/audio/transcriptions/stream` |
| TTS | `TTS_SERVICE`，地址 `TTS_BASE_URL` | 默认 `qwen3-omni`，`http://127.0.0.1:8091`。`cosyvoice` 与 `qwen3` 未设置 `TTS_BASE_URL` 时是 `http://127.0.0.1:8102` |
| LLM agent | `LLM_BASE_URL` | `http://127.0.0.1:8103/v1` |
| Pipecat bot | `BOT_HOST` / `BOT_PORT` | `127.0.0.1` / `8104` |
| 对话页 | `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `8105` |

健康检查统一为 `GET /health`。进程和模型都就绪时 HTTP 200，体为 `{"status":"ok"}`。模型还没加载完时 HTTP 503，体为 `{"status":"error","detail":"<原因>"}`。不要在 health 响应里放密钥、上游 URL 的鉴权信息或请求体。

### 5.1 ASR：SenseVoice，端口 8101

两个入口：给 Pipecat 的实时流，以及 OpenAI Whisper 兼容的整段转写。

音频进模型前统一成：**16 kHz、单声道、signed 16-bit little-endian PCM**。这与 `FunASRSTTService` 的 `_FUNASR_SAMPLE_RATE = 16000` 以及 `run_stt` 文档一致。

#### 实时流

`WS /v1/audio/transcriptions/stream`

连接建立后，客户端先发一条文本 JSON：

```json
{"type":"start","format":"pcm_s16le","sample_rate":16000,"channels":1,"language":"zh"}
```

`language` 取值：`zh`、`en`、`ja`、`ko`、`yue`、`auto`。缺省 `zh`。这是 `FunASRSTTService` 里 SenseVoice 的语言集合。

之后客户端发二进制帧，内容就是 PCM，不要加 WAV 头，不要 base64。Pipecat 每个 `InputAudioRawFrame` 对应一次 `run_stt`，一次 `send`。

服务端只回文本 JSON，不回音频：

```json
{"type":"transcript","text":"你好","is_final":false,"language":"zh"}
```

```json
{"type":"transcript","text":"你好世界","is_final":true,"language":"zh"}
```

```json
{"type":"error","message":"<原因>"}
```

规则：

- 有语音期间，至少每 800ms 音频可发一条 `is_final=false`。实现可以是对当前缓冲区做一次 SenseVoice 推理，不是 token 级自回归。
- 客户端在 VAD 结束时发 `{"type":"finalize"}`。服务端必须接着发一条 `is_final=true`，`text` 是本段最终文本。然后清空这段缓冲。
- `is_final=false` 映射 `InterimTranscriptionFrame`；`is_final=true` 映射 `TranscriptionFrame`。
- 没有识别出字时，final 的 `text` 用空字符串，不要省略这条消息。
- 错误用 `type=error`，然后可以关闭连接。不要把异常栈打进给客户端的 `message`。

#### Whisper 兼容

`POST /v1/audio/transcriptions`

`Content-Type: multipart/form-data`：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `file` | 是 | 音频文件。至少接受 `audio/wav`（PCM s16le）。其他编码可以拒绝，HTTP 415，体 `{"error":{"message":"unsupported audio format","type":"invalid_request_error"}}` |
| `model` | 否 | 缺省 `sensevoice`。服务只加载 SenseVoice，忽略其他模型名，不要 404 |
| `language` | 否 | 缺省 `zh`。映射到上一节的语言码；未知值按 `auto` |
| `response_format` | 否 | `json`（缺省）或 `text` |

`response_format=json` 时 HTTP 200，`Content-Type: application/json`：

```json
{"text":"识别结果"}
```

`response_format=text` 时 HTTP 200，`Content-Type: text/plain; charset=utf-8`，体是纯文本，没有 JSON。

WAV 不是 16 kHz 或不是单声道时，服务侧重采样/下混到 16 kHz 单声道再推理。

`GET /health` 见本节开头。

### 5.2 TTS：CosyVoice 与 PyTorch Qwen3，端口 8102

这一节是 `services/tts-cosyvoice` 和 `services/tts-qwen3` 的 HTTP。bot 默认的 `qwen3-omni` 不走这里，见 5.4。

输入文字，输出音频。对外采样率固定 **24000 Hz、单声道、signed 16-bit little-endian PCM**。选 24000 是因为 `PipelineParams.audio_out_sample_rate` 默认就是 24000。若加载的 CosyVoice 权重原生是 22050，服务内重采样到 24000 再输出，Pipecat 侧不再处理。

#### 流式 PCM（`TTS_SERVICE=cosyvoice` 或 `qwen3` 时 Pipecat 用这个）

`POST /v1/audio/speech/stream`

`Content-Type: application/json`

```json
{"model":"cosyvoice","input":"你好","voice":"default","response_format":"pcm","sample_rate":24000}
```

- `input` 必填，去掉首尾空白后为空则 HTTP 400，`{"error":{"message":"input is empty","type":"invalid_request_error"}}`。
- `response_format` 必须是 `pcm`。别的值 HTTP 400。
- `sample_rate` 缺省 24000。传入其他值 HTTP 400，本契约不在这条接口上改采样率。
- `voice` 缺省 `default`。未实现的 voice 也用默认音色，不要 404。
- 成功：HTTP 200，`Content-Type: application/octet-stream`，`Transfer-Encoding: chunked`。体是裸 PCM，没有 WAV 头，没有长度前缀。
- 失败不要先回 200 再在流里塞错误文本。

#### HTTP 合成（整段）

`POST /v1/audio/speech`

请求 JSON 与流式相同，但 `response_format` 为 `wav`（缺省也是 `wav`）。

成功：HTTP 200，`Content-Type: audio/wav`。标准 44 字节 WAV 头，`fmt` 里 sample rate = 24000，channels = 1，bits per sample = 16，后面是同一段 PCM。

`GET /health` 见第 5 节开头。

### 5.3 LLM：LangGraph agent，端口 8103

对外是 OpenAI Chat Completions。对内是一个没有工具的单节点 LangGraph：读消息，调上游，把文本流出去。bot 只访问本服务，不直接访问 DashScope 或 `192.168.0.131`。

#### 上游切换

环境变量 `LLM_BACKEND`，只能是 `dashscope` 或 `local`。未设置或别的值：进程退出，非 0，日志只写「LLM_BACKEND 必须是 dashscope 或 local」。

| `LLM_BACKEND` | 上游 `base_url` | 密钥环境变量 |
| --- | --- | --- |
| `dashscope` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY`，必填。缺失则退出。日志不打印它的值 |
| `local` | `http://192.168.0.131:8088/v1` | `LOCAL_LLM_API_KEY`，可选。未设置时请求里用 `local` |

`LLM_MODEL`：`dashscope` 时必填（调用方自己填模型名，例如控制台里的模型 id）。`local` 时可选；未设置则 `GET http://192.168.0.131:8088/v1/models`，用响应 `data[0].id`。两个都失败则 `/health` 为 503，不要猜一个模型名。

对外模型 id 永远是 `agent`，不要把上游模型名暴露给 Pipecat。

#### 禁止推理

系统提示原文，bot 的 `system_instruction` 和 agent 发给上游的系统消息都用这一句：

```text
你是语音对话助手。直接用口语回答用户的最后一句话。不要输出思考过程，不要输出 reasoning，不要使用 <think> 或 </think> 标签，不要列提纲。
```

agent 在转发给上游之前：若消息里没有 `system` 或 `developer`，在最前面插入上面这段，角色 `system`。若已有，再追加一条 `system`，内容仍是上面这段，避免调用方把禁令覆盖掉。

请求上游时关闭 thinking。DashScope 兼容模式用 OpenAI SDK 的 `extra_body`，到线上是 JSON 顶层字段：

```json
{"enable_thinking": false}
```

`local` 这条服务本任务没有探测，按下面的顺序发，遇到 HTTP 400 且错误文本指向未知字段时换下一种，最多三次：

1. `{"enable_thinking": false, "chat_template_kwargs": {"enable_thinking": false}}`
2. `{"enable_thinking": false}`
3. `{"chat_template_kwargs": {"enable_thinking": false}}`

三次都 400，则 `/health` 保持 503，对话请求返回 HTTP 502，`{"error":{"message":"upstream rejected thinking disable flag","type":"upstream_error"}}`。不要在关闭失败后继续生成，以免把思考过程漏给 TTS。

响应过滤，对流式和非流式都做，在写给客户端之前：

- 删除 `reasoning_content`，以及 `delta` / `message` 上的同名字段。不要把它拼进 `content`。
- 剥掉 `<think>` 与 `</think>` 及其间的文本。标签可能跨 SSE 分片：未闭合时先缓存，闭合后再决定哪些字节可以输出。
- 过滤后 `content` 为空的分片不要发 `content`。结束分片仍然要发，`finish_reason` 为 `stop`。
- 客户端可见的任何字段都不得含有子串 `reasoning_content`、`<think>`、`</think>`。

#### `POST /v1/chat/completions`

接受 OpenAI Chat Completions JSON。`model` 缺省或任意字符串都按 `agent` 处理。

`stream=true` 时响应 `Content-Type: text/event-stream`。每行一条，格式必须能被 `openai` SDK 的 `AsyncStream[ChatCompletionChunk]` 解析。Pipecat 还会带 `stream_options.include_usage`；不实现 usage 时忽略该字段，不要 400。

```text
data: {"id":"chatcmpl-local","object":"chat.completion.chunk","created":0,"model":"agent","choices":[{"index":0,"delta":{"role":"assistant","content":"你好"},"finish_reason":null}]}

data: {"id":"chatcmpl-local","object":"chat.completion.chunk","created":0,"model":"agent","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]
```

`stream=false` 或省略 `stream` 时，HTTP 200，`Content-Type: application/json`：

```json
{
  "id": "chatcmpl-local",
  "object": "chat.completion",
  "created": 0,
  "model": "agent",
  "choices": [
    {
      "index": 0,
      "message": {"role": "assistant", "content": "你好"},
      "finish_reason": "stop"
    }
  ]
}
```

`choices` 长度始终为 1。不要返回 `tool_calls`。

上游非 2xx：HTTP 502，`{"error":{"message":"upstream error","type":"upstream_error"}}`。日志可以记状态码，不要记 Authorization 或密钥。

#### `GET /v1/models`

HTTP 200：

```json
{"object":"list","data":[{"id":"agent","object":"model","created":0,"owned_by":"langgraph"}]}
```

#### `GET /health`

见第 5 节开头。上游不可达或 thinking 开关未被接受时返回 503。

### 5.4 Pipecat bot，端口 8104

进程读 `ASR_BASE_URL`、`TTS_SERVICE`、`TTS_BASE_URL`、`LLM_BASE_URL`。缺省即上表。

- STT：`SenseVoiceSTTService`，WebSocket 见 5.1。
- LLM：`OpenAILLMService`，见 4.2。
- TTS：`TTS_SERVICE` 默认 `qwen3-omni`，类 `Qwen3OmniTTSService`，`POST {TTS_BASE_URL}/v1/audio/speech`。可选 `cosyvoice`、`qwen3`，这两项走 5.2 的流式接口。未知值退出并列出可选项。
- 传输：`SmallWebRTCTransport`。
- HTTP：复用 runner 的 `POST /api/offer` 与 `PATCH /api/offer`，`--host 127.0.0.1 --port 8104`。不要用默认 7860。
- 启动前依次 `GET` 三个 `/health`，有一个不是 200 就退出并写明哪一个失败。不要在 bot 里加载 SenseVoice 或 TTS 模型。

### 5.5 对话页，端口 8105

只通过 Pipecat 对话。

- 页面源站：`http://127.0.0.1:8105`
- 浏览器信令只发往 `http://127.0.0.1:8104/api/offer`（POST 与 PATCH）
- 麦克风与播放大走 WebRTC 媒体轨道
- 页面代码里不出现 8101、8102、8103，也不出现 DashScope 或 `192.168.0.131`

## 6. 后续实现时不要做的事

- 不要改 `vendor/pipecat`。
- 不要把 API key、token、`.env` 内容写进源码、日志或文档。
- 不要让对话页直连 ASR、TTS 或 LLM。
- 不要用 Python 3.10。
- 不要使用已废弃的 `PipelineTask`、`WebsocketServerTransport` 作为新代码的入口。
