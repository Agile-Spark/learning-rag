risk: high

# 需求 68 实现方案：LangGraph 全链路边界隔离式异步化与高并发 SSE 吞吐改造

- **Issue**：[Agile-Spark/nexa-agent#68](https://github.com/Agile-Spark/nexa-agent/issues/68)
- **基准分支**：`main`（已合入 #66）
- **Spec 基线**：`docs/req/68/spec.md`（`spec_commit=11b9807195bd578adb2cd38d785471fb735db960`）
- **风险定级**：`risk: high`
  - 涉及 `.devflow/project.yaml` 中 `approval_required_paths`：`backend/src/rag_agent/infrastructure/db/connect.py`；
  - 对外接口新增准入限流行为（`POST /chat` 超限时预检返回 HTTP `429` + `Retry-After`），其余 SSE 事件格式、`api/admin/public.py` 投影及 `frontend/` 保持零变更；
  - 涉及 API `lifespan` 资源托管重构及 LangGraph / `AgentRuntime` / 评测 / 全量测试异步单轨切换。

---

## 1. 新增依赖与理由

- **仅新增开发依赖**：在 `backend/pyproject.toml` 的 `[dependency-groups] dev` 中新增 `pytest-asyncio>=0.24`（并在 `[tool.pytest.ini_options]` 配置 `asyncio_mode = "auto"` 与 `asyncio_default_fixture_loop_scope = "function"`）。
  - **理由**：全链路迁为原生异步单轨后，单元测试与集成测试需原生 `async def test_*` 驱动 `aopen_checkpointer`、`AsyncPostgresSaver`、`AgentRuntime.astream_chat`、异步 LangGraph 节点及并发 SSE / 断连取消测试。
- **零新增运行时依赖**：`psycopg-pool>=3.2`（提供 `ConnectionPool` / `AsyncConnectionPool`）与 `langgraph-checkpoint-postgres>=3.3.0`（提供 `AsyncPostgresSaver`）均已在 `backend/pyproject.toml` 的 `dependencies` 中；不引入 `asyncpg`。

---

## 2. 总体实施顺序（3-PR 顺序合入拆分）

严格按 `docs/req/68/spec.md` 的 3-PR 策略顺序推进，每个 PR 独立可合入且均通过 `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest`（放开本机 PostgreSQL 连接确保集成测试实际执行）：

1. **PR 1（基础设施层）**：新增配置项与参数校验、`pyproject.toml` 引入 `pytest-asyncio`、`connect.py`（`approval_required_paths`）新增有界同步业务连接池并注入 `ChatSessionService` / `TraceStore`、`checkpoints.py` 新增异步 Checkpointer 原语（暂留旧同步函数）、`BgeM3Embedder` 内部并发串行化。
2. **PR 2（异步原语层，基于 PR 1 合入 `main`）**：`ChatModel` / `ChatClient` / `TracedChat` / `TracedReranker` / `semantic_judge` 异步化、`@traced` 同步/异步双兼容且保留 1/2 参反射、`AgentDeps` 专用有界检索线程池显式异步端口及 `agent/tools/`（`aexecute_action` / `asearch_passages` 等）异步化。
3. **PR 3（全链路单轨切换，基于 PR 2 合入 `main`）**：主/子图节点与 `AgentRuntime` 单轨迁为异步、清理旧同步 checkpointer 入口、`api/admin/app.py` `lifespan` 统一托管 `AsyncPostgresSaver` + `search_executor` + `chat_semaphore`、`POST /chat` 异步 SSE + 429 预检 + 三阶段断连 `shield` 释放、评测 worker/脚本与全量测试单轨迁移。

---

## 3. PR 1：基础设施（配置、业务连接池、异步 Checkpointer 原语、BGE-M3 串行化）

### 3.1 改动文件与核心签名变更（按改动顺序）

1. **`backend/pyproject.toml`**
   - `[dependency-groups] dev` 增加 `"pytest-asyncio>=0.24"`；
   - `[tool.pytest.ini_options]` 增加 `asyncio_mode = "auto"`、`asyncio_default_fixture_loop_scope = "function"`。
2. **`backend/src/rag_agent/config/settings.py`** 与 **`backend/.env.example`**
   - 新增常量与 `Settings` 字段（及 `_EnvValues` 映射）：
     - `db_pool_max_size: int = 10`（`RAG_DB_POOL_MAX_SIZE`，正整数 `>= 1`）
     - `db_pool_timeout_seconds: float = 10.0`（`RAG_DB_POOL_TIMEOUT_SECONDS`，有限正数 `> 0`）
     - `checkpoint_pool_max_size: int = 10`（`RAG_CHECKPOINT_POOL_MAX_SIZE`，正整数 `>= 1`）
     - `checkpoint_pool_timeout_seconds: float = 10.0`（`RAG_CHECKPOINT_POOL_TIMEOUT_SECONDS`，有限正数 `> 0`）
     - `chat_max_active_graphs: int = 20`（`RAG_CHAT_MAX_ACTIVE_GRAPHS`，正整数 `>= 1`）
     - `search_executor_max_workers: int = 8`（`RAG_SEARCH_EXECUTOR_MAX_WORKERS`，正整数 `>= 1`）
   - 抽取通用 `_positive_float(name: str, text: str, default: float) -> float`（校验 `math.isfinite(n) and n > 0`，复用在 `db_pool_timeout_seconds`、`checkpoint_pool_timeout_seconds` 及既有 `judge_timeout_seconds`）；
   - `backend/.env.example` 同步补充上述 6 个配置项及默认值说明。
3. **`backend/src/rag_agent/infrastructure/db/connect.py`**（`approval_required_paths`）
   - **保留原函数不变**：`connect(database_url: str) -> psycopg.Connection`（含 `register_vector`），确保非 API 进程（CLI、worker）、测试、`identity/auth` 及 admin `DocumentStore` 行为零变化；
   - **新增有界同步池工厂与借还上下文**：
     - `open_db_pool(database_url: str, *, max_size: int = 10, timeout: float = 10.0) -> ConnectionPool`：创建 `ConnectionPool(conninfo=database_url, min_size=0, max_size=max_size, timeout=timeout, configure=register_vector, open=True)`；
     - `@contextmanager def borrow_connection(database_url: str, pool: ConnectionPool | None = None) -> Iterator[psycopg.Connection]`：
       - `pool is not None` 时 `with pool.connection() as conn: yield conn`（psycopg_pool 退出时自动提交/异常回滚并归还池中，不关闭底层连接）；
       - `pool is None` 时 `with connect(database_url) as conn: yield conn`（退出自动提交/关闭，完全兼容直连路径）。
4. **`backend/src/rag_agent/agent/chat_sessions.py`**
   - `ChatSessionService.__init__` 增加可选关键字参数 `pool: ConnectionPool | None = None`；
   - 内部所有 `with connect(self._database_url) as conn:` 统一改为 `with borrow_connection(self._database_url, self._pool) as conn:`；
   - **`LeaseKeeper` 与 `_LeaseConnection` 保持完全独立，不入池**。
5. **`backend/src/rag_agent/observability/traces.py`**
   - `TraceStore.__init__(self, database_url: str, schema: str, *, pool: ConnectionPool | None = None)`；
   - 内部所有 `with connect(self._database_url) as conn:` 统一改为 `with borrow_connection(self._database_url, self._pool) as conn:`。
6. **`backend/src/api/admin/app.py`**、**`backend/src/api/admin/deps.py`**、**`backend/src/api/admin/routers/chat.py`**（PR 1 仅接入 `db_pool`，暂不切换异步图与 checkpointer）
   - `app.py` `lifespan` 启动时创建 `app.state.db_pool = open_db_pool(loaded.database_url, max_size=loaded.db_pool_max_size, timeout=loaded.db_pool_timeout_seconds)`，用于启动期 `ChatSessionService.recover_stale()`；`finally` 中在 `lease_keeper.stop()` / `agent.close()` / `checkpoint_pool.close()` 之后关闭 `db_pool.close()`；
   - `routers/chat.py` 的 `_sessions(request)` / `_traces(request)` 与 `deps.py` 的 `get_agent` 构造 `TraceStore` 时传入 `pool=getattr(request.app.state, "db_pool", None)`；
   - 不改动 `rag_agent/identity/*`、`api/admin/routers/auth.py`、`api/admin/security.py` 与 `deps.py:open_documents`。
7. **`backend/src/rag_agent/agent/checkpoints.py`**
   - 新增类型别名 `AsyncCheckpointPool = AsyncConnectionPool[AsyncConnection[DictRow]]`；
   - 新增 `async def aopen_checkpointer(database_url: str, schema: str, *, max_size: int = 10, timeout: float = 10.0) -> tuple[AsyncCheckpointPool, AsyncPostgresSaver]`：
     - 校验 `validate_schema_name(schema)`；
     - 创建 `AsyncConnectionPool(conninfo=database_url, max_size=max_size, timeout=timeout, open=False, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row, "options": f"-c search_path={schema}"})`；
     - `await pool.open()` → `saver = AsyncPostgresSaver(pool)` → `await saver.setup()`；若任一步失败，在 `except` 中先 `await pool.close()` 再上抛，防止连接池泄漏；
   - 抽取共用消息投影辅助 `_project_checkpoint_messages(packed)`，新增 `async def ahistory_from_checkpointer(checkpointer: BaseCheckpointSaver, thread_id: str) -> list[dict[str, Any]]`（走 `await checkpointer.aget_tuple(...)`）与 `async def adelete_thread(checkpointer: BaseCheckpointSaver, thread_id: str) -> None`（走 `await checkpointer.adelete_thread(thread_id)`）；
   - PR 1 暂保留旧同步 `open_checkpointer` 与 `history_from_checkpointer`，确保既有同步路径全绿。
8. **`backend/src/rag_agent/infrastructure/embedders/bge_m3.py`**
   - 在 `BgeM3Embedder.__init__` 增加 `self._lock = threading.Lock()`；
   - 在 `embed(texts)` 中，空列表快速返回后全程加 `with self._lock:`，包裹 `_ensure_model()`、`_encode()`、MPS 推理异常回退 `_load_on("cpu")` 与重试 `_encode()`；
   - 在 `token_counts(texts)` 中加 `with self._lock:`，包裹 `_ensure_model()` 与 `self._model.tokenizer(...)`；
   - 保持 `embed` / `token_counts` / `check_available` 同步签名不变，同时保护 Agent 与管理端 `/search`。

### 3.2 关键边界与并发安全细节（PR 1）

- **连接池预算与 `min_size=0`**：`open_db_pool` 设 `min_size=0, max_size=loaded.db_pool_max_size, timeout=loaded.db_pool_timeout_seconds`，按需建连、有界上限，避免单测无查询场景下预占连接；超时抛出 `psycopg_pool.PoolTimeout`，不会无限阻塞。
- **BGE-M3 回退竞态防护**：若线程 A/B 同时触发 MPS 失败回退，持有同一 `self._lock` 后，线程 A 完成回退把 `self.device = "cpu"` 并替换 `self._model`，线程 B 进入临界区时直接运行在已切至 CPU 的 `self._model` 上，避免重复加载权重与显存峰值抖动。

### 3.3 PR 1 测试清单与 AC 映射

| AC | 测试文件与验证内容 |
|---|---|
| **AC-1** | 扩展 `backend/tests/unit/test_config.py`：校验 6 个新配置项默认值、环境变量覆盖、非正数 / `nan` / `inf` / 非法类型抛 `ConfigError`。 |
| **AC-2** | 新增 `backend/tests/unit/test_db_pool.py` + 扩展 `backend/tests/integration/test_chat_session_lease.py`：验证 `open_db_pool` / `borrow_connection` 池借还与 `pool=None` 直连回退、`create_app` `lifespan` 启动建池与停机关池、`ChatSessionService` / `TraceStore` 复用共享池、以及 `LeaseKeeper._LeaseConnection` / `identity` / `open_documents` 不入池。 |
| **AC-3** | 新增 `backend/tests/integration/test_async_checkpointer.py`：在真实 PostgreSQL（`DATABASE_URL`）下验证 `aopen_checkpointer` 建表与参数生效、`AsyncPostgresSaver.aput` + `ahistory_from_checkpointer` 读取 + `adelete_thread` 删除正常不抛 `InvalidStateError`，且 `setup()` 异常时自动关闭池无泄漏。 |
| **AC-4** | 扩展 `backend/tests/unit/test_local_embedder.py`：多线程（`ThreadPoolExecutor` + `threading.Barrier`）并发调用 `embed` 与 `token_counts`，验证首次懒加载仅调用一次 `_load_on`、`_encode` 并发计数峰值恒为 1、MPS 失败回退 CPU 无重复加载与竞态。 |
| **AC-12** | `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest` 全绿。 |

---

## 4. PR 2：异步原语层（模型网关、LangSmith 追踪、`@traced` 双兼容、显式异步端口）

### 4.1 改动文件与核心签名变更（按改动顺序）

1. **`backend/src/rag_agent/model_gateway/chat.py`**
   - 新增 `AsyncChatStream(Protocol)`：`usage: Usage`、`model: str`、`estimated: bool`、`def __aiter__(self) -> AsyncIterator[str]: ...`；
   - `ChatClient(Protocol)` 增补异步方法（保留 `complete` 供 RAGAS / `judge_correctness` 同步外部库边界使用）：
     - `async def acomplete(self, messages: list[ChatMessage], *, temperature: float | None = None, max_tokens: int | None = None, timeout: float | None = None) -> ChatResult: ...`
     - `def astream(self, messages: list[ChatMessage], *, temperature: float | None = None, max_tokens: int | None = None) -> AsyncChatStream: ...`
   - 新增 `AsyncLiteLLMChatStream`：`async def __aiter__(self) -> AsyncIterator[str]` 内部 `stream = await self._router.acompletion(**request)` 并 `async for chunk in stream:`，汇总 `reported` 用量与 `model`，复用 `translate_litellm_error` 与 `finalize_usage`；
   - `ChatModel` 新增 `acomplete(...)`（调用 `await self._router.acompletion(**request)`，复用统一响应解析 `_parse_completion_response`）与 `astream(...) -> AsyncLiteLLMChatStream`；保留同步 `complete`（PR 2 期间亦暂留同步 `stream` 避免破坏未迁移节点，PR 3 可视情况保留或仅删未用）。
2. **`backend/src/rag_agent/observability/langsmith.py`**
   - `TracedChat` 新增异步方法：
     - `@traceable(run_type="llm", name="chat.acomplete", ...)` 包装 `async def acomplete(...) -> ChatResult`；
     - `@traceable(run_type="llm", name="chat.astream", ..., process_inputs=_stream_inputs, reduce_fn=_stream_outputs)` 包装 `async def astream(...) -> AsyncIterator[str]`，配合新增 `_AsyncTracedChatStream`（实现 `__aiter__` 与 `usage` / `model` / `estimated` 属性透传）；
     - 保留同步 `complete`（及 PR 2 期 `stream`）透传；
   - `TracedReranker` 新增 `@traceable(run_type="tool", name="rerank", ...)` 包装 `async def arerank(query, documents, top_n=None) -> list[RerankHit]`，调用 `await inner.arerank(...)`（PR 2 暂留同步 `rerank`，PR 3 统一收敛）。
3. **`backend/src/rag_agent/rag/generation/semantic_judge.py`**
   - 新增 `async def arun_semantic_judge(client: ChatClient | None, *, question: str, answer: str, citations: list[dict[str, Any]], cited: list[Any], timeout: float) -> JudgeOutcome`：调用 `await client.acomplete(messages, temperature=0, timeout=timeout)`，异常处理（`TimeoutError` / `ModelGatewayError` → `unavailable`）与 `parse_judge_verdict` 与同步版一致；
   - PR 2 暂留同步 `run_semantic_judge`（PR 3 迁移 `validate_answer` 后评估是否保留给单测或一并迁为异步）。
4. **`backend/src/rag_agent/agent/tracing.py`**
   - `@traced` 升级为同步/异步双兼容：
     - 通过 `is_async = inspect.iscoroutinefunction(node)`、`takes_runtime = _positional_arity(node) >= 2`、`inputs_take_runtime = inputs is not None and _positional_arity(inputs) >= 2` 分发；
     - 抽取公共辅助 `_finalize_record(name, started, node_input, update, summarize, reset)` 处理 `_degraded`、`_usage`、`duration_ms`、`trace` 与 `trace_record.steps` 追加；
     - 按 `(is_async, takes_runtime)` 四个分支分别返回显式 1 参或 2 参包装函数（`async def wrapper(state)` / `async def wrapper(state, runtime)` / `def wrapper(state)` / `def wrapper(state, runtime)`），**绝不使用 `*args/**kwargs`**，确保 LangGraph 签名反射准确注入 `Runtime[AgentDeps]`；
     - 异常捕获只拦 `except Exception as exc:`（挂 `NODE_ATTR` 后重抛），`asyncio.CancelledError`（`BaseException`）原样透传不被吞掉、不打错误节点标记。
5. **`backend/src/rag_agent/agent/deps.py`**
   - `RerankClient(Protocol)` 增加 `async def arerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[RerankHit]: ...`（PR 2 暂留 `rerank`，PR 3 移除）；
   - `AgentDeps` 增加可选字段 `search_executor: ThreadPoolExecutor | None = None`；
   - 新增显式卸载原语 `async def run_in_search_executor(deps: AgentDeps, func: Callable[..., T], *args: Any, **kwargs: Any) -> T`：
     - 优先使用 `deps.search_executor`，未注入时（单测/离线场景）使用模块级惰性有界兜底池（`max_workers=DEFAULT_SEARCH_EXECUTOR_MAX_WORKERS`, `thread_name_prefix="nexa-search-fallback"`）；
     - 通过 `asyncio.get_running_loop().run_in_executor(executor, functools.partial(func, *args, **kwargs))` 卸载，**杜绝在节点或工具中零散调用默认 `asyncio.to_thread`**。
6. **`backend/src/rag_agent/agent/tools/`（`filters.py`、`documents.py`、`passages.py`、`actions.py`）**
   - `filters.py`：新增 `async def aindexed_documents(deps)` 与 `async def aallowed_doc_ids(deps, *, category="", requested=None)`，通过 `run_in_search_executor` 卸载 `deps.docs()` 查询；
   - `documents.py`：新增 `async def alist_documents(deps, *, category="", title_keywords=None)` 与 `async def aresolve_titles(deps, titles, *, category="")`；
   - `passages.py`：新增 `async def asearch_passages(deps, query, *, top_k, category="", doc_ids=None) -> list[dict[str, Any]]`：
     - `filters = await aallowed_doc_ids(...)`；
     - `dense, sparse = await asyncio.gather(run_in_search_executor(deps, deps.search.dense, query, candidate_k), run_in_search_executor(deps, deps.search.sparse, query, candidate_k))`（BGE-M3 内部串行化保护 dense 编码，BM25 sparse 与 dense 并行不互斥）；
     - 重排步骤直接 `ranked = await deps.reranker.arerank(...)`（不再调用会触发 `asyncio.run()` 冲突的同步 `rerank()`）；
   - `actions.py`：新增 `async def arun_action(...)` 与 `async def aexecute_action(deps, action, *, category, top_k=TOP_K) -> dict[str, Any]`：
     - 复用 `_valid_field_types` 与 #66 封闭错误码分类辅助（`invalid_action_type` / `invalid_action_params` / `model_request_error` / `tool_timeout` / `embedding_unavailable` / `tool_connection_error` / `tool_execution_error` 及 `retryable`）；
     - 严禁透传原始异常文本/SQL/DSN；`asyncio.CancelledError` 不被 `except Exception:` 拦截。

### 4.2 PR 2 测试清单与 AC 映射

| AC | 测试文件与验证内容 |
|---|---|
| **AC-5** | 扩展 `backend/tests/unit/test_model_gateway.py`、`backend/tests/unit/test_langsmith.py`、`backend/tests/unit/test_semantic_judge.py`：验证 `ChatModel.acomplete` / `astream` 调 `router.acompletion`、增量与 `usage`/`model`/`estimated` 汇总及异常翻译、同步 `complete` 仍可用；在运行中事件循环内 `await reranker.arerank(...)` 不抛 `RuntimeError`；`TracedChat.acomplete` / `astream` 与 `TracedReranker.arerank` 产出子运行并透传结果/用量；`arun_semantic_judge` 三态与超时/不可用处理。 |
| **AC-6** | 新增 `backend/tests/unit/test_tracing.py`：验证 `@traced` 装饰同步 `def` 与异步 `async def`（1 参 & 2 参）时 `inspect.signature` 参数个数精确匹配、`duration_ms`/`input`/`summary`/`_degraded`/`_usage`/`trace_record.steps` 追加、异常挂 `NODE_ATTR`，以及 `CancelledError` 透传不挂 `NODE_ATTR`。 |
| **AC-7** | 扩展 `backend/tests/unit/test_actions.py`：验证 `aexecute_action` 与 `asearch_passages` 在自定义 `search_executor` 线程上执行同步检索/文档查询（断言线程名来自专用执行器而非默认池）、重排调用 `arerank`、注入含敏感 DSN/SQL/凭据的各类异常时严格返回封闭 `error_code` 与 `retryable` 且不泄露原始文本。 |
| **AC-12** | `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest` 全绿。 |

---

## 5. PR 3：全链路异步单轨切换、429 准入限流、断连 `shield` 与评测/测试全量迁移

### 5.1 改动文件与核心签名变更（按改动顺序）

1. **主图与子图节点全量异步化（`backend/src/rag_agent/agent/nodes/*.py`、`backend/src/rag_agent/agent/graphs/*.py`）**
   - `nodes/__init__.py`：`Node` 类型更新为 `Callable[..., Awaitable[dict[str, Any]] | dict[str, Any]]`（所有主图与子图节点统一 `async def`）；
   - `nodes/route.py`：`async def fast_route` 改调 `await deps.chat.acomplete(...)`；
   - `nodes/plan.py`：`async def prepare_standard`、`async def plan_request` 改调 `await (deps.rewrite_chat or deps.chat).acomplete(...)` 与 `await aallowed_doc_ids(...)`；
   - `nodes/retrieve.py`：`async def dense_retrieval` / `async def sparse_retrieval` 经 `await run_in_search_executor(deps, deps.search.dense/sparse, ...)` 执行；`async def rerank` 改调 `await deps.reranker.arerank(...)`；`fusion` / `evaluate_retrieval` 统一 `async def`；
   - `nodes/bypass.py`：`async def reply_chitchat` 改用 `async for delta in deps.chat.astream(...):`；`chitchat_fallback` / `reply_fixed` 统一 `async def`；
   - `nodes/answer.py`：`async def generate_answer` 改用 `async for delta in deps.chat.astream(...):`；`async def validate_answer` 改调 `await arun_semantic_judge(...)`；`assemble_context` / `quality_gate` 统一 `async def`；
   - `nodes/initialize.py`、`nodes/finish.py`：统一 `async def`；
   - `nodes/adaptive.py`：`adaptive_prepare` / `adaptive_run_action`（改调 `await aexecute_action(...)`）/ `adaptive_merge` / `adaptive_evaluate` 统一 `async def`；
   - `nodes/agentic.py`：`agentic_decide`（改调 `await deps.chat.acomplete(...)`）/ `agentic_tool`（改调 `await aexecute_action(...)`）/ `agentic_audit` 统一 `async def`；
   - `agent/deps.py`、`agent/tools/passages.py`、`agent/tools/actions.py`、`observability/langsmith.py`：清理仅用于旧同步图的 `RerankClient.rerank` 协议要求（保留 `Reranker.rerank` 仅如 `test_model_gateway` 需要或同步工具说明，但 Agent 侧 `RerankClient` 仅要求 `arerank`）。
2. **`backend/src/rag_agent/agent/checkpoints.py`**
   - 移除旧同步 `open_checkpointer`、`history_from_checkpointer` 与同步 `CheckpointPool`，仅保留异步单轨 `aopen_checkpointer`、`ahistory_from_checkpointer`、`adelete_thread`。
3. **`backend/src/rag_agent/agent/runtime.py`**
   - `AgentRuntime` 迁为原生异步单轨（**不保留同步桥接门面**）：
     - `async def acreate(cls, deps: AgentDeps, *, checkpointer: BaseCheckpointSaver | None = None, pool: AsyncCheckpointPool | None = None) -> AgentRuntime`（未传 `checkpointer` 时调用 `await aopen_checkpointer(deps.settings.database_url, deps.settings.schema, max_size=deps.settings.checkpoint_pool_max_size, timeout=deps.settings.checkpoint_pool_timeout_seconds)`）；
     - `async def astream_chat(self, question: str, chat: AuthorizedChat, *, category: str = "") -> AsyncIterator[dict[str, Any]]`：
       - 底层 `graph_stream = self._graph.astream(..., stream_mode=["updates", "custom"], subgraphs=True, durability="exit")`；
       - `async for namespace, mode, chunk in graph_stream:` 维持并行顺序缓冲 `pending` 与事件投影逻辑不变；
       - **取消语义**：`except asyncio.CancelledError:` 中立即 `await graph_stream.aclose()`，**不写失败轨迹、不发射 `error` 事件、直接 `raise`**，保证 `durability="exit"` 断连不落未完成 checkpoint；
       - 普通异常 `except Exception as exc:` 刷新 `pending`、通过 `await run_in_search_executor(self._deps, self._save_failed_trace, ...)` 异步落库失败轨迹并发射 `error`；
       - 正常结束通过 `await run_in_search_executor(self._deps, self._save_ok_trace, trace_record)` 异步落库成功轨迹并发射 `done`；
     - `async def astream_evaluation(self, question: str, *, category: str = "") -> AsyncIterator[dict[str, Any]]`；
     - `async def ahistory(self, thread_id: str) -> list[dict[str, Any]]`（走 `ahistory_from_checkpointer`）；
     - `async def ahistory_via_graph(self, thread_id: str) -> list[dict[str, Any]]`（走 `await self._graph.aget_state(...)`）；
     - `async def adelete_thread(self, thread_id: str) -> None`（走 `await adelete_thread(self._checkpointer, thread_id)`）；
     - `async def adelete_evaluation_session(self, chat: AuthorizedChat) -> None`（`await adelete_thread(...)` + 执行器卸载 `traces.delete_session`）；
     - `async def aclose(self) -> None`（若持有自建 `self._pool` 则 `await self._pool.close()`；开启追踪时在执行器或收尾调用 `flush_langsmith()`）。
4. **`backend/src/rag_agent/agent/chat_sessions.py`**
   - 新增 `def mark_deleted(self, chat: AuthorizedChat) -> None`（将 `state='deleting'` 置为 `state='deleted'`）与 `async def afinish_delete(self, chat: AuthorizedChat, checkpointer: BaseCheckpointSaver, traces: TraceStore, *, executor: ThreadPoolExecutor | None = None) -> None`：先 `await adelete_thread(checkpointer, chat.thread_id)`，再在执行器中执行 `traces.delete_owned_session(...)` 与 `self.mark_deleted(chat)`，避免在事件循环中调用同步 `checkpointer.delete_thread` 触发 `InvalidStateError`。
5. **`backend/src/api/admin/app.py`** 与 **`backend/src/api/admin/deps.py`**
   - `app.py` `lifespan` 统一托管（启动与关闭顺序严格按依赖逆序）：
     - **启动顺序**：
       1. 加载 `loaded = load_settings()`、生产环境 `_disable_docs(app)`；
       2. 短连 `migrate()` + `jobs.recover_stale()`；
       3. `db_pool = open_db_pool(loaded.database_url, max_size=loaded.db_pool_max_size, timeout=loaded.db_pool_timeout_seconds)` → `app.state.db_pool`；
       4. `ChatSessionService(..., pool=db_pool).recover_stale()`；
       5. `checkpoint_pool, checkpointer = await aopen_checkpointer(loaded.database_url, loaded.schema, max_size=loaded.checkpoint_pool_max_size, timeout=loaded.checkpoint_pool_timeout_seconds)` → `app.state.checkpoint_pool` / `app.state.checkpointer`；
       6. `search_executor = ThreadPoolExecutor(max_workers=loaded.search_executor_max_workers, thread_name_prefix="nexa-search")` → `app.state.search_executor`；
       7. `app.state.chat_semaphore = asyncio.Semaphore(loaded.chat_max_active_graphs)`；
       8. `app.state.agent_lock = asyncio.Lock()`；
       9. `lease_keeper.start()`；
       10. `vector_store = build_vector_store(...)` → `app.state.vector_store`；
       11. **保持 503 契约**：不初始化 `AgentRuntime` / 模型客户端 / BGE-M3 权重（首次请求懒加载）。
     - **关闭顺序（`finally` 中逐项容错释放）**：
       1. `lease_keeper.stop()`
       2. `if app.state.agent is not None: await app.state.agent.aclose()`
       3. `if search_executor is not None: search_executor.shutdown(wait=True)`（先等检索/落库线程退出，再关连接池与向量库）
       4. `if checkpoint_pool is not None: await checkpoint_pool.close()`
       5. `if db_pool is not None: db_pool.close()`
       6. `if vector_store is not None: await vector_store.close()`
   - `deps.py`：
     - `get_checkpointer(request)` 仅返回 `app.state.checkpointer`，若为 `None` 抛出 `HTTPException(503, detail="服务尚未完成初始化。")`，彻底消除无锁懒加载竞态；
     - 新增 `get_search_executor(request) -> ThreadPoolExecutor` 与 `get_chat_semaphore(request) -> asyncio.Semaphore`；
     - `default_agent` 改为 `async def default_agent(deps: AgentDeps) -> AgentRuntime`（支持测试注入同步或异步 `agent_factory`，用 `inspect.isawaitable` 兼容）；
     - `get_agent` 改为 `async def get_agent(request: Request) -> AgentRuntime`：使用 `async with app.state.agent_lock:` 保护懒初始化，构造 `AgentDeps` 时注入 `search_executor=app.state.search_executor` 与 `traces=TraceStore(..., pool=app.state.db_pool)`，捕获 `(ModelGatewayError, ConfigError)` 返回 HTTP `503`。
6. **`backend/src/api/admin/routers/chat.py`**
   - **`POST /chat` 改为 `async def chat(body: ChatRequest, request: Request) -> Response`**：
     1. **429 准入限流预检（在 `sessions.begin` 之前）**：
        - 获取 `sem = get_chat_semaphore(request)`；
        - 非阻塞检查：若 `sem.locked()`，立即返回 `JSONResponse(status_code=429, content={"detail": "当前并发对话已达上限，请稍后再试。"}, headers={"Retry-After": "1", "Cache-Control": "no-store"})`，**不调用 `sessions.begin`，不创建或占用会话**；
        - 否则立即 `await sem.acquire()`（asyncio 单线程内无 `await` 间隙，确定非阻塞拿证），设 `sem_acquired = True`。
     2. **会话占用与 503 预检**：
        - 在 `search_executor` 中执行 `sessions.begin(_owner(request), body.question, body.session_id)`；404/409/任何异常时立即归还 `sem` 并抛出；
        - 调用 `agent = await get_agent(request)`；若抛出 `HTTPException` 或其他异常，执行 `await _release_session(started=False)` 并归还 `sem`，返回 `_preflight_error(exc.status_code / 503, ...)`。
     3. **异步 SSE 生成器与三阶段断连 `shield` 释放**：
        - 实现异步事件流生成器 `async def event_stream() -> AsyncIterator[str]`（或带幂等 `aclose()` 的异步迭代器），内部 `astream = agent.astream_chat(body.question, authorized, category=body.category)`；
        - 对每条事件做 `project_event` 投影并 `yield f"event: {projected['event']}\ndata: {data}\n\n"`（公开 SSE 格式与 `api/admin/public.py` 完全不变）；
        - 清理函数 `_cleanup(was_started: bool)` 保证幂等执行一次：
          - `cleanup_task = asyncio.create_task(_do_release(was_started))`（内部在执行器运行 `sessions.release(authorized, started=was_started)`，其中先 `LeaseKeeper.unregister` 再 CAS `UPDATE`，`finally` 中幂等 `sem.release()`）；
          - 通过 `await asyncio.shield(cleanup_task)` 等待释放完成；即使外层因断连再次收到 `CancelledError`，已创建的 `cleanup_task` 仍会继续在事件循环中完成数据库释放与信号量归还；
        - 在 `event_stream()` 的 `try / except (asyncio.CancelledError, GeneratorExit) / except Exception / finally` 中：
          - **首帧前 / 模型等待中 / 收尾前**任意阶段断连：先 `await astream.aclose()`（立即取消上游挂起的 `acompletion` / `arerank`），再执行 `await _cleanup(started)`，然后重抛 `CancelledError` / `GeneratorExit`；
          - 若 `StreamingResponse` 构造异常，立即执行 `await _cleanup(False)` 并返回 500。
   - **读/删路由异步化**：
     - `GET /chat/sessions/{session_id}/messages` 改为 `async def session_messages(...)`：在执行器中执行 `sessions.authorize_read(...)` 与 `sessions.require_visible(...)`，历史读取直接 `await ahistory_from_checkpointer(get_checkpointer(request), authorized.thread_id)`；
     - `DELETE /chat/sessions/{session_id}` 改为 `async def delete_session(...)`：在执行器中执行 `sessions.begin_delete(...)`，删除收尾调用 `await sessions.afinish_delete(authorized, get_checkpointer(request), _traces(request), executor=get_search_executor(request))`。
7. **评测调用方单轨异步迁移**
   - `backend/src/worker/evaluation/main.py`：
     - `build_runtime` → `async def abuild_runtime(settings, gateway)`（调用 `await AgentRuntime.acreate(deps)`）；
     - `make_target` 返回 `async def target(inputs)`，内部 `async for event in runtime.astream_chat(...)` 与 `await runtime.adelete_evaluation_session(chat)`；
     - `main` 顶层用 `asyncio.run(_run_langsmith_eval(...))` 调用 `await aevaluate(...)`，`finally` 中 `await runtime.aclose()`；`judge_correctness` 与 RAGAS 继续复用 `ChatClient.complete` 同步边界。
   - `backend/src/rag_agent/evaluation/fact_runtime.py`：
     - `FixedCandidateChat` 增加 `acomplete` 与 `astream`（配 `FixedCandidateAsyncStream`）；
     - `run_sample` → `async def arun_sample(runtime, sample)`（消费 `async for event in runtime.astream_chat(...)`，`finally` 中 `await runtime.adelete_evaluation_session(chat)` 与 `await runtime.aclose()`）。
   - `backend/src/rag_agent/evaluation/branch_baseline.py`：
     - `BranchForcedChat` 增加 `acomplete` 与 `astream`；
     - `run_branch` → `async def arun_branch(samples, *, branch)`。
   - `backend/src/worker/evaluation/local.py`：
     - `_run_fixed` / `_run_samples` / `_run_multi_branch` 迁为异步，由 `run_local` 顶层 `asyncio.run(...)` 驱动。

### 5.2 全量测试迁移与新增回归测试清单（PR 3）

1. **测试支撑层迁移**：
   - `backend/tests/support/fake_agent.py`：`FakeChat` 增加 `acomplete` / `astream`（配 `FakeAsyncChatStream`）；`FakeReranker` 迁为 `async def arerank(...)`。
2. **既有单元测试迁移（改为 `async def` + `await`）**：
   - `backend/tests/unit/test_agent_nodes.py`
   - `backend/tests/unit/test_agent_graph.py`
   - `backend/tests/unit/test_agent_subgraphs.py`
   - `backend/tests/unit/test_agent_generation.py`
   - `backend/tests/unit/test_evaluation.py`
   - `backend/tests/unit/test_qa_fact_eval.py`（含 `open_checkpointer` monkeypatch 改为 `aopen_checkpointer`）
   - `backend/tests/unit/test_qa_branch_baseline.py`
3. **既有集成测试迁移**：
   - `backend/tests/integration/test_chat_persistence.py`：`CountingPostgresSaver` 改为继承 `AsyncPostgresSaver` 并覆写 `aput` / `aput_writes`；所有用例迁为 `async def` 使用 `aopen_checkpointer` 与 `astream_chat` / `ahistory` / `adelete_thread`；
   - `backend/tests/integration/test_chat_api.py`、`backend/tests/integration/test_chat_isolation.py`、`backend/tests/integration/test_chat_session_lease.py`：适配 `lifespan` 托管 `AsyncPostgresSaver`、`async` `agent_factory` 与异步路由；
   - `backend/tests/integration/test_identity_regressions.py`：更新原 monkeypatch `api.admin.deps.open_checkpointer` 的 2 处用例以匹配 `lifespan` 托管 `aopen_checkpointer`。
4. **PR 3 新增高并发 / 限流 / 断连回归测试**：
   - 扩展 `backend/tests/integration/test_chat_api.py`（使用 `httpx.AsyncClient` + `ASGITransport` 或真实 `lifespan` 上下文）：
     - **429 准入限流**：设 `chat_max_active_graphs=2`，用 `asyncio.Event` 挂起 2 路活跃 SSE，验证第 3 路 `POST /chat` 立即返回 `429`（含 `Retry-After` 头与中文 `detail`），且数据库中未新建 `chat_sessions` 行；释放 1 路后第 4 路正常通过；
     - **三阶段客户端断连 `shield` 释放**：分别在「首帧到达前」「模型流式等待中」「输出完部分 token 收尾前」取消客户端流，验证：(a) 上游 `acomplete`/`astream` 收到取消事件；(b) `durability="exit"` 不落未完成 checkpoint；(c) `LeaseKeeper` 已注销、会话状态通过 CAS 恢复（新会话置 `deleted` 或已有会话恢复 `ready`）、信号量计数归还；(d) 同会话立即再次 `POST /chat` 不返回 `409`；
     - **并发 SSE 下 `/health` 与历史读/删可用性**：多路 SSE 挂起等待模型期间，并发调用 `GET /health`、`GET /chat/sessions/{id}/messages` 与 `DELETE /chat/sessions/{id}` 均及时响应且无 `InvalidStateError` 或线程池耗尽。

### 5.3 PR 3 验收标准映射

| AC | 验证方式 |
|---|---|
| **AC-8** | `test_agent_nodes.py`、`test_agent_graph.py`、`test_agent_subgraphs.py`、`test_chat_persistence.py` + 静态核对 `AgentRuntime` 与 `checkpoints.py` 无旧同步接口。 |
| **AC-9** | `test_chat_api.py`（含 `test_chat_reports_unavailable_model_as_503` 与并发首请求）、`test_chat_persistence.py`、`test_identity_regressions.py`（真实 PostgreSQL）。 |
| **AC-10** | `test_chat_api.py` 新增的 429 限流、三阶段断连 `shield` 释放与并发 `/health` 回归用例。 |
| **AC-11** | `test_evaluation.py`、`test_qa_fact_eval.py`、`test_qa_branch_baseline.py` + `git diff --stat main -- frontend/ backend/src/api/admin/public.py` 确认零改动。 |
| **AC-12** | `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest` 全绿（集成测试实际执行不 skip）。 |
| **AC-13** | PR 1–3 全量合入并部署至真实 `ingest_bge_m3_1024` 环境后的运行核验（`(post-merge)`）。 |

---

## 6. 风险点、回滚策略与 `approval_required_paths` 影响说明

### 6.1 `approval_required_paths` 影响说明

- 本需求仅触及 1 个受保护路径文件：**`backend/src/rag_agent/infrastructure/db/connect.py`**（归属 **PR 1**）。
- **变更最小化约束**：
  - 既有 `connect(database_url)` 签名与行为一字不改；
  - 仅增量新增 `open_db_pool` 与 `borrow_connection`，仅注入 `ChatSessionService` 与 `TraceStore`；
  - `backend/src/rag_agent/identity/*`、`backend/src/api/admin/routers/auth.py`、`backend/src/api/admin/security.py`、`migrations/` 与 `api/admin/deps.py:open_documents` **零改动**。

### 6.2 关键风险点与缓解措施

1. **Starlette/FastAPI `StreamingResponse` 同步 `TestClient` 与异步 `AsyncPostgresSaver` 事件循环冲突**
   - 风险：旧集成测试使用同步 `TestClient`，若在外部线程或不同 event loop 中直接操作 `app.state.checkpointer` 会触发跨循环绑定错误。
   - 缓解：在 `test_chat_api.py` / `test_chat_persistence.py` 中，通过 `TestClient` 内部 lifespan 同一事件循环访问接口，并发/断连测试统一使用 `httpx.AsyncClient(transport=ASGITransport(app=app))` 配合显式 `async with app.router.lifespan_context(app):`。
2. **连接池预算与停机关闭顺序导致的死锁或 `PoolClosed`**
   - 风险：若先关闭 `db_pool` 再等待 `search_executor`，在途 `TraceStore.save` 或检索查询会撞 `PoolClosed`。
   - 缓解：`lifespan` 关闭顺序严格固定为 `lease_keeper.stop()` → `await agent.aclose()` → `search_executor.shutdown(wait=True)` → `await checkpoint_pool.close()` → `db_pool.close()` → `await vector_store.close()`；且默认总连接池预算（业务池 10 + checkpoint 池 10 + LeaseKeeper 1）远低于 PostgreSQL 默认 `max_connections=100`。
3. **客户端断连二次取消导致僵尸 `running` 会话或信号量泄漏**
   - 风险：uvicorn 断连触发 `CancelledError` 时，若清理逻辑直接 `await` 而不加 `shield`，二次取消会中断 `sessions.release` 与 `sem.release`。
   - 缓解：使用 `asyncio.create_task` + `await asyncio.shield(cleanup_task)`，且在 `_do_release` 的 `finally` 中幂等执行 `sem.release()`，保证即便外层取消也不泄漏。
4. **CRLF/LF 混用导致整文件 diff**
   - 风险：`chat_sessions.py`、`checkpoints.py`、`actions.py`、`passages.py`、`langsmith.py` 等文件当前为 CRLF 换行。
   - 缓解：实现时严格保持各文件原有行尾格式，避免无关 diff 干扰评审。

### 6.3 回滚策略

- **按 PR 粒度独立可回滚**：
  - PR 1 回滚：直接 `git revert` PR 1 提交即可恢复无池直连与无锁 BGE-M3，无数据库 schema 变更（零迁移风险）；
  - PR 2 回滚：直接 `git revert` PR 2 提交，不影响线上同步图；
  - PR 3 回滚：直接 `git revert` PR 3 提交即可退回 PR 2 结束时的同步稳定基线；因未改动任何 checkpoint / session / trace 表结构，回滚无数据兼容性风险。
