# 独立实时语音 Agent 大脑 — Cursor Agent 开发执行手册

> **使用方式**：将下方每个 Wave 的 Prompt 直接复制给 **Cursor Agent** 执行。  
> **建议执行顺序**：按 `Wave 0 -> Wave 1 (A/B/C 可并行) -> Wave 2 -> Wave 3` 顺序推进。  
> **红线约束**（每次 Prompt 已内嵌提醒）：
> - 严禁修改 `vendor/pipecat`。
> - 严禁下载大体积本地模型或重型依赖（仅允许新增纯 Python 轻量包如 `pypdf`、`pytest`、`pytest-asyncio`）。
> - 所有修改限定在 `services/llm-agent/` 内，保持 `bot/bot.py` 零改动即可直接兼容运行。

---

## 1. 开发波次与依赖关系

```mermaid
flowchart TD
    W0["Wave 0: 契约与配置底座 (单 Agent)\ncontracts.py + config.py + requirements.txt + 示例知识库"]

    W1A["Wave 1 - Track A (并行)\n独立上下文记忆模块\nmemory.py + test_memory.py"]
    W1B["Wave 1 - Track B (并行)\n轻量 MD/PDF 混合检索\nrag.py + test_rag.py"]
    W1C["Wave 1 - Track C (并行)\n工具注册表与演示工具\ntools.py + test_tools.py"]

    W2["Wave 2: 核心大脑组装\nupstream.py + messages.py + orchestrator.py + server.py"]
    W3["Wave 3: 独立验收与语音回归\ntest_e2e_agent.py + 兼容 bot/verify.py 检查"]

    W0 --> W1A
    W0 --> W1B
    W0 --> W1C
    W1A --> W2
    W1B --> W2
    W1C --> W2
    W2 --> W3
```

---

## 2. Wave 0 — 契约冻结与配置扩展（串行前置）

### 归属文件
- `services/llm-agent/llm_agent/contracts.py`（新建）
- `services/llm-agent/llm_agent/config.py`（修改）
- `services/llm-agent/requirements.txt`（修改）
- `services/llm-agent/.env.example`（修改）
- `services/llm-agent/.gitignore`（修改，忽略 `data/`）
- `services/llm-agent/knowledge/demo_faq.md`（新建，用于测试 RAG 的示例文档）

### 可直接复制给 Cursor Agent 的 Prompt
```text
请仔细阅读 @docs/agent/00-ARCHITECTURE-AND-DESIGN.md 和 @services/llm-agent/llm_agent/config.py。

请完成 Wave 0（契约与配置底座），只修改或创建以下文件，不要提前改动 upstream.py 和 server.py：
1. 新建 `services/llm-agent/llm_agent/contracts.py`，严格按照设计文档第 3 节定义所有数据类（ToolCall、ToolResult、RetrievedChunk、LLMResponse、TurnMetrics）与 Protocol 接口（MemoryStore、Retriever、SlowTaskExecutor）。
2. 更新 `services/llm-agent/llm_agent/config.py`：
   - 保留所有既有 Settings 字段与 dashscope/local 加载逻辑，不能破坏现有启动行为。
   - 新增可配置的记忆、RAG、工具参数（均带默认值，对应设计文档第 6 节），并新增 `TEXT_SYSTEM_PROMPT` 与 `VOICE_SYSTEM_PROMPT`（保留原 SYSTEM_PROMPT 作为语音模式默认提示词）。
3. 更新 `services/llm-agent/requirements.txt`：仅新增轻量依赖 `pypdf`（不要安装 torch/langchain/sentence-transformers 等重包）。
4. 更新 `services/llm-agent/.env.example` 和 `services/llm-agent/.gitignore`（忽略 `data/`）。
5. 创建示例知识库文档 `services/llm-agent/knowledge/demo_faq.md`，写入 3~4 条清晰的中文问答（如产品开放时间、联系方式、退换货规则、支持语言等），方便后续 RAG 验收。

完成后用 `services/llm-agent/.venv/bin/python`（或当前环境的 python）做一次 import 语法检查确认无报错。
```

---

## 3. Wave 1 — 三大插件模块（可并行开发，文件零冲突）

### Track A：独立上下文记忆模块（`memory.py`）
- **归属文件**：
  - `services/llm-agent/llm_agent/memory.py`
  - `services/llm-agent/tests/test_memory.py`

#### Cursor Agent Prompt（Track A）
```text
请阅读 @docs/agent/00-ARCHITECTURE-AND-DESIGN.md 第 4.1 节和 @services/llm-agent/llm_agent/contracts.py。

请实现独立上下文记忆模块：
1. 新建 `services/llm-agent/llm_agent/memory.py`，实现满足 `MemoryStore` 协议的 `SQLiteMemoryStore`（使用 Python 标准库 sqlite3，通过 `asyncio.to_thread` 避免阻塞事件循环，自动创建父目录和表）。
2. 支持：
   - `get_history(session_id, max_turns=None)`：按时间正序返回最近 N 轮（且受 `max_chars` 字符预算限制）。
   - `append_turn(session_id, user_text, assistant_text)`：追加一轮完整对话。
   - `truncate_last_assistant(session_id, played_text)`：语音打断同步；若最新记录是 assistant，played_text 非空则覆盖其内容，为空则删除该条记录。
   - `clear(session_id)`：删除指定会话全部记录。
3. 新建 `services/llm-agent/tests/test_memory.py`，使用 `:memory:` 覆盖：多轮读写、窗口裁剪、字符数裁剪、打断截断（非空覆盖与空文本删除）、清空会话。

完成后运行单元测试确认全部通过。
```

---

### Track B：轻量 MD/PDF 混合检索（`rag.py`）
- **归属文件**：
  - `services/llm-agent/llm_agent/rag.py`
  - `services/llm-agent/tests/test_rag.py`

#### Cursor Agent Prompt（Track B）
```text
请阅读 @docs/agent/00-ARCHITECTURE-AND-DESIGN.md 第 4.2 节和 @services/llm-agent/llm_agent/contracts.py。

请实现轻量混合知识库检索模块：
1. 新建 `services/llm-agent/llm_agent/rag.py`，实现满足 `Retriever` 协议的 `HybridRetriever`。
2. 功能要求：
   - 扫描目录内 `.md`、`.txt`、`.pdf`（PDF 用 `pypdf.PdfReader` 解析；若某文件解析失败仅记 warning 不影响其他文件）。
   - 按段落/标题切块（chunk_size=400, overlap=60），记录 `source`（文件名）与 `chunk_id`。
   - 内置纯 Python 中英文分词（中文单字+2-gram，英文小写单词）与 BM25 打分，保证离线/无 Embedding Key 时开箱即用且检索 < 20ms。
   - 可选 Embedding 增强：若配置了 `embedding_model` 与 `api_key`/`base_url`，调用 OpenAI 兼容 `/embeddings` 接口并按文件 SHA-256 将向量缓存在 `cache_file` JSON 中；查询时与 BM25 融合打分。若 Embedding 调用失败或超时，自动降级为纯 BM25。
   - `search(query, top_k=3, timeout_s=0.35)` 必须用 `asyncio.wait_for` 做硬超时保护，超时或低于 `min_score` 时返回空列表 `[]`。
   - 提供 `reload()` 异步方法重新加载目录并返回总 chunk 数。
3. 新建 `services/llm-agent/tests/test_rag.py`，使用临时目录测试：Markdown 切块与精准召回、未命中低分过滤、硬超时降级返回空列表、`reload()` 热更新。

完成后运行单元测试确认全部通过。
```

---

### Track C：工具注册表与演示工具（`tools.py`）
- **归属文件**：
  - `services/llm-agent/llm_agent/tools.py`
  - `services/llm-agent/tests/test_tools.py`

#### Cursor Agent Prompt（Track C）
```text
请阅读 @docs/agent/00-ARCHITECTURE-AND-DESIGN.md 第 4.3 节和 @services/llm-agent/llm_agent/contracts.py。

请实现工具注册表与内置演示工具：
1. 新建 `services/llm-agent/llm_agent/tools.py`：
   - 定义 `ToolSpec` 数据类（含 name、description、parameters、handler、filler）。
   - 实现 `ToolRegistry` 类：
     - `@registry.register(name, description, parameters, filler=None)` 装饰器。
     - `list_openai_schemas() -> list[dict]`：返回标准 OpenAI `[{"type": "function", "function": {...}}]`。
     - `get_filler(name) -> str | None`：获取工具对应的口语垫话。
     - `execute(tool_call: ToolCall, timeout_s: float = 5.0) -> ToolResult`：解析 JSON 参数、用 `asyncio.wait_for` 执行、记录 `latency_ms`；捕获参数错误和运行异常返回 `ToolResult(ok=False, ...)`，但**严禁吞掉 `asyncio.CancelledError`**。
2. 实现 `build_default_registry() -> ToolRegistry`，内置两个演示工具：
   - `get_current_time(timezone: str = "Asia/Shanghai")`：即时返回当前日期、星期与时间（无网络依赖）。
   - `get_weather(city: str)`：使用 `httpx.AsyncClient(timeout=2.5)` 查询公开天气接口（如 `https://wttr.in/{city}?format=j1`）；若网络不可达或超时，优雅降级返回模拟天气并清晰说明为本地演示数据，确保离线环境演示稳定。
3. 新建 `services/llm-agent/tests/test_tools.py`，覆盖：Schema 生成、正常调用、非法 JSON 参数容错、超时保护、`asyncio.CancelledError` 正确透传。

完成后运行单元测试确认全部通过。
```

---

## 4. Wave 2 — 大脑总装（上游升级 + 调度器 + HTTP API）

### 归属文件
- `services/llm-agent/llm_agent/messages.py`（修改）
- `services/llm-agent/llm_agent/upstream.py`（修改）
- `services/llm-agent/llm_agent/orchestrator.py`（新建）
- `services/llm-agent/llm_agent/server.py`（修改）
- `services/llm-agent/llm_agent/graph.py`（保留极简兼容说明或移除未使用引用）

### 可直接复制给 Cursor Agent 的 Prompt
```text
请仔细阅读 @docs/agent/00-ARCHITECTURE-AND-DESIGN.md 第 4.4、4.5、5 节，以及现有的 `messages.py`、`upstream.py`、`server.py`、`filter.py`。

请完成 Wave 2（核心大脑总装），要求如下：
1. 升级 `llm_agent/messages.py`：
   - `prepare_messages` 支持 `output_mode: OutputMode = "voice"` 和可选 `rag_context: str | None = None`。
   - 保留 `tool` role、`tool_call_id`、`name`，并且正确透传 assistant 消息中的 `tool_calls` 字段（不要把带 tool_calls 的 assistant 消息破坏掉）。
   - `voice` 模式使用口语+禁思考系统提示词；`text` 模式使用允许结构化文本的系统提示词。
   - 若有 `rag_context`，合并进系统提示词（在 `single_system=True` 时仍严格保证只有一个 index 0 的 system 消息）。
2. 升级 `llm_agent/upstream.py`：
   - 保留所有 `enable_thinking: false` 自适应回退和 `ThinkFilter` 逻辑。
   - `generate(...)` 新增可选参数 `tools: list[dict] | None = None`、`output_mode: OutputMode = "voice"`、`emit_lifecycle: bool = False`，返回值改为 `LLMResponse(content, tool_calls, finish_reason)`。
   - 在 `_stream` 中正确按 `index` 增量拼装 `delta.tool_calls`（id、name、arguments）；仅对可见 `delta.content` 经过 `ThinkFilter` 推入 `bus`。
   - 注意：`READY` 和结束哨兵 `None` 改为由 `orchestrator.py` 统一管理发送（避免多轮工具调用时提前关闭 SSE 流）。
   - 若上游不支持 `tools` 参数返回 400（提示 unknown/unsupported），记 warning 并自动降级为不传 `tools` 重试一次。
3. 新建 `llm_agent/orchestrator.py`：
   - 实现 `AgentOrchestrator(upstream, memory, retriever, tools, settings)`，提供 `run_turn(...)` 方法。
   - 完整实现设计文档第 4.5 节流程：
     - 有 `session_id` 时读写 `MemoryStore`，无 `session_id` 时走无状态兼容模式。
     - 前置极速 RAG（350ms 硬超时）。
     - 最多 `MAX_TOOL_ROUNDS` 轮工具循环；在流式 + `voice` 模式触发工具且尚未输出文本时，立刻向 `bus` 推送工具的 `filler` 垫话，然后 `asyncio.gather` 并发执行工具，再继续在同一个 SSE 流里输出最终回答。
     - 捕获 `asyncio.CancelledError` 时取消所有在途工具协程，不写入残缺助手回复到记忆。
     - 每轮结束打印结构化 `TurnMetrics` INFO 日志（rag_ms、ttft_ms、tool_ms、total_ms、rag_hits、tools_used、cancelled）。
4. 升级 `llm_agent/server.py`：
   - `Runtime` 初始化 `SQLiteMemoryStore`、`HybridRetriever`（启动时执行 `reload()`）、`ToolRegistry` 和 `AgentOrchestrator`；保留原有的启动自检（用 `"只回答一个字：好"` 验证 thinking 禁用，自检时可关闭 RAG 和 Tools 以免干扰）。
   - `POST /v1/chat/completions` 保持 100% 向后兼容，同时支持从 Header（`X-Session-Id`、`X-Output-Mode`）或 Body（`session_id`、`output_mode`）读取参数。
   - 新增设计文档第 5.2 节的 5 个管理端点：`GET /v1/sessions/{id}`、`POST /v1/sessions/{id}/truncate`、`DELETE /v1/sessions/{id}`、`POST /v1/rag/reload`、`GET /v1/tools`。
   - 在 SSE 流式生成器的 `finally` 中确保客户端断连时取消后台 `orchestrator` 任务。

完成后确认所有单元测试仍通过，且 `server.py` 可正常 import。
```

---

## 5. Wave 3 — 独立端到端验收与语音兼容性检查

### 归属文件
- `services/llm-agent/tests/test_e2e_agent.py`（新建）

### 可直接复制给 Cursor Agent 的 Prompt
```text
请为升级后的独立 Agent 大脑编写端到端测试 `services/llm-agent/tests/test_e2e_agent.py`（使用 FastAPI TestClient / httpx ASGITransport + Mock Upstream，确保离线无密钥也能稳定运行），覆盖以下全部验收场景：
1. 【向后兼容】不传 `session_id` 调用 `POST /v1/chat/completions`（流式与非流式），响应格式严格符合 OpenAI 协议，且不含 `<think>`、`</think>`、`reasoning_content`。
2. 【独立多轮记忆】传 `X-Session-Id: s1` 连续发 2 轮，验证第 2 轮发给上游的消息自动包含第 1 轮历史，且 `GET /v1/sessions/s1` 可查到记录。
3. 【语音打断截断】调用 `POST /v1/sessions/s1/truncate` 传入 `{"played_text": "前十个字"}`，验证后续对话中上一条助手历史已被精准替换。
4. 【前置极速 RAG】提问命中 `demo_faq.md` 中的内容，验证上游收到的 prompt 已注入对应知识片段，且 `POST /v1/rag/reload` 返回 chunk 数量 > 0。
5. 【工具调用 + 同流垫话】Mock 上游第 1 次返回 `get_weather` tool_call、第 2 次返回最终口语回答；验证流式 SSE 中：
   - 先收到工具对应的 `filler` 垫话；
   - 同一个 SSE 流中随后收到最终天气回答；
   - 整个流只发送一次 `data: [DONE]`。
6. 【工具列表】`GET /v1/tools` 正确返回已注册的工具列表。

运行 `pytest services/llm-agent/tests/`，确保所有测试 100% 通过。
```

---

## 6. 最终人工联调验收清单（真实环境）

全部测试通过后，按以下步骤在真实环境中验证（无需修改 `bot/bot.py`）：

1. **启动 Agent**：
   ```bash
   cd services/llm-agent
   .venv/bin/python run.py
   ```
2. **检查健康状态与工具列表**：
   - `GET http://127.0.0.1:8103/health` → `200 {"status": "ok"}`
   - `GET http://127.0.0.1:8103/v1/tools` → 看到 `get_current_time`、`get_weather`
3. **独立文字对话测试（不启动 Pipecat）**：
   - 带 `X-Session-Id: test-1` 问一句关于 `knowledge/demo_faq.md` 的问题 → 观察日志中 `rag_hits > 0` 且 `rag_ms < 100ms`。
   - 带 `X-Session-Id: test-1` 问“北京今天天气怎么样” → 观察 SSE 流先吐出垫话，再吐出真实天气。
   - 再问“那刚才我问的是哪个城市？” → 验证大脑独立记忆生效。
4. **Pipecat 语音回归测试**：
   - 运行现有 `bot/verify.py`（不改一行 `bot/` 代码），确认语音全链路正常通过且无 `<think>` 泄漏。
