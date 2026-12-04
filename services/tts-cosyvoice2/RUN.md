# CosyVoice2（未启动）

权重和官方推理代码已放在本目录，供以后测试「文本增量输入 + 音频增量输出」。当前没有加载模型，没有占 GPU 的长期进程，没有监听端口，也没有接到 Pipecat。`TTS_SERVICE` 没有这一项。不要把 bot 的 `TTS_BASE_URL` 指到这里。Qwen3-TTS 的服务代码监听 **8102**（`services/tts-qwen3/server.py`）。本目录默认不绑定 8102，也不使用 8101–8105。

## 权重

- 路径：`services/tts-cosyvoice2/models/CosyVoice2-0.5B`
- 来源：ModelScope `iic/CosyVoice2-0.5B`。`FunAudioLLM/CosyVoice2-0.5B` 在 ModelScope 上不存在（404）。这份 `iic` 仓库的主文件大小与 Hugging Face `FunAudioLLM/CosyVoice2-0.5B` 一致，并多了 JIT / cache 文件。本机原先没有这份权重，所以没有做硬链接。
- 目录约 **5.23 GiB**（5,616,074,425 字节）。
- 配置：`cosyvoice2.yaml`（采样率 24000，`chunk_size: 25`）。
- 主权重：`llm.pt`（1.88 GiB）、`flow.pt`（430 MiB）、`hift.pt`（80 MiB）。
- 推理还会读到：`speech_tokenizer_v2.onnx`、`campplus.onnx`、`CosyVoice-BlankEN/`（含 `model.safetensors`）。
- 可选、默认推理不用：`flow.encoder.fp16.zip`、`flow.encoder.fp32.zip`、`flow.cache.pt`、`flow.decoder.estimator.fp32.onnx`、`speech_tokenizer_v2.batch.onnx`。
- 没有 `spk2info.pt`。前端发现文件不存在时用空说话人表，零样本推理不依赖它。

## 代码

- 路径：`services/tts-cosyvoice2/third_party/CosyVoice`
- 仓库：`https://github.com/FunAudioLLM/CosyVoice.git`（GitHub 会转到 `QwenAudio/CosyVoice`）
- 版本：`074ca6dc9e80a2f424f1f74b48bdd7d3fea531cc`（2026-05-26，`Add FunAudioLLM ecosystem section with links to ASR projects`），与当时 `main` 一致
- 子模块 Matcha-TTS：`third_party/Matcha-TTS` @ `dd9105b34bf2be2230f4aa1e4769fb586a3c824e`
- 没有改 `services/tts-cosyvoice/third_party/CosyVoice`

## 环境

复用 `services/tts-cosyvoice/.venv`（Python 3.12，torch 2.9.1+cu128）。没有新建虚拟环境，也没有重装 CUDA torch。

在这个环境里、加上下面的 `PYTHONPATH` 后，`from cosyvoice.cli.cosyvoice import CosyVoice2` 可以成功。类导入不会加载权重。

真正执行 `CosyVoice2(model_dir)` 时，flow 会导入 Matcha 的 `matcha.utils`。该包的 `__init__.py` 会连带导入这些尚未安装的模块：

- `hydra`（pip 包名 `hydra-core`）
- `lightning`
- `gdown`
- `matplotlib`
- `wget`

`rich`、`omegaconf`、`transformers` 已经有了。补装时用阿里云镜像，并避免升级现有 torch，例如：

```bash
services/tts-cosyvoice/.venv/bin/pip install \
  -i https://mirrors.aliyun.com/pypi/simple \
  --upgrade-strategy only-if-needed \
  hydra-core lightning gdown matplotlib wget
```

这步本次没有执行。

## 增量文本和流式音频

对外入口是 `CosyVoice2` 继承的生成器方法。`tts_text` 传入一个 Python generator 就是增量文本；`stream=True` 时按块吐出音频。两者可以同时用。官方示例把 bistream 写成了 `stream=False`，只是那一段没有打开音频分块。

| 作用 | 函数 | 文件 |
| --- | --- | --- |
| 增量文本入口（generator 作为 `tts_text`） | `CosyVoice.inference_zero_shot` | `third_party/CosyVoice/cosyvoice/cli/cosyvoice.py` |
| 同样接受 generator 和 `stream` | `inference_cross_lingual`、`CosyVoice2.inference_instruct2` | 同上 |
| 发现 generator 后跳过整段文本归一化 | `CosyVoiceFrontEnd.text_normalize` | `third_party/CosyVoice/cosyvoice/cli/frontend.py` |
| 把 generator 收成逐 token | `CosyVoiceFrontEnd._extract_text_token`、`_extract_text_token_generator` | 同上 |
| generator 走双向流式 LLM | `CosyVoiceModel.llm_job` → `Qwen2LM.inference_bistream` | `cosyvoice/cli/model.py`、`cosyvoice/llm/llm.py` |
| `stream=True` 时按 hop 产出音频块 | `CosyVoice2Model.tts` | `third_party/CosyVoice/cosyvoice/cli/model.py` |

`stream=True` 时，`tts` 多次 `yield {'tts_speech': tensor}`，tensor 在 CPU 上，形状为 `[1, 采样点数]`。采样率是 `cosyvoice.sample_rate`（这份权重为 24000）。官方说明：generator 里仍要按句子切开，模型处理不了任意长的碎片。

参考示例：`third_party/CosyVoice/example.py` 里的 `cosyvoice2_example`。提示音可以用同仓库的 `third_party/CosyVoice/asset/zero_shot_prompt.wav`。

## 以后怎么跑（现在不要跑）

下面的脚本会把模型载入 GPU。本次没有执行它，也不会起 HTTP 服务。若以后要包一层 HTTP，监听 `127.0.0.1:8112` 或其他 **8101–8105 以外** 的端口，不要用 8102，也不要改 Pipecat 现有的 TTS 地址。

```bash
ROOT=/home/gwi-ai/dengkaihang/audio_plaform_pipecat
CV=$ROOT/services/tts-cosyvoice2/third_party/CosyVoice
export PYTHONPATH=$CV:$CV/third_party/Matcha-TTS
cd $CV
$ROOT/services/tts-cosyvoice/.venv/bin/python - <<'PY'
import torchaudio
from cosyvoice.cli.cosyvoice import CosyVoice2

model_dir = "/home/gwi-ai/dengkaihang/audio_plaform_pipecat/services/tts-cosyvoice2/models/CosyVoice2-0.5B"
cosyvoice = CosyVoice2(model_dir, load_jit=False, load_trt=False, load_vllm=False, fp16=False)

def text_generator():
    yield "收到好友从远方寄来的生日礼物，"
    yield "那份意外的惊喜与深深的祝福"
    yield "让我心中充满了甜蜜的快乐，"
    yield "笑容如花儿般绽放。"

prompt = "希望你以后能够做的比我还好呦。"
wav = "./asset/zero_shot_prompt.wav"
for i, chunk in enumerate(cosyvoice.inference_zero_shot(text_generator(), prompt, wav, stream=True)):
    torchaudio.save(f"chunk_{i}.wav", chunk["tts_speech"], cosyvoice.sample_rate)
PY
```

`load_vllm=True` 需要额外的 vLLM 权重和依赖，与 `services/tts-omni` 里正在安装的 vLLM-Omni 无关，默认不要开。
