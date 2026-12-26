ui: false

# 需求 68：LangGraph 全链路边界隔离式异步化与高并发 SSE 吞吐改造

- Issue：[Agile-Spark/nexa-agent#68](https://github.com/Agile-Spark/nexa-agent/issues/68)
- 基准分支：`main`（已合入 #66）
- 需求分级：`high`（涉及 `approval_required_paths` 中的 `backend/src/rag_agent/infrastructure/db/connect.py`）
- 界面标记说明：`ui: false`（保持现有 SSE 事件格式与公开 API 契约不变；准入限流触发 HTTP `429` 时前端沿用现有错误处理，`frontend/` 零改动）。

## 背景与目标

当前系统已完成 LangGraph 主图与 Adaptive / Agentic 隔离子图重构，并已合入 #66（统一动作边界 `execute_action` 异常降级熔断与 `LeaseKeeper` + 三路径 CAS 僵尸会话恢复）。但问答主链路仍采用同步 `graph.stream` + 同步节点函数 + 同步 `PostgresSaver`（连接池 `max_size=10`）+ 无池 `psycopg.connect` 短连接处理 SSE 流式问答：

1. **同步阻塞与线程池耗尽**：多用户并发 SSE 问答时，长耗时 LLM/Rerank 网络等待与检索调用持续占满 FastAPI/AnyIO 默认同步工作线程池（默认 40 线程），导致请求排队雪崩、管理接口受阻，且客户端断连后无法即时取消阻塞中的模型调用。
2. **异步化炸环与生命周期竞态**：`model_gateway/reranker.py` 的同步 `rerank()` 内部调用 `asyncio.run()`，在运行中的事件循环内调用会直接冲突；`api/admin/deps.py` 懒加载 checkpointer 缺少并发保护；`AsyncPostgresSaver` 不可在事件循环中同步调用 `get_tuple` / `delete_thread`。
3. **高并发短连接风暴与本地模型并发竞态**：解除 40 线程瓶颈后，`ChatSessionService` 与 `TraceStore` 每次操作新建无池 `psycopg.connect` 短连接易引发 PostgreSQL 连接风暴；`BgeM3Embedder` 在 Agent 与管理端 `/search` 间共享，懒加载与 MPS→CPU 回退缺少并发串行保护。

**目标**：基于已合入的 #66，以 **3 个可独立合入、各自测试全绿的 PR** 落地「边界隔离式分层异步化」：
- 将 SSE 路由、LangGraph 主/子图节点、`@traced`、LiteLLM Chat/Rerank/语义裁判、`AsyncPostgresSaver` 及其历史读/删路径全量迁为原生异步单轨；
- 将同步重资产（`SearchService`、`Bm25Corpus`、`DocumentStore`）显式隔离到异步端口 + 专用有界线程池，并在 `BgeM3Embedder` 内部实现串行化同时保护 Agent 与 `/search`；
- 治理业务短连接池化（有界同步 `psycopg_pool.ConnectionPool` 注入 `ChatSessionService` / `TraceStore`），补充跨请求 `asyncio.Semaphore` 准入限流（`429`）与客户端断连 `asyncio.shield` 释放协同；
- 将评测 worker、离线核验脚本与全量测试统一迁移至异步单轨（引入 `pytest-asyncio`），不保留同步桥接门面。

## 范围 / 不做什么

### 范围

允许改动的路径（按模块归类）：
- **配置与环境示例**：
  - `backend/src/rag_agent/config/settings.py`、`backend/.env.example`：新增业务连接池、Checkpoint 连接池、活跃图并发上限与专用检索线程池上限配置项及参数校验。
  - `backend/pyproject.toml`：在 `[dependency-groups] dev` 中新增 `pytest-asyncio`。
- **数据库连接池与本地 Embedding 串行化**：
  - `backend/src/rag_agent/infrastructure/db/connect.py`（位于 `approval_required_paths`）：保留既有 `connect(database_url)` 直连函数；新增有界同步 `psycopg_pool.ConnectionPool` 工厂（`open_db_pool`）供 API `lifespan` 创建与关闭。
  - `backend/src/rag_agent/agent/chat_sessions.py` 与 `backend/src/rag_agent/observability/traces.py`：支持注入可选共享同步 `ConnectionPool`（未传入时回退 `connect()` 直连）；`LeaseKeeper` 的 `_LeaseConnection` 保持独立不入池。
  - `backend/src/rag_agent/infrastructure/embedders/bge_m3.py`：在 `BgeM3Embedder` 内部实现串行化保护（覆盖 `_ensure_model`、`_encode`、MPS→CPU 回退与 `token_counts`）。
- **Checkpointer 与 API 生命周期**：
  - `backend/src/rag_agent/agent/checkpoints.py`：提供 `aopen_checkpointer`（`AsyncConnectionPool` + `AsyncPostgresSaver`）、`ahistory_from_checkpointer`（`aget_tuple`）、`adelete_thread`（`adelete_thread`），最终移除旧同步 `open_checkpointer` / `history_from_checkpointer`。
  - `backend/src/api/admin/app.py` 与 `backend/src/api/admin/deps.py`：`lifespan` 统一管理 `db_pool`、`AsyncConnectionPool` + `AsyncPostgresSaver`（`open`/`setup`/`close`）、专用有界检索线程池、`LeaseKeeper` 与 `vector_store`；保持 `AgentRuntime` / 模型客户端 / BGE-M3 懒加载以维持 503 契约。
- **模型网关、追踪与显式异步端口**：
  - `backend/src/rag_agent/model_gateway/chat.py`：`ChatClient` / `ChatModel` 新增 `acomplete` 与 `astream`（`AsyncLiteLLMChatStream`），保留同步 `complete` 供 RAGAS / `judge_correctness` 同步外部库边界使用。
  - `backend/src/rag_agent/model_gateway/reranker.py`：异步路径直接调用 `arerank`。
  - `backend/src/rag_agent/observability/langsmith.py`：`TracedChat` 与 `TracedReranker` 支持异步 `acomplete` / `astream` / `arerank` 子运行追踪。
  - `backend/src/rag_agent/agent/tracing.py`：`@traced` 改造为同步/异步双兼容并保留 1 参 / 2 参签名反射。
  - `backend/src/rag_agent/rag/generation/semantic_judge.py`：新增 `arun_semantic_judge`。
  - `backend/src/rag_agent/agent/deps.py` 与 `backend/src/rag_agent/agent/tools/`（`actions.py`、`passages.py`、`documents.py`、`filters.py`）：新增专用有界线程池显式异步端口与 `aexecute_action`（对接 #66 脱敏错误码契约）。
- **LangGraph 节点、运行时与 SSE 路由**：
  - `backend/src/rag_agent/agent/nodes/*.py`、`backend/src/rag_agent/agent/graphs/*.py`：主图及 Adaptive / Agentic 子图节点统一改为 `async def`。
  - `backend/src/rag_agent/agent/runtime.py`：`AgentRuntime` 迁为异步单轨（`astream_chat`、`astream_evaluation`、`ahistory`、`adelete_thread`、`adelete_evaluation_session`、`aclose`），移除同步 `stream_chat` 等。
  - `backend/src/api/admin/routers/chat.py`：`POST /chat` 改为 `async def` + 异步 SSE 生成器 + 预检 `asyncio.Semaphore`（`429`）+ 断连取消与 `asyncio.shield` 释放；`session_messages` 与 `delete_session` 改走异步 checkpointer 接口。
- **评测与测试单轨迁移**：
  - `backend/src/worker/evaluation/main.py`、`backend/src/worker/evaluation/local.py`、`backend/src/rag_agent/evaluation/fact_runtime.py`、`backend/src/rag_agent/evaluation/branch_baseline.py`：迁为异步消费 `AgentRuntime.astream_chat`。
  - `backend/tests/`：引入 `pytest-asyncio`，迁移既有单元与集成测试，补充连接池、BGE-M3 并发串行化、`@traced` 异步、`aexecute_action`、429 准入限流、断连 `shield` 释放与并发 SSE 回归测试。

### 不做什么

- 不改动 `frontend/` 任何代码或依赖，不改动现有公开 SSE 事件格式与 `api/admin/public.py` 投影结构（仅在准入限流时新增 HTTP `429` 预检响应）。
- 不引入 `asyncpg`，不将 LlamaIndex `PGVectorStore`、BM25 或本地 BGE-M3 强行重写为原生 async。
- 不将 `identity/auth`（`rag_agent/identity/*`、`api/admin/routers/auth.py`、`api/admin/security.py`）与管理端 `DocumentStore`（`api/admin/deps.py:open_documents`）纳入本期连接池改造，避免静默扩大 `approval_required_paths` 改动面；非 API 进程（CLI、ingestion/evaluation worker）与测试保留直连或显式自建/关闭池。
- 不将 `LeaseKeeper` 的独立 `_LeaseConnection` 纳入共享业务连接池。
- 不引入分布式任务队列（Celery/RQ）或跨进程消息总线。
- 不改动现有 checkpoint 表 schema 与 `durability="exit"` 持久化策略。
- 不在 `AgentRuntime` 保留同步桥接门面（`stream_chat` 等直接单轨迁为异步）。

## 已确认的 Intake 决策与设计假设

以下 6 项结论已在 Intake 阶段获主人全部确认，方案与实现须严格遵守：

1. **准入限流位置、行为与状态码**：在 `api/admin/routers/chat.py` 返回 `StreamingResponse` 前的预检阶段获取跨请求 `asyncio.Semaphore`（位于 `sessions.begin` 之前，拒绝时不创建/占用会话），超限立即拒绝不等待，释放挂在流关闭/断连 `shield` 上；返回 HTTP **429**（带 `Retry-After` 响应头及明确中文 `detail`），HTTP **503** 继续专用于模型/服务不可用；配置项为 `RAG_CHAT_MAX_ACTIVE_GRAPHS`，默认 `20`。
2. **`connect.py` 业务连接池范围与生命周期**：API 进程由 `lifespan` 创建并关闭有界同步 `psycopg_pool.ConnectionPool`（`RAG_DB_POOL_MAX_SIZE=10`、`RAG_DB_POOL_TIMEOUT_SECONDS=10.0`），注入 `ChatSessionService` 与 `TraceStore`；`identity/auth` 与 admin `DocumentStore` 保持既有直连策略以严控 `approval_required_paths` 改动面；非 API 进程（CLI/worker）与测试保留直连或显式自建/关闭池；`LeaseKeeper` 的 `_LeaseConnection` 保持独立不入池。
3. **`lifespan` 重初始化与 503 契约**：`lifespan` 仅统一管理同步业务连接池、异步 `AsyncConnectionPool` + `AsyncPostgresSaver`（`open`/`setup`/`close`）、专用有界检索线程池、`LeaseKeeper` 及已有 `vector_store`；`AgentRuntime` / 模型客户端 / BGE-M3 权重保持首次请求懒初始化以维持既有 503 契约（如 `test_chat_reports_unavailable_model_as_503`）。如需预热，仅允许在 `embedding_provider == "local"` 且本地权重目录完整存在时做 best-effort 预热，失败仅记 warning 日志，绝不阻塞应用启动。
4. **同步调用方单轨迁移范围**：`AgentRuntime` 仅保留异步接口（`astream_chat`、`astream_evaluation`、`ahistory`、`adelete_thread`、`adelete_evaluation_session`、`aclose`），不保留同步桥接；覆盖全部评测/离线/追踪调用方（`worker/evaluation/main.py`、`worker/evaluation/local.py`、`fact_runtime`、`branch_baseline`、`judge_correctness` / `ragas_eval` / `semantic_judge`、`TracedChat` / `TracedReranker`）；单测统一引入 `pytest-asyncio`；`ChatClient` 同步 `complete` 仅按需保留给确实同步的外部库边界（RAGAS / `judge_correctness`）。
5. **BGE-M3 内部串行化与分 PR 推进**：在 `BgeM3Embedder` 内部实现串行化（覆盖 `_ensure_model` + `_encode` + MPS→CPU 回退 + `token_counts`），确保 Agent 与管理端 `/search` 同受保护；Agent 同步重资产经显式异步端口 + 专用有界线程池卸载。整体拆分为 **3 个可独立合入、各自测试全绿的 PR** 分阶段推进（详见下方「PR 拆分策略与交付边界」）。
6. **既有假设**：直接基于已合入的 #66（`execute_action`、`LeaseKeeper`、三路径 CAS 回收与 `release`）实现；不改动现有 checkpoint 表 schema 与 `durability="exit"` 策略；不引入 `asyncpg`；公开 SSE 事件格式与 API 契约不变（仅新增 429 准入限流预检）。

## 功能与行为规格

### 1. 运行配置项（`config/settings.py`、`backend/.env.example`）

在 `Settings` 与 `_EnvValues` 中新增以下可选配置项（全部支持环境变量与 `.env` 覆盖，并同步在 `backend/.env.example` 补充说明）：

| 配置字段 | 环境变量 | 默认值 | 校验规则 |
|---|---|---|---|
| `db_pool_max_size: int` | `RAG_DB_POOL_MAX_SIZE` | `10` | 正整数（`>= 1`），非法抛 `ConfigError` |
| `db_pool_timeout_seconds: float` | `RAG_DB_POOL_TIMEOUT_SECONDS` | `10.0` | 有限正数（`> 0`），非法抛 `ConfigError` |
| `checkpoint_pool_max_size: int` | `RAG_CHECKPOINT_POOL_MAX_SIZE` | `10` | 正整数（`>= 1`），非法抛 `ConfigError` |
| `checkpoint_pool_timeout_seconds: float` | `RAG_CHECKPOINT_POOL_TIMEOUT_SECONDS` | `10.0` | 有限正数（`> 0`），非法抛 `ConfigError` |
| `chat_max_active_graphs: int` | `RAG_CHAT_MAX_ACTIVE_GRAPHS` | `20` | 正整数（`>= 1`），非法抛 `ConfigError` |
| `search_executor_max_workers: int` | `RAG_SEARCH_EXECUTOR_MAX_WORKERS` | `8` | 正整数（`>= 1`），非法抛 `ConfigError` |

### 2. 业务短连接有界同步池化（`infrastructure/db/connect.py`、`chat_sessions.py`、`traces.py`）

1. **`connect.py` 扩展**：
   - 保留原有 `connect(database_url: str) -> psycopg.Connection` 直连入口（含 `register_vector`），供非 API 进程（CLI、ingestion/evaluation worker）、测试、`identity/auth` 及 admin `DocumentStore` 使用。
   - 新增 `open_db_pool(database_url: str, *, max_size: int = 10, timeout: float = 10.0) -> ConnectionPool`（同步有界 `psycopg_pool.ConnectionPool`，`configure` 回调中注册 `register_vector` 或按业务需要配置连接，`open=True`）。
   - 提供统一的上下文管理器（如 `borrow_connection(database_url: str, pool: ConnectionPool | None = None)`）：当 `pool` 非空时通过 `pool.connection()` 借还连接，当 `pool is None` 时回退直连 `connect(database_url)` 并在退出时关闭连接。
2. **注入边界**：
   - `ChatSessionService.__init__` 与 `TraceStore.__init__` 接受可选关键字参数 `pool: ConnectionPool | None = None`，内部所有数据库操作统一改用 `borrow_connection(self._database_url, self._pool)`。
   - `api/admin/app.py` `lifespan` 在启动时创建 `app.state.db_pool = open_db_pool(...)`，关闭时在 `finally` 中 `db_pool.close()`；`routers/chat.py` 的 `_sessions(request)`、`_traces(request)` 与 `deps.py` 构造 `TraceStore` 时注入 `app.state.db_pool`。
   - `LeaseKeeper` 的 `_LeaseConnection`（独立 interruptible socket 轮询连接）保持不入池；`identity/auth` 与 admin `DocumentStore` 保持既有直连策略不变。

### 3. `AsyncPostgresSaver` 生命周期与读/删路径异步化（`checkpoints.py`、`app.py`、`deps.py`）

1. **异步 Checkpointer 工厂与操作（`agent/checkpoints.py`）**：
   - 新增 `aopen_checkpointer(database_url: str, schema: str, *, max_size: int = 10, timeout: float = 10.0) -> tuple[AsyncConnectionPool, AsyncPostgresSaver]`：
     - 校验 `validate_schema_name(schema)`；
     - 创建 `AsyncConnectionPool(conninfo=database_url, max_size=max_size, timeout=timeout, open=False, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "options": f"-c search_path={schema}"})`；
     - 依次 `await pool.open()`、`saver = AsyncPostgresSaver(pool)`、`await saver.setup()` 后返回 `(pool, saver)`；若 `setup()` 失败须先 `await pool.close()` 再上抛，避免连接池泄漏。
   - 新增 `ahistory_from_checkpointer(checkpointer: BaseCheckpointSaver, thread_id: str) -> list[dict[str, Any]]`：调用 `await checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})`，消息投影逻辑与原 `history_from_checkpointer` 完全一致。
   - 新增 `adelete_thread(checkpointer: BaseCheckpointSaver, thread_id: str) -> None`：调用 `await checkpointer.adelete_thread(thread_id)`。
   - 在 PR 1 阶段暂保留旧同步 `open_checkpointer` / `history_from_checkpointer` 以保证未迁移路径测试全绿；在 PR 3 全链路迁完后移除旧同步函数。
2. **`lifespan` 统一托管与 503 契约（`api/admin/app.py`、`api/admin/deps.py`）**：
   - `lifespan` 启动时统一初始化并挂载到 `app.state`：
     - `app.state.db_pool`（业务同步连接池）
     - `app.state.checkpoint_pool` 与 `app.state.checkpointer`（`await aopen_checkpointer(...)`）
     - `app.state.search_executor`（专用有界 `ThreadPoolExecutor(max_workers=loaded.search_executor_max_workers, thread_name_prefix="nexa-search")`）
     - `app.state.lease_keeper`（启动清扫 `recover_stale()` + 启动守护线程）
     - `app.state.vector_store`（`build_vector_store(...)`）
   - `lifespan` 关闭时在 `finally` 中按依赖逆序释放：`lease_keeper.stop()` → `await agent.aclose()`（若已初始化）→ `search_executor.shutdown(wait=True)` → `await checkpoint_pool.close()` → `db_pool.close()` → `await vector_store.close()`。
   - `deps.py` 的 `get_checkpointer(request)` 仅返回 `app.state.checkpointer`（未初始化时返回 503），彻底消除原先无锁懒加载竞态。
   - `AgentRuntime`、模型客户端（Chat / Rewrite / Judge / Reranker）与 `BgeM3Embedder` 权重继续保持首次请求懒初始化，确保模型配置缺失或非法时首次 `POST /chat` 返回 `503` 且不创建持久化会话；如需启动预热，仅允许在 `embedding_provider == "local"` 且权重目录存在时做 best-effort 预热，失败仅告警不阻塞启动。

### 4. `BgeM3Embedder` 内部串行化（`infrastructure/embedders/bge_m3.py`）

- 在 `BgeM3Embedder` 实例内部维护独占串行化控制（如 `threading.Lock` 或单线程专用执行器），将 `_ensure_model()`、`_encode()`、MPS 推理异常后的 CPU 回退重加载及 `token_counts()` 全程包裹在同一临界区/单线程队列内。
- 确保高并发下来自 Agent 异步检索端口与管理端 `/search` 的并发调用共享同一份串行化保护，彻底消除多线程同时加载权重或触发 MPS→CPU 回退导致的竞态与显存/内存峰值抖动。
- 对外保持 `embed(texts)`、`token_counts(texts)`、`check_available()` 同步签名不变，兼容 ingestion worker 与 `/search`。

### 5. 模型网关异步化、`@traced` 双兼容与显式异步端口

1. **模型网关与 LangSmith 追踪**：
   - `model_gateway/chat.py`：
     - 新增 `AsyncChatStream` 协议（`__aiter__`、`usage`、`model`、`estimated`）与 `AsyncLiteLLMChatStream`（调用 `await self._router.acompletion(**request)` 并 `async for chunk in stream`，汇总用量与 `translate_litellm_error`）。
     - `ChatClient` 与 `ChatModel` 新增 `async def acomplete(...) -> ChatResult` 与 `def astream(...) -> AsyncChatStream`（或 `async def astream` 返回 `AsyncChatStream`，与调用方一致）；保留同步 `complete` 专供 RAGAS（`GatewayRagasLLM`）与 `judge_correctness` 等同步外部库边界使用。
   - `agent/deps.py`：`RerankClient` 协议升级为 `async def arerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[RerankHit]`，直接对接 `Reranker.arerank`，彻底消除在事件循环中调用 `Reranker.rerank` 触发 `asyncio.run()` 冲突的可能。
   - `observability/langsmith.py`：`TracedChat` 新增异步 `acomplete` / `astream` 包装（`@traceable` 兼容 async 函数与 async 生成器），保留同步 `complete` 透传；`TracedReranker` 新增 `arerank` 异步包装。
   - `rag/generation/semantic_judge.py`：新增 `async def arun_semantic_judge(...) -> JudgeOutcome`，调用 `await client.acomplete(...)`。
2. **`@traced` 同步/异步双兼容（`agent/tracing.py`）**：
   - 通过 `inspect.iscoroutinefunction(node)` 判断被装饰节点是同步还是异步：
     - 异步节点返回显式 1 参 `async def wrapper(state)` 或 2 参 `async def wrapper(state, runtime)`；
     - 同步节点返回显式 1 参 `def wrapper(state)` 或 2 参 `def wrapper(state, runtime)`。
   - 不使用 `*args/**kwargs`，严格保持 `inspect.signature` 位置参数个数供 LangGraph 准确注入 `Runtime[AgentDeps]`；保留耗时统计、`inputs`、`_degraded`、`_usage`、`trace_record.steps` 追加及异常 `NODE_ATTR` 标记行为完全一致。
3. **同步重资产显式异步端口与 `aexecute_action`**：
   - `AgentDeps` 持有显式异步检索/文档端口或专用有界线程池 `search_executor: ThreadPoolExecutor`（默认可按需创建有界兜底池，API 进程由 `lifespan` 注入 `app.state.search_executor`）。
   - 提供显式异步卸载原语（`loop.run_in_executor(executor, ...)`），将 `SearchService.dense`、`SearchService.sparse`、`Bm25Corpus`、`DocumentStore`（`allowed_doc_ids` / `list_documents` / `resolve_titles`）等同步重资产卸载至专用有界线程池，**不在节点中零散调用默认 `asyncio.to_thread`**。
   - `agent/tools/passages.py` 提供 `async def asearch_passages(...)`：前置文档过滤与 dense/sparse 检索经专用有界线程池卸载（可 `asyncio.gather` 并行触发 dense 与 sparse，受 BGE-M3 内部串行化保护），重排步骤直接在事件循环上 `await deps.reranker.arerank(...)`。
   - `agent/tools/actions.py` 提供 `async def aexecute_action(deps, action, *, category, top_k=TOP_K) -> dict[str, Any]`：严格复用 #66 `execute_action` 的入参校验、封闭错误码映射（`invalid_action_type` / `invalid_action_params` / `model_request_error` / `tool_timeout` / `embedding_unavailable` / `tool_connection_error` / `tool_execution_error`）与 `retryable` 语义，严禁透传原始异常文本/SQL/DSN。

### 6. 主/子图节点、`AgentRuntime` 单轨异步与 SSE 准入/断连协同

1. **主图与子图节点异步化（`agent/nodes/*.py`）**：
   - 主图节点（`fast_route`、`plan_request`、`prepare_standard`、`dense_retrieval`、`sparse_retrieval`、`rerank`、`reply_chitchat`、`generate_answer`、`validate_answer` 等涉及 I/O 或模型调用的节点，以及其余节点按统一约定）改为 `async def`；
   - Adaptive 子图节点（`adaptive_run_action` 等）与 Agentic 子图节点（`agentic_decide`、`agentic_tool`、`agentic_audit`）改为 `async def`，内部调用 `acomplete` / `astream` / `arerank` / `arun_semantic_judge` / `aexecute_action`。
2. **`AgentRuntime` 单轨异步化（`agent/runtime.py`）**：
   - 移除同步 `stream_chat` / `stream_evaluation` / `history` / `history_via_graph` / `delete_thread` / `delete_evaluation_session` / `close`（不保留同步桥接门面），统一提供：
     - `async def acreate(cls, deps, *, checkpointer=None, pool=None) -> AgentRuntime`
     - `async def astream_chat(self, question, chat, *, category="") -> AsyncIterator[dict[str, Any]]`（底层 `async for ... in self._graph.astream(..., stream_mode=["updates", "custom"], subgraphs=True, durability="exit")`）
     - `async def astream_evaluation(self, question, *, category="") -> AsyncIterator[dict[str, Any]]`
     - `async def ahistory(self, thread_id: str) -> list[dict[str, Any]]`
     - `async def ahistory_via_graph(self, thread_id: str) -> list[dict[str, Any]]`（走 `await self._graph.aget_state(...)`）
     - `async def adelete_thread(self, thread_id: str) -> None`
     - `async def adelete_evaluation_session(self, chat: AuthorizedChat) -> None`
     - `async def aclose(self) -> None`
   - 轨迹落库（`_save_ok_trace` / `_save_failed_trace`）通过专用执行器卸载调用 `TraceStore.save`（借用同步业务连接池），避免阻塞事件循环。
   - 当 `astream_chat` 捕获 `asyncio.CancelledError`（客户端断连）时：**不吞掉取消信号、不写失败轨迹、不发射 `error` 事件**，立即关闭图流并向上重新抛出 `CancelledError`，保持 `durability="exit"` 断连不落未完成 checkpoint。
3. **SSE 路由、429 准入限流与断连 `shield` 释放（`api/admin/routers/chat.py`）**：
   - **活跃图准入限流**：
     - `app.state.chat_semaphore = asyncio.Semaphore(loaded.chat_max_active_graphs)` 在 `lifespan` 初始化；
     - `POST /chat` 改为 `async def chat(...)`。在调用 `sessions.begin` **之前**执行非阻塞准入预检（检查 `semaphore.locked()` / 非阻塞获取，确保不排队等待）：
       - 若已达并发上限：立即返回 HTTP **429** `JSONResponse`，携带响应头 `Retry-After: 1`、`Cache-Control: no-store` 与明确中文 `detail`（如 `"当前并发对话已达上限，请稍后再试。"`），**不调用 `sessions.begin`，不创建或占用会话**；
       - 若获取成功：标记持有许可，许可释放统一与会话释放绑定在预检失败与流关闭/断连 `shield` 清理中，确保任何异常路径都不泄漏信号量计数。
   - **预检与 503 契约**：
     - 信号量获取成功后，在执行器中调用 `sessions.begin(...)`（404/409 语义不变，失败时立即归还信号量）；
     - 接着获取 `get_agent(request)`（503 语义不变：模型配置缺失或不可用时释放会话并归还信号量，返回 HTTP `503`）。
   - **异步 SSE 生成器与断连 `shield` 释放**：
     - 流式响应改为 `async def` 异步生成器消费 `agent.astream_chat(...)`，事件投影沿用 `project_event`，公开 SSE 格式不变；
     - 无论正常结束、内部异常，还是客户端在首帧前 / 模型等待中 / 收尾前断连触发 `asyncio.CancelledError` / `GeneratorExit`：
       1. 先关闭底层 `astream_chat` 异步生成器（取消上游挂起的 `acompletion` / `arerank`）；
       2. 使用 `asyncio.create_task` + `await asyncio.shield(cleanup_task)` 保护释放链路（在执行器中执行 `sessions.release(authorized, started=started)`，内部先 `LeaseKeeper.unregister` 再 CAS `release`），并在 `finally` 中幂等归还 `chat_semaphore`；即使外层再次被取消，释放任务仍会完成，避免遗留僵尸 `running` 会话或信号量泄漏。
   - **读/删与辅助路由异步化**：
     - `GET /chat/sessions/{session_id}/messages` 改为 `async def`，调用 `await ahistory_from_checkpointer(checkpointer, authorized.thread_id)`；
     - `DELETE /chat/sessions/{session_id}` 改为 `async def`，在 `finish_delete` 异步版（或路由内）调用 `await adelete_thread(checkpointer, authorized.thread_id)`，不再在事件循环中同步调用 `AsyncPostgresSaver`。

### 7. 评测调用方与测试单轨异步迁移

- `worker/evaluation/main.py`：改为异步驱动（`build_runtime` 改为 `abuild_runtime` 使用 `await AgentRuntime.acreate(...)`，`make_target` 返回 `async def target(inputs)` 消费 `async for event in runtime.astream_chat(...)` 与 `await runtime.adelete_evaluation_session(chat)`，通过 `asyncio.run` 调用 `langsmith.aevaluate(...)`；`judge_correctness` 与 RAGAS 指标继续复用 `ChatClient.complete` 同步边界）。
- `worker/evaluation/local.py`、`rag_agent/evaluation/fact_runtime.py`、`rag_agent/evaluation/branch_baseline.py`：`run_sample` / `run_branch` / 离线运行函数改为异步并由 CLI 顶层 `asyncio.run` 驱动；`FixedCandidateChat` / `BranchForcedChat` 补齐 `acomplete` / `astream`。
- `backend/tests/`：在 `pyproject.toml` 引入 `pytest-asyncio` 并配置运行模式；将消费 `AgentRuntime`、图节点、`open_checkpointer`、`CountingPostgresSaver`（迁为 `AsyncPostgresSaver` 子类）的单元与集成测试统一迁为异步单轨。

## PR 拆分策略与交付边界

为控制高风险改动（`approval_required_paths`）与跨 10+ 模块、500+ 测试的评审面，本需求拆分为 **3 个顺序合入、每个 PR 独立可合入且 `ruff` + 全量 `pytest` 全绿** 的 PR：

| PR | 主题与交付边界 | 核心改动路径 | 合入前置 | 对应验收标准 |
|---|---|---|---|---|
| **PR 1** | **基础设施：配置项、业务连接池、异步 Checkpointer 原语与 BGE-M3 内部串行化** | `pyproject.toml`、`config/settings.py`、`backend/.env.example`、`infrastructure/db/connect.py`（`approval_required_paths`）、`agent/chat_sessions.py`、`observability/traces.py`、`agent/checkpoints.py`（新增异步原语，暂留旧同步函数）、`infrastructure/embedders/bge_m3.py`、`api/admin/app.py`（托管 `db_pool`）、`api/admin/routers/chat.py`（注入 `db_pool`）、对应单测与集成测试 | 无（基于 `main`） | `AC-1`、`AC-2`、`AC-3`、`AC-4`、`AC-12` |
| **PR 2** | **异步原语层：模型网关异步化、LangSmith 异步追踪、`@traced` 双兼容与同步重资产显式异步端口** | `model_gateway/chat.py`、`observability/langsmith.py`、`agent/tracing.py`、`rag/generation/semantic_judge.py`、`agent/deps.py`、`agent/tools/`（`actions.py`、`passages.py`、`documents.py`、`filters.py`）、对应单元测试 | PR 1 已合入 `main` | `AC-5`、`AC-6`、`AC-7`、`AC-12` |
| **PR 3** | **全链路切换：主/子图节点与 `AgentRuntime` 单轨异步、`lifespan` 接管 `AsyncPostgresSaver`、SSE 异步与 429/断连 `shield`、评测与测试全量迁移** | `agent/nodes/*.py`、`agent/graphs/*.py`、`agent/runtime.py`、`agent/checkpoints.py`（移除旧同步函数）、`api/admin/app.py`、`api/admin/deps.py`、`api/admin/routers/chat.py`、`worker/evaluation/*`、`rag_agent/evaluation/*`、全量单测与集成测试迁移及并发/断连/限流回归测试 | PR 2 已合入 `main` | `AC-8`、`AC-9`、`AC-10`、`AC-11`、`AC-12`（合入部署后核验 `AC-13`） |

> 拆分原则：每个 PR 均不引入临时同步桥接门面；PR 1 独立隔离 `approval_required_paths`（`connect.py`）以便重点审批；PR 2 新增异步原语不破坏既有同步图；PR 3 在全量测试迁为 `pytest-asyncio` 的同时一次性完成图、路由与 `lifespan` 切换。

## 验收标准

- **AC-1（配置项与参数校验，归属 PR 1）**：运行 `cd backend && uv run pytest tests/unit/test_config.py`，确认 `Settings` 默认提供 `db_pool_max_size=10`、`db_pool_timeout_seconds=10.0`、`checkpoint_pool_max_size=10`、`checkpoint_pool_timeout_seconds=10.0`、`chat_max_active_graphs=20`、`search_executor_max_workers=8`，支持对应 `RAG_*` 环境变量覆盖，非正数或非法类型均抛出 `ConfigError`；`backend/.env.example` 已同步补充注释说明。
- **AC-2（业务短连接有界同步池化与边界隔离，归属 PR 1）**：运行单元与集成测试验证：(1) `connect.py` 提供 `open_db_pool` 与连接借还辅助且保留 `connect()` 直连；(2) `create_app` 的 `lifespan` 启动时创建有界 `app.state.db_pool` 并注入 `ChatSessionService` 与 `TraceStore`，关闭时正常关闭池；(3) `ChatSessionService` 与 `TraceStore` 未传 `pool` 时自动回退直连（兼容 CLI / worker / 测试）；(4) `LeaseKeeper` 的 `_LeaseConnection`、`rag_agent/identity/*` 与 admin `DocumentStore` 均保持独立不入池。
- **AC-3（异步 Checkpointer 原语独立验证，归属 PR 1）**：在配置 `DATABASE_URL` 的环境中运行异步 checkpointer 集成测试，验证 `aopen_checkpointer` 按配置的 `max_size` / `timeout` 打开 `AsyncConnectionPool` 并完成 `AsyncPostgresSaver.setup()`，通过 `ahistory_from_checkpointer`（`aget_tuple`）与 `adelete_thread`（`adelete_thread`）读写删除线程历史正常、不抛 `InvalidStateError`，且池关闭无泄漏。
- **AC-4（`BgeM3Embedder` 内部并发串行化，归属 PR 1）**：运行单元测试模拟多线程并发调用 `BgeM3Embedder.embed` 与 `token_counts`（含首次懒加载与 MPS 推理失败触发回退 CPU 两个场景），验证 `_ensure_model` 仅加载一次、`_encode` 与 MPS→CPU 回退严格串行执行无竞态，且同时覆盖 Agent 与管理端 `/search` 共享路径。
- **AC-5（模型网关异步化与 LangSmith 异步追踪，归属 PR 2）**：运行单元测试验证：(1) `ChatModel.acomplete` 与 `ChatModel.astream` 调用 LiteLLM `router.acompletion`，正确产出增量、汇总 `usage` / `model` / `estimated` 并翻译异常，且同步 `complete` 仍保留可用；(2) `Reranker.arerank` 在运行中的事件循环内正常执行，不触发 `asyncio.run()` 冲突；(3) `TracedChat` 的 `acomplete` / `astream` 与 `TracedReranker.arerank` 在开启追踪时正常产出子运行并透传结果与用量；(4) `arun_semantic_judge` 通过 `acomplete` 正确返回三态/不可用结果。
- **AC-6（`@traced` 同步/异步双兼容与签名反射，归属 PR 2）**：运行单元测试验证 `rag_agent.agent.tracing.traced` 装饰同步 `def` 与异步 `async def` 节点（含 1 参 `(state)` 与 2 参 `(state, runtime)`）时：(1) `inspect.signature` 保留准确位置参数个数，不退化为 `*args/**kwargs`；(2) 正确记录 `duration_ms`、`input`、`summary`、`_degraded`、`_usage`、`trace_record.steps` 追加及异常 `NODE_ATTR` 标记。
- **AC-7（显式异步端口、专用有界线程池与 #66 脱敏契约，归属 PR 2）**：运行单元测试验证：(1) `aexecute_action` 与 `asearch_passages` 将 `SearchService` / `Bm25Corpus` / `DocumentStore` 卸载至专用有界 `ThreadPoolExecutor`（不调用默认 `asyncio.to_thread`），重排步骤直接 `await deps.reranker.arerank(...)`；(2) 注入含敏感标记（如伪造 DSN/SQL/凭据）的异常时，`aexecute_action` 严格返回 #66 封闭 `error_code` 与 `retryable` 标记，不泄露原始异常文本。
- **AC-8（主/子图节点与 `AgentRuntime` 单轨异步化，归属 PR 3）**：运行图与子图单元测试及集成测试验证：(1) 主图与 Adaptive / Agentic 子图全部节点为 `async def` 并通过 `graph.astream(..., durability="exit")` 执行；(2) `AgentRuntime` 仅保留异步接口（`astream_chat` / `astream_evaluation` / `ahistory` / `adelete_thread` / `adelete_evaluation_session` / `aclose`），无同步 `stream_chat` 桥接；(3) `checkpoints.py` 旧同步 `open_checkpointer` / `history_from_checkpointer` 已清理。
- **AC-9（`lifespan` 统一托管 `AsyncPostgresSaver` 与 503 契约，归属 PR 3）**：在配置 `DATABASE_URL` 的环境中运行集成测试（含 `test_chat_api.py` 与 `test_chat_persistence.py`）验证：(1) `app.py` `lifespan` 启动时统一初始化 `AsyncConnectionPool`、`AsyncPostgresSaver`、`db_pool`、`search_executor` 与 `vector_store`，停机时有序关闭，并发首请求无 checkpointer 初始化竞态；(2) 模型配置缺失时首次 `POST /chat` 仍返回 `503` 且不创建持久化会话；(3) `GET /chat/sessions/{id}/messages` 与 `DELETE /chat/sessions/{id}` 在真实 `lifespan` 下读写/删除历史正常，不抛 `InvalidStateError`。
- **AC-10（SSE 异步路由、429 准入限流与断连 `shield` 释放，归属 PR 3）**：运行集成测试验证：(1) 配置 `RAG_CHAT_MAX_ACTIVE_GRAPHS=N` 并占满 `N` 个活跃 SSE 后，第 `N+1` 个 `POST /chat` 在进入 `sessions.begin` 前立即返回 HTTP `429`（含 `Retry-After` 头与明确 `detail`），不创建会话且不阻塞排队；(2) 分别模拟**首帧前**、**模型等待中**、**收尾前**三阶段客户端断连，能够及时取消上游挂起的 `acomplete`/`arerank`、不落未完成 checkpoint（`durability="exit"`），并通过 `create_task` + `asyncio.shield` 完成 `LeaseKeeper` 注销、CAS `release` 与信号量归还，同会话立即重入不再返回 `409`；(3) 并发多路 SSE 期间管理接口（如 `/health`）保持及时响应，不出现线程池耗尽或连接池死锁。
- **AC-11（评测调用方与全量测试单轨异步迁移及前端零改动，归属 PR 3）**：核对代码与测试验证：(1) `worker/evaluation/main.py`、`worker/evaluation/local.py`、`fact_runtime.py`、`branch_baseline.py` 均已迁为异步消费 `astream_chat` 并通过对应单测（含离线多分支/事实核验测试）；(2) `backend/pyproject.toml` 已引入 `pytest-asyncio`，单元与集成测试全部迁为异步单轨；(3) `git diff` 确认 `frontend/` 零改动，`api/admin/public.py` 公开 SSE 投影契约不变。
- **AC-12（后端检查与全量测试全绿，归属 PR 1 / PR 2 / PR 3）**：每个 PR 合入前在 `backend/` 目录下（放开本机 PostgreSQL 连接确保集成测试实际执行而非 skip）执行 `uv run ruff check . && uv run ruff format --check . && uv run pytest`，全部命令退出码为 `0`。
- **AC-13（合并部署后并发 SSE 与连接池实库核验，归属 PR 3）**：PR 1–3 全部合并并部署至目标环境后，在真实 `ingest_bge_m3_1024` 环境下：(1) 检查应用启动日志确认 `db_pool`、`AsyncPostgresSaver`、`search_executor` 与 `LeaseKeeper` 初始化无报错；(2) 发起并发 SSE 请求（达到并超过 `RAG_CHAT_MAX_ACTIVE_GRAPHS`），确认超限请求立即返回 `429` + `Retry-After`、PostgreSQL 活跃连接数受业务池与 checkpoint 池上限约束无短连接风暴；(3) 并发问答期间验证 `/health`、`/chat/sessions/{id}/messages` 与 `DELETE /chat/sessions/{id}` 正常响应 `(post-merge)`。

## 待确认问题

无。Intake 阶段的 5 项待拍板问题及拆 PR 策略均已获用户全部确认采纳，所有配置默认值、连接池范围、`lifespan` 与 503 契约、单轨迁移边界、BGE-M3 内部串行化及 3 个 PR 的交付切分均已在本 spec 中明确落地。
