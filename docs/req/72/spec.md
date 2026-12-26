ui: false

# 需求 72：客户端断连 Token / `cancelled` 审计补记与 Checkpoint 存储瘦身

- Issue：[Agile-Spark/nexa-agent#72](https://github.com/Agile-Spark/nexa-agent/issues/72)
- 基准分支：`main`（已合入 #66 与 #68）
- 需求分级：`high`（涉及 `approval_required_paths` 中的 `backend/src/rag_agent/infrastructure/db/migrate.py`）
- 界面标记说明：`ui: false`（仅扩展 `frontend/src/lib/api.ts` 中的 TypeScript 联合类型以支持 `'cancelled'`，不改动 `ChatPage.tsx` 及任何页面布局、组件或交互流）。

## 背景与目标

基于已合入的 #66（异常降级熔断与 `LeaseKeeper` 僵尸会话恢复）和 #68（全链路边界隔离式单轨异步化），当前系统在客户端中途断连与 Checkpoint 持久化存储上仍存在两处中优先级稳定性与成本隐患：

1. **客户端断连审计与 Token 计费漏记**：客户端中途关闭页面或取消生成时，`@traced` 仅在节点正常返回时记录 `_usage`，流式中断或节点间断连会导致已发生的 LLM Token 消耗与取消轨迹未被落库到 `agent_traces`。
2. **Checkpoint 存储膨胀**：正常完成一轮对话并落盘时，`langgraph` 会将 `AgentState` 中大量瞬态字段（`vector_results`、`keyword_results`、`fused_results`、`reranked_results`、`context`、`citations`、`response`、`trace`、`trace_record` 等）写入 `checkpoints` / `checkpoint_blobs` 表，且存量历史会话累积了多版本旧 checkpoint，造成数据库存储持续膨胀。

**目标**：
- 建立网关层请求级去重账本（`RunLedger`）与断连收尾补记链路，在客户端中途断连/取消时准确补记已完成与在途流式 LLM Token 消耗及 `status='cancelled'` 轨迹，同时防覆写、防并发删除竞态、防首帧前无消耗孤儿行；
- 通过独立的 `SlimCheckpointSaver` 在正常落盘边界单点白名单瘦身，保留现有 `CompletedTurnSaver` 的取消丢弃与同事务原子提交能力，不破坏 `ahistory_from_checkpointer` 兼容性；
- 交付基于 `AsyncPostgresSaver.aprune(..., strategy="keep_latest")` 的离线幂等运维 CLI，并在合入后按规范清单确认流程清理 `ingest_bge_m3_1024` 存量膨胀数据。

## 范围 / 不做什么

### 范围

允许改动的路径（按模块归类）：
- **数据库迁移（`approval_required_paths`）**：
  - `backend/src/rag_agent/infrastructure/db/migrate.py`：新增 v6 迁移，将 `{schema}.agent_traces.status` 的 CHECK 约束扩展为 `('ok', 'error', 'cancelled')`。
- **模型网关与请求级用量账本**：
  - `backend/src/rag_agent/model_gateway/`（`chat.py`、`usage.py` 及新增 `ledger.py` 或同类模块）：通过 `ContextVar` 绑定请求级 `RunLedger`，为每次异步聊天调用分配 `call_id` 并在调用完成或异步流关闭/断连时幂等入账，区分 `usage_status`（`reported` | `estimated` | `unknown`）。
  - `backend/src/rag_agent/observability/langsmith.py`：确保 `TracedChat` 包装下的异步调用/流提前关闭与 `RunLedger` 协同一致，不漏记、不重记。
- **轨迹追踪与持久化**：
  - `backend/src/rag_agent/agent/tracing.py`：保持 `steps[].usage` 向后兼容，支持透传 `call_id`（用于去重）与 `usage_status`。
  - `backend/src/rag_agent/observability/traces.py`：`TraceStore.save` / `_insert` 增加 `WHERE ... AND {schema}.agent_traces.status <> 'ok'` 守卫；更新用量统计聚合逻辑以正确处理 `usage_status='unknown'`（无有效用量时不误标 `usage_recorded=true`）。
- **运行时与 SSE 路由收尾护栏**：
  - `backend/src/rag_agent/agent/runtime.py`：在 `astream_chat` 生命周期绑定 `RunLedger`，断连/取消收尾时合并 `flush_all_pending()` 已完成步与账本中未落入 `steps` 的调用记录（按 `call_id` 去重），在满足落库条件时写入 `status='cancelled'`、`error=NULL` 的轨迹。
  - `backend/src/api/admin/routers/chat.py`：在断连 `shield` 清理链路中严格按序执行「有界超时（2s）补记轨迹 → `LeaseKeeper.unregister` → `sessions.release()`」，并在首帧前无模型消耗且无已完成步骤时不写轨迹行、维持 `started=False` 软删语义。
- **Checkpointer 存储瘦身与离线清理 CLI**：
  - `backend/src/rag_agent/agent/checkpoints.py`：新增 `SlimCheckpointSaver(AsyncPostgresSaver)` 子类做 `aput` 白名单过滤；确保 `aopen_checkpointer` 与 `acheckpoint_transaction` 返回同类实例以保持 `isinstance(..., AsyncPostgresSaver)` 及 checkpoint+trace 同事务原子提交；保留 `CompletedTurnSaver` 原有职责不变。
  - 离线清理 CLI 模块（位于 `backend/src/rag_agent/agent/` 下，可通过 `cd backend && uv run python -m ...` 运行）：基于 `AsyncPostgresSaver.aprune(thread_ids, strategy="keep_latest")` 实现幂等清理、`--dry-run` 清单输出、默认排除 `running` 会话及并发冲突重试。
- **前端类型适配**：
  - `frontend/src/lib/api.ts`：仅扩展 `SessionUsageTurn.status` 与 `TraceRecord.status` 联合类型为 `"ok" | "error" | "cancelled"`。
- **测试更新与新增**：
  - `backend/tests/unit/`、`backend/tests/integration/`：新增迁移 v6、`RunLedger`、断连补记、防覆写/防竞态、`SlimCheckpointSaver` 键白名单、取消不污染历史、离线清理 CLI 的单元与集成测试；同步更新 #68 遗留断连断言（如 `test_chat_disconnect_cancels_graph_and_releases_admission`）及旧测试中从 checkpoint 读瞬态字段（如 `chitchat_attempt`、`trace`）的断言。

### 不做什么

- 不改动 `frontend/src/pages/ChatPage.tsx` 或其他前端组件/样式/交互流。
- 不改动 `backend/src/api/admin/public.py` 的脱敏逻辑（约定 `cancelled` 轨迹 `error=NULL`）。
- 不额外实现 `ContextVar` 取消跳过 `aput` 机制（取消/异常不落盘已由现有 `CompletedTurnSaver` 覆盖）。
- 不引入逐节点 WAL 写入或独立 LLM 计费账本表。
- 不在请求热路径执行 `DELETE` 裁剪旧 checkpoint，也不自写三表 `DELETE` 替代 `aprune`。
- 不修改 `migrate()` 的单事务结构或拆分两阶段锁迁移。
- 不在代码 PR 验证中自动删除 `ingest_bge_m3_1024` 存量数据（该操作作为 post-merge 验收项，先 `--dry-run` 输出清单经主人确认后再执行）。

## 已确认的 Intake 决策与设计假设

以下 5 项结论均已获主人明确拍板，设计与实现须严格遵守：

1. **`SlimCheckpointSaver` 与 `CompletedTurnSaver` 分工（方案 A）**：保留 `CompletedTurnSaver` 负责每请求缓冲、取消/异常丢弃与原子提交；新增独立 `SlimCheckpointSaver` 子类（继承 `AsyncPostgresSaver`，覆写 `aput` 做白名单过滤，同步过滤 `channel_values` 与 `new_versions`），并让 `aopen_checkpointer` 与 `acheckpoint_transaction` 返回同类实例以保持 `isinstance(..., AsyncPostgresSaver)` 与 checkpoint+trace 同事务原子提交；不再额外实现 `ContextVar` 取消跳过机制，仅补齐取消不污染历史的回归测试并同步更新从 checkpoint 读瞬态字段的旧测试断言。
2. **`cancelled` 轨迹与 `unknown` 用量字段形状**：保持 `steps[].usage` 向后兼容，新增 `usage_status`（`reported` | `estimated` | `unknown`），`unknown` 时 `usage` 省略或全 0 且 `usage_recorded=false`；约定 `cancelled` 轨迹 `error=NULL`（`public.py` 无需脱敏改动）；`TraceStore.save` 增加 `WHERE agent_traces.status <> 'ok'` 守卫防止尾帧断连覆写已落库成功轨迹；路由 `shield` 内严格按序执行「有界超时（2s）补记轨迹 → `LeaseKeeper.unregister` → `sessions.release()`」；首帧前无模型消耗且无已完成步骤时不写轨迹行并维持 `started=False` 软删语义；同步更新 #68 遗留的断连不写轨迹断言。
3. **前端验收范围**：仅扩展 `frontend/src/lib/api.ts` 联合类型支持 `'cancelled'`，不改 `ChatPage.tsx` 展示；无页面布局或交互流变更（`ui: false`）。
4. **离线清理 CLI 与存量清理执行边界**：交付基于 `AsyncPostgresSaver.aprune(thread_ids, strategy="keep_latest")` 的离线幂等运维 CLI，显式支持 schema 与线程过滤参数，默认仅筛选 `chat_sessions` 中非 `running` 会话，带并发 `SerializationFailure` / `DeadlockDetected` 重试，并提供 `--dry-run` 输出将删对象清单；实际存量数据清理不放在代码 PR 验证中自动执行，列为 post-merge 验收项。
5. **v6 迁移锁策略**：在 `backend/src/rag_agent/infrastructure/db/migrate.py` 新增 v6 迁移将 `agent_traces.status` 约束扩展为 `('ok', 'error', 'cancelled')`，接受 `agent_traces` 小表在现有 `migrate()` 单事务迁移中的短暂锁。

## 功能与行为规格

### 1. v6 数据库迁移（`infrastructure/db/migrate.py`）

- 在 `MIGRATIONS` 末尾追加版本 `6`（只追加，不修改 v1–v5）：
  - 在现有 `migrate()` 单事务与 `pg_advisory_xact_lock` 保护下，将 `{schema}.agent_traces` 上原有的 `status` CHECK 约束（默认命名或按列/系统目录查找，确保兼容已有库与新初始化库）替换为允许 `status IN ('ok', 'error', 'cancelled')` 的命名约束；
  - 写入 `{schema}.schema_migrations` 版本 `6`，支持重复调用 `migrate()` 幂等跳过。

### 2. 网关层请求级去重账本（`RunLedger`）与 `usage_status`

- **请求级绑定**：通过 `ContextVar` 在单次 `astream_chat` 生命周期内绑定 `RunLedger` 实例，跨并发请求隔离，请求结束时通过 token `reset` 清理，不泄漏到其他协程。
- **幂等入账（`call_id`）**：
  - `model_gateway/chat.py` 在每次 `acomplete` 返回或 `AsyncLiteLLMChatStream` 迭代结束/提前关闭（含客户端断连触发的 `CancelledError` / `GeneratorExit` / `aclose()`）时，按唯一 `call_id` 向当前 `RunLedger` 幂等记录一次调用条目（含 `call_id`、`model`、`usage`、`usage_status`、`estimated`、是否完成/中断标识等）。
  - `usage_status` 三态语义：
    - `"reported"`：供应商返回了有效 token 用量（`has_usage(reported)` 为真），`estimated=False`；
    - `"estimated"`：供应商未返回有效用量（含流式中途断连导致尾帧 usage 未到达），经本地 `estimate_usage` 估算成功得到正用量，`estimated=True`；
    - `"unknown"`：供应商未返回有效用量且本地估算不可用/失败或结果为全 0（例如流尚未发出内容且估算异常），此时 `usage` 字段可省略或为全 0，`estimated=False`，且在 `TraceStore` 汇总时计为 `usage_recorded=False`。
- **向后兼容与去重**：
  - 节点经 `with_usage` 写入 `steps[].usage` 时保持现有字段（`model`、`prompt_tokens`、`completion_tokens`、`total_tokens`、`estimated`）完全向后兼容，并新增 `usage_status` 字段；
  - `RunLedger` 与 `steps` 通过 `call_id` 关联，确保节点正常完成已写入 `steps` 的调用不会在断连补记时被重复计入；未落入 `steps` 的已完成调用或中途断连的在途流式调用，则从 `RunLedger` 补齐为断连步骤条目（带 `usage_status` 及对应 `usage`）。

### 3. `cancelled` 轨迹补记、防覆写与路由 `shield` 收尾护栏

- **补记触发条件与孤儿行防护**：
  - 当客户端断连触发取消时，先合并 `flush_all_pending()` 中已完成的步骤，再按 `call_id` 合并 `RunLedger` 中未落入 `steps` 的调用记录；
  - **首帧前无模型消耗且无已完成步骤时**（即合并后既无已完成节点步骤也无任何账本模型调用消耗，例如预检阶段、尚未进入模型调用前即断连）：**不写 `agent_traces` 行**，且路由层维持 `started=False` 软删语义（新建未开始的会话转为 `deleted`，不留孤儿会话与孤儿轨迹）；
  - 当存在已完成步骤或至少一条账本模型调用记录（含 `reported` / `estimated` / `unknown`）时，写入 `status='cancelled'`、`error=NULL` 的轨迹行（`answer=None` 或不写入未完成答案，`latency_ms` 为自请求开始至取消的耗时）。
- **`TraceStore` 防覆写守卫与用量聚合**：
  - `TraceStore._insert` 的 `ON CONFLICT (trace_id) DO UPDATE` 条件在现有 `session_id` / `user_id` / `request_id` 校验基础上，新增 `AND {schema}.agent_traces.status <> 'ok'` 守卫，确保尾帧断连或迟到的取消补记绝不能覆写已落库的 `ok` 成功轨迹；
  - `TraceStore` 的 `_USAGE_SELECT` 聚合查询确保仅对具有有效用量（非 `usage_status='unknown'` 且存在 `usage`）的步骤置 `usage_recorded=True`，`unknown` 场景保持 `usage_recorded=False`、token 合计为 `0`。
- **路由 `shield` 严格收尾顺序（`api/admin/routers/chat.py`）**：
  - 客户端断连或流取消后，在 `asyncio.shield` 保护的收尾任务中严格按序执行：
    1. 关闭图流并等待**有界超时（2s）**完成 `cancelled` 轨迹补记落库（超时或写库异常记录告警日志，绝不阻塞或中断后续释放）；
    2. 执行 `LeaseKeeper.unregister(session_id, request_id)` 停止租约续期；
    3. 执行 `sessions.release(authorized, started=started)` 释放会话占用（并最终归还 `chat_semaphore`）。
  - 保证在 `sessions.release()` 将会话恢复为 `ready` 之前，取消轨迹补记已经完成或超时放弃，从而闭环与并发 `DELETE /chat/sessions/{id}` 之间的竞态，避免删除后迟到写入僵尸轨迹行。

### 4. Checkpointer 存储瘦身（`SlimCheckpointSaver`）与 `CompletedTurnSaver` 协同

- **职责分工（方案 A）**：
  - `CompletedTurnSaver` 保持现有缓冲与提交语义不变：图正常退出时由 `runtime._commit_turn` 统一提交；取消或异常退出时不调用 `commit()`，天然丢弃本轮全部未完成写入（含 `initialize` 写入的未回答 `HumanMessage`），不污染历史；
  - 新增 `SlimCheckpointSaver(AsyncPostgresSaver)` 子类，覆写 `aput(self, config, checkpoint, metadata, new_versions)`：
    - 白名单保留通道：`messages`（保留完整 `HumanMessage` / `AIMessage` 及其 `additional_kwargs` 中的 `citations`、`trace_id`）以及 LangGraph 内部控制通道（`__*`、`branch:*`、`TASK` 等前缀/常量）；
    - 同步过滤 `checkpoint["channel_values"]`、`checkpoint["channel_versions"]` 与 `new_versions`，剔除所有业务瞬态大字段（`vector_results`、`keyword_results`、`fused_results`、`reranked_results`、`context`、`citations`、`response`、`trace`、`trace_record`、`chitchat_attempt`、`plan`、`actions`、`evidence_audit`、`validation_result` 等非白名单业务状态键）；
    - 将过滤后的浅拷贝对象传给 `await super().aput(...)`，不原地篡改调用方内存中的原始字典。
- **工厂与同事务原子提交一致性**：
  - `aopen_checkpointer` 构造并返回 `SlimCheckpointSaver(pool)`（仍是 `AsyncPostgresSaver` 实例）；
  - `acheckpoint_transaction(saver)` 使用 `type(saver)(conn, serde=saver.serde)`（当 `saver` 为 `SlimCheckpointSaver` 时产出同类型事务 saver），确保 `runtime._commit_turn` 中的 `isinstance(self._checkpointer, AsyncPostgresSaver)` 判断通过，且 checkpoint 瘦身落盘与 `TraceStore.asave_in_transaction` 仍在同一 PostgreSQL 事务中原子提交。
- **历史兼容**：
  - `ahistory_from_checkpointer` 与 `AgentRuntime.ahistory_via_graph` 从瘦身后的 checkpoint 读取多轮对话、`citations` 与 `trace_id` 行为完全不变。

### 5. 离线幂等 Checkpoint 清理 CLI

- 提供独立命令行入口（如 `cd backend && uv run python -m rag_agent.agent.prune_checkpoints`），直接复用 `langgraph-checkpoint-postgres 3.3.0` 内置的 `AsyncPostgresSaver.aprune(thread_ids, strategy="keep_latest")`，不自写 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 三表 `DELETE` SQL。
- **参数与默认筛选**：
  - 显式支持 `--schema`（默认读取配置 `settings.schema` 并校验合法 schema 名）、`--database-url`（可选，默认读取配置）、线程过滤参数（如 `--thread-id` 指定一个或多个线程）、批大小 `--batch-size` 与 `--dry-run` 开关；
  - 未显式指定 `--thread-id` 时，默认仅查询 `{schema}.chat_sessions` 中 `state <> 'running'`（排除正在运行中的会话）对应的个人会话线程（`chat:v1:<session_id>`），且仅筛选存在多余历史 checkpoint（条数 > 1）的线程；若显式指定了 `--thread-id`，仍应保护跳过当前处于 `running` 状态的对应会话（或明确拒绝并提示）。
- **`--dry-run` 模式**：
  - 仅执行只读统计查询，输出结构化清单（目标 schema、符合条件的线程数量与 `thread_id` 列表、当前总 checkpoint 数、预计删除的历史 checkpoint 数与保留的最新 checkpoint 数），**不对数据库做任何写入或删除**。
- **幂等与并发冲突重试**：
  - 重复执行 CLI 对已裁剪线程安全幂等；
  - 分批调用 `await saver.aprune(batch, strategy="keep_latest")` 时，对 `psycopg.errors.SerializationFailure` 与 `psycopg.errors.DeadlockDetected` 实施有限次退避重试（可按单批或退化为单线程重试），最终汇总报告已清理线程数、跳过数与失败数（如有失败以非零退出码退出）。

### 6. 前端轻量类型适配（`frontend/src/lib/api.ts`）

- 仅将 `frontend/src/lib/api.ts` 中 `SessionUsageTurn.status` 与 `TraceRecord.status` 的联合类型从 `"ok" | "error"` 扩展为 `"ok" | "error" | "cancelled"`。
- 不修改 `ChatPage.tsx` 及其他前端文件，无页面布局、文案或交互变化。

## 验收标准

- **AC-1（v6 迁移扩展 `agent_traces.status` 支持 `cancelled`）**：在配置 `DATABASE_URL` 的环境中运行迁移与轨迹集成测试，验证：(1) 新建临时 schema 执行 `migrate()` 及已有 v5 schema 升级到 v6 后，`schema_migrations` 包含版本 `6` 且重复执行 `migrate()` 幂等；(2) `{schema}.agent_traces` 允许写入 `status` 为 `'ok'`、`'error'`、`'cancelled'`，且拒绝 `'unknown'` 等非法状态值。
- **AC-2（网关层请求级 `RunLedger` 与 `usage_status` 采集）**：运行单元测试验证：(1) `ChatModel.acomplete` 与 `AsyncLiteLLMChatStream`（含经 `TracedChat` 包装场景）在正常完成、无供应商 usage 触发本地估算、本地估算失败/不可用、以及流式中途取消关闭四种路径下，均按唯一 `call_id` 幂等向当前 `ContextVar` 的 `RunLedger` 入账，并准确标记 `usage_status` 为 `'reported'`、`'estimated'` 或 `'unknown'`；(2) 并发协程间 `RunLedger` 相互隔离、退出后正确重置无状态泄漏。
- **AC-3（断连 `cancelled` 轨迹补记、去重合并与向后兼容）**：运行单元与集成测试，分别模拟**工具/节点步骤间断连**与**流式生成中途断连**，验证：(1) 已完成节点调用的真实 Token 按 `call_id` 去重不重复计入，在途流式调用按实际结果标 `'estimated'` 或 `'unknown'` 并补记到 `steps`；(2) `agent_traces` 落库 `status='cancelled'`、`error IS NULL`，通过 `GET /chat/traces/{trace_id}` 与 `GET /chat/sessions/{id}/usage` 查询不触发 `public.py` 错误脱敏且 `steps[].usage` 保持向后兼容；(3) 当仅存在 `usage_status='unknown'` 用量时，`usage` 省略或全 0 且 `TraceStore` 汇总返回的 `usage_recorded` 为 `false`。
- **AC-4（防覆写守卫、首帧前无孤儿行与路由 `shield` 有界收尾顺序）**：运行单元与集成测试验证：(1) 模拟尾帧断连或重复对同一 `trace_id` 写入 `cancelled` 时，`TraceStore.save` 的 `WHERE agent_traces.status <> 'ok'` 守卫生效，已落库的 `ok` 轨迹不被覆写；(2) 模拟首帧前无模型消耗且无已完成步骤时断连，`agent_traces` 无新行写入，新建会话维持 `started=False` 软删为 `deleted`；(3) 验证路由 `shield` 收尾严格按「有界超时（2s）补记轨迹 → `LeaseKeeper.unregister` → `sessions.release()`」顺序执行：注入轨迹落库阻塞超过 2s 时能按 2s 超时放弃补记并继续完成租约注销、会话释放与信号量归还；并发 `DELETE /chat/sessions/{id}` 在释放后执行时不会遗留迟到写入的僵尸轨迹行。
- **AC-5（`SlimCheckpointSaver` 瘦身、`CompletedTurnSaver` 协同与取消不污染历史）**：运行单元与实库集成测试验证：(1) `aopen_checkpointer` 与 `acheckpoint_transaction` 返回的均为 `SlimCheckpointSaver`（满足 `isinstance(..., AsyncPostgresSaver)`），正常对话结束后 checkpoint 与 `ok` 轨迹在同一事务内原子提交；(2) 实库核查落盘 checkpoint 的 `channel_values` 与 `new_versions` 键集合满足 `⊆ {"messages"} ∪ LangGraph 控制通道`，不包含 `vector_results`、`keyword_results`、`fused_results`、`reranked_results`、`context`、`citations`、`response`、`trace`、`trace_record`、`chitchat_attempt` 等瞬态大字段；(3) `ahistory_from_checkpointer` 与 `ahistory_via_graph` 仍完整返回多轮对话、`citations` 与 `trace_id`；(4) 断连/取消回归测试确认 `CompletedTurnSaver` 丢弃本轮写入，历史 `messages` 与 `checkpoints` / `checkpoint_writes` 行数均不变，无孤儿 `HumanMessage` 污染历史。
- **AC-6（离线幂等 Checkpoint 清理 CLI）**：在临时测试 schema（`ingest_test_*`）中构造多轮历史会话（含 `ready` 与 `running` 状态）并运行离线清理 CLI 测试，验证：(1) `--dry-run` 仅输出目标 schema、待清理线程清单及预计删留数量，不修改数据库任何行；(2) 默认执行仅调用 `AsyncPostgresSaver.aprune(..., strategy="keep_latest")` 清理非 `running` 会话的历史旧 checkpoint，保留最新 checkpoint 且 `ahistory_from_checkpointer` 历史完整，`running` 会话不被裁剪；(3) 显式 `--schema` 与 `--thread-id` 参数生效，重复执行幂等；(4) 模拟 `aprune` 抛出 `SerializationFailure` / `DeadlockDetected` 时自动重试并成功完成。
- **AC-7（前端类型轻量适配与 UI 零改动）**：核对 `git diff frontend/`，确认仅改动 `frontend/src/lib/api.ts` 中 `SessionUsageTurn.status` 与 `TraceRecord.status` 联合类型（增加 `"cancelled"`），`ChatPage.tsx` 及其他前端文件零改动；在 `frontend/` 下运行 `npm run lint && npm run typecheck && npm run build` 全部退出码为 `0`。
- **AC-8（后端检查与全量测试全绿）**：在 `backend/` 目录下（放开本机 PostgreSQL 连接确保集成测试实际执行而非 skip）运行 `uv run ruff check . && uv run ruff format --check . && uv run pytest`，全部命令退出码为 `0`（含同步更新后的 #68 断连测试与旧 checkpoint 瞬态字段断言测试）。
- **AC-9（`ingest_bge_m3_1024` 存量膨胀 Checkpoint 离线清理核验）**：代码 PR 合入 `main` 并完成部署后，在真实环境针对 `ingest_bge_m3_1024` schema：(1) 先运行离线清理 CLI 的 `--dry-run` 模式，完整输出将删除的对象清单（线程列表与预计删除 checkpoint 数）提交主人确认；(2) 获主人明确同意后执行正式清理，确认命令零报错退出、`checkpoints` / `checkpoint_blobs` 历史膨胀条目已裁剪且各存量会话最新对话历史通过 `GET /chat/sessions/{id}/messages` 读取完整无损 `(post-merge)`。

## 待确认问题

无。Intake 阶段识别的 5 项设计偏差与执行边界均已获主人全部明确拍板，所有方案分工、字段形状、防覆写/防竞态护栏、前端范围、v6 迁移锁策略及 post-merge 存量清理边界均已在本 spec 中明确落地。
