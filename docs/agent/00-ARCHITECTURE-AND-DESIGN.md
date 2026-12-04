# 独立实时语音 Agent 大脑 — 详细架构与接口设计规范

> **适用范围**：`services/llm-agent`（端口 `127.0.0.1:8103`）  
> **设计定位**：面向“实时全双工语音 + 通用文本多端复用”的**微内核、插件化独立 Agent 服务（Headless Brain）**。  
> **核心原则**：
> 1. **大脑独立**：上下文记忆（Memory）、知识库检索（RAG）、工具调用（Tools）、调度编排（Orchestrator）全部由 Agent 服务自身维护，脱离 Pipecat 亦可独立运行与测试。
> 2. **实时优先**：所有扩展能力必须服从语音首字延迟（TTFT < 1.5s）与全双工打断（Barge-in）约束，支持超时降级、同流垫话（Filler）与即时任务取消（Cancellation）。
> 3. **向后兼容**：严格保持与现有 `bot/bot.py`、`bot/verify.py` 及 `docs/interface-contract.md` 的接口兼容，不修改 `vendor/pipecat`。
> 4. **轻量化约束**：宿主机根分区磁盘紧张（可用空间 < 20G），禁止下载本地大模型或重型 ML 依赖（如 PyTorch/Sentence-Transformers/Chroma 全家桶）。

---

## 1. 总体架构（微内核 + 插件化）

```mermaid
flowchart LR
    subgraph Clients["多端接入（解耦）"]
        PC["Pipecat Voice Bot (:8104)\n耳+嘴：WebRTC/VAD/STT/TTS/打断"]
        TXT["独立文本客户端 / CLI / 测试脚本"]
    end

    subgraph Brain["Agent Service (:8103) — 独立大脑"]
        API["FastAPI 接口层 (server.py)\n/v1/chat/completions + /v1/sessions/* + /v1/rag/*"]
        ORCH["微内核调度器 (orchestrator.py)\n并发编排 / 超时降级 / 同流垫话 / 取消保护 / 埋点"]
        MEM["MemoryStore (memory.py)\nSession 记忆 / 窗口裁剪 / 打断截断"]
        RAG["Retriever (rag.py)\nMD & PDF 极速检索 (350ms硬超时)"]
        TOOL["ToolRegistry (tools.py)\n@tool 注册表 / 并发执行 / MCP 预留"]
        UP["Upstream Client (upstream.py)\n双后端 / 禁思考回退 / 流式 tool_calls 解析"]
        FLT["ThinkFilter (filter.py)\n跨分片 <think> 过滤"]
    end

    subgraph LLM["上游模型后端"]
        DS["DashScope (qwen-flash 等)"]
        LOC["局域网本地模型 (192.168.0.131:8088)"]
    end

    PC -->|"OpenAI SSE + 可选 Session/Truncate"| API
    TXT -->|"HTTP SSE / Session API"| API
    API --> ORCH
    ORCH <--> MEM
    ORCH <--> RAG
    ORCH <--> TOOL
    ORCH --> UP
    UP --> FLT
    UP --> DS
    UP --> LOC
```

### 1.1 为什么用“纯 Python `asyncio` 微内核”替代 LangGraph 主链路？
1. **并发与取消控制**：实时语音需要 `RAG 350ms 硬超时`、`工具触发瞬间吐出垫话`、`客户端断连瞬间 cancel 工具协程`。原生 `asyncio` 精确到毫秒，避免 LangGraph 状态图抽象层带来的流式桥接复杂性。
2. **打断截断可控**：自定义 `MemoryStore` 可直接对最后一条助手消息执行 `truncate(played_text)`，避免与框架 Checkpointer 快照冲突。
3. **平滑演进**：内核只依赖抽象接口（`Protocol`），未来可无痛替换底层存储（Redis / Qdrant / MCP Server），或将复杂多步慢任务（>5s）封装为独立的 `SlowTaskExecutor`（慢脑内部可局部挂载 LangGraph）。

---

## 2. 目标目录结构

在 `services/llm-agent/` 内按以下结构演进（保留 `run.py`、`.env`、`config.py`、`filter.py`、`messages.py` 的核心能力）：

```text
services/llm-agent/
├── run.py                      # 入口不变：加载 .env，写 pid，启动 uvicorn 127.0.0.1:8103
├── requirements.txt            # 轻量依赖（新增 pypdf，无需重型向量库）
├── .env.example                # 补充 RAG / Memory / Tool 可选配置项
├── knowledge/                  # 默认知识库目录（放 .md / .txt / .pdf 文件，含 1 个示例 md）
├── data/                       # 运行时持久化目录（.gitignore 忽略）：memory.db、rag_cache.json
├── tests/                      # 独立单元与端到端测试（不依赖 ASR/TTS/Pipecat）
│   ├── test_memory.py
│   ├── test_rag.py
│   ├── test_tools.py
│   └── test_e2e_agent.py
└── llm_agent/
    ├── __init__.py
    ├── config.py               # 扩展配置：RAG、Memory、Tool、Embedding 参数
    ├── contracts.py            # [新增] 核心数据模型与 Protocol 抽象接口
    ├── memory.py               # [新增] Session 记忆管理（SQLite + 内存实现 + truncate）
    ├── rag.py                  # [新增] 轻量混合检索（MD/PDF 切块 + Embedding/BM25 混合 + 超时保护）
    ├── tools.py                # [新增] ToolRegistry + 内置演示工具（天气、时间、查知识库）
    ├── orchestrator.py         # [新增] 微内核调度器（替代 graph.py 核心职责）
    ├── upstream.py             # [升级] 支持 tools 参数与流式 tool_calls 增量拼接
    ├── messages.py             # [升级] 支持 tool role / tool_calls / voice vs text 提示词
    ├── filter.py               # 保留：跨 SSE 分片 <think> 过滤器
    ├── server.py               # [升级] 接入 Orchestrator，新增 Session/RAG/Tools 管理接口
    └── graph.py                # [保留兼容壳或移除] 若保留，仅做转发以防外部引用报错
```

---

## 3. 核心数据模型与抽象接口（`contracts.py`）

所有模块均面向 `contracts.py` 中的 `Protocol` 编程，确保未来可无痛替换底层实现：

```python
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

OutputMode = Literal["voice", "text"]

@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # 原始 JSON 字符串

@dataclass
class ToolResult:
    tool_call_id: str
    name: str
    content: str
    ok: bool = True
    latency_ms: float = 0.0

@dataclass
class RetrievedChunk:
    chunk_id: str
    source: str          # 文件名，如 "company_faq.md"
    content: str
    score: float

@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"

@dataclass
class TurnMetrics:
    session_id: str | None
    output_mode: OutputMode
    rag_ms: float = 0.0
    rag_hits: int = 0
    ttft_ms: float = 0.0          # 首字吐出耗时
    tool_ms: float = 0.0
    tools_used: list[str] = field(default_factory=list)
    total_ms: float = 0.0
    cancelled: bool = False
    error: str | None = None

class MemoryStore(Protocol):
    async def get_history(self, session_id: str, max_turns: int | None = None) -> list[dict[str, Any]]: ...
    async def append_turn(self, session_id: str, user_text: str, assistant_text: str) -> None: ...
    async def truncate_last_assistant(self, session_id: str, played_text: str) -> bool: ...
    async def clear(self, session_id: str) -> None: ...

class Retriever(Protocol):
    async def search(self, query: str, *, top_k: int = 3, timeout_s: float = 0.35) -> list[RetrievedChunk]: ...
    async def reload(self) -> int: ...

class SlowTaskExecutor(Protocol):
    """二期快慢脑预留接口：用于 >5s 异步后台长任务。"""
    async def submit(self, session_id: str, turn_id: str, task_name: str, payload: dict[str, Any]) -> str: ...
    async def cancel_session_tasks(self, session_id: str) -> int: ...
```

---

## 4. 各核心模块详细设计

### 4.1 上下文管理（`memory.py`）
* **实现类**：`SQLiteMemoryStore`（使用 Python 标准库 `sqlite3`，零第三方依赖，默认库路径 `services/llm-agent/data/memory.db`，测试时支持 `:memory:`）。
* **表结构**：
  ```sql
  CREATE TABLE IF NOT EXISTS session_messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL,
      role TEXT NOT NULL,        -- 'user' | 'assistant'
      content TEXT NOT NULL,
      created_at REAL NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_session_id ON session_messages(session_id, id);
  ```
* **裁剪策略（保实时性）**：
  * 读取历史时默认取最近 `AGENT_MAX_HISTORY_TURNS`（默认 `10` 轮，即最多 20 条消息），且总字符数超过 `AGENT_MAX_HISTORY_CHARS`（默认 `6000` 字）时从最旧轮次开始截断。
* **语音打断同步（`truncate_last_assistant`）**：
  * 找到该 `session_id` 最新的一条记录；若其 `role == "assistant"`：
    * 若 `played_text.strip()` 非空，将该条 `content` 更新为 `played_text.strip()`；
    * 若 `played_text.strip()` 为空（用户还没听到任何字就打断了），删除该条 `assistant` 记录。
  * 返回 `True` 表示已截断，`False` 表示无对应助手消息。

### 4.2 轻量知识库检索（`rag.py`）
针对“少量 Markdown / PDF + 极速低延迟 + 离线可用”的需求，设计 **HybridRetriever**：

1. **文档加载与切块**：
   * 扫描 `RAG_KNOWLEDGE_DIR`（默认 `services/llm-agent/knowledge`）下的 `.md`、`.txt`、`.pdf`。
   * PDF 使用纯 Python 轻量库 `pypdf` 提取文本（单包 < 500KB）。
   * 切块策略：优先按双换行/Markdown 标题切分，超长段落按 `chunk_size=400`、`overlap=60` 滑窗切分，保留来源文件名 `source`。
2. **双模检索（零外部服务依赖，支持离线降级）**：
   * **词法检索（BM25，始终可用）**：使用轻量的中英文分词（中文按字 + 2-gram，英文按正则单词）计算 BM25 分数，内存检索耗时通常 `< 5ms`。
   * **向量检索（可选加速，API 模式）**：若配置了 `RAG_EMBEDDING_MODEL`（如 DashScope 的 `text-embedding-v3`）且有 API Key，在启动或 `reload()` 时调用 `/embeddings` 接口，将向量按文件内容 SHA-256 缓存在 `data/rag_cache.json` 中（文件未变不重复计费/请求）。查询时用余弦相似度与 BM25 分数做融合（如归一化加权 `0.7 * vec + 0.3 * bm25`）。
   * **离线/本地模式回退**：若未配置 Embedding 或 Embedding API 不可用，自动无缝退化为纯 BM25 检索，不报错、不阻塞启动。
3. **硬超时保护**：
   * `search()` 内部使用 `asyncio.wait_for(..., timeout=timeout_s)`（默认 `0.35s`）。超时或最高分低于阈值（`RAG_MIN_SCORE`）时直接返回空列表 `[]`，绝不拖慢主对话。
4. **Prompt 注入格式**：
   * 命中片段时，将精简后的参考资料作为辅助指令拼入上下文，并约束模型：“仅在参考资料与用户问题直接相关时使用，口语化自然转述，不要念出文件名或编号”。

### 4.3 工具注册表与执行器（`tools.py`）
* **对齐 OpenAI Function Calling + 预留 MCP 扩展点**：
  * 提供 `ToolRegistry` 类与 `@registry.register(...)` 装饰器：
    ```python
    @registry.register(
        name="get_weather",
        description="查询指定城市的当前天气、温度和风力情况",
        parameters={
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名称，例如 北京、上海、深圳"}
            },
            "required": ["city"],
        },
        filler="好的，我帮您查一下天气，稍等。",
    )
    async def get_weather(city: str) -> str: ...
    ```
  * 每个工具可配置专属的 `filler`（语音模式触发该工具时立刻播报的口语垫话）。
* **第一批内置演示工具**：
  1. `get_current_time`：返回当前日期、星期、时间（本地计算，< 1ms，无 `filler` 或无需等待）。
  2. `get_weather`：异步请求免费无需 Key 的公开天气接口（如 `wttr.in` 或 `open-meteo`，设置 `2.5s` 超时）；若处于无外网/沙箱环境或请求失败，优雅降级返回模拟演示天气并标注为演示数据（或返回明确提示，不抛未捕获异常）。
* **安全与取消保护**：
  * 单个工具执行强制包裹 `asyncio.wait_for(..., timeout=TOOL_TIMEOUT_S)`（默认 `5.0s`）。
  * 捕获参数 JSON 解析错误与运行时异常，封装为 `ToolResult(ok=False, content="工具调用失败：...")` 交还模型由模型口语化解释，不让整个对话崩溃。
  * **严禁吞掉 `asyncio.CancelledError`**：收到取消信号时立即向上抛出，确保用户打断时立刻终止工具请求。

### 4.4 上游模型客户端升级（`upstream.py`）
在完全保留现有 `enable_thinking: false` 自适应回退、`ThinkFilter` 和双后端能力的基础上，新增 **Function Calling（Tools）支持**：

1. `_kwargs(...)` 新增可选参数 `tools: list[dict] | None = None`。当 `tools` 非空时传入 `tools=tools, tool_choice="auto"`。
2. **流式 `tool_calls` 增量组装**：
   * 在 `_stream()` 中，除了解析 `delta.content` 经 `ThinkFilter` 推送到 `bus` 外，同时监听 `delta.tool_calls`：
     * 按 `tc["index"]` 聚合 `id`、`function.name`、`function.arguments` 片段。
   * 重要细节：**如果上游模型在 `local` 模式下不支持 `tools` 并返回 400**，需在日志告警并自动降级为不带 `tools` 重试一次，保证纯对话永不中断。
3. `_complete()` 和 `_stream()` 统一返回 `LLMResponse(content=..., tool_calls=..., finish_reason=...)`。

### 4.5 微内核大脑调度器（`orchestrator.py`）
替代 `graph.py` 成为核心入口，负责单轮对话的完整生命周期：

```text
run_turn(session_id, incoming_messages, output_mode, bus)
  │
  ├─ 1. 提取 user_query & 组装基础历史
  │     - 若传了 session_id：从 MemoryStore 读历史 + 取 incoming_messages 最后一条 user 消息
  │     - 若未传 session_id：直接沿用 incoming_messages（100% 兼容现有无状态 bot.py）
  │
  ├─ 2. 前置极速 RAG（仅当 RAG 启用且知识库非空）
  │     - chunks = await retriever.search(user_query, top_k=3, timeout_s=0.35)
  │     - 命中则注入参考资料上下文
  │
  ├─ 3. 主循环（最多 MAX_TOOL_ROUNDS = 2 轮工具调用）
  │     - 调用 upstream.generate(messages, bus=bus, tools=tool_schemas)
  │     - 若无 tool_calls：退出循环，进入第 4 步
  │     - 若有 tool_calls：
  │         a) 【同流垫话】若是流式请求、output_mode=="voice" 且本轮尚未输出过任何可见文本：
  │            立刻向 bus 推送工具对应的 filler 文案（如 "好的，我帮您查一下天气，稍等。"）
  │         b) 并发执行所有 tool_calls：await asyncio.gather(...)
  │         c) 将 assistant(tool_calls) 与各 tool(content) 追加到本轮临时消息列表
  │         d) 继续下一轮 LLM 调用，流式吐出最终口语化回答（仍在同一个 SSE 流中！）
  │
  ├─ 4. 持久化记忆 & 输出结构化耗时指标
  │     - 若有 session_id 且最终文本非空：memory.append_turn(session_id, user_query, final_text)
  │     - 记录 INFO 日志：TurnMetrics（rag_ms / ttft_ms / tool_ms / total_ms / tools_used）
  │     - 向 bus 推送 None 结束流
  │
  └─ 异常处理（asyncio.CancelledError）：
        - 标记 cancelled=True，取消子任务，不写入未完成的回复到 MemoryStore
```

> **关键细节（`bus` 生命周期控制）**：  
> 改造后，由 `orchestrator.py` 统一负责发送 `READY` 和最终的结束哨兵 `None`（而不是 `upstream._stream()` 每次调用完就发 `None`）。这样当发生「垫话 → 工具执行 → 二次 LLM 生成」时，**多个阶段的文本片段可以无缝拼接在同一个 SSE 流里**，客户端和 TTS 零感知！

---

## 5. HTTP API 契约（`server.py`）

### 5.1 保持 100% 兼容的既有接口
| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /health` | 返回 `200 {"status": "ok"}` 或 `503 {"status": "error", "detail": "..."}`（保持启动自检逻辑不变） |
| `GET /v1/models` | 仍只公布 `id: "agent"` |
| `POST /v1/chat/completions` | **兼容现有 OpenAI 客户端**。新增可选字段/Header：<br>- `X-Session-Id`（Header）或请求体 `session_id`：启用 Agent 独立记忆；不传则按无状态模式运行<br>- `X-Output-Mode`（Header）或请求体 `output_mode`：`"voice"`（默认，强口语+去思考+同流垫话）或 `"text"`（允许 Markdown，适合网页/CLI 文本调试） |

### 5.2 新增独立大脑管理接口
| 方法与路径 | 请求 / 响应 | 用途 |
| :--- | :--- | :--- |
| `GET /v1/sessions/{session_id}` | `200 {"session_id": "...", "messages": [...]}` | 查看大脑当前记忆内容 |
| `POST /v1/sessions/{session_id}/truncate` | 请求：`{"played_text": "用户实际听到的前20字"}`<br>响应：`200 {"truncated": true}` | **语音打断（Barge-in）同步接口**，独立文本端无需调用 |
| `DELETE /v1/sessions/{session_id}` | `200 {"deleted": true}` | 清空某会话记忆 |
| `POST /v1/rag/reload` | `200 {"status": "ok", "chunks": 42}` | 热重载 `knowledge/` 下的 MD/PDF，无需重启服务 |
| `GET /v1/tools` | `200 {"tools": [...]}` | 查看当前已注册的工具列表与 JSON Schema |

---

## 6. 新增环境变量配置（`services/llm-agent/.env.example`）

所有新增变量均有合理默认值，**不配置也能直接启动**：

```bash
# === 既有配置（不变）===
LLM_BACKEND=dashscope
DASHSCOPE_API_KEY=replace-with-dashscope-key
LOCAL_LLM_API_KEY=
LLM_MODEL=qwen-flash

# === 新增：上下文记忆 ===
AGENT_MEMORY_DB=data/memory.db
AGENT_MAX_HISTORY_TURNS=10
AGENT_MAX_HISTORY_CHARS=6000

# === 新增：轻量 RAG ===
RAG_ENABLED=true
RAG_KNOWLEDGE_DIR=knowledge
RAG_CACHE_FILE=data/rag_cache.json
RAG_TOP_K=3
RAG_TIMEOUT_MS=350
RAG_MIN_SCORE=0.15
# 可选：留空则自动使用纯本地 BM25（零成本、离线可用）；填 text-embedding-v3 则启用混合检索
RAG_EMBEDDING_MODEL=

# === 新增：工具调用 ===
TOOLS_ENABLED=true
TOOL_TIMEOUT_S=5.0
MAX_TOOL_ROUNDS=2
```

---

## 7. 二期演进预留（不在本期实现，但架构已铺平）

1. **接入 MCP 工具**：在 `tools.py` 中新增 `MCPToolAdapter`，连接外部 MCP Server 并把其工具动态注册进 `ToolRegistry`，`orchestrator.py` 零改动。
2. **升级专业向量库**：在 `rag.py` 中新增 `QdrantRetriever` 实现 `Retriever` 协议，替换 `HybridRetriever`，`orchestrator.py` 零改动。
3. **升级真·快慢脑异步推送**：当出现 >5s 长任务时，在 `server.py` 增加 `WS /v1/sessions/{session_id}/ws`，实现 `SlowTaskExecutor` 后台跑完后主动向事件流推送 `async_result`；Pipecat 侧只需新增一个薄 WebSocket 适配层即可。
