# Pipecat 全链路可观测平台（Pipecat Observatory）— 总体架构与演进设计

> **文档角色**：系统总览与架构设计规范（Design Master Doc）  
> **目标受众**：项目负责人、架构师、Cursor Agent 并行开发团队  
> **配套文档**：
> - [01-DATA-CONTRACT-AND-PROTOCOL.md](./01-DATA-CONTRACT-AND-PROTOCOL.md) — 统一数据契约、协议 Schema 与帧分类规则（前后端/SDK 唯一事实来源）
> - [02-UI-UX-AND-VISUAL-SPEC.md](./02-UI-UX-AND-VISUAL-SPEC.md) — 数据大屏视觉设计规范、交互细节与排障工作流
> - [03-CURSOR-MULTITASK-DEV-PLAN.md](./03-CURSOR-MULTITASK-DEV-PLAN.md) — 面向 Cursor Agent + Multitask 的并行任务拆解与验收标准

---

## 1. 设计背景与核心目标

当前语音对话平台基于 `vendor/pipecat` 构建了初版线性管线：
`SmallWebRTCInput -> SenseVoiceSTT -> UserAggregator(SileroVAD) -> OpenAILLM -> TTS -> PlaybackSync -> SmallWebRTCOutput -> AssistantAggregator`。

随着业务演进，Pipeline 必然持续变化（例如：引入 `ParallelPipeline` 并行分支、情绪/意图识别处理器、RAG 检索节点、Tool Calling 执行器、安全护栏、多 Agent 路由、打断控制器或自定义 `Frame` 子类）。

因此，本观测平台的核心目标不是“为当前 8 个节点画一张静态图”，而是**构建一套独立、协议驱动、可随 Pipeline 持续演进的实时观测与排障框架**：

1. **全自动拓扑发现（Zero-Hardcode Topology）**：无论未来增删节点、嵌套 `ParallelPipeline` 还是动态路由，平台自动解析处理器拓扑图并完成 DAG 自动布局，**前端无需改一行代码**。
2. **全链路双向帧流可视化（Bidirectional Frame Flow）**：用语义色区分不同帧类型，清晰呈现 `DOWNSTREAM`（下行）与 `UPSTREAM`（上行，如打断、错误）的真实轨迹、生产节点（`first_push`）与透传节点。
3. **高效排障与归因（Diagnosis-First）**：不仅好看，更要好用——支持单轮对话（Turn）耗时瀑布图、单帧全路径高亮追踪、慢节点标红、以及历史会话慢放复盘（Time-Travel Replay）。
4. **独立部署、零侵入主业务（Decoupled & Non-Blocking）**：作为独立项目运行，通过极轻量的 SDK 接入任意 Pipecat Bot；严格禁止修改 `vendor/pipecat`；观测系统宕机或网络抖动时，**绝对不影响主语音通话质量**。

---

## 2. 系统总体架构

平台拆分为三个完全解耦的子系统，组成独立仓库或独立顶层目录 `pipecat-observatory/`：

```mermaid
flowchart LR
    subgraph BotHost["被观测侧：任意 Pipecat Bot 进程 (如 :8104)"]
        direction TB
        Pipe["Pipecat Pipeline / ParallelPipeline"]
        Obs["ObservatoryObserver\n(继承 BaseObserver, 只读挂接)"]
        Agg["高频音频聚合器 + 有界异步队列\n(背压丢弃, 零阻塞主线程)"]
        Pipe -. "on_push_frame / on_process_frame\n/ on_processor_setup" .-> Obs
        Obs --> Agg
    end

    subgraph ObsServer["独立观测平台后端：pipecat-observatory/server (:8200)"]
        direction TB
        Ingest["WS Ingest Gateway\n/api/v1/ingest"]
        Hub["Session Hub & Event Router\n(多会话路由 + 实时拓扑维护)"]
        Store["Recording Store\n(JSONL / SQLite 持久化回放)"]
        Poller["External Service Health Poller\n(ASR/Agent/TTS 探活)"]
        Tax["Taxonomy Engine\n(YAML 帧分类与配色规则)"]
        Broadcast["WS Stream & REST Replay API\n/api/v1/stream, /api/v1/sessions"]
        Ingest --> Hub
        Hub --> Store
        Hub --> Broadcast
        Poller --> Broadcast
        Tax --> Broadcast
    end

    subgraph Dashboard["观测大屏前端：pipecat-observatory/web (静态构建产出 dist/)"]
        direction TB
        Canvas["动态 DAG 拓扑 & 双轨粒子画布"]
        Waterfall["Turn 耗时瀑布时间轴"]
        Inspector["帧探针检视器 & 实时字幕对照"]
        Replay["离线仿真器 & 历史回放控制器"]
    end

    Agg == "WS Push (JSON, 断线自动重连)" ==> Ingest
    Broadcast == "WS Stream / REST" ==> Dashboard
```

### 为什么选择“独立项目 + SDK 推送（Push）”架构？
1. **支持多 Bot / 多版本并存**：同一个大屏可以同时接入线上版 Bot、实验版 Bot（改了 Pipeline 结构）和 `bot/verify.py` 自动化回归测试，一键切换对比不同 Pipeline 的帧流与延迟。
2. **契合现有服务器资源约束**：主仓库 [README.md](../../README.md) 指出 GPU 宿主机磁盘紧张。采用**前端开发期构建为极小静态产物 `dist/`（< 500KB）并由 Python 观测后端直接托管**的方式，宿主机**无需安装 Node.js**，且观测服务也可以直接跑在开发机/另一台监控机上，Bot 只需配置 `OBSERVATORY_URL=ws://<monitor-ip>:8200/api/v1/ingest` 即可远程上报。
3. **故障域隔离**：即使大屏有 10 个浏览器同时观看、拉取历史回放或做复杂过滤，压力完全在 Observatory Server，不会抢占 Pipecat Bot 的单线程 `asyncio` 事件循环。

---

## 3. 面向未来演进的四大可扩展机制

为了确保未来 Pipeline 怎么改都不需要重写大屏，框架从底层设计了四个扩展点：

### 3.1 混合拓扑发现（Static Introspection + Dynamic Patching）
- **静态启动扫描**：在 `PipelineWorker` 启动时，SDK 递归遍历 `pipeline.processors`：
  - 遇到普通 `FrameProcessor` → 注册为普通节点（记录 `id`、`name`、`class_name`、`role` 推断标签）。
  - 遇到 `Pipeline` → 串联其内部处理器（过滤或折叠框架自动生成的 `::Source` / `::Sink` 辅助节点，避免干扰视野，同时提供“显示内部桥接节点”调试开关）。
  - 遇到 `ParallelPipeline` → 自动生成 `group` 容器节点，其每条子分支 `branch_index` 独立成泳道，形成标准 fan-out / fan-in DAG。
- **动态运行时补丁**：在 `on_push_frame(data)` 中，如果出现静态扫描未见过的 `source` / `destination` 或跨分支跳转边，SDK 自动发送一条 `topology.patch` 事件，大屏增量更新 DAG 并平滑重排。

### 3.2 声明式帧分类规则引擎（MRO-Aware Taxonomy）
- 不在前端硬编码 `if (frame === 'TTSAudioRawFrame')`。
- 维护一份可热更新的配置文件 `taxonomy.yaml`，规则按**优先级**匹配：
  1. 精确类名匹配（如 `InterruptionFrame` → `control`）
  2. 继承链 `mro` 父类匹配（例如未来新写了 `CustomEmotionAudioFrame(AudioRawFrame)`，因 `mro` 中含 `AudioRawFrame`，自动归入音频类！）
  3. 兜底规则：完全未知的自定义 `Frame` 自动归入 `custom` 类（青柠/靛蓝等独立色系），依然完整展示其所有 dataclass 字段。

### 3.3 处理器自定义指标插槽（Schema-Driven Widget Slots）
- 不同处理器有不同的内部关键状态：例如本项目的 [PlaybackSyncProcessor](../../bot/playback_sync.py) 独有 `0.5s 预缓冲水位` 和 `剩余待播字幕`；未来可能新增 `RAGProcessor`（命中文档数、检索耗时）或 `BargeInGuard`（置信度阈值）。
- 框架定义通用的 `processor.state` 上报协议，支持 4 种声明式微件（`progress_bar` 进度条、`metric_pill` 数值胶囊、`badge` 状态徽章、`sparkline` 微型趋势线）。**任意处理器只需通过 SDK 上报一个轻量 dict，大屏对应节点卡片就会自动渲染出专属微型仪表，无需改动前端组件。**

### 3.4 可插拔外部依赖卡片（Declarative External Deps）
- 外部微服务（ASR `:8101`、LLM Agent `:8103`、TTS `:8091/:8102` 或未来的向量库、MCP 工具服务）通过配置文件声明并与 Pipeline 节点 ID 绑定。大屏在对应处理器下方自动拉出虚线协议连线（WS / SSE / HTTP）并展示健康状态与延迟。

---

## 4. 独立项目目录蓝图

建议将独立观测平台创建为独立目录（或独立仓库）`pipecat-observatory/`，结构清晰且天然匹配 Cursor 多 Agent 并行开发：

```text
pipecat-observatory/
├── README.md                        # 启动方式、接入指南、配置说明
├── config/
│   ├── taxonomy.yaml                # 帧分类、颜色、聚合策略配置（唯一配色源）
│   └── external_services.yaml       # 外部微服务探活配置模板
├── shared/
│   └── schema/
│       └── protocol.v1.json         # JSON Schema（可用于自动化契约校验）
├── sdk/                             # [Track A] Python 采集端 SDK（零重依赖）
│   ├── pyproject.toml
│   ├── pipecat_observatory_sdk/
│   │   ├── __init__.py              # 暴露 attach_observatory() 极简接入入口
│   │   ├── protocol.py              # Pydantic / Dataclass 事件模型
│   │   ├── topology.py              # Pipeline / ParallelPipeline 递归拓扑解析器
│   │   ├── serializer.py            # 安全帧摘要提取（绝不传输裸 PCM 字节，脱敏密钥）
│   │   ├── aggregator.py            # 高频音频帧时间窗聚合器 + RMS 计算
│   │   ├── observer.py              # ObservatoryObserver(BaseObserver) 核心实现
│   │   ├── reporter.py              # 处理器自定义状态上报 Helper（Widget API）
│   │   └── transport.py             # 异步非阻塞 WS 上报器（有界队列 + 断线重连）
│   └── tests/
├── server/                          # [Track B] 观测平台独立后端 (:8200)
│   ├── pyproject.toml
│   ├── observatory_server/
│   │   ├── main.py                  # FastAPI 入口 + 托管 web/dist 静态文件
│   │   ├── config.py                # 端口、存储路径、探活配置加载
│   │   ├── hub.py                   # 多会话注册表、订阅广播、背压控制
│   │   ├── store.py                 # JSONL 分片录制 + SQLite 会话索引 + 回放读取
│   │   ├── taxonomy.py              # 加载 taxonomy.yaml 并对外暴露 /api/v1/taxonomy
│   │   ├── health_poller.py         # 外部微服务异步健康检查
│   │   └── demo_generator.py        # 内置真实语音对话仿真回放流（无 GPU 也能演示）
│   └── tests/
└── web/                             # [Track C & D] 数据大屏前端 (React + TS + Vite)
    ├── package.json
    ├── tsconfig.json
    ├── vite.config.ts
    └── src/
        ├── types/protocol.ts        # 与 protocol v1 1:1 对应的 TS 类型定义
        ├── store/useObservatoryStore.ts # 状态管理（实时流、回放指针、过滤、选中态）
        ├── engine/
        │   ├── layoutEngine.ts      # DAG 自动布局引擎（支持 ParallelPipeline 分组）
        │   ├── particleEngine.ts    # Canvas 2D 60fps 双轨粒子/光带/冲击波动画引擎
        │   └── mockReplay.ts        # 纯前端离线 Demo 数据源（无后端也可预览 UI）
        ├── components/
        │   ├── HudHeader.tsx        # 顶部状态栏、会话切换、KPI、外部服务灯珠
        │   ├── PipelineStage.tsx    # 中央主舞台（Canvas 动画层 + SVG/DOM 节点卡片层）
        │   ├── ProcessorCard.tsx    # 自适应处理器节点（含动态 Widget 插槽）
        │   ├── TurnWaterfall.tsx    # 左下：单轮对话毫秒级泳道瀑布图
        │   ├── FrameInspector.tsx   # 右下：过滤器、实时帧流、JSON 详情与字幕对照
        │   └── ReplayBar.tsx        # 底部回放进度条（Live / Pause / 0.25x~2x Scrub）
        └── styles/tokens.css        # Dark Observatory 设计令牌
```

---

## 5. 关键约束与红线（所有 Agent 必须遵守）

1. **严禁修改 `vendor/pipecat`**：所有观测能力只通过公开的 `BaseObserver`、`Pipeline.processors`、`ParallelPipeline.processors` 和 `PipelineWorker(observers=[...])` 实现。
2. **严禁阻塞主语音管线**：`ObservatoryObserver` 的回调执行时间必须控制在 **< 0.1ms**（只做极轻量元数据摘取与 `queue.put_nowait()`）；队列满时立即丢弃并累计 `dropped_events` 计数，绝不 `await` 网络 IO。
3. **严禁传输裸 PCM 与敏感信息**：`AudioRawFrame.audio` 只计算字节长度、时长与 RMS/峰值能量，严禁把原始音频字节塞入 JSON；过滤并脱敏任何可能出现的 API Key / Authorization 字段。
4. **向后兼容演进**：所有消息携带版本号 `v: 1`，前端对未知 `frame_class`、未知 `widget.type`、未知 `event.type` 必须优雅降级展示而非崩溃。
