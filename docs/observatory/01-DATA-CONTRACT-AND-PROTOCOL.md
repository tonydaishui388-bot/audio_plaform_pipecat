# Pipecat Observatory — 统一数据契约与通信协议（Protocol v1）

> **重要说明**：本文档是 `sdk/`、`server/`、`web/` 三端并行开发的**唯一契约基准（Single Source of Truth）**。  
> 所有并行 Cursor Agent 必须严格遵循本文档的字段命名、枚举值、端点路径与分类规则，严禁私自更改字段名。

---

## 1. 通信端点总览

独立观测后端默认监听 `0.0.0.0:8200`（通过 `OBSERVATORY_HOST` / `OBSERVATORY_PORT` 配置）：

| 协议与路径 | 方向 | 用途 |
| --- | --- | --- |
| `WS /api/v1/ingest` | Bot SDK → Server | Bot 上报会话生命周期、拓扑图、帧事件、聚合脉冲、节点状态与指标 |
| `WS /api/v1/stream` | Server ↔ Dashboard | 大屏订阅指定会话（或自动跟随最新活跃会话）的实时推送与健康状态 |
| `GET /api/v1/sessions` | Dashboard → Server | 获取所有活跃及历史录制会话列表（支持分页、状态筛选） |
| `GET /api/v1/sessions/{session_id}` | Dashboard → Server | 获取某会话的完整元信息、最终拓扑快照、轮次（Turn）摘要与统计 |
| `GET /api/v1/sessions/{session_id}/events` | Dashboard → Server | 拉取历史事件流（支持 `from_seq`、`limit`、`turn_id`、`categories` 过滤），供回放与瀑布图使用 |
| `POST /api/v1/demo/start` | Dashboard → Server | 触发后端启动一场内置仿真语音通话会话（用于无 GPU 时的联调演示） |
| `GET /api/v1/taxonomy` | Dashboard → Server | 获取当前生效的帧分类规则与视觉配色表 |
| `GET /api/v1/health` | Probe → Server | 观测后端自身健康检查，返回 `{"status":"ok","active_sessions":N}` |

---

## 2. 统一消息信封（Event Envelope）

无论通过 `WS /api/v1/ingest` 上报、`WS /api/v1/stream` 下发，还是持久化到 JSONL 录制文件，每条消息统一使用如下 JSON 信封：

```json
{
  "v": 1,
  "type": "frame.event",
  "session_id": "sess_20261203_a1b2c3",
  "seq": 42,
  "ts_ns": 1764770000123456789,
  "mono_ms": 12450.32,
  "payload": {}
}
```

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `v` | `int` | 是 | 协议版本，固定为 `1` |
| `type` | `string` | 是 | 事件类型枚举（见第 3 节） |
| `session_id` | `string` | 是 | 会话全局唯一 ID（全局事件如 `service.health` 可为 `"__global__"`） |
| `seq` | `int` | 是 | 会话内严格单调递增序号（从 1 开始），用于保序、丢包检测与回放定位 |
| `ts_ns` | `int` | 是 | UTC Unix 纳秒时间戳（`time.time_ns()`） |
| `mono_ms` | `float` | 是 | 相对会话启动时的单调时钟毫秒数（精度 0.01ms），**用于计算所有耗时与绘制瀑布图** |
| `payload` | `object` | 是 | 具体事件载荷 |

---

## 3. 事件类型详细定义

### 3.1 `session.hello`（会话启动 & 初始拓扑快照）
在 `PipelineWorker` 启动或建链时发送一次，携带自动扫描出的完整 DAG 拓扑。

```json
{
  "bot_name": "audio-platform-bot",
  "bot_instance": "192.168.0.108:8104",
  "pipeline_name": "SmallWebRTC-Voice-Pipeline",
  "tags": {
    "tts_service": "qwen3-omni",
    "llm_model": "agent"
  },
  "topology": {
    "groups": [
      {
        "id": "grp_parallel_1",
        "label": "ParallelPipeline#0",
        "kind": "parallel",
        "parent_group_id": null
      }
    ],
    "nodes": [
      {
        "id": "proc_101",
        "name": "SmallWebRTCInputTransport#0",
        "display_name": "WebRTC Input",
        "class_name": "SmallWebRTCInputTransport",
        "role": "transport_in",
        "is_internal": false,
        "group_id": null,
        "branch_index": null,
        "external_service_id": null,
        "meta": { "sample_rate": 16000 }
      },
      {
        "id": "proc_102",
        "name": "SenseVoiceSTTService#0",
        "display_name": "SenseVoice STT",
        "class_name": "SenseVoiceSTTService",
        "role": "stt",
        "is_internal": false,
        "group_id": null,
        "branch_index": null,
        "external_service_id": "asr-sensevoice",
        "meta": { "protocol": "ws", "endpoint": "ws://127.0.0.1:8101" }
      }
    ],
    "edges": [
      {
        "id": "edge_101_102",
        "source_id": "proc_101",
        "target_id": "proc_102",
        "kind": "pipeline"
      }
    ],
    "external_services": [
      {
        "id": "asr-sensevoice",
        "label": "ASR SenseVoice",
        "protocol": "ws",
        "address": "127.0.0.1:8101",
        "health_url": "http://127.0.0.1:8101/health"
      }
    ]
  }
}
```

**`role` 节点角色枚举**（SDK 根据类名/父类自动推断，用于节点图标与分组语义，未知类型回落为 `custom`）：
`transport_in` | `transport_out` | `stt` | `vad` | `aggregator` | `llm` | `tts` | `sync` | `router` | `filter` | `tool` | `internal` | `custom`

> **关于 `is_internal`**：Pipecat 的 `PipelineSource`、`PipelineSink`、`RTVIProcessor` 标记为 `is_internal: true`。大屏默认折叠内部桥接节点并自动直连其上下游真实节点；开启「开发者深度模式」后可一键展开所有内部节点。

---

### 3.2 `topology.patch`（运行时动态拓扑增量补丁）
当运行过程中发现静态扫描未覆盖的新处理器、新连线，或节点可用性发生变化时发送。

```json
{
  "add_groups": [],
  "add_nodes": [
    {
      "id": "proc_999",
      "name": "DynamicToolProcessor#0",
      "display_name": "Dynamic Tool",
      "class_name": "DynamicToolProcessor",
      "role": "tool",
      "is_internal": false,
      "group_id": null,
      "branch_index": null,
      "external_service_id": null,
      "meta": {}
    }
  ],
  "add_edges": [
    { "id": "edge_104_999", "source_id": "proc_104", "target_id": "proc_999", "kind": "dynamic" }
  ],
  "update_nodes": [
    { "id": "proc_102", "status": "error", "detail": "WebSocket disconnected" }
  ]
}
```

---

### 3.3 `frame.event`（单帧流转事件 — 低频/语义/控制帧全量上报）
对应 `BaseObserver.on_push_frame(FramePushed)`，并可关联 `on_process_frame` 的耗时。

```json
{
  "frame_id": 88421,
  "frame_name": "TranscriptionFrame#14",
  "frame_class": "TranscriptionFrame",
  "mro": ["TranscriptionFrame", "TextFrame", "DataFrame", "Frame"],
  "category": "stt",
  "direction": "downstream",
  "source_id": "proc_102",
  "dest_id": "proc_103",
  "first_push": true,
  "turn_id": 3,
  "pts_ns": null,
  "interruptible": true,
  "queue_wait_ms": 0.42,
  "summary": "明天北京天气怎么样？",
  "fields": {
    "text": "明天北京天气怎么样？",
    "language": "zh",
    "user_id": "",
    "timestamp": "2026-12-03T13:20:01.210Z"
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `frame_id` | Pipecat `frame.id`，同一帧在多个处理器间传递时 ID 保持不变，用于前端**全路径高亮追踪** |
| `mro` | 从具体类到 `Frame` 的父类名数组，供规则引擎做继承链分类 |
| `category` | 分类枚举：`audio_in` / `vad_turn` / `stt` / `llm` / `tts` / `control` / `metrics` / `custom` |
| `direction` | `"downstream"` 或 `"upstream"` |
| `first_push` | `true` 表示 `source_id` 是该帧的生产者；`false` 表示仅透传 |
| `summary` | 简短可读预览（截断至 ≤ 120 字符），用于粒子气泡与列表快速扫描 |
| `fields` | 脱敏后的结构化属性字典（截断超长字符串 ≤ 512 字符，绝不含原始二进制音频） |

---

### 3.4 `frame.batch`（高频帧聚合脉冲 — 音频流专用）
针对 `InputAudioRawFrame`、`TTSAudioRawFrame`、`OutputAudioRawFrame` 等高频帧（≥ 20Hz），SDK 按 `(source_id, dest_id, direction, frame_class)` 每 **60ms~80ms** 聚合输出一条脉冲事件：

```json
{
  "frame_class": "TTSAudioRawFrame",
  "category": "tts",
  "direction": "downstream",
  "source_id": "proc_105",
  "dest_id": "proc_106",
  "first_push": true,
  "turn_id": 3,
  "window_ms": 80.0,
  "count": 4,
  "sample_rate": 24000,
  "num_channels": 1,
  "total_bytes": 3840,
  "audio_duration_ms": 80.0,
  "rms": 0.284,
  "peak": 0.712,
  "sample_frame_ids": [90101, 90102, 90103, 90104]
}
```

> **设计收益**：将 50~100 次/秒的音频帧压缩为 ~12 次/秒的脉冲流，既保持 60fps 极其顺滑的波形光带动画，又将带宽与 CPU 开销降低 85%+。

---

### 3.5 `processor.state`（可扩展处理器自定义仪表插槽）
任意处理器（内置或未来新增）均可周期性或状态变更时推送自身内部指标，大屏直接按 `widgets` 声明渲染：

```json
{
  "processor_id": "proc_106",
  "status": "buffering",
  "widgets": [
    {
      "key": "preroll",
      "label": "预缓冲",
      "type": "progress_bar",
      "value": 0.34,
      "max": 0.5,
      "unit": "s",
      "tone": "warn"
    },
    {
      "key": "remaining_chars",
      "label": "待播字幕",
      "type": "metric_pill",
      "value": 18,
      "unit": "字",
      "tone": "info"
    }
  ]
}
```

- `status` 枚举：`idle` | `active` | `buffering` | `warn` | `error`
- `widget.type` 枚举：`progress_bar` | `metric_pill` | `badge` | `sparkline`
- `tone` 枚举：`neutral` | `info` | `ok` | `warn` | `danger`

---

### 3.6 `metrics.event`（性能与用量指标）
由 `MetricsFrame` 或 `UserBotLatencyObserver` / `on_processor_setup` 转换产生：

```json
{
  "processor_id": "proc_104",
  "turn_id": 3,
  "kind": "ttfb",
  "value": 215.4,
  "unit": "ms",
  "extra": {
    "model": "agent",
    "prompt_tokens": 128,
    "completion_tokens": 34
  }
}
```
- `kind` 枚举：`setup_ms` | `ttfb` | `processing_ms` | `e2e_latency_ms` | `llm_tokens` | `tts_chars` | `dropped_telemetry`

---

### 3.7 `turn.event`（轮次生命周期与实时字幕对照）
用于驱动左下角 **Turn 瀑布图分组** 和右下角 **实时字幕三栏对照**（用户转写 vs LLM 原始文本 vs TTS 播报字幕）：

```json
{
  "turn_id": 3,
  "phase": "assistant_speaking",
  "user_interim": "",
  "user_final": "明天北京天气怎么样？",
  "llm_text_delta": "明天北京晴转多云，",
  "tts_spoken_delta": "明天北京",
  "interrupted": false,
  "milestones_ms": {
    "vad_start": 10200.0,
    "vad_stop": 11800.0,
    "stt_final": 12050.0,
    "llm_first_token": 12265.0,
    "tts_first_audio": 12490.0,
    "playback_start": 12990.0,
    "turn_end": null
  }
}
```
- `phase` 枚举：`user_speaking` | `transcribing` | `thinking` | `synthesizing` | `assistant_speaking` | `completed` | `interrupted`

---

### 3.8 `service.health`（外部微服务探活状态）
由 Observatory Server 后台每 3 秒异步轮询（`external_services.yaml` + `session.hello` 注册项）后广播：

```json
{
  "services": [
    {
      "id": "asr-sensevoice",
      "label": "ASR SenseVoice",
      "address": "127.0.0.1:8101",
      "status": "ok",
      "http_status": 200,
      "latency_ms": 4.2,
      "detail": ""
    }
  ]
}
```

---

### 3.9 `session.bye`（会话结束）
```json
{
  "reason": "client_disconnected",
  "duration_ms": 48320.5,
  "total_turns": 4,
  "total_frames": 1824,
  "dropped_telemetry": 0
}
```

---

## 4. 帧分类与配色规则配置（`config/taxonomy.yaml`）

前后端共享同一套分类定义，修改 YAML 即可调整任意旧帧或新增自定义帧的归类、颜色与聚合策略：

```yaml
version: 1

categories:
  audio_in:
    label: "上行音频"
    color: "#38BDF8"       # 亮青蓝
    shape: "ribbon"
    default_visible: true
    aggregate_window_ms: 70

  vad_turn:
    label: "VAD / 轮次"
    color: "#A78BFA"       # 紫罗兰
    shape: "diamond"
    default_visible: true
    aggregate_window_ms: 0

  stt:
    label: "语音转写"
    color: "#34D399"       # 翡翠绿
    shape: "pill"
    default_visible: true
    aggregate_window_ms: 0

  llm:
    label: "LLM 文本"
    color: "#FBBF24"       # 琥珀金
    shape: "comet"
    default_visible: true
    aggregate_window_ms: 0

  tts:
    label: "TTS 语音/字幕"
    color: "#FB923C"       # 珊瑚橙
    shape: "beam"
    default_visible: true
    aggregate_window_ms: 70  # 仅对含 AudioRawFrame 的子类生效

  control:
    label: "系统/打断/错误"
    color: "#F43F5E"       # 猩红
    shape: "shockwave"
    default_visible: true
    aggregate_window_ms: 0

  metrics:
    label: "指标与心跳"
    color: "#94A3B8"       # 雾灰蓝
    shape: "dot"
    default_visible: false  # 默认静默降噪，可一键打开
    aggregate_window_ms: 0

  custom:
    label: "自定义/未分类帧"
    color: "#2DD4BF"       # 蓝绿（确保未来新增帧立即可见）
    shape: "hex"
    default_visible: true
    aggregate_window_ms: 0

# 匹配优先级：自上而下，先精确类名，再 MRO 父类名
rules:
  - match_exact: ["InterruptionFrame", "CancelFrame", "ErrorFrame", "StartFrame", "EndFrame", "StopFrame", "BotInterruptionFrame"]
    category: "control"
  - match_exact: ["MetricsFrame", "HeartbeatFrame", "BotSpeakingFrame", "UserSpeakingFrame"]
    category: "metrics"
  - match_exact: ["VADUserStartedSpeakingFrame", "VADUserStoppedSpeakingFrame", "UserStartedSpeakingFrame", "UserStoppedSpeakingFrame", "UserIdleTimeoutUpdateFrame"]
    category: "vad_turn"
  - match_exact: ["InterimTranscriptionFrame", "TranscriptionFrame"]
    category: "stt"
  - match_exact: ["TTSStartedFrame", "TTSStoppedFrame", "TTSTextFrame", "TTSAudioRawFrame", "OutputAudioRawFrame"]
    category: "tts"
  - match_exact: ["InputAudioRawFrame", "UserAudioRawFrame"]
    category: "audio_in"
  - match_exact: ["LLMContextFrame", "LLMFullResponseStartFrame", "LLMFullResponseEndFrame", "LLMTextFrame", "AggregatedTextFrame", "OpenAILLMContextFrame", "FunctionCallInProgressFrame", "FunctionCallResultFrame"]
    category: "llm"
  # MRO 继承兜底规则（未来任意自定义子类自动命中）
  - match_mro: ["SystemFrame"]
    category: "control"
  - match_mro: ["OutputAudioRawFrame"]
    category: "tts"
  - match_mro: ["InputAudioRawFrame"]
    category: "audio_in"
  - match_mro: ["TextFrame"]
    category: "llm"
  - match_mro: ["ControlFrame"]
    category: "control"
```

---

## 5. Dashboard WebSocket 双向指令（`/api/v1/stream`）

前端连接 `WS /api/v1/stream` 后，可发送轻量控制消息切换观测目标：

```json
// 1. 订阅指定会话（或 "latest" 自动跟随最新活跃会话）
{ "action": "subscribe", "session_id": "latest", "include_history": true }

// 2. 服务端推送初始同步快照
{ "type": "stream.sync", "session": { "...": "..." }, "recent_events": [ ... ] }

// 3. 之后服务端持续推送与第 2 节格式完全一致的 Event Envelope
```
