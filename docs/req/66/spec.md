ui: false

# 需求 66：Agentic 工具异常安全降级与对话会话租约自动回收

- Issue：[Agile-Spark/nexa-agent#66](https://github.com/Agile-Spark/nexa-agent/issues/66)
- 基准分支：`main`
- 需求分级：`high`（涉及 `approval_required_paths` 中的 `backend/src/rag_agent/infrastructure/db/` 与 v5 数据库迁移）
- 界面标记说明：`ui: false`（全工具故障且 0 命中采用内部 `fixed_reply="tool_unavailable"` + 固定中文文案，走既有 `done` 事件返回，不新增 SSE `error` 事件，前端零改动）。

## 背景与目标

当前系统已完成 LangGraph 主图与 Adaptive / Agentic 隔离子图重构及个人会话隔离，但在企业级生产稳定性上存在两处高优先级隐患：

1. **工具调用异常缺少统一脱敏边界与 Agentic 降级熔断**：
   - `backend/src/rag_agent/agent/nodes/agentic.py` 中 `agentic_tool` 直接调用 `run_action`，无异常捕获；单次检索/工具异常会直接中断整条图执行并丢弃前序已收集的有效证据。
   - `backend/src/rag_agent/agent/nodes/adaptive.py` 中 `adaptive_run_action` 虽有异常捕获，但会将原始 `type(exc).__name__: exc` 写入 `lane["error"]` 与轨迹 `reason`，经 `project_trace` 存在泄露底层 SQL/DSN/异常细节的风险。
2. **进程崩溃或异常重启后 `chat_sessions.state = 'running'` 永久锁死 `409`**：
   - `backend/src/rag_agent/agent/chat_sessions.py` 中的 `recover_running` 为未调用死代码；当服务进程 OOM、崩溃或异常重启时，在途会话会永久滞留在 `state = 'running'`，导致 `_resume`、`authorize_read`、`begin_delete` 持续返回 `409 Conflict`。

**目标**：以单 PR 完成两项稳定性治理：
- 在 `tools/actions.py` 收口统一且脱敏的动作执行边界 `execute_action`，为 Adaptive 与 Agentic 共用；为 `agentic_tool` 补齐超时复核、最小故障分类、连续失败熔断与已有证据保留，并显式区分「工具不可用（`tool_unavailable`）」与「知识库无证据（`no_evidence`）」。
- 通过 v5 纯增量可空租约列 `lease_expires_at`、进程级单守护线程 `LeaseKeeper`（带单请求最大续租硬上限）、`GREATEST` 兼容过期判定、三路径按需 CAS 懒回收与 `lifespan` 启动清扫，消除崩溃后的永久 `409` 同时避免误杀正常长耗时请求，并同步更新身份与会话架构文档。

## 范围 / 不做什么

### 范围

允许改动的路径：
- `backend/src/rag_agent/agent/planning/types.py`：新增连续工具失败熔断阈值常量 `AGENTIC_TOOL_FAILURE_LIMIT = 2`。
- `backend/src/rag_agent/agent/tools/actions.py`：新增统一 `execute_action` 执行边界与最小故障分类脱敏映射。
- `backend/src/rag_agent/agent/nodes/adaptive.py`：`adaptive_run_action` 接入 `execute_action`，改为写入脱敏 `error_code`。
- `backend/src/rag_agent/agent/nodes/agentic.py` 与 `backend/src/rag_agent/agent/graphs/agentic.py`：`agentic_tool` 超时复核、接入 `execute_action`、脱敏 `tool_errors` 与 `observations`、熔断状态与条件边直转 `agentic_audit`；`agentic_audit` 按优先级处理证据保留、`partial`、`coverage_gaps` 与 `tool_unavailable`。
- `backend/src/rag_agent/agent/routers/__init__.py`：调整 `after_agentic` 路由，确保 `tool_unavailable` 正确路由至 `reply_fixed`。
- `backend/src/rag_agent/rag/generation/prompts.py` 与 `backend/src/rag_agent/agent/nodes/bypass.py`：新增 `TOOL_UNAVAILABLE_REPLY` 固定中文文案，并在 `reply_fixed` 中映射 `fixed_reply == "tool_unavailable"`。
- `backend/src/rag_agent/infrastructure/db/migrate.py`：追加 v5 增量迁移（`chat_sessions.lease_expires_at TIMESTAMPTZ NULL` 及 `WHERE state = 'running'` 部分索引）。
- `backend/src/rag_agent/config/settings.py` 与 `backend/.env.example`：新增租约 TTL、心跳周期、单请求硬上限配置项、校验规则及示例注释。
- `backend/src/rag_agent/agent/chat_sessions.py`：实现进程级单守护线程 `LeaseKeeper`、`begin`/`_create`/`_resume`/`release` 租约读写与注册注销、`GREATEST` 过期判定谓词、`_resume`/`authorize_read`/`begin_delete` 三路径按需 CAS 懒回收及 `recover_stale` 启动清扫。
- `backend/src/api/admin/app.py` 与 `backend/src/api/admin/routers/chat.py`：在 `app.state`（`lifespan`）托管 `LeaseKeeper` 启停与启动 `recover_stale` 一次清扫，并在 `_sessions(request)` 中将 `LeaseKeeper` 与租约配置注入 `ChatSessionService`。
- `backend/tests/`：更新 `tests/unit/test_agent_subgraphs.py` 中 2 条既有断言，并补充动作执行脱敏、Agentic 降级熔断、配置校验、v5 迁移、租约心跳与三路径回收的单测与集成测试。
- `docs/requirements/identity-access/decisions.md` 与 `docs/architecture/identity-access/README.md`：同步更新决策记录（取代 D3-A）与架构设计说明。

### 不做什么

- 不改动 `frontend/` 任何代码或依赖，不新增 SSE `error` 事件类型（`api/admin/public.py` 不投影 `fixed_reply`）。
- 不做全链路同步转异步重构（`graph.stream` / `PostgresSaver` 异步化单独立项）。
- 不做 LangGraph checkpoint 断点续跑或 SQL 级 fencing token（在 `durability="exit"` 下只保证会话不永久 `409`，不承诺强取消同步阻塞线程或阻止极端误回收后的旧请求晚写）。
- 不引入常驻独立 sweeper 进程、定时清扫任务或独立请求租约表。
- 不承诺新旧版本实例滚动混跑期间保护旧实例在途长请求（与 `docs/architecture/identity-access/rollout.md` 一致）。
- 不改动 `clarify` / HITL 多轮状态机，不改动 `chat_sessions` 既有 `running_lock` CHECK 约束。

## 已确认结论与设计假设

以下为 Intake 阶段经主人确认的全部 5 项拍板结论，方案与实现须严格遵守：

1. **Q1（全工具故障且 0 命中对外形态）**：采用内部 `fixed_reply="tool_unavailable"` + 固定中文文案（`检索服务暂不可用，请稍后重试。`），走正常 `done` 回答（`evidence_sufficient=False`、`partial=False`、`citations=[]`），不新增 SSE `error` 事件，前端零改动；调整 `after_agentic` 路由使其正确路由到 `reply_fixed`（`public.py` 维持现状，不投影 `fixed_reply`）。
2. **Q2（统一 `execute_action` 与 Adaptive 脱敏）**：在 `backend/src/rag_agent/agent/tools/actions.py` 收口统一 `execute_action`，返回 `{ok, hits, documents, error_code, retryable}`；`adaptive_run_action` 同步改为写入脱敏 `error_code`，并更新 `tests/unit/test_agent_subgraphs.py` 中 2 条断言原始异常文本的用例（`test_adaptive_retry_failure_keeps_degraded_lane_and_marks_partial`、`test_adaptive_single_lane_exception_degrades_without_breaking_others`）。
3. **Q3（租约参数默认值与兼容范围）**：默认租约 `TTL = 60s`、心跳周期 `15s`、单请求最大续租硬上限 `900s`（`15min`），均纳入 `Settings` 可配；兼容目标明确为「旧行 `lease_expires_at IS NULL` 与回滚后陈旧租约均按 `GREATEST(lease_expires_at, updated_at + TTL) < NOW()` 判定」，不承诺新旧版本滚动混跑在途长请求。
4. **Q4（审计拒绝与混合失败优先级）**：审计结论优先——若已有 `hits` 但 `agentic_audit` 判 `refuse`/`clarify`，保持 `no_evidence`/`clarify` 与 `partial=False`（仅内部/trace 记录脱敏 `tool_errors`）；仅当审计允许作答（`sufficient`/`partial`）时才因工具失败置 `partial=True` 并写 `coverage_gaps`。仅当**全部已执行工具均故障且 `hits=[]`** 时才判 `tool_unavailable`；若存在正常执行返回 0 命中的工具调用，即使同时有其他工具故障，仍按 `no_evidence` 处理。
5. **Q5（`LeaseKeeper` 宿主、故障分类与单 PR）**：在单进程部署前提下，因 `ChatSessionService` 在 `routers/chat.py` 每请求新建，将 `LeaseKeeper` 提升至 `app.state`（`lifespan` 启停）并注入 `ChatSessionService`；`begin`/`_create`/`_resume` 写入 `lease_expires_at`，`release` 清空；定义最小故障分类与连续失败阈值常量 `AGENTIC_TOOL_FAILURE_LIMIT = 2`；全部变更合并为单 PR 交付。

## 功能与行为规格

### 1. 统一动作执行边界与故障脱敏（`tools/actions.py`）

1. **统一入口 `execute_action`**：
   - 签名：`execute_action(deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K) -> dict[str, Any]`。
   - 返回固定结构：
     ```python
     {
         "ok": bool,          # 正常执行且命中非空为 True；正常 0 命中或失败为 False
         "hits": list[dict],  # 命中列表；失败时为 []
         "documents": list[dict],  # list_documents 结果；其他动作或失败时为 []
         "error_code": str | None, # 正常执行（含 0 命中）为 None；失败时为封闭枚举字符串
         "retryable": bool,   # 正常执行为 False；失败时按分类表取值
     }
     ```
   - 正常执行时（包括 `hits == []` 的合法 0 命中）`error_code` 为 `None`。
2. **最小故障分类与脱敏约束**：
   - **不可重试（`retryable = False`）**：
     - 未知动作类型（`action.get("type")` 不在 `ACTION_TYPES` 中）：`error_code = "invalid_action_type"`。
     - 非法动作参数（如 `ValueError`、`TypeError`、`KeyError` 或动作入参结构不合法）：`error_code = "invalid_action_params"`。
     - 模型请求被拒绝/未注册（`ModelRequestError`、`ModelNotRegisteredError`）：`error_code = "model_request_error"`。
   - **可重试（`retryable = True`）**：
     - 超时（`TimeoutError`）：`error_code = "tool_timeout"`。
     - 模型/Embedding 不可用或网关瞬时故障（`ModelUnavailableError`、`ModelResponseError`、`ModelGatewayError`）：`error_code = "embedding_unavailable"`。
     - 连接/网络/数据库瞬时故障（`ConnectionError`、`OSError`、`psycopg.OperationalError` / `psycopg.InterfaceError`）：`error_code = "tool_connection_error"`。
     - 其他未分类异常（兜底）：`error_code = "tool_execution_error"`。
   - **严禁透传原文**：`execute_action` 捕获所有受控异常后，只返回上述封闭枚举 `error_code`，不得将原始 `str(exc)`、堆栈、SQL、DSN 或凭据拼入返回值、`observations`、`lane["error"]`、`coverage_gaps` 或 `trace.steps[].reason`。
3. **Adaptive 接入（`nodes/adaptive.py`）**：
   - `adaptive_run_action` 改为调用 `execute_action`。
   - 当 `result["error_code"]` 非空时：设置 `lane["error"] = result["error_code"]`，以脱敏文案（包含 `action_id`、`action_type` 与 `error_code`，不含原始异常文本）调用 `degraded({"round_lanes": [lane]}, reason)` 返回。
   - 当 `result["error_code"] is None` 时：按正常路径写回 `lane["ok"]` 与 `lane["hits"]`。

### 2. Agentic 异常降级、熔断与 0 命中语义（`nodes/agentic.py`、`graphs/agentic.py`、`routers/__init__.py`、`nodes/bypass.py`）

1. **状态与常量**：
   - `planning/types.py` 定义 `AGENTIC_TOOL_FAILURE_LIMIT = 2`。
   - `AgenticState` 新增私有状态字段：`consecutive_tool_failures: int`、`tool_errors: list[dict[str, Any]]`、`tool_successes: int`（用于精确区分「全工具故障」与「存在正常 0 命中工具」）。
   - `nodes/agentic.py` 新增停止原因常量 `STOP_TOOL_ERROR = "tool_error"`。
2. **`agentic_tool` 执行与熔断逻辑**：
   - **入口超时复核**：读取 `deadline_at`，若 `deadline_at > 0 and time.time() >= deadline_at`，不执行工具，立即清空 `pending_action = None`，设置 `stop_reason = STOP_TIMEOUT`，由条件边直转 `agentic_audit`。
   - **正常返回（`result["error_code"] is None`）**：
     - 合并去重 `hits` 与 `seen_chunks`，追加正常 `_observe(...)` 至 `observations`；
     - `consecutive_tool_failures = 0`、`tool_successes += 1`、`pending_action = None`、`stop_reason = ""`。
   - **工具失败（`result["error_code"] is not None`）**：
     - 清空 `pending_action = None`，不抛出异常，完整保留已累计的 `hits` 与 `seen_chunks`；
     - `consecutive_tool_failures += 1`；
     - 向 `tool_errors` 追加脱敏记录 `{"tool": action_type, "error_code": error_code, "retryable": retryable}`；
     - 向 `observations` 追加脱敏观察文本（仅含工具名与 `error_code`，例如 `{action_type} 执行失败（{error_code}）`）；
     - 若 `not retryable` 或 `consecutive_tool_failures >= AGENTIC_TOOL_FAILURE_LIMIT`，设置 `stop_reason = STOP_TOOL_ERROR` 触发熔断；
     - 通过 `degraded(update, reason)` 在轨迹步骤中记录脱敏降级原因（仅含工具名与 `error_code`）。
   - **子图边调整（`graphs/agentic.py`）**：将 `agentic_tool → agentic_decide` 无条件边改为条件边 `after_agentic_tool`：若 `state.get("stop_reason")` 非空则直达 `agentic_audit`，否则回 `agentic_decide`。
3. **`agentic_audit` 优先级与路由**：
   - 设 `tool_errors = list(state.get("tool_errors") or [])`，`tool_successes = int(state.get("tool_successes") or 0)`，`hits = list(state.get("hits") or [])`。
   - **分支 A（全工具故障且 0 命中）**：当 `not hits and bool(tool_errors) and tool_successes == 0` 时：
     - 判定为工具不可用：设置 `evidence_sufficient = False`、`partial = False`、`fixed_reply = "tool_unavailable"`、`next_action = "tool_unavailable"`、`reranked_results = []`，审计摘要与轨迹保留脱敏 `tool_errors` 计数/错误码。
   - **分支 B（其他情况：已有 hits，或存在正常 0 命中工具，或未发生工具故障）**：
     - 正常调用 `audit_evidence(...)`；
     - 若 `audit["next_action"] in ("refuse", "clarify")`：**审计结论优先**，保持 `evidence_sufficient = False`、`partial = False`、`fixed_reply = "no_evidence"`（或 `"clarify"`），不因 `tool_errors` 改写为 `partial=True` 或 `tool_unavailable`；
     - 若 `audit["verdict"] in ("sufficient", "partial")` 且存在 `tool_errors`：保留已有 `hits`，强制置 `partial = True`，并向 `coverage_gaps` 追加脱敏的工具降级缺口说明（去重）。
4. **主图路由与固定回复**：
   - `routers/__init__.py` 的 `after_agentic`：当 `next_action in ("refuse", "clarify", "tool_unavailable")`（或 `fixed_reply` 非空）时路由至 `reply_fixed`，否则路由至 `assemble_context`。
   - `prompts.py` 新增 `TOOL_UNAVAILABLE_REPLY = "检索服务暂不可用，请稍后重试。"`；`nodes/bypass.py` 的 `reply_fixed` 在 `reason == "tool_unavailable"` 时输出 `TOOL_UNAVAILABLE_REPLY`，返回 `citations = []`、`evidence_sufficient = False`、`fixed_reply = "tool_unavailable"`，走正常 `format_response → done` 流程。

### 3. 数据库 v5 迁移与租约配置（`migrate.py`、`settings.py`）

1. **v5 增量迁移（`backend/src/rag_agent/infrastructure/db/migrate.py`）**：
   - 追加版本 `5`（`_v5_chat_session_lease`）：
     - `ALTER TABLE {schema}.chat_sessions ADD COLUMN lease_expires_at TIMESTAMPTZ NULL`
     - `CREATE INDEX {schema}_chat_sessions_running_lease_idx ON {schema}.chat_sessions (lease_expires_at) WHERE state = 'running'`
   - 不修改既有 `{schema}_chat_sessions_running_lock` CHECK 约束，不改写存量数据。
2. **可配置租约参数（`backend/src/rag_agent/config/settings.py`）**：
   - `chat_session_lease_ttl_seconds: int = 60`（环境变量 `RAG_CHAT_SESSION_LEASE_TTL_SECONDS`）
   - `chat_session_heartbeat_interval_seconds: int = 15`（环境变量 `RAG_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS`）
   - `chat_session_lease_max_seconds: int = 900`（环境变量 `RAG_CHAT_SESSION_LEASE_MAX_SECONDS`）
   - 校验规则：三者均为正整数，且必须满足 `heartbeat_interval < lease_ttl <= lease_max`，不满足时抛出 `ConfigError`。
   - 同步在 `backend/.env.example` 中补充上述 3 个可选变量的注释说明。

### 4. 进程级单守护线程 `LeaseKeeper` 与三路径按需回收（`chat_sessions.py`、`app.py`、`routers/chat.py`）

1. **统一过期判定谓词**：
   - 过期条件固定为：`GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()`（其中参数为 `lease_ttl_seconds`）。
   - PostgreSQL `GREATEST` 忽略 `NULL`：旧行 `lease_expires_at IS NULL` 等价于 `updated_at + TTL < NOW()`；回滚后新行带陈旧 `lease_expires_at` 也能按两者较晚时间正确判定。
2. **`LeaseKeeper`（进程级单守护线程）**：
   - 在 `api/admin/app.py` 的 `lifespan` 启动时创建并启动唯一 `LeaseKeeper` 实例，挂载于 `app.state.lease_keeper`，关闭时调用 `stop()` 优雅退出线程。
   - `routers/chat.py` 的 `_sessions(request)` 将 `app.state.lease_keeper` 与 `settings` 租约参数注入 `ChatSessionService`。
   - 内部以线程锁维护活跃注册表 `(session_id, request_id) -> hard_deadline_monotonic`：
     - `register(session_id, request_id)`：记录 `hard_deadline = time.monotonic() + lease_max_seconds`；
     - `unregister(session_id, request_id)`：移除记录。
   - 守护线程每 `heartbeat_interval_seconds` 唤醒一次（通过 `threading.Event.wait` 支持立即停机）：
     - 过滤并移除已超过 `hard_deadline` 的条目（不再为其续租，允许其自然过期被回收）；
     - 对其余活跃条目在单次数据库连接中批量执行：
       ```sql
       UPDATE {schema}.chat_sessions
       SET lease_expires_at = NOW() + make_interval(secs => %s)
       WHERE session_id = %s AND state = 'running' AND active_request_id = %s
       ```
     - **严禁更新 `updated_at`**，避免污染 `list_visible` 排序与 `(owner_id, updated_at DESC, session_id DESC)` 索引写放大。
     - 单轮续租数据库异常只记 warning 日志，不导致守护线程退出。
3. **`begin` / `release` 租约联动**：
   - `_create`：`INSERT` 写入 `lease_expires_at = NOW() + make_interval(secs => %s)`；
   - `_resume`：`UPDATE` 写入 `state = 'running', active_request_id = %s, lease_expires_at = NOW() + make_interval(secs => %s), updated_at = NOW()`；
   - `begin` 事务 `commit()` 成功后调用 `lease_keeper.register(chat.session_id, chat.request_id)`；
   - `release` 先调用 `lease_keeper.unregister(chat.session_id, chat.request_id)`，再将 `lease_expires_at = NULL`（`ready` 与未开始新建回退 `deleted` 均清空）。
4. **三路径按需 CAS 懒回收**：
   - **`_resume`**：在现有 `SELECT ... FOR UPDATE` 事务内，若 `row["state"] == "running"`：
     - 若满足过期谓词，在同一连接/事务内按 `session_id + owner_id + active_request_id` CAS 更新（先回收或直接原子接管为新 `request_id` 与新 `lease_expires_at`），继续续问而不返回 `409`；
     - 若未过期，维持抛出 `ConflictError`（`409`）。
   - **`begin_delete`**：在现有 `SELECT ... FOR UPDATE` 事务内，若 `row["state"] == "running"`：
     - 若满足过期谓词，在同一连接/事务内按 `session_id + owner_id + active_request_id` CAS 将状态推进为 `deleting`（同时清空 `active_request_id = NULL, lease_expires_at = NULL, title = ''`），继续删除流程而不返回 `409`；
     - 若未过期，维持抛出 `ConflictError`（`409`）。
   - **`authorize_read`**：先通过只读查询读取 `state` 及是否过期：
     - 若 `state == "ready"`：直接返回授权，**不开启写事务、不加 `FOR UPDATE` 锁**，保证读热路径零写放大；
     - 若 `state == "running"` 且未过期：直接抛 `ConflictError`（`409`）；
     - 若 `state == "running"` 且满足过期谓词：再进入 `FOR UPDATE` 短写事务复核 `state == "running"`、过期谓词及 `active_request_id`，按 CAS 回收为 `state = 'ready', active_request_id = NULL, lease_expires_at = NULL` 并提交后返回授权（若复核发现已被新请求接管且未过期，则抛 `ConflictError`）。
5. **启动清扫一次（`recover_stale`）**：
   - `ChatSessionService.recover_stale()` 执行单条 SQL 批量将满足 `state = 'running' AND GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()` 的会话更新为 `state = 'ready', active_request_id = NULL, lease_expires_at = NULL`，返回回收行数。
   - `api/admin/app.py` 的 `lifespan` 在 `migrate` 之后调用一次 `recover_stale()`，不引入常驻后台扫表任务。

### 5. 文档同步

- `docs/requirements/identity-access/decisions.md`：更新架构决策表，取代旧决策 `D3-A`（明确由「异常占用人工恢复」演进为「租约心跳 + 过期懒回收与启动清扫自动恢复」，仍保留单会话互斥 `409` 与不同会话并发）。
- `docs/architecture/identity-access/README.md`：同步更新 §3 `chat_sessions` 表结构（补充 `lease_expires_at`）、§6.2 异常恢复机制与 §9 决策表（取代 `D3-A`），保持与 `rollout.md` 一致（不承诺新旧版本滚动混跑）。

## 验收标准

- **AC-1（统一 `execute_action` 边界与最小故障分类）**：在 `backend/` 运行单元测试验证 `rag_agent.agent.tools.actions.execute_action`：(1) 正常命中返回 `{ok: True, hits: [...], documents: [...], error_code: None, retryable: False}`，正常 0 命中返回 `{ok: False, hits: [], documents: [], error_code: None, retryable: False}`；(2) 未知动作类型与非法参数返回 `retryable=False` 与对应封闭 `error_code`；(3) 超时、连接/数据库故障、Embedding/网关故障返回 `retryable=True` 与对应封闭 `error_code`，且均不向上抛未捕获异常。
- **AC-2（Adaptive 与 Agentic 异常脱敏及基线用例更新）**：运行 `cd backend && uv run pytest tests/unit/test_agent_subgraphs.py`，确认：(1) 注入含敏感标记（如伪造 DSN/SQL/密码片段）的异常时，`adaptive_run_action` 的 `lane["error"]`、`agentic_tool` 的 `observations` / `tool_errors` 以及 `project_trace` 输出中均不包含原始异常文本、堆栈、SQL 或 DSN；(2) `test_adaptive_retry_failure_keeps_degraded_lane_and_marks_partial` 与 `test_adaptive_single_lane_exception_degrades_without_breaking_others` 已同步更新为断言脱敏 `error_code` 并全部通过。
- **AC-3（`agentic_tool` 超时复核与熔断）**：在 `backend/` 运行 Agentic 子图单元测试验证：(1) `agentic_tool` 入口检测到 `time.time() >= deadline_at` 时不执行工具，直接清空 `pending_action` 并以 `STOP_TIMEOUT` 转入 `agentic_audit`；(2) 连续可重试工具失败达到 `AGENTIC_TOOL_FAILURE_LIMIT`（默认 `2` 次）时立即熔断并直转 `agentic_audit`，不再返回 `agentic_decide` 空转至 `MAX_AGENTIC_TOOLS`；(3) 遇到 `retryable=False` 的不可重试故障时，第 `1` 次失败即熔断直转 `agentic_audit`；(4) 失败后若后续某次工具正常执行，连续失败计数清零。
- **AC-4（证据保留、审计优先与 `tool_unavailable` 语义）**：在 `backend/` 运行单元与主图测试验证以下 4 种分支：(1) 前序步骤已收集有效 `hits` 后工具故障，且 `agentic_audit` 允许作答时，不中断图执行，保留已有 `hits`，输出 `partial=True` 并写入脱敏 `coverage_gaps`；(2) 已有 `hits` 但 `agentic_audit` 判 `refuse` 或 `clarify` 时，审计结论优先，保持 `fixed_reply="no_evidence"` / `"clarify"` 且 `partial=False`；(3) 全部已执行工具均故障且 `hits=[]` 时，`agentic_audit` 置 `fixed_reply="tool_unavailable"`、`evidence_sufficient=False`、`partial=False`，经 `after_agentic` 路由到 `reply_fixed`，通过正常 `done` 事件返回固定中文文案「检索服务暂不可用，请稍后重试。」且 `citations=[]`；(4) 混合场景（存在至少一次正常返回 0 命中的工具，同时另有工具故障，且 `hits=[]`）按 `no_evidence` 处理而非 `tool_unavailable`。
- **AC-5（v5 增量迁移与向后兼容）**：在配置 `DATABASE_URL` 的环境中运行 `cd backend && uv run pytest tests/integration/test_migrate.py`，确认：(1) `migrate` 幂等应用版本 `5`；(2) `chat_sessions` 表新增可空列 `lease_expires_at TIMESTAMPTZ` 及 `WHERE state = 'running'` 部分索引；(3) 既有 `running_lock` CHECK 约束保持不变，已有测试数据不受破坏。
- **AC-6（租约配置项与参数校验）**：运行 `cd backend && uv run pytest tests/unit/test_config.py`，确认 `Settings` 默认提供 `TTL=60s`、心跳周期 `15s`、硬上限 `900s`，支持环境变量覆盖，且当值为非正数或违反 `heartbeat_interval < lease_ttl <= lease_max` 时抛出 `ConfigError`。
- **AC-7（进程级单守护线程 `LeaseKeeper` 续租与硬上限）**：运行集成/单元测试验证：(1) `create_app` 在 `lifespan` 启停唯一进程级 `LeaseKeeper` 并注入 `ChatSessionService`，不会因多次请求创建多个心跳线程；(2) 活跃 `running` 会话经 `LeaseKeeper` 周期性批量续租后 `lease_expires_at` 前进，且 `updated_at` 保持不变、`list_visible` 排序不受心跳影响；(3) 当请求存活超过单请求硬上限后，`LeaseKeeper` 停止续租并移除该条目，待租约到期后可被回收；(4) `release` 执行后立即注销心跳并清空 `lease_expires_at = NULL`。
- **AC-8（三路径按需 CAS 懒回收与 `GREATEST` 谓词）**：在配置 `DATABASE_URL` 的环境中运行集成测试验证：(1) 构造 `state='running'` 且租约过期的会话（含显式过期 `lease_expires_at`、旧行 `lease_expires_at IS NULL` 且 `updated_at + TTL < NOW()`、以及回滚后陈旧租约三类样本），分别调用 `_resume`（`POST /chat`）、`authorize_read`（`GET /chat/sessions/{id}/messages`）、`begin_delete`（`DELETE /chat/sessions/{id}`），均通过 `active_request_id` CAS 自动回收并正常响应（不再返回永久 `409`）；(2) 未过期的 `running` 会话在三条路径仍返回 `409`；(3) `authorize_read` 访问 `state='ready'` 会话时不触发 `FOR UPDATE` 写事务。
- **AC-9（`lifespan` 启动清扫一次）**：在配置 `DATABASE_URL` 的环境中运行集成测试验证：预置过期与未过期两条 `state='running'` 会话后启动应用 `lifespan`，过期会话被自动回收为 `ready` 且清空 `active_request_id` 与 `lease_expires_at`，未过期会话保持 `running` 不被误杀；且系统中未引入常驻扫表进程或定时 sweeper。
- **AC-10（文档同步与前端零改动）**：核对 `git diff` 确认：(1) `docs/requirements/identity-access/decisions.md` 已更新并明确取代旧决策 `D3-A`；(2) `docs/architecture/identity-access/README.md` 已同步更新 §3、§6.2、§9；(3) `backend/.env.example` 已补充租约配置注释；(4) `frontend/` 下无任何文件改动，`backend/src/api/admin/public.py` 未投影 `fixed_reply`。
- **AC-11（后端检查与全量测试全绿）**：在 `backend/` 目录下（放开本机 PostgreSQL 连接确保集成测试实际执行而非 skip）执行 `uv run ruff check . && uv run ruff format --check . && uv run pytest`，全部命令退出码为 `0`。
- **AC-12（部署后实库 v5 迁移与启动清扫核验）**：合并并部署至目标环境后，在业务库 `ingest_bge_m3_1024` schema 执行只读核验 SQL（检查 `schema_migrations` 包含版本 `5`、`chat_sessions` 存在 `lease_expires_at` 列与 `WHERE state = 'running'` 部分索引、`running_lock` 约束完整），并检查应用启动日志确认 `lifespan` 启动 `recover_stale` 执行无报错且历史遗留过期 `running` 会话已自动清零 `(post-merge)`。

## 待确认问题

无。Intake 阶段的 5 项待拍板问题（Q1–Q5）均已获用户全部确认采纳，所有行为边界、默认参数、故障分类与文档同步范围均已在本 spec 中明确落地。
