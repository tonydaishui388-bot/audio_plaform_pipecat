# CosyVoice TTS

契约：`POST /v1/audio/speech/stream` 返回 24000 Hz 单声道 s16le 裸 PCM；`POST /v1/audio/speech` 返回同样 PCM 的 WAV；`GET /health`。监听 `127.0.0.1:8102`。bot 只有在 `TTS_SERVICE=cosyvoice` 时才连这里，默认不连。

模型是 CosyVoice-300M-SFT，原生采样率 22050。服务在输出前重采样到 24000。权重在 `models/CosyVoice-300M-SFT/`，与本机已有 checkpoint 硬链接，避免在剩余磁盘上再复制约 3GB。不要覆盖这些文件。

文本前端 wetext 的资源这次被 ModelScope 限流，没有下下来。普通中文可以合成。含数字的句子暂时不会做专门的读法归一化。

## 当前进程

- PID：`1781622`
- 日志：`logs/server.log`
- PID 文件：`logs/server.pid`

## 启动

```bash
cd /home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/tts-cosyvoice
./start.sh
```

`start.sh` 会把环境缓存限制在本目录，并设置 `CUDA_VISIBLE_DEVICES=0`。已有本服务进程时不会再启动一份。

## 验收

```bash
curl -sS http://127.0.0.1:8102/health
curl -sS -D - -o outputs/zh-test.wav \
  -H 'Content-Type: application/json' \
  -d '{"model":"cosyvoice","input":"你好，这是语音合成测试。","voice":"default","response_format":"wav","sample_rate":24000}' \
  http://127.0.0.1:8102/v1/audio/speech
ffprobe -hide_banner outputs/zh-test.wav
```

2026-12-02 实测 WAV：`pcm_s16le`，24000 Hz，单声道，16 bit，时长 2.449708 秒，文件 117630 字节。
