# Qwen3-TTS vLLM-Omni

本地权重，不重新下载主模型。环境是 Python 3.12 的 `services/tts-omni/.venv`，装的是 vLLM 0.34.0、vLLM-Omni 0.34.0、PyTorch 2.14.0+cu130。采样走 PyTorch 回退，不给 FlashInfer 设置 `CUDA_HOME`，否则 sm_120 上 JIT 会失败。

## 当前进程

- PID：267773
- 监听：`127.0.0.1:8091`
- 日志：`services/tts-omni/logs/server.log`
- PID 文件：`services/tts-omni/logs/server.pid`
- 模型：`services/tts-qwen3/models/Qwen3-TTS-12Hz-1.7B-CustomVoice`
- 部署配置：`services/tts-omni/qwen3_tts.yaml`
- 两个 stage 的 `gpu_memory_utilization` 是 0.22 和 0.15，并且 `enforce_eager: true`
- `async_chunk: true`，`codec_streaming: true`
- `initial_codec_chunk_frames: 2`。1 帧只有解码延迟，PCM 峰值是 1，听不到声音
- `talker_first_audio: false`，避免把那一帧静音当成第一包
- 声音：`vivian`

## 启动

在仓库根目录：

```bash
bash services/tts-omni/start.sh
```

等价命令：

```bash
services/tts-omni/.venv/bin/vllm serve \
  services/tts-qwen3/models/Qwen3-TTS-12Hz-1.7B-CustomVoice \
  --omni \
  --host 127.0.0.1 \
  --port 8091 \
  --deploy-config services/tts-omni/qwen3_tts.yaml \
  --trust-remote-code
```

Bot 默认 `TTS_SERVICE=qwen3-omni`，类名 `Qwen3OmniTTSService`。未设置 `TTS_BASE_URL` 时地址是 `http://127.0.0.1:8091`。它 POST `/v1/audio/speech`，带 `stream=true`、`stream_format=audio`、`response_format=pcm`、`sample_rate=24000`、`initial_codec_chunk_frames=2`、`voice=vivian`。返回的是 24000 Hz、单声道、s16le 裸 PCM。

## 流式测量

句子：「你好，这是一段用来测量耗时的话。」服务刚起来的第一句要做预热，第一包 1830 ms、整段 2070 ms，第一包 7680 字节、峰值 14848。预热之后同一句：

- 第一包：52 ms，7680 字节（2 个 codec 帧），峰值 10432，不是静音
- 后面的包：473 ms、901 ms、975 ms
- 整段结束：975 ms
- PCM：203520 字节，按 24000 Hz 单声道 s16le 计算是 4.240 秒，整段峰值 11264
- 响应头：`content-type: audio/pcm`，`x-audio-sample-rate: 24000`，`x-audio-channels: 1`

第一包早于整段结束，而且后面的包是分开发出来的，不是等整段生成完再切块。
