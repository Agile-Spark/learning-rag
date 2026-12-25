risk: high

# 需求 66 实现方案：Agentic 工具异常安全降级与对话会话租约自动回收

- 对应规格：[docs/req/66/spec.md](spec.md)
- Issue：[Agile-Spark/nexa-agent#66](https://github.com/Agile-Spark/nexa-agent/issues/66)
- 基准分支：`main` · 工作分支：`orca/req-66`
- 风险等级：`high`（涉及 `approval_required_paths` 中的 `backend/src/rag_agent/infrastructure/db/migrate.py` 与 v5 数据库迁移，以及对话会话并发状态机变更）
- 新增依赖：无（全部基于现有 Python 标准库 `threading`/`time`、`psycopg`、`pydantic-settings` 与 `langgraph` 实现）

---

## 1. 实施顺序与文件级改动清单

严格按依赖关系分 5 个阶段实施，保持最小改动；编辑既有文件时保持原 LF/CRLF 换行风格，避免整文件 diff；不改动 `frontend/` 与 `backend/src/api/admin/public.py`。

### 阶段 1：统一动作执行边界与 Adaptive 脱敏

1. **`backend/src/rag_agent/agent/planning/types.py`**
   - 新增常量 `AGENTIC_TOOL_FAILURE_LIMIT = 2`（连续工具失败熔断阈值）。
2. **`backend/src/rag_agent/agent/tools/actions.py`**
   - 新增封闭故障分类映射与统一入口 `execute_action(deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K) -> dict[str, Any]`。
   - 保留 `run_action` 供内部调用，但在 `execute_action` 入口先做 `action` 形态与 `action.get("type") in ACTION_TYPES` 校验，避免未知动作类型静默落入 `search_passages`。
3. **`backend/src/rag_agent/agent/nodes/adaptive.py`**
   - `adaptive_run_action` 改为调用 `execute_action`，移除 `try/except` 拼接原始 `type(exc).__name__: exc` 与 `ERROR_CHARS` 截断逻辑。
   - 当 `result["error_code"]` 非空时：写 `lane["error"] = result["error_code"]`，以脱敏原因 `f"动作 {lane['id']}({lane['type']}) 执行失败：{result['error_code']}"` 调用 `degraded({"round_lanes": [lane]}, reason)` 返回。
   - 当 `result["error_code"] is None` 时：按既有逻辑写回 `lane["ok"]` 与 `lane["hits"]`。

### 阶段 2：Agentic 超时复核、降级熔断、`tool_unavailable` 语义与主图路由

4. **`backend/src/rag_agent/rag/generation/prompts.py`**
   - 新增固定文案常量 `TOOL_UNAVAILABLE_REPLY = "检索服务暂不可用，请稍后重试。"`。
5. **`backend/src/rag_agent/agent/nodes/bypass.py`**
   - `reply_fixed` 引入 `TOOL_UNAVAILABLE_REPLY`，当 `reason == "tool_unavailable"` 时输出 `TOOL_UNAVAILABLE_REPLY`，返回 `citations = []`、`evidence_sufficient = False`、`fixed_reply = "tool_unavailable"`，走既有 `format_response → done` 流程。
6. **`backend/src/rag_agent/agent/graphs/agentic.py`**
   - `AgenticState` 新增 3 个子图私有字段：
     - `consecutive_tool_failures: int`
     - `tool_errors: list[dict[str, Any]]`
     - `tool_successes: int`
   - 新增条件边函数 `after_agentic_tool(state: AgenticState) -> str`：`state.get("stop_reason")` 非空时直达 `"agentic_audit"`，否则回 `"agentic_decide"`。
   - 将 `builder.add_edge("agentic_tool", "agentic_decide")` 替换为 `builder.add_conditional_edges("agentic_tool", after_agentic_tool, ["agentic_decide", "agentic_audit"])`。
7. **`backend/src/rag_agent/agent/nodes/agentic.py`**
   - 新增停止原因常量 `STOP_TOOL_ERROR = "tool_error"`，改用 `execute_action` 并引入 `AGENTIC_TOOL_FAILURE_LIMIT`。
   - `agentic_tool`：
     - 入口墙钟复核：若 `deadline_at > 0 and time.time() >= deadline_at`，不执行工具，返回 `{"pending_action": None, "stop_reason": STOP_TIMEOUT}`。
     - 正常返回（`error_code is None`）：合并去重 `hits`/`seen_chunks`，追加 `_observe(...)`，`consecutive_tool_failures = 0`、`tool_successes = int(state.get("tool_successes", 0)) + 1`、`pending_action = None`、`stop_reason = ""`。
     - 工具失败（`error_code is not None`）：保留已有 `hits`/`seen_chunks`，`consecutive_tool_failures += 1`，向 `tool_errors` 追加 `{"tool": action_type, "error_code": error_code, "retryable": retryable}`，向 `observations` 追加脱敏文本 `f"{action_type} 执行失败（{error_code}）"`，`pending_action = None`；若 `not retryable or consecutive_tool_failures >= AGENTIC_TOOL_FAILURE_LIMIT` 设 `stop_reason = STOP_TOOL_ERROR`；以 `degraded(update, f"{action_type} 执行失败：{error_code}")` 返回。
     - 更新 `_tool_summary` 输出脱敏摘要（`hits`、`observations`、`stop_reason`，失败时附 `error_code`）。
   - `agentic_audit`：
     - 分支 A（全工具故障且 0 命中）：当 `not hits and bool(tool_errors) and tool_successes == 0` 时，不调用 `audit_evidence`，直接返回 `fixed_reply = "tool_unavailable"`、`next_action = "tool_unavailable"`、`evidence_sufficient = False`、`partial = False`、`reranked_results = []`、`coverage_gaps = []`，并在 `evidence_audit` 中填充兼容结构（含 `verdict="tool_unavailable"`、`conflicts=[]` 与脱敏 `tool_errors`/`error_codes` 统计）。
     - 分支 B（其他情况）：调用 `audit_evidence(...)`；若 `action in ("refuse", "clarify")` 则保持审计优先（`partial = False`、`fixed_reply = "no_evidence"` 或 `"clarify"`）；若 `verdict in ("sufficient", "partial")` 且存在 `tool_errors`，保留已有 `hits`，强制置 `partial = True`，并向 `coverage_gaps` 去重追加脱敏缺口说明（如 `f"部分检索工具暂不可用（{code}）"`）。
8. **`backend/src/rag_agent/agent/routers/__init__.py`**
   - `after_agentic` 调整为：`if action in ("refuse", "clarify", "tool_unavailable") or state.get("fixed_reply"): return "reply_fixed"`，其余返回 `"assemble_context"`。

### 阶段 3：v5 增量迁移与租约配置

9. **`backend/src/rag_agent/infrastructure/db/migrate.py`**
   - 在 `MIGRATIONS` 末尾追加版本 `5`（`_v5_chat_session_lease`）：为 `{schema}.chat_sessions` 新增可空列 `lease_expires_at TIMESTAMPTZ NULL` 及 `WHERE state = 'running'` 部分索引。不触碰既有 `running_lock` CHECK 约束与存量行。
10. **`backend/src/rag_agent/config/settings.py`**
    - 新增默认常量：`DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS = 60`、`DEFAULT_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS = 15`、`DEFAULT_CHAT_SESSION_LEASE_MAX_SECONDS = 900`。
    - 在 `Settings` 与 `_EnvValues` 中新增对应 3 个字段（`RAG_CHAT_SESSION_LEASE_TTL_SECONDS`、`RAG_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS`、`RAG_CHAT_SESSION_LEASE_MAX_SECONDS`）。
    - 在 `load_settings()` 中用 `_positive_int` 解析，并校验 `heartbeat_interval < lease_ttl <= lease_max`，违反时抛 `ConfigError`。
11. **`backend/.env.example`**
    - 补充上述 3 个可选租约环境变量的默认值与约束注释。

### 阶段 4：进程级单守护线程 `LeaseKeeper`、三路径按需 CAS 懒回收与 `lifespan` 启动清扫

12. **`backend/src/rag_agent/agent/chat_sessions.py`**
    - 实现 `LeaseKeeper`（进程级单守护线程，线程安全活跃表、硬上限过期剔除、单连接批量续租且绝不改写 `updated_at`、优雅停机、单轮 DB 异常仅 warning 日志不崩线程）。
    - `ChatSessionService.__init__` 新增可选参数 `lease_ttl_seconds: int = DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS` 与 `lease_keeper: LeaseKeeper | None = None`（保持既有无参默认兼容）。
    - 封装统一过期判定谓词 `GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()`。
    - 改造 `_create` / `_resume` / `begin` / `release`：事务提交后注册心跳，释放前先注销心跳并清空 `lease_expires_at = NULL`。
    - 改造 `_resume`、`begin_delete`、`authorize_read` 三路径，实现按需 CAS 懒回收（`authorize_read` 在 `state='ready'` 时保持纯只读无锁热路径）。
    - 新增 `recover_stale() -> int` 供启动清扫一次调用；保留 `recover_running` 并同步清空 `lease_expires_at = NULL`。
13. **`backend/src/api/admin/app.py`**
    - `app.state` 新增 `lease_keeper = None`。
    - `lifespan` 在 `migrate` 后调用一次 `ChatSessionService(...).recover_stale()` 并记录 info 日志；随后创建并启动唯一 `LeaseKeeper` 实例挂载至 `app.state.lease_keeper`；`finally` 中调用 `lease_keeper.stop()`。
14. **`backend/src/api/admin/routers/chat.py`**
    - `_sessions(request)` 将 `settings.chat_session_lease_ttl_seconds` 与 `getattr(request.app.state, "lease_keeper", None)` 注入 `ChatSessionService`。

### 阶段 5：文档同步与测试补齐

15. **`docs/requirements/identity-access/decisions.md`**
    - 更新架构决策表，明确以租约心跳 + 过期懒回收与启动清扫自动恢复取代旧决策 `D3-A`（保留单会话互斥 `409` 与不同会话并发）。
16. **`docs/architecture/identity-access/README.md`**
    - 同步更新 §3（`chat_sessions` 表补充 `lease_expires_at`）、§6.2（异常恢复由人工恢复演进为租约心跳 + 三路径懒回收 + 启动清扫，标注与 `rollout.md` 一致不承诺新旧版本混跑保护）、§9（决策表取代 `D3-A`）。
17. **测试文件更新与新增**（详见第 3 节测试矩阵）：
    - 更新：`backend/tests/unit/test_agent_subgraphs.py`、`backend/tests/unit/test_config.py`、`backend/tests/integration/test_migrate.py`。
    - 新增：`backend/tests/unit/test_actions.py`、`backend/tests/integration/test_chat_session_lease.py`（并在 `backend/tests/unit/test_agent_graph.py` 或 `test_agent_subgraphs.py` 补全主图 `tool_unavailable` 路由测试）。

---

## 2. 核心数据结构、SQL 与并发/事务边界

### 2.1 `execute_action` 返回契约与故障分类表

```python
# backend/src/rag_agent/agent/tools/actions.py
{
    "ok": bool,                  # 正常执行且 hits 非空 -> True；正常 0 命中或失败 -> False
    "hits": list[dict[str, Any]],
    "documents": list[dict[str, Any]],
    "error_code": str | None,    # 正常（含 0 命中）-> None；失败 -> 下列封闭枚举之一
    "retryable": bool,           # 正常 -> False；失败 -> 按下表取值
}
```

| 捕获条件 / 异常类型 | `error_code` | `retryable` | 说明 |
|---|---|---|---|
| `not isinstance(action, dict)` 或 `action.get("type") not in ACTION_TYPES` | `"invalid_action_type"` | `False` | 入口预校验，避免未知类型落入 `search_passages` |
| 入参字段类型非法，或 `ValueError` / `TypeError` / `KeyError` | `"invalid_action_params"` | `False` | 动作参数构造或解包错误 |
| `ModelRequestError` / `ModelNotRegisteredError` | `"model_request_error"` | `False` | 4xx / 逻辑模型未注册，重试无效 |
| `TimeoutError` | `"tool_timeout"` | `True` | 检索或底层 IO 超时 |
| `ModelUnavailableError` / `ModelResponseError` / `ModelGatewayError` | `"embedding_unavailable"` | `True` | Embedding/网关瞬时不可用（注意在子类 `ModelRequestError`/`ModelNotRegisteredError` 之后匹配） |
| `ConnectionError` / `OSError` / `psycopg.OperationalError` / `psycopg.InterfaceError` | `"tool_connection_error"` | `True` | 网络/数据库连接瞬时故障（`TimeoutError` 为 `OSError` 子类，必须先于 `OSError` 匹配） |
| 其他 `Exception`（兜底） | `"tool_execution_error"` | `True` | 未知受控异常，不透传原文 |

> **脱敏约束**：`execute_action` 严禁将 `str(exc)`、异常类名、SQL、DSN 或堆栈写入返回值；所有上游（`adaptive_run_action`、`agentic_tool`、`agentic_audit`）只消费 `error_code` 与 `retryable`。

### 2.2 Agentic 状态与 `agentic_audit` 判定矩阵

| `hits` | `tool_errors` | `tool_successes` | `audit_evidence` 结论 | 输出语义 |
|---|---|---|---|---|
| 空 | 非空 | `0` | 跳过调用（分支 A） | `fixed_reply="tool_unavailable"`, `next_action="tool_unavailable"`, `evidence_sufficient=False`, `partial=False`, `citations=[]` → `reply_fixed` → `TOOL_UNAVAILABLE_REPLY` |
| 空 | 非空 | `>= 1` | `refuse` / `clarify` | 混合场景按 `no_evidence` / `clarify` 处理，`partial=False` |
| 非空 | 非空 | `>= 1` | `refuse` / `clarify` | **审计结论优先**：保持 `fixed_reply="no_evidence"` / `"clarify"`，`partial=False` |
| 非空 | 非空 | `>= 1` | `sufficient` / `partial` | 保留 `hits`，强制 `partial=True`，`coverage_gaps` 去重追加脱敏缺口说明 |
| 任意 | 空 | 任意 | 既有逻辑 | 与改造前完全一致 |

### 2.3 数据库 v5 增量迁移 SQL

```sql
-- _v5_chat_session_lease（运行在 migrate() 的 advisory lock 单事务内）
ALTER TABLE {schema}.chat_sessions
    ADD COLUMN lease_expires_at TIMESTAMPTZ NULL;

CREATE INDEX {schema}_chat_sessions_running_lease_idx
    ON {schema}.chat_sessions (lease_expires_at)
    WHERE state = 'running';
```

- 纯增量可空列 + 部分索引，锁持有时间短；不修改 `{schema}_chat_sessions_running_lock` CHECK 约束，不回填存量行。

### 2.4 租约过期谓词、三路径 CAS 事务边界与 `LeaseKeeper`

统一过期谓词（PostgreSQL `GREATEST` 自动忽略 `NULL`）：

```sql
GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()
```

1. **`LeaseKeeper`（进程级单守护线程）**：
   - 生命周期由 `api/admin/app.py` 的 `lifespan` 托管，挂在 `app.state.lease_keeper`。
   - 活跃注册表：`self._active: dict[tuple[str, str], float]`（`(session_id, request_id) -> hard_deadline_monotonic`），由 `self._lock` 保护；停止信号为 `self._stop_event: threading.Event`。
   - 心跳周期唤醒（`self._stop_event.wait(heartbeat_interval_seconds)`）：
     - 在锁内剔除 `now >= hard_deadline` 的条目，拷贝剩余 `(session_id, request_id)` 快照后释放锁；
     - 若快照非空，打开单次短连接批量执行：
       ```sql
       UPDATE {schema}.chat_sessions
       SET lease_expires_at = NOW() + make_interval(secs => %s)
       WHERE session_id = %s AND state = 'running' AND active_request_id = %s
       ```
       并 `commit()`。**严禁更新 `updated_at`**。
     - 捕获异常仅记 `logger.warning`，继续下一周期，线程不退出。
2. **`begin` / `release` 顺序边界**：
   - `begin`：写 `lease_expires_at = NOW() + make_interval(secs => %s)` → `conn.commit()` 成功后才 `lease_keeper.register(chat.session_id, chat.request_id)`，避免未提交会话进入心跳表。
   - `release`：先 `lease_keeper.unregister(chat.session_id, chat.request_id)`，再执行带 `WHERE session_id = %s AND owner_id = %s AND state = 'running' AND active_request_id = %s` 的 `UPDATE`（将 `lease_expires_at = NULL`），防止注销前最后一次心跳把刚释放的行误续租（即使并发触发，SQL 中 `state = 'running' AND active_request_id = %s` 也会兜底拒绝）。
3. **三路径按需 CAS 懒回收事务边界**：
   - **`_resume`**：
     - 既有 `SELECT session_id, owner_id, state, active_request_id, (GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()) AS lease_expired FROM {schema}.chat_sessions WHERE session_id = %s FOR UPDATE`。
     - 若 `state == 'running'`：未过期抛 `ConflictError`；已过期则在同事务内执行 CAS 接管：
       ```sql
       UPDATE {schema}.chat_sessions
       SET state = 'running',
           active_request_id = %s,
           lease_expires_at = NOW() + make_interval(secs => %s),
           updated_at = NOW()
       WHERE session_id = %s AND owner_id = %s
         AND state = 'running' AND active_request_id = %s
       ```
       校验 `cur.rowcount == 1`（否则抛 `ConflictError`）。
     - 若 `state == 'ready'`：按 `WHERE session_id = %s AND owner_id = %s AND state = 'ready'` 更新为 `running` 并写 `lease_expires_at`。
   - **`begin_delete`**：
     - 既有 `SELECT ... FOR UPDATE` 同样增加 `active_request_id` 与 `lease_expired`。
     - 若 `state == 'running'`：未过期抛 `ConflictError`；已过期则按 `WHERE session_id = %s AND owner_id = %s AND state = 'running' AND active_request_id = %s` CAS 更新为 `state = 'deleting', active_request_id = NULL, lease_expires_at = NULL, title = '', updated_at = NOW()`，校验 `cur.rowcount == 1`。
     - 若 `state == 'ready'`：更新为 `state = 'deleting', active_request_id = NULL, lease_expires_at = NULL, title = '', updated_at = NOW()`。
   - **`authorize_read`（两段式：热路径零写放大）**：
     - 第一段（纯只读无锁）：查询 `session_id, owner_id, state, active_request_id, (GREATEST(...) < NOW()) AS lease_expired`。
       - 不可见/非本人 → `NotFoundError`；
       - `state == 'ready'` → 直接返回授权，**不开启写事务、不加 `FOR UPDATE`**；
       - `state == 'running'` 且 `not lease_expired` → 抛 `ConflictError`。
     - 第二段（仅在 `state == 'running'` 且 `lease_expired` 时进入）：开启短写事务 `SELECT ... FOR UPDATE` 复核：
       - 若已变为不可见 → `NotFoundError`；
       - 若已变为 `ready` → `commit()` 并直接返回授权；
       - 若仍为 `running` 且 `not lease_expired`（已被新请求接管）→ 抛 `ConflictError`；
       - 若仍为 `running` 且 `lease_expired` → 按 `WHERE session_id = %s AND owner_id = %s AND state = 'running' AND active_request_id = %s` CAS 更新为 `state = 'ready', active_request_id = NULL, lease_expires_at = NULL`（不改 `updated_at`），`commit()` 后返回授权。
4. **`recover_stale()` 启动清扫**：
   ```sql
   UPDATE {schema}.chat_sessions
   SET state = 'ready', active_request_id = NULL, lease_expires_at = NULL
   WHERE state = 'running'
     AND GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()
   ```
   - 仅在 `lifespan` 启动时于 `migrate()` 之后调用一次，无常驻后台扫表任务。

---

## 3. 验收标准与测试矩阵

| AC | 验证目标 | 测试文件与用例 | 执行命令 |
|---|---|---|---|
| **AC-1** | `execute_action` 返回契约与最小故障分类（正常命中/0 命中/不可重试/可重试/不向上抛） | 新增 `backend/tests/unit/test_actions.py`：覆盖 `search_passages`/`list_documents`/`search_in_docs` 正常与 0 命中、未知动作类型、非法参数、超时、连接/psycopg 故障、ModelRequestError/ModelUnavailableError、未知异常兜底 | `cd backend && uv run pytest tests/unit/test_actions.py` |
| **AC-2** | Adaptive/Agentic 异常脱敏（不含 DSN/SQL/敏感片段）+ 2 条基线用例更新 | 更新 `backend/tests/unit/test_agent_subgraphs.py` 中 `test_adaptive_retry_failure_keeps_degraded_lane_and_marks_partial` 与 `test_adaptive_single_lane_exception_degrades_without_breaking_others`；新增含敏感标记异常的 Adaptive/Agentic 与 `project_trace` 脱敏断言 | `cd backend && uv run pytest tests/unit/test_agent_subgraphs.py` |
| **AC-3** | `agentic_tool` 入口超时复核、连续失败达到 `AGENTIC_TOOL_FAILURE_LIMIT=2` 熔断、不可重试第 1 次熔断、成功后计数清零 | `backend/tests/unit/test_agent_subgraphs.py` 新增 4 条 Agentic 工具超时与熔断单测 | `cd backend && uv run pytest tests/unit/test_agent_subgraphs.py` |
| **AC-4** | 证据保留 + `partial=True` + 脱敏 `coverage_gaps`；审计 `refuse`/`clarify` 优先；全故障 0 命中走 `tool_unavailable` → `reply_fixed` → `done`；混合 0 命中走 `no_evidence` | `backend/tests/unit/test_agent_subgraphs.py` 新增 4 条审计分支单测；`backend/tests/unit/test_agent_graph.py` 新增主图 `execute_agentic → after_agentic → reply_fixed → format_response` 端到端单测，断言 `TOOL_UNAVAILABLE_REPLY`、`citations=[]`、`partial=False` | `cd backend && uv run pytest tests/unit/test_agent_subgraphs.py tests/unit/test_agent_graph.py` |
| **AC-5** | v5 迁移幂等、新增 `lease_expires_at TIMESTAMPTZ NULL` 列与 `WHERE state = 'running'` 部分索引、`running_lock` 约束与存量数据无损 | 更新 `backend/tests/integration/test_migrate.py`：校验 `schema_migrations` 含版本 5、`information_schema.columns` 中 `lease_expires_at` 可空、`pg_indexes` 含部分索引、`pg_constraint` 含 `running_lock` | `cd backend && uv run pytest tests/integration/test_migrate.py` |
| **AC-6** | `Settings` 默认 `60/15/900`、环境变量覆盖、非正整数与 `heartbeat_interval < lease_ttl <= lease_max` 边界校验抛 `ConfigError` | 更新 `backend/tests/unit/test_config.py`：新增租约默认值、覆盖值、非法值与 `.env.example` 存在性校验 | `cd backend && uv run pytest tests/unit/test_config.py` |
| **AC-7** | 进程级唯一 `LeaseKeeper` 随 `lifespan` 启停、批量续租推进 `lease_expires_at` 且 `updated_at` 与 `list_visible` 排序不变、超硬上限停续租、`release` 注销并清空 `lease_expires_at` | 新增 `backend/tests/integration/test_chat_session_lease.py`（配合短 TTL/心跳/硬上限参数，如 `ttl=2s, heartbeat=1s, max=2s` 或 monkeypatch clock） | `cd backend && uv run pytest tests/integration/test_chat_session_lease.py` |
| **AC-8** | 三类过期样本（显式过期、`lease_expires_at IS NULL`、回滚陈旧租约）在 `_resume`/`authorize_read`/`begin_delete` 均 CAS 回收不返 `409`；未过期仍返 `409`；`authorize_read` 读 `ready` 不加 `FOR UPDATE` | `backend/tests/integration/test_chat_session_lease.py`：覆盖三类样本 × 三条 HTTP/服务路径、未过期 `409`、以及 `authorize_read` 读 `ready` 的 SQL/事务无锁校验 | `cd backend && uv run pytest tests/integration/test_chat_session_lease.py` |
| **AC-9** | `lifespan` 启动执行 `recover_stale` 一次：过期 `running` 回收为 `ready` 并清空 `active_request_id`/`lease_expires_at`，未过期 `running` 保持不变 | `backend/tests/integration/test_chat_session_lease.py`：预置过期与未过期两条 `running` 行后进入 `TestClient(app)` 触发 `lifespan` 并查库断言 | `cd backend && uv run pytest tests/integration/test_chat_session_lease.py` |
| **AC-10** | 文档同步与前端/`public.py` 零改动 | 人工/命令核对 `git diff --stat`：`decisions.md`、`README.md`、`.env.example` 已更新，`frontend/` 与 `api/admin/public.py` 无改动 | `git diff --stat` |
| **AC-11** | 后端 lint、format 与全量单测+集成测试全绿（确保配置本机 `DATABASE_URL` 且集成测试未 skip） | 全量校验 | `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest` |
| **AC-12** | **(post-merge)** 部署后实库 `ingest_bge_m3_1024` v5 迁移与启动清扫只读核验 | 合并部署后执行只读 SQL 检查 `schema_migrations`、`chat_sessions` 列/索引/约束，并查看启动日志确认 `recover_stale` 无报错 | 见部署核验 SQL（post-merge） |

---

## 4. 风险与回滚策略

1. **数据库迁移回滚兼容性（v5）**：
   - v5 仅新增可空列 `lease_expires_at` 与部分索引，不改写存量列和 `running_lock` 约束。
   - 若应用回滚到 v4 代码：旧代码 `INSERT`/`UPDATE` 不引用 `lease_expires_at`（默认保持 `NULL`），可正常运行；待后续重新升级至 v5 时，`GREATEST(lease_expires_at, updated_at + TTL) < NOW()` 会自动按 `updated_at + TTL` 兼容处理旧代码写入的行及回滚残留的陈旧租约。
   - 如确需彻底回退库结构（仅在停服且经主人确认后执行，严禁擅自操作业务 schema），可按需 `DROP INDEX` / `ALTER TABLE DROP COLUMN lease_expires_at` 并删除 `schema_migrations` 版本 `5` 记录。
2. **并发与长请求边界**：
   - 本方案不引入 SQL fencing token，也不承诺新旧版本实例滚动混跑期间保护旧实例在途长请求（与 `docs/architecture/identity-access/rollout.md` 一致）。
   - 默认参数 `TTL=60s`、`heartbeat=15s`（约 4 次心跳容错）、硬上限 `900s`，在正常单进程部署下既避免误杀长问答，又保证卡死请求最迟 15 分钟 + 60 秒后可自动解锁。
3. **测试前置与隔离**：
   - 集成测试严格仅使用 `ingest_test_*` 临时 schema，不触碰 `ingest_bge_m3_1024`。
   - 实施阶段若本机 PostgreSQL 运行在 `/tmp` socket，运行集成测试时需放开数据库访问并设置 `DATABASE_URL`，确保 AC-5/7/8/9/11 真实执行而非 skip。
