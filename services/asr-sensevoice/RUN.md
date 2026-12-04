# SenseVoice ASR

- 监听：`127.0.0.1:8101`
- PID：`1680699`（父进程为 1，由 `start.sh` 双 fork 拉起）
- 日志：`/home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/asr-sensevoice/logs/asr.log`
- PID 文件：`/home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/asr-sensevoice/asr.pid`
- 解释器：`/home/gwi-ai/miniconda3/envs/qwen3-asr/bin/python`（Python 3.12.13，已有 funasr 1.4.14 与支持 RTX 5090 的 torch）。没有往该环境安装新包。
- 模型：`services/asr-sensevoice/models/SenseVoiceSmall`。与本机已有 `~/.cache/modelscope/hub/models/iic/SenseVoiceSmall` 硬链接，没有再下载，也没有写入其他服务目录。

## 启动

```bash
bash /home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/asr-sensevoice/start.sh
```

脚本会在空闲显存低于 2560 MiB 时退出，不会结束其他进程。

## 验收（2026-12-02）

样例来自模型自带 `example/zh.mp3`，转成 16 kHz 单声道 PCM WAV（时长 5.616 秒）：`testdata/zh.wav`。

`POST /v1/audio/transcriptions` 返回 `开放时间早上9点至下午5点。`。首次请求 curl `time_total=0.330255`，服务端推理 325.5 ms；紧接着的文本格式请求 curl `time_total=0.029084`，服务端推理 27.9 ms。

WebSocket `/v1/audio/transcriptions/stream` 的最终结果相同。从建连到 `is_final=true` 为 0.209 秒，最后一次推理 25.7 ms。
