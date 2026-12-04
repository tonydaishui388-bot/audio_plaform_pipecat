# Pipecat Observatory — Cursor Agent + Multitask 并行开发执行手册

> **使用方式**：本文档专为 **Cursor 多 Agent 并行开发（Multitask）** 编排。  
> 所有任务按严格的文件归属权（File Ownership）切分，避免多 Agent 并行改动同一文件产生 Git 冲突。  
> 每个任务都附带了可直接复制的 **Cursor Agent Prompt** 与可执行的 **验收检查清单**。

---

## 1. 并行开发波次与依赖关系

```mermaid
flowchart TD
    W0["Wave 0: 脚手架与共享契约 (单 Agent, ~10min)\n初始化 pipecat-observatory/ 目录 + taxonomy.yaml + protocol.v1.json"]

    W1A["Wave 1 - Track A (并行)\nPython SDK 采集端\n目录: sdk/"]
    W1B["Wave 1 - Track B (并行)\n独立观测后端 + 回放存储 + 仿真器\n目录: server/"]
    W1C["Wave 1 - Track C (并行)\n大屏核心引擎 (类型/Store/DAG布局/Canvas粒子)\n目录: web/src/types, store, engine"]
    W1D["Wave 1 - Track D (并行)\n大屏 UI 组件 (HUD/卡片/瀑布图/检视器/回放条)\n目录: web/src/components, styles"]

    W2A["Wave 2 - Track E (联调集成)\n前端总装 + 静态构建接入 Server + 端到端 Demo 验证"]
    W2B["Wave 2 - Track F (主项目接入)\n极简接入 bot/bot.py + bot/playback_sync.py (可选环境变量开关)"]

    W0 --> W1A
    W0 --> W1B
    W0 --> W1C
    W0 --> W1D
    W1A --> W2B
    W1B --> W2A
    W1C --> W2A
    W1D --> W2A
    W2A --> W2B
```

> **提示**：Track C 与 Track D 若同时启动，建议先让 Wave 0 把 `web/src/types/protocol.ts` 和 `web/src/store/useObservatoryStore.ts` 的**接口签名（Stub）**一并生成出来，这样 Track C（底层引擎）和 Track D（UI 组件）就能 100% 零冲突并行开发！

---

## 2. Wave 0 — 项目脚手架与契约冻结（串行前置）

### 归属文件
- `pipecat-observatory/README.md`
- `pipecat-observatory/config/taxonomy.yaml`
- `pipecat-observatory/config/external_services.yaml`
- `pipecat-observatory/shared/schema/protocol.v1.json`
- `pipecat-observatory/web/package.json`, `tsconfig.json`, `vite.config.ts`, `src/types/protocol.ts`

### 可直接复制给 Cursor Agent 的 Prompt
```text
请仔细阅读 @docs/observatory/00-OVERVIEW-AND-ARCHITECTURE.md 和 @docs/observatory/01-DATA-CONTRACT-AND-PROTOCOL.md。

作为 Wave 0 初始化任务，请在仓库外层（或当前工作区平级目录）创建独立项目目录 `pipecat-observatory/`，仅完成以下脚手架和共享契约文件，不要提前实现业务逻辑：
1. 创建 `config/taxonomy.yaml`（完全按照 01 文档第 4 节的 8 类配色与 MRO 规则）。
2. 创建 `config/external_services.yaml`（默认配置本机 ASR :8101、LLM Agent :8103、TTS Omni :8091 三个健康探活项）。
3. 创建 `shared/schema/protocol.v1.json`，完整定义 Event Envelope 与全部 9 种 payload 的 JSON Schema。
4. 初始化 `web/`（React 18 + TypeScript + Vite + Tailwind CSS + dagre + lucide-react），并编写 `web/src/types/protocol.ts`，与 01 文档所有字段 1:1 精确对齐；同时定义 `ObservatoryStoreState` 接口供后续并行开发复用。
5. 初始化 `sdk/pyproject.toml` 与 `server/pyproject.toml` 空包结构。

完成后运行一次 `cd pipecat-observatory/web && npm run build` 确认类型和脚手架无报错。
```

### 验收标准
- [ ] `config/taxonomy.yaml` 可被 PyYAML 正常解析。
- [ ] `web/src/types/protocol.ts` 编译零错误，包含全部 9 种事件类型和 4 种 Widget 类型。

---

## 3. Wave 1 — 四路完全并行开发（开 4 个 Cursor Agent 同时跑）

### Track A：Python SDK 采集端（`pipecat-observatory/sdk/`）
- **独占目录**：`pipecat-observatory/sdk/**`（禁止修改其他目录）
- **参考源码（只读）**：
  - `vendor/pipecat/src/pipecat/observers/base_observer.py`
  - `vendor/pipecat/src/pipecat/pipeline/pipeline.py`
  - `vendor/pipecat/src/pipecat/pipeline/parallel_pipeline.py`
  - `vendor/pipecat/src/pipecat/frames/frames.py`
- **关键技术要点**：
  1. `topology.py`：递归遍历 `Pipeline` 和 `ParallelPipeline`，生成 `nodes / edges / groups`，自动将 `PipelineSource`、`PipelineSink` 标记为 `is_internal=True`，自动推断处理器 `role`（如继承自 `STTService` → `stt`，`TTSService` → `tts`，`LLMService` → `llm`）。
  2. `aggregator.py`：对 `InputAudioRawFrame` / `TTSAudioRawFrame` / `OutputAudioRawFrame` 按 `(source_id, dest_id, direction, frame_class)` 做 `70ms` 时间窗聚合，计算 `count / total_bytes / audio_duration_ms / rms / peak`（用 `array('h')` 或 `numpy` 快速算 RMS，绝不复制或发送原始音频字节）。
  3. `serializer.py`：提取帧的 `mro`、`summary`、`fields`，对超长字符串截断，对包含 `key/token/secret/authorization` 的字段名做脱敏替换 `***`。
  4. `observer.py`：继承 `BaseObserver(observe_every_push=True)`，重写 `on_push_frame`、`on_process_frame`、`on_processor_setup`、`on_pipeline_started`。用 `on_push_frame` 检测未知节点/边并自动补发 `topology.patch`。追踪 `turn_id` 并发出 `turn.event`。
  5. `transport.py`：后台独立 `asyncio.Task` 通过 `websockets` 连接 `OBSERVATORY_URL`，使用 `asyncio.Queue(maxsize=2048)`，队列满时 `QueueFull` 直接丢弃并累加 `dropped_telemetry`，断线按指数退避重连，**绝不向上抛异常影响 Bot**。
  6. `reporter.py`：提供 `emit_processor_state(processor, status, widgets)` 供自定义处理器（如 `PlaybackSyncProcessor`）上报专属微件。

#### Cursor Agent Prompt（Track A）
```text
你是 Track A 负责人，只允许修改 `pipecat-observatory/sdk/` 下的文件。
请严格按照 @docs/observatory/00-OVERVIEW-AND-ARCHITECTURE.md 和 @docs/observatory/01-DATA-CONTRACT-AND-PROTOCOL.md，并只读参考 `vendor/pipecat/src/pipecat/observers/base_observer.py`、`pipeline.py`、`parallel_pipeline.py` 实现 `pipecat_observatory_sdk`：
1. 实现静态+动态混合拓扑发现（同时支持线性 Pipeline 与嵌套 ParallelPipeline）。
2. 实现高频音频帧 70ms 聚合器（含 16-bit PCM 的 RMS/Peak 计算，严禁传输原始音频字节）。
3. 实现非阻塞有界队列 WS 上报器（背压丢弃 + 自动重连 + 零异常泄漏）。
4. 暴露极简接入函数 `attach_observatory(pipeline, *, url, bot_name, external_services=None) -> ObservatoryHandle` 和 `emit_processor_state(...)`。
5. 在 `sdk/tests/` 编写单元测试：
   - 测试线性 Pipeline 与 ParallelPipeline 拓扑解析；
   - 测试高频音频聚合（100 帧合并、RMS 计算准确性、无原始字节泄漏）；
   - 测试队列满背压不阻塞与断线容错；
   - 测试自定义 Frame 子类的 MRO 自动分类。

运行 pytest 确保所有测试通过。
```

---

### Track B：独立观测后端服务（`pipecat-observatory/server/`）
- **独占目录**：`pipecat-observatory/server/**`
- **关键技术要点**：
  1. **FastAPI + Uvicorn** 监听 `0.0.0.0:8200`，启用 CORS，并在 `web/dist` 存在时自动挂载静态根路径 `/`（SPA fallback 到 `index.html`）。
  2. **Session Hub（`hub.py`）**：
     - 接收 `WS /api/v1/ingest`，校验信封版本 `v == 1`，维护内存中活跃会话状态（当前拓扑、最新 `processor.state`、Turn 摘要列表、最近 2000 条环形事件）。
     - 维护 `WS /api/v1/stream` 订阅者列表，支持 `session_id: "latest"` 自动切换到新连入的通话。
  3. **录制与回放存储（`store.py`）**：
     - 每个会话落盘为 `data/sessions/{session_id}.jsonl`（追加写，极低内存占用），用轻量 SQLite `data/index.db` 记录会话索引与 Turn 元数据，支持按需分页拉取历史事件回放。
     - 支持磁盘上限清理（如默认只保留最近 50 场会话，防止撑爆磁盘）。
  4. **Taxonomy & 外部探活**：
     - `taxonomy.py` 读取 `config/taxonomy.yaml` 并提供 `GET /api/v1/taxonomy`。
     - `health_poller.py` 每 3 秒异步并发探活 `external_services.yaml` 与活跃会话注册的 `health_url`，推送 `service.health`。
  5. **内置仿真对话生成器（`demo_generator.py`）**：
     - `POST /api/v1/demo/start` 启动一场约 20 秒、包含 **2 轮正常对话 + 1 次中途插话打断（UPSTREAM 猩红 `InterruptionFrame`）+ 1 个 `ParallelPipeline` 扩展分支示例（可选参数 `topology_mode="linear" | "parallel"`）** 的高度逼真事件流，注入 Hub 如同真实 Bot 上报。

#### Cursor Agent Prompt（Track B）
```text
你是 Track B 负责人，只允许修改 `pipecat-observatory/server/` 下的文件。
请严格按照 @docs/observatory/01-DATA-CONTRACT-AND-PROTOCOL.md 实现独立的观测平台后端 `observatory_server`（FastAPI + uvicorn，默认端口 8200）：
1. 实现全部 REST 与 WebSocket 端点：`/api/v1/ingest`、`/api/v1/stream`、`/api/v1/sessions`、`/api/v1/sessions/{id}`、`/api/v1/sessions/{id}/events`、`/api/v1/taxonomy`、`/api/v1/health`、`POST /api/v1/demo/start`。
2. 实现 SessionHub（支持多会话并存、`subscribe: latest` 自动跟随、新订阅者立即收到 `stream.sync` 快照）。
3. 实现 JSONL + SQLite 录制回放存储，并内置最多保留 50 个历史会话的自动清理策略。
4. 实现外部服务异步健康探活（3s 周期，超时 1.5s，异常安全降级为 error 状态）。
5. 实现 `demo_generator.py`：支持生成贴合本项目 8 节点管线的仿真通话，以及带 ParallelPipeline 分支的演进版管线仿真（包含音频 RMS 脉动、Interim/Final 转写、LLM 流式 Token、PlaybackSync 0.5s 预缓冲水位变化、以及一次完整的 UPSTREAM 打断冲击波）。
6. 编写 pytest 测试覆盖 WS Ingest -> Stream 广播、JSONL 回放查询、Taxonomy 接口与 Demo 生成器。

运行 pytest 确保所有测试通过。
```

---

### Track C：前端核心引擎（`pipecat-observatory/web/src/store/` & `engine/`）
- **独占目录**：`pipecat-observatory/web/src/store/**`, `pipecat-observatory/web/src/engine/**`
- **关键技术要点**：
  1. `useObservatoryStore.ts`（推荐 Zustand）：
     - 管理连接状态（`live` / `paused` / `replay` / `demo_offline`）、当前会话拓扑（自动合并 `topology.patch`）、每节点实时统计（in/out FPS、最近 TTFB、最新 `widgets`）、Turn 列表、最近 5000 条帧环形缓冲、当前选中的 `selectedFrameId`（用于全路径高亮）与过滤条件（按 category、direction、`first_push_only`、搜索词）。
     - 内置 WebSocket 客户端（自动重连）以及回放引擎（支持 `0.25x / 0.5x / 1x / 2x` 倍速播放与进度条任意拖拽重建当时快照）。
  2. `layoutEngine.ts`：
     - 基于 `dagre` 实现自动布局：输入 `{ nodes, edges, groups, showInternal, layoutMode }`，输出每个节点坐标 `(x, y, width, height)`、每个 ParallelPipeline 分组框坐标、以及每条边的双轨控制点（`downstreamPath` 上轨 & `upstreamPath` 下轨，间距 10px）。
     - 当 `showInternal === false` 时，自动穿透折叠 `is_internal` 节点并合并为虚拟边，保证真实处理器不断链。
  3. `particleEngine.ts`：
     - 纯 TypeScript Canvas 2D 60fps 渲染循环（脱离 React 重渲染）。
     - 按 @docs/observatory/02-UI-UX-AND-VISUAL-SPEC.md 实现 8 种几何粒子形态（Ribbon 脉动光带、Diamond 菱形、Pill 胶囊、Comet 流星拖尾、Beam 音频光束、Shockwave 逆向红波、Dot、Hexagon）。
     - 支持 `first_push` 发光外环、单帧路径高亮（`highlightFrameId`）与点击命中检测（Hit-testing，冻结态点击粒子可直接选中该帧）。
  4. `mockReplay.ts`：
     - 纯前端离线仿真数据集（含线性与 ParallelPipeline 两套），确保前端在无后端时也能独立启动验证。

#### Cursor Agent Prompt（Track C）
```text
你是 Track C 负责人，只允许修改 `pipecat-observatory/web/src/store/` 和 `pipecat-observatory/web/src/engine/` 下的文件。
请严格按照 @docs/observatory/01-DATA-CONTRACT-AND-PROTOCOL.md 和 @docs/observatory/02-UI-UX-AND-VISUAL-SPEC.md 实现前端核心状态管理与图形渲染引擎：
1. `store/useObservatoryStore.ts`：使用 Zustand 实现实时 WS 流接收、拓扑增量合并、5000 条环形帧缓冲、单帧路径索引（frame_id -> hops[]）、时间轴回放控制器（play/pause/scrub/speed）与多维过滤器。
2. `engine/layoutEngine.ts`：基于 Dagre 实现动态 DAG 自动布局，必须同时支持线性长链自动换行、ParallelPipeline 分组框与并行分支、内部节点折叠穿透，以及每条边的 DOWNSTREAM/UPSTREAM 双轨几何路径计算。
3. `engine/particleEngine.ts`：实现独立的 Canvas 2D 60fps 粒子引擎，严格实现 02 文档定义的 8 种帧视觉形态、音频 RMS 光带粗细脉动、first_push 外发光、UPSTREAM 红色打断冲击波、400 粒子上限保护、以及选中 frame_id 的全路径高亮与单跳耗时标注。
4. `engine/mockReplay.ts`：提供纯前端离线 Demo 数据生成器。
5. 编写 Vitest 单元测试覆盖 layoutEngine（线性+并行+内部折叠）和 store 环形缓冲与回放指针逻辑。
```

---

### Track D：前端数据大屏 UI 组件（`pipecat-observatory/web/src/components/` & `styles/`）
- **独占目录**：`pipecat-observatory/web/src/components/**`, `pipecat-observatory/web/src/styles/**`
- **关键技术要点**：
  1. `styles/tokens.css`：落实 Dark Observatory 全部色板、点阵背景、微妙玻璃质感与微动画。
  2. `HudHeader.tsx`：会话下拉切换、Live/Pause/Demo 按钮、外部微服务健康灯珠（点击查看探测详情）、核心 KPI 数值翻牌（E2E、STT/LLM/TTS TTFB、实时 FPS）。
  3. `PipelineStage.tsx` + `ProcessorCard.tsx`：
     - 底层挂载 `particleEngine` Canvas，上层按 `layoutEngine` 坐标绝对定位 DOM 节点卡片与 ParallelPipeline 分组框，支持鼠标滚轮缩放、拖拽平移、一键居中。
     - `ProcessorCard` 内置 **动态 Widget 渲染器**（严格支持 `progress_bar`、`metric_pill`、`badge`、`sparkline`，未知类型优雅降级为纯文本键值）。
     - 节点下方渲染虚线连接的外部依赖卫星卡片。
     - 浮层提供彩色图例一键过滤开关、`仅看生产帧`、`显示内部节点`、`布局切换`。
  4. `TurnWaterfall.tsx`：单轮对话毫秒级泳道瀑布图，自动标出耗时最长的瓶颈阶段与占比；点击任意色块触发全局 `selectFrame(frame_id)`。
  5. `FrameInspector.tsx`：
     - Tab 1：虚拟滚动帧流水列表（带颜色色条、方向箭头 `→/←`、`NEW` 生产标记、耗时与摘要）+ 展开结构化 JSON 检视器。
     - Tab 2：三栏实时字幕对照（STT 转写 vs LLM 原始输出 vs TTS 播报字幕，自动高亮检测异常 `<think>` 标签）。
  6. `ReplayBar.tsx`：底部时间轴回放条（播放/暂停、0.25x~2x 慢放、进度拖拽、一键回到 Live）。

#### Cursor Agent Prompt（Track D）
```text
你是 Track D 负责人，只允许修改 `pipecat-observatory/web/src/components/` 和 `pipecat-observatory/web/src/styles/` 下的文件。
请严格按照 @docs/observatory/02-UI-UX-AND-VISUAL-SPEC.md 和 `web/src/types/protocol.ts` 实现全部数据大屏 UI 组件：
1. 视觉风格严格遵循 Dark Observatory（深炭黑底色、24px 细网格、语义色高对比、信息层级清晰）。
2. `ProcessorCard.tsx` 必须通过 Schema 驱动渲染 `widgets[]`（支持 progress_bar / metric_pill / badge / sparkline），绝不硬编码任何特定处理器名称。
3. `PipelineStage.tsx` 实现 Canvas + DOM 节点叠加层，支持缩放/平移/居中、ParallelPipeline 分组框、点击节点筛选、点击冻结粒子查看帧详情。
4. `TurnWaterfall.tsx` 按 Turn 展示各阶段耗时条，自动计算并标注主瓶颈阶段。
5. `FrameInspector.tsx` 实现虚拟滚动帧列表、关键词/方向/类别过滤、JSON 详情面板、以及三栏字幕对照视图。
6. `ReplayBar.tsx` 实现时间轴回放控制。

确保 TypeScript 编译通过且在 1920×1080 与 1440×900 两种常见屏宽下均无布局溢出。
```

---

## 4. Wave 2 — 总装联调与主项目极简接入

### Track E：观测平台端到端总装与 Visual Polish 打磨
- 组装 `web/src/App.tsx` 连接 Track C 与 Track D，执行 `npm run build` 生成 `web/dist/`。
- 启动 `observatory_server`（`:8200`），浏览器打开 `http://127.0.0.1:8200`：
  1. 点击「启动仿真通话（线性）」：观察 8 个处理器自动布局、青蓝上行音频光带随 RMS 脉动、紫罗兰 VAD、翡翠绿转写、琥珀金 LLM 流星、珊瑚橙 TTS 光束、`PlaybackSync` 0.5s 预缓冲进度条上涨、以及中途打断时猩红冲击波沿下轨逆向回冲。
  2. 点击「启动仿真通话（并行分支）」：验证无需改任何前端代码，画布自动渲染出 `ParallelPipeline` 分组框与多路并行流向。
  3. 暂停并点击任意帧：验证画布进入聚焦高亮态，正确标出单帧完整路径与每跳耗时。
  4. 切换 `0.25x` 慢放回放历史会话，确认进度条拖拽准确无报错。
- **必做：Visual QA 视觉打磨回合（1~2 轮）**：
  - 按 `02-UI-UX-AND-VISUAL-SPEC.md` 第 7 节，在 `1920×1080` 与 `1440×900` 截取 4 个关键状态图；
  - 将截图贴进 Cursor，使用如下 Visual Polish Prompt 让 Agent 专职精修视觉细节：

```text
请以资深数据可视化设计师的身份审视这几张实际渲染截图，对照 @docs/observatory/02-UI-UX-AND-VISUAL-SPEC.md 第 6 节的视觉品质红线，逐项排查并修复以下问题：
1. 卡片对齐、文字截断、数字是否严格等宽不抖动；
2. 静态面板是否过于花哨抢眼（收敛多余发光，只保留粒子与告警的聚焦光效）；
3. 节点间距与画布留白是否舒服，浮层图例有无遮挡节点；
4. 双轨连线与粒子色彩对比度、清晰度与抗锯齿质感；
5. 瀑布图与检视器的信息密度与留白平衡。
请先列出你观察到的视觉问题清单，再一次性做精细化样式与绘制调优。
```

### Track F：主仓库 Pipecat Bot 的极简非侵入接入
> **原则**：默认关闭，仅当设置了环境变量 `OBSERVATORY_URL`（如 `ws://127.0.0.1:8200/api/v1/ingest`）时才启用，未设置时主 Bot 行为与之前 100% 一致；**严禁修改 `vendor/pipecat`**。

需要改动的主仓库文件仅限以下 2 处（合计约 20 行代码）：
1. **[bot/bot.py](../../bot/bot.py)**：
   - 在 `run_bot()` 中检查 `os.environ.get("OBSERVATORY_URL")`；
   - 若存在，调用 `handle = attach_observatory(pipeline, url=..., bot_name="audio-platform-bot", external_services=...)` 获取 observer；
   - 将 `observers=[handle.observer]` 传入 `PipelineWorker(...)`，并在结束时调用 `await handle.aclose()`。
2. **[bot/playback_sync.py](../../bot/playback_sync.py)**（可选增强）：
   - 在 `_take_audio()` / `_flush_hold()` / `_emit_text()` 中通过 `try/except` 轻量调用 `emit_processor_state(self, ...)`，上报 `preroll`（当前 `self._held_seconds / PREROLL_SECONDS`）与 `remaining_chars`（`len(self._remaining)`），即可在大屏上实时点亮专属预缓冲水位条。
3. **验证方式**：
   - 使用 [bot/verify.py](../../bot/verify.py) 跑一次进程内样例管道测试（`OBSERVATORY_URL=ws://127.0.0.1:8200/api/v1/ingest`），确认大屏实时捕获整条真实语音链路且 `verify.py` 耗时与结果零退化。

---

## 5. 最终交付验收总清单（Definition of Done）

- [ ] **零侵入**：`git status` 确认 `vendor/pipecat` 零改动；关闭观测后端时，Bot 通话完全正常、无报错、无延迟增加。
- [ ] **演进自适应**：在测试中向 Pipeline 任意增删处理器、嵌套 `ParallelPipeline`、或发送全新自定义 `MyCustomFrame(Frame)`，大屏均自动重排并正确着色展示，**零前端代码修改**。
- [ ] **高频稳健**：持续 60fps 音频流压测 10 分钟，前端内存平稳、帧率 ≥ 50fps，Bot 端 `dropped_telemetry` 在正常网络下为 0。
- [ ] **排障闭环**：能通过大屏在 10 秒内回答三个核心问题——“这一轮慢在哪个环节？”、“刚才打断帧传到了哪一层？”、“有没有 `<think>` 泄漏进 TTS？”。
