risk: high

# 实现方案：需求 72 — 客户端断连 Token / `cancelled` 审计补记与 Checkpoint 存储瘦身

- 对应规格：[docs/req/72/spec.md](spec.md)（`ui: false`）
- 对应 Issue：[Agile-Spark/nexa-agent#72](https://github.com/Agile-Spark/nexa-agent/issues/72)
- 风险级别：`high`（涉及 `.devflow/project.yaml` 中 `approval_required_paths` 下的 `backend/src/rag_agent/infrastructure/db/migrate.py` 数据库约束迁移，以及聊天 SSE 断连收尾并发时序与持久化存储格式变更）。
- 新增依赖：无（离线清理直接复用已安装的 `langgraph-checkpoint-postgres>=3.3.0` 内置 `AsyncPostgresSaver.aprune`）。

---

## 1. 总体方案与边界（严格遵循 Spec 方案 A）

1. **数据库 v6 单事务迁移**：在 `migrate.py` 末尾追加 v6 迁移，在现有 `pg_advisory_xact_lock` 单事务中将 `{schema}.agent_traces.status` 的 CHECK 约束扩展为 `('ok', 'error', 'cancelled')`。
2. **网关层请求级去重账本（`RunLedger`）与 `usage_status`**：通过 `ContextVar` 绑定单次请求的 `RunLedger`，在 `ChatModel.acomplete` 与 `AsyncLiteLLMChatStream`（含 `TracedChat` 包装）完成或流提前关闭时按 `call_id` 幂等入账，明确区分 `usage_status`（`reported` | `estimated` | `unknown`）。
3. **断连补记、防覆写与路由 `shield` 有界收尾顺序**：
   - `runtime.astream_chat` 在取消清理时先 `await graph_stream.aclose()` 触发在途流估算入账，再合并 `flush_all_pending()` 与账本未入步记录（按 `call_id` 去重）；首帧前无模型消耗且无已完成步骤时不写轨迹行，否则有界超时（2s）落库 `status='cancelled'`、`error=NULL`；
   - `TraceStore._insert` 增加 `WHERE ... AND {schema}.agent_traces.status <> 'ok'` 守卫防止尾帧断连覆写已落库成功轨迹，`_USAGE_SELECT` 对 `usage_status='unknown'` 不误标 `usage_recorded=true`；
   - `routers/chat.py` 的 `shield` 收尾严格按序执行：**有界超时（2s）补记轨迹 → `LeaseKeeper.unregister` → `sessions.release()`**（最后释放 `chat_semaphore`）。
4. **Checkpointer 单点白名单瘦身（方案 A）**：保留 `CompletedTurnSaver` 的每请求缓冲、取消/异常丢弃与原子提交职责不变；新增独立 `SlimCheckpointSaver(AsyncPostgresSaver)` 子类，覆写 `aput` 同步过滤 `channel_values`、`channel_versions` 与 `new_versions`（仅保留 `messages` 与 LangGraph 内部控制通道），并让 `aopen_checkpointer` 与 `acheckpoint_transaction` 返回同类实例。
5. **离线幂等清理 CLI**：新增 `rag_agent.agent.prune_checkpoints` 命令行模块，复用 `AsyncPostgresSaver.aprune(thread_ids, strategy="keep_latest")`，支持 `--schema`、`--database-url`、`--thread-id`、`--batch-size`、`--dry-run`、默认排除 `running` 会话及 `SerializationFailure` / `DeadlockDetected` 重试；不在代码 PR 中执行 `ingest_bge_m3_1024` 存量清理（留作 post-merge AC-9）。
6. **前端轻量类型适配**：仅扩展 `frontend/src/lib/api.ts` 中 `SessionUsageTurn.status` 与 `TraceRecord.status` 联合类型加入 `"cancelled"`，不改 `ChatPage.tsx` 及其他前端文件；不改 `backend/src/api/admin/public.py`。

---

## 2. 分步骤改动清单与涉及文件

按依赖关系自底向上分 7 步实施：

### Step 1：数据库 v6 迁移（扩展 `agent_traces.status` 约束）

- **改动文件**：`backend/src/rag_agent/infrastructure/db/migrate.py`
- **关键改动**：
  - 新增 `_v6_agent_traces_cancelled_status(cur: Cursor, schema: str) -> None` 并追加到 `MIGRATIONS` 末尾（版本 `6`，不修改 v1–v5，保持现有单事务与 `pg_advisory_xact_lock`）：
    - 通过系统目录 `pg_constraint` + `pg_attribute` 查出 `{schema}.agent_traces` 上作用在 `status` 列的现有 `CHECK` 约束（兼容旧库默认名 `agent_traces_status_check` 与显式命名），逐个 `ALTER TABLE {schema}.agent_traces DROP CONSTRAINT ...`；
    - 添加命名约束 `{schema}_agent_traces_status_check CHECK (status IN ('ok', 'error', 'cancelled'))`。
  - 验证重复调用 `migrate()` 幂等跳过版本 `6`。

### Step 2：请求级去重账本 `RunLedger` 与 `usage_status`

- **改动 / 新增文件**：
  1. `backend/src/rag_agent/model_gateway/usage.py`
  2. `backend/src/rag_agent/model_gateway/ledger.py`（新增）
  3. `backend/src/rag_agent/models/schemas.py`
  4. `backend/src/rag_agent/model_gateway/chat.py`
  5. `backend/src/rag_agent/observability/langsmith.py`
- **关键函数与数据结构**：
  - `model_gateway/usage.py`：
    - 定义 `UsageStatus = Literal["reported", "estimated", "unknown"]`；
    - 新增 `finalize_usage_with_status(model, messages, completion, reported) -> tuple[Usage, bool, UsageStatus]`：有供应商有效用量返回 `(normalized, False, "reported")`；本地 `estimate_usage` 成功且有正用量返回 `(estimated, True, "estimated")`；估算异常或全 0 返回 `(Usage(), False, "unknown")`；保持现有 `finalize_usage` 签名与返回值完全兼容。
  - `model_gateway/ledger.py`（新增）：
    - 定义 `LedgerEntry`（`call_id`, `model`, `usage`, `usage_status`, `estimated`, `completed`, `interrupted`）与 `RunLedger`（按 `call_id` 幂等 `record(...)`、保持记录顺序的 `entries()`、静态生成唯一 `new_call_id()`）；
    - 定义 `_CURRENT_LEDGER: ContextVar[RunLedger | None]`，提供 `bind_run_ledger(ledger)`（进入 `set`、退出 `reset(token)`）、`current_run_ledger()` 与 `record_current_usage(...)`。
  - `models/schemas.py`：
    - `ChatResult` 增加带默认值的可选字段 `usage_status: str = "unknown"` 与 `call_id: str | None = None`，保持现有构造调用向后兼容。
  - `model_gateway/chat.py`：
    - `ChatModel.acomplete` / `_parse_completion_response`：分配 `call_id`，调用 `finalize_usage_with_status`，向当前 `RunLedger` 幂等入账（`completed=True, interrupted=False`），并填充到 `ChatResult`。
    - `AsyncLiteLLMChatStream`：初始化时分配 `call_id`、`usage_status = "unknown"`；在 `__aiter__` 中记录是否已发起上游调用（`started_upstream`）、已产出分片 `parts` 与 `reported`，在 `finally` 中（覆盖正常结束与 `CancelledError` / `GeneratorExit` / `aclose()` 提前关闭）统一调用 `finalize_usage_with_status` 更新 `self.usage` / `self.estimated` / `self.usage_status`，只要已发起上游调用或存在分片/用量即按 `call_id` 向当前 `RunLedger` 幂等入账（正常完成 `completed=True, interrupted=False`，提前关闭 `completed=False, interrupted=True`）。
    - `AsyncChatStream` Protocol 兼容暴露 `usage` / `model` / `estimated`（以及可选的 `call_id` / `usage_status`）。
  - `observability/langsmith.py`：
    - `_TracedStream` 增加 `call_id` 与 `usage_status` 透传属性（使用 `getattr` 兼容测试替身）；
    - 核验 `_AsyncTracedChatStream.__aiter__` 在提前取消/关闭时通过 `closing_chat_stream(inner_iterator)` 必然触发内部 `AsyncLiteLLMChatStream` 的 `finally` 完成单次幂等入账，既不漏记也不重记。

### Step 3：轨迹追踪与 `TraceStore` 防覆写及用聚合守卫

- **改动文件**：
  1. `backend/src/rag_agent/agent/tracing.py`
  2. `backend/src/rag_agent/agent/nodes/route.py`
  3. `backend/src/rag_agent/agent/nodes/plan.py`
  4. `backend/src/rag_agent/agent/nodes/agentic.py`
  5. `backend/src/rag_agent/agent/nodes/answer.py`
  6. `backend/src/rag_agent/agent/nodes/bypass.py`
  7. `backend/src/rag_agent/observability/traces.py`
- **关键改动**：
  - `agent/tracing.py`：
    - 扩展 `with_usage(update, *, model, usage, estimated=False, usage_status=None, call_id=None)`：
      - 当 `usage_status` 未显式传入时自动推导（`estimated=True` → `"estimated"`；`has_usage(usage)` → `"reported"`；否则 `"unknown"`）；
      - 保留 `steps[].usage` 现有 5 个键（`model`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `estimated`）向后兼容，新增 `usage_status`（`unknown` 时各 token 为 `0`、`estimated=False`、`usage_status="unknown"`）；
      - 透传 `call_id` 供 `runtime` 去重（可放在 `_usage` 中由 `_finalize_record` 保留在步骤记录上，不破坏 `public.py` 白名单投影）。
  - `agent/nodes/{route,plan,agentic,answer,bypass}.py`：
    - 调用 `with_usage(...)` 时透传 `usage_status=getattr(..., "usage_status", None)` 与 `call_id=getattr(..., "call_id", None)`（对测试中的 `FakeChat` / `FakeStream` 安全兜底）。
  - `observability/traces.py`：
    - `TraceStore._insert`：在 `ON CONFLICT (trace_id) DO UPDATE ... WHERE ...` 末尾追加 `AND {}.agent_traces.status <> 'ok'`，确保已落库的 `ok` 轨迹绝不会被尾帧断连或迟到的 `cancelled` 补记覆写。
    - `TraceStore._USAGE_SELECT`：将 `BOOL_OR(step ? 'usage')` 调整为 `BOOL_OR(step ? 'usage' AND COALESCE(step->'usage'->>'usage_status', '') <> 'unknown')`，确保 `usage_status='unknown'` 时 `usage_recorded=False`、token 合计为 `0`，同时对历史无 `usage_status` 的记录完全向后兼容。

### Step 4：运行时断连补记与路由 `shield` 严格收尾顺序

- **改动文件**：
  1. `backend/src/rag_agent/agent/runtime.py`
  2. `backend/src/api/admin/routers/chat.py`
- **关键改动**：
  - `agent/runtime.py`：
    - 定义常量 `CANCELLED_TRACE_TIMEOUT_SECONDS = 2.0`。
    - 在 `astream_chat` 入口初始化 `ledger = RunLedger()`，通过 `bind_run_ledger(ledger)` 绑定到当前协程上下文，并在 `finally` 中 `reset` 清理；引入 `committed = False` 标记是否已进入/完成成功提交。
    - 提取 `_merge_cancelled_steps(steps, ledger)`：先合并 `flush_all_pending()`，收集已落入 `steps` 的 `call_id` 集合，将 `ledger.entries()` 中尚未在 `steps` 的条目按序补记为步骤记录（`node="llm_cancelled"`，`status="degraded"`，`reason="client_disconnected"`，`summary={"interrupted": entry.interrupted, "usage_status": entry.usage_status}`，带 `usage` 字段含 `usage_status`；`unknown` 时全 0、`estimated=False`）。
    - 在 `astream_chat` 的取消路径（`except (asyncio.CancelledError, GeneratorExit):` 或 `finally` 中检测到未完成且未走异常分支）：
      1. **先**在 `CancelScope(shield=True)` / `try ... finally` 中 `await graph_stream.aclose()`，确保在途 `AsyncLiteLLMChatStream` 触发 `finally` 完成本地估算并入账 `RunLedger`；
      2. 若 `not committed` 且 `not failed`：合并 `flush_all_pending()` 与 `ledger`；
      3. **首帧前无孤儿行防护**：若合并后的 `steps` 为空（既无已完成节点步骤，也无任何账本模型调用消耗），直接跳过写库；
      4. 否则调用 `_save_cancelled_trace(...)`（写入 `status="cancelled"`、`error=None`、`answer=None`、`steps=merged_steps`、`latency_ms=...`），并通过 `asyncio.wait_for(..., timeout=CANCELLED_TRACE_TIMEOUT_SECONDS)` 施加 2s 有界超时，超时或写库异常仅记录 warning 日志，绝不阻塞或吞掉取消语义。
  - `api/admin/routers/chat.py`：
    - 在 `_ChatResponse.__call__` 的 `finish()` 与 `do_release()` 中严格落实 **「有界超时（2s）补记轨迹 → `LeaseKeeper.unregister` → `sessions.release()`」** 顺序：
      1. 收到断连或流结束时，`stream.cancel(); disconnect.cancel()` 并等待 `stream` 完成 `aclosing` 与有界 2s 取消轨迹补记（外层增加有界保护避免流关闭本身无限挂起）；
      2. 若 `begin` 已成功拿到 `authorized`，在调用 `sessions.release(...)` **之前**显式调用 `lease_keeper.unregister(authorized.session_id, authorized.request_id)`（若存在 `lease_keeper`）；
      3. 再调用 `sessions.release(authorized, started=started)` 恢复会话为 `ready`（或 `started=False` 且 `created=True` 时软删为 `deleted`），最后 `sem.release()`。
    - 借此保证在会话状态从 `running` 释放为 `ready` 前，取消轨迹补记已完成或超时放弃，与并发 `DELETE /chat/sessions/{id}`（在 `running` 期返回 409）彻底无竞态。

### Step 5：Checkpointer 白名单瘦身（`SlimCheckpointSaver`）

- **改动文件**：`backend/src/rag_agent/agent/checkpoints.py`
- **关键改动**：
  - 定义通道白名单 `_is_retained_channel(key: str) -> bool`：
    - 保留 `"messages"`；
    - 保留 LangGraph 内部控制通道：以 `"__"` 开头、以 `"branch:"` 开头，以及 `langgraph.constants` 内的控制通道名（如 `TASKS` 等，实现时以 `langgraph.constants` 实测为准）；
    - 剔除所有其余业务瞬态字段（`vector_results`、`keyword_results`、`fused_results`、`reranked_results`、`context`、`citations`、`response`、`trace`、`trace_record`、`chitchat_attempt`、`plan`、`actions`、`evidence_audit`、`validation_result` 等）。
  - 新增 `SlimCheckpointSaver(AsyncPostgresSaver)`：
    - 覆写 `async def aput(self, config, checkpoint, metadata, new_versions) -> RunnableConfig`：
      - 构造 `checkpoint` 浅拷贝，分别按 `_is_retained_channel` 过滤 `channel_values`、`channel_versions` 以及 `new_versions`（不原地修改调用方传入的字典）；
      - 调用 `return await super().aput(config, slim_checkpoint, metadata, slim_versions)`。
  - 修改 `aopen_checkpointer`：实例化并返回 `SlimCheckpointSaver(pool)`（仍满足 `isinstance(..., AsyncPostgresSaver)`）。
  - 修改 `acheckpoint_transaction(saver)`：将 `AsyncPostgresSaver(conn, serde=saver.serde)` 改为 `type(saver)(conn, serde=saver.serde)`，保证事务内落盘同样经过 `SlimCheckpointSaver.aput` 瘦身，且与 `TraceStore.asave_in_transaction` 维持同事务原子提交。
  - 保留 `CompletedTurnSaver` 现有缓冲、取消丢弃与 `commit` 实现不变。

### Step 6：离线幂等 Checkpoint 清理 CLI

- **新增文件**：`backend/src/rag_agent/agent/prune_checkpoints.py`
- **关键函数与逻辑**：
  - CLI 入口 `main(argv: Sequence[str] | None = None) -> int` 及 `if __name__ == "__main__": raise SystemExit(main())`，运行方式 `cd backend && uv run python -m rag_agent.agent.prune_checkpoints ...`。
  - 参数：`--schema`（默认 `settings.schema`，经 `validate_schema_name` 校验）、`--database-url`（默认 `settings.database_url`）、`--thread-id`（可重复）、`--batch-size`（默认 `50`）、`--dry-run`、`--max-retries`（默认 `3`）。
  - `collect_prune_candidates(...)`：
    - 只读查询 `{schema}.chat_sessions` 中 `state = 'running'` 的会话集合，构造需保护的 `running_threads`；
    - 未指定 `--thread-id` 时，默认仅查询 `{schema}.chat_sessions` 中 `state <> 'running'` 且在 `{schema}.checkpoints` 中存在 `COUNT(*) > 1` 的 `personal_thread_id(session_id)`；
    - 显式指定 `--thread-id` 时，自动跳过命中 `running_threads` 的线程并记录为 `skipped`，对其余存在多余历史 checkpoint 的线程纳入候选清单。
  - `--dry-run` 模式：只输出目标 schema、候选线程列表、当前总 checkpoint 数、预计删除数与预计保留数，不执行任何写/删语句。
  - `aprune_batches(...)`：
    - 通过 `aopen_checkpointer` 获取 `AsyncPostgresSaver`，按 `--batch-size` 分批调用 `await saver.aprune(batch, strategy="keep_latest")`（严禁自写三表 `DELETE` SQL）；
    - 捕获 `psycopg.errors.SerializationFailure` 与 `psycopg.errors.DeadlockDetected`，进行有限次退避重试（批次冲突时可退化为逐线程重试以缩小冲突面）；
    - 输出汇总（已清理、跳过、失败线程数），若有失败返回非零退出码。

### Step 7：前端轻量类型适配

- **改动文件**：`frontend/src/lib/api.ts`
- **关键改动**：
  - 第 157 行 `SessionUsageTurn.status`：`status: "ok" | "error"` → `status: "ok" | "error" | "cancelled"`；
  - 第 182 行 `TraceRecord.status`：`status: "ok" | "error"` → `status: "ok" | "error" | "cancelled"`；
  - 不改动 `frontend/src/pages/ChatPage.tsx` 及其他任何前端文件。

---

## 3. 测试计划（逐条对应 AC-1～AC-8 与旧测试同步调整）

### 3.1 旧测试断言同步调整清单

| 现有测试文件 | 测试函数 / 位置 | 调整原因与内容 |
| --- | --- | --- |
| `backend/tests/integration/test_migrate.py` | `test_v5_migrates_existing_running_v4_session`（`MIGRATIONS[:-1]`） | 追加 v6 后 `MIGRATIONS[:-1]` 会包含 v5；改为 `MIGRATIONS[:4]`（或切片至 v4/v5）以精确测试 v4→v5 升级，并新增 v5→v6 升级测试。 |
| `backend/tests/integration/test_chat_api.py` | `test_chat_disconnect_cancels_graph_and_releases_admission`（#68 遗留断言 `agent_traces` 为 0 行） | 同步更新：`before-finish`（已有 `fast_route` 完成及流式输出）断言落库 `status='cancelled'`、`error IS NULL` 且带用量；`model-wait` 按实际是否已有已完成步骤/模型调用断言；另补专测覆盖首帧前无消耗不写轨迹行。 |
| `backend/tests/integration/test_chat_persistence.py` | `test_legacy_postgres_checkpoint_reads_and_continues`（`assert state["chitchat_attempt"] == 0`） | `SlimCheckpointSaver` 不再持久化瞬态键 `chitchat_attempt`；改为断言 `chitchat_attempt` 不在持久化 checkpoint 键集合中且 `messages` 历史完整。 |
| `backend/tests/integration/test_chat_persistence.py` | `test_postgres_standard_parallel_retrieval_trace_order_is_consistent`（从 `aget_state().values["trace"]` 读瞬态 `trace`） | `trace` 不再落盘到 checkpoint；改为断言流式 `steps == row[0]`（`agent_traces.steps`）且 `"trace"` 不在 checkpoint 持久化键中。 |
| `backend/tests/unit/test_async_checkpointer_cleanup.py` | `test_aopen_checkpointer_closes_pool_when_setup_fails` | `aopen_checkpointer` 改为构造 `SlimCheckpointSaver`，同步更新 monkeypatch 目标为 `SlimCheckpointSaver`。 |

### 3.2 逐条 AC 验证矩阵

| AC | 验证方式与测试文件 | 覆盖要点 |
| --- | --- | --- |
| **AC-1**（v6 迁移） | `backend/tests/integration/test_migrate.py`（新增 `test_v6_migrates_agent_traces_status_check`） | 新建 schema 与 v5→v6 升级后 `schema_migrations` 含版本 `6`、重复 `migrate()` 幂等；`agent_traces` 允许写入 `ok`/`error`/`cancelled`，拒绝 `'unknown'`（抛 `CheckViolation`）。 |
| **AC-2**（`RunLedger` 与 `usage_status`） | `backend/tests/unit/test_model_gateway.py`、`backend/tests/unit/test_langsmith.py`（新增用例） | 验证 `acomplete` 与 `AsyncLiteLLMChatStream`（含 `TracedChat` 包装）在 `reported`、`estimated`、估算失败 `unknown`、流中途取消关闭四种路径下按 `call_id` 幂等入账；验证并发 `asyncio.gather` 任务间 `ContextVar` 隔离与退出 `reset`。 |
| **AC-3**（断连补记、去重与兼容） | `backend/tests/unit/test_tracing.py`、`backend/tests/integration/test_chat_api.py`（新增用例） | 分别模拟节点步骤间断连与流式生成中途断连：已完成步与在途流按 `call_id` 去重合并，落库 `status='cancelled'`、`error IS NULL`；核验 `GET /chat/traces/{trace_id}` 与 `GET /chat/sessions/{id}/usage` 不触发脱敏、`steps[].usage` 向后兼容；验证纯 `usage_status='unknown'` 时 `usage_recorded=False`、token 合计为 `0`。 |
| **AC-4**（防覆写、无孤儿行与 2s `shield` 顺序） | `backend/tests/integration/test_chat_api.py`、`backend/tests/integration/test_chat_persistence.py`（新增用例） | (1) 对已有 `status='ok'` 的 `trace_id` 重复保存 `cancelled` 不被覆写；(2) 首帧前无模型消耗且无已完成步骤断连不写 `agent_traces` 行，新建会话软删为 `deleted`；(3) 记录调用序验证「2s 补记 → `LeaseKeeper.unregister` → `sessions.release()`」，注入写库阻塞 >2s 时按 2s 超时放弃并继续释放租约/会话/信号量；验证并发 `DELETE /chat/sessions/{id}` 在释放后执行不残留迟到僵尸轨迹。 |
| **AC-5**（`SlimCheckpointSaver` 与取消不污染历史） | `backend/tests/unit/test_checkpoints.py`（新增或扩充）、`backend/tests/integration/test_async_checkpointer.py`、`backend/tests/integration/test_chat_persistence.py` | (1) `aopen_checkpointer` 与 `acheckpoint_transaction` 返回 `SlimCheckpointSaver` 且 `isinstance(..., AsyncPostgresSaver)`，同事务原子提交；(2) 实库核查落盘 `channel_values` 与 `new_versions` 键集合仅含 `messages` 与 LangGraph 控制通道，无 `vector_results`/`context`/`citations`/`response`/`trace`/`trace_record`/`chitchat_attempt` 等瞬态键；(3) `ahistory_from_checkpointer` 与 `ahistory_via_graph` 返回完整多轮消息、`citations`、`trace_id`；(4) 断连/取消回归验证 `CompletedTurnSaver` 丢弃本轮写入，历史消息与 `checkpoints`/`checkpoint_writes` 行数不变。 |
| **AC-6**（离线清理 CLI） | `backend/tests/integration/test_prune_checkpoints.py`（新增）、`backend/tests/unit/test_prune_checkpoints.py`（新增） | 在 `ingest_test_*` 构造多轮 `ready` 与 `running` 会话：(1) `--dry-run` 输出清单且数据库零修改；(2) 默认执行仅经 `aprune(..., strategy="keep_latest")` 裁剪非 `running` 会话，最新历史完整，`running` 会话不受影响；(3) `--schema`、`--thread-id` 生效且重复执行幂等；(4) 模拟 `aprune` 抛出 `SerializationFailure` / `DeadlockDetected` 时自动重试并成功。 |
| **AC-7**（前端类型适配） | 命令行检查 | `git diff --name-only frontend/` 仅包含 `frontend/src/lib/api.ts`；在 `frontend/` 下运行 `npm run lint && npm run typecheck && npm run build` 退出码均为 `0`。 |
| **AC-8**（后端检查与全量测试） | 命令行检查 | 在 `backend/` 下（放开本机 PostgreSQL 连接确保集成测试实际执行不 skip）运行 `uv run ruff check . && uv run ruff format --check . && uv run pytest` 全部退出码为 `0`。 |
| **AC-9**（post-merge 存量清理） | 合入后运维核验（不在本 PR 自动执行） | 合入部署后针对 `ingest_bge_m3_1024` 先运行 `--dry-run` 输出清单给主人确认，确认后再正式执行并核验 `GET /chat/sessions/{id}/messages` 历史无损。 |

---

## 4. 风险评估与回滚控制

1. **v6 迁移锁风险**：`ALTER TABLE {schema}.agent_traces DROP/ADD CONSTRAINT` 在现有单事务迁移中获取短时 `ACCESS EXCLUSIVE` 锁。`agent_traces` 为轻量审计表且已有 `pg_advisory_xact_lock` 保护，风险可控；若需回滚代码版本，扩展后的 CHECK 约束向前兼容旧版仅写 `ok`/`error` 的代码，无需回退 DDL。
2. **断连清理阻塞或泄漏风险**：轨迹补记严格限定 2s 有界超时并包裹异常捕获，且外层 `finish()` 保证无论补记成功、超时还是异常，均必按序执行 `LeaseKeeper.unregister` → `sessions.release()` → `sem.release()`，防止信号量或会话租约死锁。
3. **Checkpoint 白名单过严风险**：`SlimCheckpointSaver.aput` 同步过滤 `channel_values`、`channel_versions` 与 `new_versions` 并完整保留 `messages` 与 LangGraph 内部控制通道；通过实库多轮续聊、`ahistory_from_checkpointer` / `ahistory_via_graph` 对照测试与旧格式 checkpoint 续聊回归测试验证兼容性。
4. **离线清理误删风险**：CLI 默认排除 `running` 会话、严禁自写三表 `DELETE`、强制仅调用 `AsyncPostgresSaver.aprune(..., strategy="keep_latest")` 并提供 `--dry-run` 先行核对清单；对 `ingest_bge_m3_1024` 的操作严格遵循 post-merge 先 `--dry-run` 经主人确认后再执行的流程。
