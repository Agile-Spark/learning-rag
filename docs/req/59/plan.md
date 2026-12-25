risk: low

# 需求 59 实现计划：将 Agent 流程中手写编排统一迁入 LangGraph 编排

- **Issue**：[Agile-Spark/nexa-agent#59](https://github.com/Agile-Spark/nexa-agent/issues/59)
- **基准分支**：`main`
- **对应 Spec**：`docs/req/59/spec.md`（`ui: false`）
- **新增依赖**：无（复用已锁定的 `langgraph==1.3.5` 原生能力：`StateGraph(..., context_schema=..., input_schema=..., output_schema=...)`、`langgraph.runtime.Runtime`、`langgraph.types.Send`、`langgraph.types.Overwrite`、`subgraphs=True`、`max_concurrency=4`、`durability="exit"`）

## 风险评估说明

对照 `.devflow/project.yaml` 与 `devflow-plan` 规则逐项核对：
- **`approval_required_paths`**：不涉及（`migrations/`、`auth/`、`.github/`、`infrastructure/db/`、`identity/`、`api/admin/routers/auth.py` 均不改动）。
- **数据迁移**：不涉及（不改数据库 schema、迁移脚本、checkpointer 表结构与 thread key `chat:v1:<session_id>` / `eval:v1:...`）。
- **权限与鉴权**：不涉及。
- **对外接口变更**：不涉及（公开 HTTP/SSE 协议白名单事件名与字段、`api/admin/public.py` 投影规则保持不变；`frontend/src/lib/nodes.ts` 仅新增 8 个叶子节点中文标签并保留 3 个存量历史键）。
- **运行期保障**：`durability="exit"` 在真实 `PostgresSaver` 与 SSE 中途断连场景下有明确集成测试门禁与自动回退 LangGraph 默认 `durability="async"` 的判定条款。

综合判定：**`risk: low`**。

---

## 架构与关键实现设计

### 1. `@traced` 双参签名与 `context_schema=AgentDeps`

- **`backend/src/rag_agent/agent/tracing.py`**：
  - 使用 `inspect.signature(node)` 检查被装饰节点函数的位置参数数量（1 参 `(state)` 或 2 参 `(state, runtime)`），分别返回显式 1 参 `wrapper(state)` 或显式 2 参 `wrapper(state, runtime)`，**禁止**用 `*args, **kwargs` 包装，确保 LangGraph 1.3.5 通过签名反射准确注入 `runtime: Runtime[AgentDeps]`。
  - `inputs` 回调同样按参数数量支持 `inputs(state)` 与 `inputs(state, runtime)`（`retrieve.py` 中 `evaluate_retrieval` 的 `inputs` 需读取 `runtime.context.settings.agent_evidence_threshold`，移除闭包后必须经 `runtime` 获取）。
  - 节点抛异常时仍执行 `setattr(exc, NODE_ATTR, name)` 后原样重抛，确保子图叶子节点失败时 runtime 精准记录出错的叶子节点名。
  - `Node` 类型定义放宽为支持任意 `Mapping[str, Any]` / `TypedDict` 状态，供父图与私有状态子图节点共用。
- **去除所有 `make_*` 闭包工厂**：
  - 所有依赖节点改为顶层 `(state, runtime: Runtime[AgentDeps]) -> dict[str, Any]`，通过 `deps = runtime.context` 获取依赖。
  - `build_rag_graph(checkpointer: BaseCheckpointSaver | None)` 不再接收 `deps` 参数，使用 `StateGraph(AgentState, context_schema=AgentDeps)` 构建。
  - 调用端（`AgentRuntime.stream_chat` 及 `tests/unit/test_langsmith.py`）通过 `context=deps` 传入 `AgentDeps`。

### 2. 状态隔离与防 Trace 重复合并

- 父状态 `AgentState`（`backend/src/rag_agent/agent/state.py`）与 `initialize.py`：
  - 移除子图私有键：`lanes`、`retry_lane_ids`、`adaptive_retry`、`react_steps`。
  - 新增主图键：`chitchat_attempt: int`（在 `initialize.py` 中重置为 `0`）。
- **子图 `input_schema` 不包含 `trace`（关键约束）**：
  - `AgenticInput`、`AdaptiveInput` 仅接收父状态中子图真正需要的字段（如 `question`、`rewritten_query`、`category`、`need`、`actions`、`messages` 等），**不接收**父图的 `trace`。
  - 子图内部私有 `trace: Annotated[list[dict[str, Any]], merge_trace]` 从空列表开始，仅累计本次子图执行的叶子节点轨迹。
  - 子图 `output_schema` 将子图累计的 `trace` 与业务输出键（`reranked_results`、`evidence_score`、`evidence_sufficient`、`evidence_audit`、`partial`、`coverage_gaps`、`next_action`、`fixed_reply`）映射回父状态，经父图 `merge_trace` 追加一次，避免历史步骤重复合并。

### 3. `AgentRuntime.stream_chat` 子图流适配与递归/并发配置

- 在 `backend/src/rag_agent/agent/runtime.py` 中定义常量：
  - `GRAPH_RECURSION_LIMIT = 64`
  - `GRAPH_MAX_CONCURRENCY = 4`
  - `_SUBGRAPH_NODES = frozenset({"execute_agentic", "execute_adaptive"})`
- `self._graph.stream(...)` 调用参数：
  - `config` 增加 `"recursion_limit": GRAPH_RECURSION_LIMIT` 与 `"max_concurrency": GRAPH_MAX_CONCURRENCY`。
  - 传入 `context=self._deps`、`stream_mode=["updates", "custom"]`、`subgraphs=True`、`durability="exit"`。
- 流式事件解析（`subgraphs=True` 且多 `stream_mode` 时每项为 `(namespace, (mode, chunk))`）：
  - `mode == "custom"`：无论 `namespace` 为何，按既有格式转发 `token` / `reset` 等自定义事件。
  - `mode == "updates"`：遍历 `payload.items()`，若 `namespace == ()` 且 `node in _SUBGRAPH_NODES`，跳过 `steps.append` 与 `yield {"event": "node", ...}`（防止子图边界汇总重复上报）；其余叶子节点提取 `update["trace"][-1]` 追加 `steps` 并发出 `node` 事件；主图 `format_response` 与 `persist_trace` 照常提取 `response`、`trace_id`、`trace_record`。
- 由此保证成功、降级、子图中途抛异常三条路径下：runtime `steps`、父 `state["trace"]`、`trace_record["steps"]`、`_save_failed_trace` 落库 `steps` 与实际执行的叶子节点完全一致，token `usage` 合计不重不漏。

---

## 实施切片与改动文件顺序

严格按 3 个切片顺序实施，每个切片完成后均需通过对应单测与静态检查再进入下一切片；全部 3 个切片完成并通过全量门禁才算交付。

### 切片 1：DI / `@traced` / `AgentRuntime` 子图流 + Agentic 隔离子图

**改动文件与顺序**：
1. `backend/src/rag_agent/agent/tracing.py`
   - 改造 `@traced` 支持 1 参 `(state)` 与 2 参 `(state, runtime)` 节点及 `inputs` 回调，保留精确签名与 `NODE_ATTR` 异常标记。
2. `backend/src/rag_agent/agent/state.py`、`backend/src/rag_agent/agent/nodes/initialize.py`
   - 移除 `lanes`、`retry_lane_ids`、`adaptive_retry`、`react_steps`；新增 `chitchat_attempt: int` 并由 `initialize` 重置为 `0`。
3. 既有主图节点去闭包化（均改为顶层函数，移除 `make_*`）：
   - `backend/src/rag_agent/agent/nodes/route.py`（`fast_route`）
   - `backend/src/rag_agent/agent/nodes/plan.py`（`prepare_standard`、`plan_request`）
   - `backend/src/rag_agent/agent/nodes/retrieve.py`（`dense_retrieval`、`sparse_retrieval`、`rerank`、`evaluate_retrieval`）
   - `backend/src/rag_agent/agent/nodes/answer.py`（`generate_answer`、`validate_answer`）
   - `backend/src/rag_agent/agent/nodes/finish.py`（`persist_trace`）
   - `backend/src/rag_agent/agent/nodes/bypass.py`（本切片先将 `make_reply_chitchat` 去闭包为 `reply_chitchat(state, runtime)`，切片 2 拆分为单次尝试 + 回边）
   - `backend/src/rag_agent/agent/nodes/adaptive.py`（本切片先将 `make_execute_adaptive` / `make_evaluate_adaptive` 去闭包以使主图通过 `context_schema=AgentDeps` 编译，切片 3 迁入 Adaptive 子图）
4. `backend/src/rag_agent/agent/nodes/agentic.py` + 新增 `backend/src/rag_agent/agent/graphs/agentic.py`
   - 私有状态：`AgenticInput`、`AgenticState`、`AgenticOutput`（含 `deadline_at: float`、`iteration: int`、`tool_calls: int`、`consecutive_dups: int`、`observations: list[str]`、`seen_calls: list[str]`、`seen_chunks: list[str]`、`hits: list[dict[str, Any]]`、`pending_action: dict[str, Any] | None`、`stop_reason: str`、`trace`）。
   - 三个顶层节点（均带 `@traced`）：
     - `agentic_decide(state, runtime)`：首次进入初始化 `deadline_at = time.time() + AGENTIC_TIMEOUT_S`；检查超时 / 迭代上限 `MAX_AGENTIC_ITERS` / 工具上限 `MAX_AGENTIC_TOOLS` / 连续重复 `CONSECUTIVE_DUP_LIMIT`；调用 `deps.chat.complete` 并通过 `with_usage` 上报当次用量；`ModelGatewayError` 时标记 `degraded` 并转 `agentic_audit`。
     - `agentic_tool(state, runtime)`：执行 `run_action(deps, pending_action, ...)`，按 `chunk_id` 去重追加 `hits`，追加 `_observe(...)` 至 `observations`，更新 `tool_calls` 与 `seen_calls`。
     - `agentic_audit(state, runtime)`：调用 `audit_evidence(..., allow_retry=False)`，映射输出父状态契约字段（`reranked_results`、`evidence_score`、`evidence_sufficient`、`evidence_audit`、`partial`、`coverage_gaps`、`next_action`、`fixed_reply`）。
   - 条件边 `after_agentic_decide`：`pending_action` 非空 → `agentic_tool`；重复未达上限 → 回边 `agentic_decide`；其余（finish / 超时 / 超预算 / 连续重复达上限 / 降级）→ `agentic_audit`。
   - `build_agentic_graph()`：`StateGraph(AgenticState, context_schema=AgentDeps, input_schema=AgenticInput, output_schema=AgenticOutput).compile(checkpointer=False)`。
5. `backend/src/rag_agent/agent/nodes/__init__.py`、`backend/src/rag_agent/agent/graphs/rag_qa.py`、`backend/src/rag_agent/agent/runtime.py`
   - `rag_qa.py` 使用 `StateGraph(AgentState, context_schema=AgentDeps)` 注册顶层节点与 `execute_agentic` 编译子图。
   - `runtime.py` 适配 `subgraphs=True`、`context=self._deps`、叶子节点过滤、`recursion_limit=64`、`max_concurrency=4`。
6. 测试更新与新增：
   - 更新 `backend/tests/unit/test_langsmith.py`（`build_rag_graph(InMemorySaver())` + `graph.invoke(..., context=deps)`）。
   - 更新 `backend/tests/unit/test_agent_graph.py` 中 Agentic 节点名断言（由 `execute_agentic` 更新为 `agentic_decide` / `agentic_tool` / `agentic_audit`）。
   - 新增 `backend/tests/unit/test_agent_nodes.py`（`@traced` 单双参 + `NODE_ATTR`、主图节点与条件边单测）。
   - 新增 `backend/tests/unit/test_agent_subgraphs.py`（Agentic 子图独立编译与全分支单测）。

### 切片 2：Chitchat 主图条件回边与用量修复

**改动文件与顺序**：
1. `backend/src/rag_agent/agent/nodes/bypass.py`
   - 改写 `reply_chitchat(state, runtime: Runtime[AgentDeps])`：移除 `for attempt in range(MAX_CHITCHAT_TRIES)` 循环；若 `state.get("chitchat_attempt", 0) > 0` 则在流式输出前先发 `emit({"type": "reset"})`；仅执行 1 次 `deps.chat.stream(...)`，递增 `chitchat_attempt`，将本次 `usage` 通过 `with_usage` 写入轨迹；回答非空时写入 `answer`、`citations=[]`、`context=""`、`evidence_sufficient=False`、`validation_result={...}`。
   - 新增顶层节点 `@traced("chitchat_fallback", ...)` `chitchat_fallback(state)`：若已尝试过且需覆盖草稿则由回边/兜底逻辑确保输出干净，发送 `_emit(CHITCHAT_FALLBACK)` 并写入兜底 `answer` 与 `validation_result`。
2. `backend/src/rag_agent/agent/routers/__init__.py`
   - 新增 `after_chitchat(state: AgentState) -> str`：
     - `(state.get("answer") or "").strip()` 非空 → `"format_response"`；
     - `state.get("chitchat_attempt", 0) < MAX_CHITCHAT_TRIES` → `"reply_chitchat"`；
     - 否则 → `"chitchat_fallback"`。
3. `backend/src/rag_agent/agent/nodes/__init__.py`、`backend/src/rag_agent/agent/graphs/rag_qa.py`
   - 注册 `chitchat_fallback`；将 `reply_chitchat → format_response` 替换为 `add_conditional_edges("reply_chitchat", after_chitchat, ["reply_chitchat", "chitchat_fallback", "format_response"])` 与 `add_edge("chitchat_fallback", "format_response")`。
4. 测试补充：
   - 在 `backend/tests/unit/test_agent_nodes.py` 中补充 `reply_chitchat`、`chitchat_fallback`、`after_chitchat` 独立单测。
   - 在 `backend/tests/unit/test_agent_graph.py` 中补充空回复触发 `reset` + 条件回边重试、达 `MAX_CHITCHAT_TRIES` 路由 `chitchat_fallback`、两次尝试 `usage` 均进入 `trace` 且合计不漏的断言。

### 切片 3：Adaptive 隔离子图 + `durability="exit"` 验证 + 前端标签 + 全量收口

**改动文件与顺序**：
1. `backend/src/rag_agent/agent/nodes/adaptive.py` + 新增 `backend/src/rag_agent/agent/graphs/adaptive.py`
   - 私有状态：`AdaptiveInput`、`AdaptiveState`、`AdaptiveOutput`（不含父图 `trace` 作为输入；私有通道包括 `lanes: list[dict[str, Any]]`、`round_lanes: Annotated[list[dict[str, Any]], operator.add]`、`pending_tasks: list[dict[str, Any]]`、`retry_lane_ids: list[str]`、`adaptive_retry: int`、`reranked_results`、`trace` 等）。
   - 四个顶层节点（均带 `@traced`）：
     - `adaptive_prepare(state)`：筛选本轮待执行动作（首轮全量，重试轮仅 `retry_lane_ids`），为每条动作附带其在原 `actions` 中的下标 `order`（`0..len-1`），写入 `pending_tasks`，并通过 `Overwrite([])` 清空 `round_lanes`，避免上一轮残留。
     - 条件派发路由 `dispatch_adaptive_actions(state)`：若 `pending_tasks` 非空，返回 `[Send("adaptive_run_action", {"task": task, "category": state.get("category", "")}) for task in pending_tasks]`；否则直达 `"adaptive_merge"`。
     - `adaptive_run_action(state, runtime)`：调用 `run_action(deps, action, category=category, top_k=TOP_K)`；捕获非致命 `Exception`（不吞 `KeyboardInterrupt` / `SystemExit`），构造 spec 规定的降级 lane `{order, id, type, query, ok: False, hits: [], error: f"{type(exc).__name__}: {exc}"[:300]}`，并调用 `degraded(update, f"动作 {action['id']}({action['type']}) 执行失败：{exc}")`；返回 `{"round_lanes": [lane]}`。
     - `adaptive_merge(state)`：以 `action["id"]` 为键将 `round_lanes` 覆盖合并进旧 `lanes`（无论新 lane 的 `ok` 为 `True` 还是 `False` 均覆盖），严格按 `order`（对应原 `actions` 顺序）排序输出 `lanes`；按归并后 lane 顺序提取 `hits`，以 `str(hit.get("chunk_id"))` 保序去重写入 `reranked_results`；支持任意自定义 `action["id"]`。
     - `adaptive_evaluate(state, runtime)`：复用 `_lane_ok` 与 `audit_evidence` 判定缺口与重试预算，设置 `retry_lane_ids`、`adaptive_retry`、`evidence_score`、`evidence_sufficient`、`evidence_audit`、`coverage_gaps`、`partial`、`next_action`、`fixed_reply`。
   - 条件边 `after_adaptive_evaluate`：`next_action == "retry_missing"` → `"adaptive_prepare"`；否则 → `END`。
   - `build_adaptive_graph()`：`StateGraph(AdaptiveState, context_schema=AgentDeps, input_schema=AdaptiveInput, output_schema=AdaptiveOutput).compile(checkpointer=False)`。
   - 移除 `ThreadPoolExecutor` 与旧 `execute_adaptive` / `evaluate_adaptive` 函数。
2. `backend/src/rag_agent/agent/nodes/__init__.py`、`backend/src/rag_agent/agent/routers/__init__.py`、`backend/src/rag_agent/agent/graphs/rag_qa.py`
   - 主图移除 `evaluate_adaptive` 节点；`execute_adaptive` 挂载 `build_adaptive_graph()`；`after_adaptive` 仅路由 `reply_fixed` / `assemble_context`（不再回边 `execute_adaptive`）。
3. `backend/src/rag_agent/agent/runtime.py`
   - 开启 `durability="exit"`，并配合 `config={"recursion_limit": 64, "max_concurrency": 4}`。
4. `frontend/src/lib/nodes.ts`
   - 在 `NODE_LABEL` 中新增 8 个新叶子节点中文标签（`chitchat_fallback`、`agentic_decide`、`agentic_tool`、`agentic_audit`、`adaptive_prepare`、`adaptive_run_action`、`adaptive_merge`、`adaptive_evaluate`），同时**保留** `execute_adaptive`、`evaluate_adaptive`、`execute_agentic` 三个历史键。
5. `backend/README.md`（可选）
   - 若注释或目录描述提及旧编排，仅做最小同步说明；无必要则不改。
6. 测试完善与基线核对：
   - `backend/tests/unit/test_agent_subgraphs.py`：补全 Adaptive 子图 7 项单测场景（见 AC-6）。
   - `backend/tests/unit/test_agent_graph.py`：更新 Adaptive 叶子节点断言；补充最深路径（5 轮 Agentic + 1 轮生成校验重试）与超限 `GraphRecursionError` 测试、旧格式存量 checkpoint 读取与续聊测试、计数 saver `put <= 2` 断言、子图成功/降级/异常三条路径 `steps` 与 `usage` 一致性测试。
   - `backend/tests/integration/test_chat_api.py`（或新增 `backend/tests/integration/test_chat_persistence.py`）：补充真实 `PostgresSaver` + SSE 中途断连 + 写放大计数 + 节点异常保护集成测试。
   - 运行多分支基线核对（`test_qa_branch_baseline.py`、`test_qa_fact_eval.py` 与 `--compare` 离线核对）。

---

## AC-1 ~ AC-13 验收与测试映射

| 验收标准 | 证明方式（测试文件 / 用例 / 命令） |
| --- | --- |
| **AC-1** 清除手写编排 | 仓库根执行 `grep -rnE "ThreadPoolExecutor\|for .* in range\(.*MAX_(AGENTIC_ITERS\|CHITCHAT_TRIES)\)\|time\.monotonic\(\)\|last_usage" backend/src/rag_agent/agent/nodes backend/src/rag_agent/agent/graphs` 无匹配。 |
| **AC-2** DI 与 `@traced` 签名 | `grep -rn "def make_" backend/src/rag_agent/agent/nodes` 无匹配；`tests/unit/test_agent_nodes.py` 验证 `@traced` 装饰 1 参 `(state)` 与 2 参 `(state, runtime)` 函数时 `inspect.signature` 参数形态正确、异常时挂载 `NODE_ATTR`、以及父图/子图均用 `context_schema=AgentDeps` 编译执行。 |
| **AC-3** 节点与子图独立单测 | `tests/unit/test_agent_nodes.py` 直接单测各核心节点与全部条件边路由；`tests/unit/test_agent_subgraphs.py` 独立 compile Agentic 与 Adaptive 子图执行 `invoke`/`stream`；执行 `cd backend && uv run pytest tests/unit/test_agent_nodes.py tests/unit/test_agent_subgraphs.py` 全绿。 |
| **AC-4** Agentic 子图与用量修复 | `tests/unit/test_agent_subgraphs.py` 验证：每轮 `agentic_decide`/`agentic_tool`/`agentic_audit` 独立轨迹；多轮调用 `steps` 中各 `usage` 合计等于全部模型调用之和；`deadline_at` 墙钟超时分支（通过 monkeypatch `time.time`）；finish、迭代/工具预算耗尽、连续重复上限、`ModelGatewayError` 降级分支。 |
| **AC-5** Chitchat 回边与用量修复 | `tests/unit/test_agent_nodes.py` + `tests/unit/test_agent_graph.py` 验证：首次空回复发 `reset` 后经 `after_chitchat` 回边重试；重试成功走 `format_response`；达 `MAX_CHITCHAT_TRIES` 走 `chitchat_fallback` 输出 `CHITCHAT_FALLBACK`；每次尝试的 `reply_chitchat` 均记录 `usage`，合计不漏。 |
| **AC-6** Adaptive 子图并发、降级与确定性 | `tests/unit/test_agent_subgraphs.py` 覆盖 7 项：(1) `sleep` 制造乱序完成仍按 `order` 保序归并；(2) 自定义 `action.id`；(3) 同 `id` 重试覆盖旧 lane（含重试失败 `ok=False` 覆盖旧值）；(4) `reranked_results` 按 `chunk_id` 保序去重；(5) 单路抛异常输出固定降级 dict 且轨迹标 `status="degraded"`，其余路正常完成并可触发单路重试；(6) 用线程安全计数器 + 屏障/短暂 sleep 测得并发峰值 `≤ 4`；(7) 相同输入重复 20 次输出完全一致。 |
| **AC-7** 状态清理与既有路径不变 | `tests/unit/test_agent_nodes.py` 断言 `AgentState.__annotations__` 与 `initialize` 返回字典均不含 `lanes`/`retry_lane_ids`/`adaptive_retry`/`react_steps` 且含 `chitchat_attempt=0`；`tests/unit/test_agent_graph.py` 中 `standard` 路径、检索重试、`initialize` 其余重置字段用例全部通过。 |
| **AC-8** 子图流与 Trace/Usage 一致性 | `tests/unit/test_agent_graph.py` 验证 `runtime.stream_chat` 在 `subgraphs=True` 下转发子图 `custom` 事件、仅对叶子节点发 `node` 事件、不重复上报 `execute_agentic`/`execute_adaptive`；构造成功、降级、子图中途抛异常 3 条路径，断言 runtime `steps`、父 `state["trace"]`、`trace_record["steps"]`、`_save_failed_trace` 落库 `steps` 与 `usage` 总额完全一致。 |
| **AC-9** 递归上限与最深路径 | `tests/unit/test_agent_graph.py` 断言 `GRAPH_RECURSION_LIMIT == 64`；构造 5 轮 Agentic（5 次决策 + 5 次工具 + 1 次审计）+ 1 轮生成校验重试最深合法路径不触发 `GraphRecursionError`；通过 monkeypatch 调小上限触发 `GraphRecursionError` 并验证 runtime 转为 `error` 事件且记录失败轨迹。 |
| **AC-10** 持久化与真实 PostgresSaver / SSE 断连 | 单测（`tests/unit/test_agent_graph.py`）：子图 `checkpointer is False`；预置改造前格式旧 checkpoint 验证 `history_from_checkpointer` / `history_via_graph` 与续聊；计数包装 `InMemorySaver` 断言单次正常请求 `put <= 2`。集成测试（`tests/integration/test_chat_api.py` 或 `test_chat_persistence.py`，本机 PostgreSQL + `ingest_test_*`）：(1) 正常持久化与多轮续聊及旧格式兼容；(2) 计数包装 `PostgresSaver` 单次正常请求 `put <= 2`；(3) 收到 `meta`/首 `token` 后主动关闭流（`GeneratorExit` / `_ChatEventStream.close()`），验证无未捕获异常、会话锁释放（同会话再问不返回 409）、已有历史不损坏、同会话后续请求正常完成；(4) 中途节点抛异常时历史不受损且失败轨迹落库。 |
| **AC-11** 前端标签与节点断言同步 | `frontend/src/lib/nodes.ts` 包含全部 8 个新叶子节点中文标签及 3 个保留历史键；`tests/unit/test_agent_graph.py` 节点序列断言全部同步更新并通过。 |
| **AC-12** 行为基线一致 | 改造前在基线提交先生成参考报告（或使用现有离线基线测试），改造后执行 `cd backend && uv run pytest tests/unit/test_qa_branch_baseline.py tests/unit/test_qa_fact_eval.py` 全绿，并复跑 `worker.evaluation.main --local-dataset ../dataset/qa_fact_check.jsonl --mode multi-branch --compare <baseline.json>` 核对无非预期差异。 |
| **AC-13** 全量门禁与三切片完成 | 三个切片全部完成后，运行下方全部验证命令全绿。 |

---

## `durability="exit"` 验证与回退策略

1. 在切片 3 落地 `durability="exit"` 后，优先在本机 PostgreSQL 环境运行 AC-10 真实 `PostgresSaver` 集成测试（含 SSE 断连与节点异常）。
2. 若出现以下**任一**情况，立即回退：
   - 正常完成后 `history_from_checkpointer` 与 `history_via_graph` 丢消息或不一致；
   - SSE 中途断连或节点异常导致 `PostgresSaver` 事务/连接异常、连接池泄漏、`chat_sessions` 会话锁残留（返回 409）、checkpoint 损坏或同 thread 后续请求失败；
   - LangGraph `1.3.5` 在 `subgraphs=True` + `durability="exit"` 组合下抛出框架级异常或丢失流事件。
3. **回退动作**：仅移除 `AgentRuntime.stream_chat` 中 `self._graph.stream(...)` 的 `durability="exit"` 参数（恢复 LangGraph 默认 `durability="async"`），保留子图 `checkpointer=False` 与所有其余编排改动；重新运行全部单元与集成测试，并在实现说明中记录复现现象及默认 `async` 下实测的单请求 `put` 写入次数。

---

## 验证命令清单

```bash
# 1. AC-1 静态检查（仓库根）
grep -rnE "ThreadPoolExecutor|for .* in range\(.*MAX_(AGENTIC_ITERS|CHITCHAT_TRIES)\)|time\.monotonic\(\)|last_usage" backend/src/rag_agent/agent/nodes backend/src/rag_agent/agent/graphs
grep -rn "def make_" backend/src/rag_agent/agent/nodes

# 2. 后端代码风格与全量测试（必须在 backend/ 下）
cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest

# 3. 节点与子图专项单测
cd backend && uv run pytest tests/unit/test_agent_nodes.py tests/unit/test_agent_subgraphs.py tests/unit/test_agent_graph.py tests/unit/test_langsmith.py

# 4. 行为基线核对
cd backend && uv run pytest tests/unit/test_qa_branch_baseline.py tests/unit/test_qa_fact_eval.py

# 5. 真实 PostgreSQL 集成测试（需 DATABASE_URL 与本机 PostgreSQL）
cd backend && uv run pytest -m integration tests/integration/test_chat_api.py

# 6. 前端检查与构建（必须在 frontend/ 下）
cd frontend && npm run lint && npm run typecheck && npm run build
```

## 实现约束提醒

- 不修改 `docs/req/59/spec.md` 与任何业务外配置文件。
- 编辑既有文件时保持原 LF/CRLF 换行格式，避免整文件 diff（注意 `adaptive.py`、`agentic.py`、`bypass.py`、`plan.py`、`route.py`、`checkpoints.py` 当前为 CRLF）。
- `backend/` 变更若涉及依赖勿漏 `--extra local`；本需求不改依赖，无需重装。
- 集成测试只使用 `ingest_test_*` 临时 schema，严禁触碰 `ingest_bge_m3_1024`。
