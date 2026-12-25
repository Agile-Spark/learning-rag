ui: false

# 需求 59：将 Agent 流程中手写编排（Agentic / Adaptive / Chitchat）统一迁入 LangGraph 编排

- Issue：[Agile-Spark/nexa-agent#59](https://github.com/Agile-Spark/nexa-agent/issues/59)
- 基准分支：`main`
- 界面标记说明：`ui: false`。本需求仅在 `frontend/src/lib/nodes.ts` 的 `NODE_LABEL` 字典中补充新叶子节点中文标签（`StepTimeline.tsx` 已有未知节点名回退，不改动任何页面、组件、样式、布局或交互，无需 UI 原型设计）。

## 背景与目标

问答主图（`backend/src/rag_agent/agent/graphs/rag_qa.py`）已是 LangGraph `StateGraph`，但仍有三处核心编排由节点内业务代码手写：

| 位置 | 当前手写编排 | 问题 |
| --- | --- | --- |
| `nodes/agentic.py` | `for` ReAct 循环 + `time.monotonic()` | 迭代/超时/去重为节点局部变量，不可观测；只上报 `last_usage`，漏记前几轮用量 |
| `nodes/adaptive.py` | `ThreadPoolExecutor` + `pool.map`（上限 4） | 手工并发归并 lanes、按 `chunk_id` 去重，单路异常直接打崩整节点 |
| `nodes/bypass.py` | `for attempt in range(MAX_CHITCHAT_TRIES)` | 同样只上报 `last_usage`，漏记失败重试轮次的用量 |

**目标**：基于锁定的 LangGraph `1.3.5` 生态能力，采用「主图 + 隔离子图」架构，将上述三处手写编排全部迁入 LangGraph；节点与路由支持独立单测；`standard` 路径维持现状；保持父状态对外契约、存量会话历史与公开 SSE 协议完全兼容。

## 范围 / 不做什么

### 范围

本需求按 3 个实施切片交付，**全部切片验证通过才算完成**：

1. **切片 1**：`AgentRuntime` 子图流适配（`subgraphs=True`）+ 依赖注入改造（`context_schema=AgentDeps` + `Runtime[AgentDeps]` + `traced` 双参适配）+ Agentic 隔离子图（`graphs/agentic.py`）与节点/子图单测。
2. **切片 2**：Chitchat 主图条件回边（`reply_chitchat` 单次尝试 + `chitchat_fallback`）与 `reset`/usage 验收。
3. **切片 3**：Adaptive 隔离子图（`graphs/adaptive.py`，含 `Send` 并发、`max_concurrency=4`、单路异常降级）+ `durability="exit"` 持久化与真实 `PostgresSaver` / SSE 断连验证 + 最深路径递归测试 + `frontend/src/lib/nodes.ts` 标签更新 + 全量门禁与行为基线核对。

允许改动的路径：
- `backend/src/rag_agent/agent/`（`graphs/`、`nodes/`、`routers/`、`state.py`、`tracing.py`、`runtime.py`、`deps.py`）
- `backend/tests/unit/`、`backend/tests/integration/`、`backend/tests/support/`
- `frontend/src/lib/nodes.ts`
- `backend/README.md`（若同步更新流程图注释）

### 不做什么

- 不引入 `interrupt()` / `Command(resume)`，不改 `chat_sessions` 状态机，不承诺断点续跑（另立需求）。
- 不将 `standard` 路径子图化；不做 `EvidenceBundle` / `RequestState` 顶层状态重构。
- 不改检索、重排、生成、证据审计与校验算法及提示词。
- 不改公开 SSE 协议（`api/admin/public.py` 白名单事件名与字段不变）、不改数据库 schema 与迁移、不改 thread key（`chat:v1:<session_id>` / `eval:v1:...`）。
- 不改评测数据集与评测口径；不迁移非 agent 流程（如入库/评测 worker）。
- 不使用 `RetryPolicy`、`TimeoutPolicy`、`ToolNode`、`create_react_agent`、`CachePolicy` 及 LangGraph 1.3.5 不存在的 `langgraph.testing`。
- 不改动 `frontend/` 除 `frontend/src/lib/nodes.ts` 外的任何组件、样式或页面。

## 架构与行为约束

### 1. 依赖注入与 `@traced` 适配

- 父图与子图均使用 `StateGraph(..., context_schema=AgentDeps)` 编译，调用 `stream` / `invoke` 时通过 `context=deps` 传入 `AgentDeps`。
- 需要依赖的节点写成顶层函数 `(state, runtime: Runtime[AgentDeps]) -> dict[str, Any]`，移除闭包工厂 `make_*`；纯状态节点保持 `(state) -> dict[str, Any]`。
- `tracing.py` 中 `@traced` 同时适配 `(state)` 与 `(state, runtime)` 两种签名（保持被装饰函数签名可被 LangGraph 正确识别为单参或双参节点），失败时仍在异常对象上挂载 `NODE_ATTR` 记录出错的叶子节点名。

### 2. 状态隔离与父子状态契约

- 子图（Agentic、Adaptive）各自拥有私有 `TypedDict` 状态，使用 `input_schema` 接收父状态必要字段，使用 `output_schema` 将结果映射回父状态既有键名（如 `reranked_results`、`evidence_score`、`evidence_sufficient`、`evidence_audit`、`partial`、`coverage_gaps`、`next_action`、`fixed_reply`、`trace`）。
- 从父 `AgentState` 及 `initialize.py` 清零项中移除子图私有键：`lanes`、`retry_lane_ids`、`adaptive_retry`、`react_steps`。
- 父 `AgentState` 新增 `chitchat_attempt: int`（由 `initialize.py` 重置为 `0`），用于主图 Chitchat 条件回边计数。
- `standard` 路径与 `initialize` 其余字段重置语义维持不变。

### 3. 三处编排迁移细则

#### 3.1 Agentic 子图（`graphs/agentic.py`，主图挂载节点名 `execute_agentic`）

- 子图拓扑：`START → agentic_decide ⇄ agentic_tool → agentic_audit → END`（`agentic_decide` 在结束/超预算/超时/连续重复/决策降级时直达 `agentic_audit`）。
- 超时控制改为可序列化墙钟时间戳 `deadline_at: float`（首次进入 `agentic_decide` 时初始化为 `time.time() + AGENTIC_TIMEOUT_S`，不再使用 `time.monotonic()`）。
- 每轮 `agentic_decide`、`agentic_tool`、`agentic_audit` 各自使用 `@traced` 记录轨迹；每次模型调用均通过 `with_usage` 上报当次用量，彻底修复多轮决策只报 `last_usage` 的漏记问题。
- 保留既有上限与终止条件：`MAX_AGENTIC_ITERS`（5）、`MAX_AGENTIC_TOOLS`（5）、`CONSECUTIVE_DUP_LIMIT`（2）、`ModelGatewayError` 降级后转 `agentic_audit` 做最终判定。

#### 3.2 Chitchat 主图条件回边（留在 `graphs/rag_qa.py`）

- 拓扑：`fast_route(chitchat) → reply_chitchat`，经条件边 `after_chitchat` 路由：
  - `answer` 非空 → `format_response`；
  - `answer` 为空且 `chitchat_attempt < MAX_CHITCHAT_TRIES` → 回边 `reply_chitchat`（重试轮次进入时在流式输出前发 `emit({"type": "reset"})`）；
  - `answer` 为空且已达 `MAX_CHITCHAT_TRIES` → `chitchat_fallback` → `format_response`。
- `reply_chitchat` 每次调用仅执行 1 次模型流式请求，递增 `chitchat_attempt` 并记录当次 `with_usage`；`chitchat_fallback` 输出 `CHITCHAT_FALLBACK` 文本（发 `token` 事件）并写入兜底字段。两次尝试的 usage 均进入 `trace`，不漏记。

#### 3.3 Adaptive 子图（`graphs/adaptive.py`，主图挂载节点名 `execute_adaptive`）

- 子图拓扑：`START → adaptive_prepare → Send(adaptive_run_action) → adaptive_merge → adaptive_evaluate`，`adaptive_evaluate` 按缺口与重试预算通过条件边决定回边至 `adaptive_prepare` 或 `END`。
- 并发上限通过 LangGraph 原生配置 `max_concurrency=4` 控制，移除 `ThreadPoolExecutor`。
- `adaptive_prepare` 为待执行的每条动作附带其在原 `actions` 列表中的下标 `order`（`0..len-1`），通过 `Send("adaptive_run_action", ...)` 派发（重试轮次仅派发 `retry_lane_ids` 对应的缺失路，并通过 `Overwrite` 或自定义 reducer 清理上一轮单轮产出通道，避免旧批次结果残留）。
- `adaptive_merge` 按 `order` 顺序归并所有 lane：同 `action["id"]` 的新结果（无论 `ok` 为 `True` 或 `False`）必须覆盖旧 lane；按归并后的 lane 顺序提取 `hits`，以 `str(hit.get("chunk_id"))` 保序去重写入 `reranked_results`；支持任意自定义 `action.id`。
- **单路异常降级（显式行为变更，已敲定细节）**：
  - `adaptive_run_action` 捕获 `run_action` 抛出的非致命 `Exception`（不吞 `KeyboardInterrupt`/`SystemExit`），不得打崩其他并行路或整个子图。
  - 异常路输出固定形态的降级 lane：
    ```python
    {
        "order": order,
        "id": action["id"],
        "type": action["type"],
        "query": action.get("query", ""),
        "ok": False,
        "hits": [],
        "error": f"{type(exc).__name__}: {exc}"[:300],
    }
    ```
  - 同时通过 `degraded(update, f"动作 {action['id']}({action['type']}) 执行失败：{exc}")` 标记该步轨迹为 `status="degraded"` 并写入 `reason`（`format_response` 自动将其计入 `response["degraded"]`）。
  - 下游 `adaptive_merge` 照常按 `order` 归并该 lane，`adaptive_evaluate` 将其识别为缺失路（触发缺口记录与在预算内的单路重试；重试成功则同 `id` 覆盖旧失败 lane，预算耗尽后基于其余有效路输出 `partial` 回答或无证据时转 `refuse`/`clarify`）。

### 4. Runtime 子图流适配与 Trace / Usage 一致性

- `AgentRuntime.stream_chat` 调用 `self._graph.stream(..., stream_mode=["updates", "custom"], subgraphs=True, context=self._deps)`。
- 流事件分发规则：
  - `mode == "custom"`：无论来自主图还是子图（任意 `namespace`），一律按原格式转发（`token`、`reset` 等）。
  - `mode == "updates"`：仅对**叶子节点**（主图非子图节点，以及 `namespace != ()` 的子图内部节点）提取 `trace[-1]` 追加到 runtime `steps` 并发出 `{"event": "node", "data": record}`；主图侧子图边界汇总更新（`namespace == ()` 且节点名为 `execute_agentic` 或 `execute_adaptive`）**不**重复发出 `node` 事件、**不**重复追加 `steps`。
- 子图 `output_schema` 将子图内累计的 `trace` 列表回写父状态，经 `merge_trace` 合并至父 `AgentState["trace"]`。
- 一致性要求：在**成功**、**降级**、**子图中途抛异常**三条路径下，runtime 累计的 `steps`、父图 `state["trace"]`（成功/降级）、`trace_record["steps"]`（成功/降级）以及 `_save_failed_trace` 写入的 `steps`（异常）必须与实际执行的叶子节点完全一致，且各步 `usage` 合计不重不漏（`TraceStore` 基于 `steps` 聚合的 token 总额等于本次请求所有模型调用用量之和）。

### 5. 新叶子节点名与 `frontend/src/lib/nodes.ts` 标签清单（已敲定细节）

`frontend/src/lib/nodes.ts` 的 `NODE_LABEL` 必须补齐以下 8 个新叶子节点中文标签，同时**保留**既有 3 个历史节点键（`execute_adaptive`、`evaluate_adaptive`、`execute_agentic`），确保数据库 `agent_traces` 中存量历史轨迹在管理员时间轴仍显示中文：

| 节点名 | 中文标签 | 来源 |
| --- | --- | --- |
| `chitchat_fallback` | `"寒暄兜底"` | 主图（新增） |
| `agentic_decide` | `"多步决策"` | Agentic 子图（新增） |
| `agentic_tool` | `"多步取证调用"` | Agentic 子图（新增） |
| `agentic_audit` | `"多步证据审计"` | Agentic 子图（新增） |
| `adaptive_prepare` | `"分路取证准备"` | Adaptive 子图（新增） |
| `adaptive_run_action` | `"分路动作执行"` | Adaptive 子图（新增） |
| `adaptive_merge` | `"分路结果归并"` | Adaptive 子图（新增） |
| `adaptive_evaluate` | `"分路证据评估"` | Adaptive 子图（新增） |
| `execute_adaptive` | `"自适应取证"` | 保留（存量轨迹兼容） |
| `evaluate_adaptive` | `"分路证据评估"` | 保留（存量轨迹兼容） |
| `execute_agentic` | `"多步取证"` | 保留（存量轨迹兼容） |

### 6. `recursion_limit` 取值与最深路径校准（已敲定细节）

- 取值：**`GRAPH_RECURSION_LIMIT = 64`**，在 `AgentRuntime.stream_chat` 调用 `self._graph.stream` 时经 config 显式传入 `"recursion_limit": GRAPH_RECURSION_LIMIT`。
- 最深路径校准依据：
  - 当前最深合法路径为「Agentic 5 轮决策 + 5 次工具调用 + 1 次审计（子图 11–12 步）+ 主图前缀 3 步 + 主图生成含 1 次校验重试与收尾 9 步」，合计约 **23–24** 个 superstep（已逼近 LangGraph 默认值 25）。
  - 选定 `64`（`> 2.5 ×` 最深合法路径步数），既保证 5 轮 Agentic + 1 轮生成重试及后续小幅扩展不误触 `GraphRecursionError`，又能在出现意外死循环时快速熔断并由 runtime 捕获转为 `error` 事件。

### 7. 持久化、`durability="exit"` 验证口径与回退判定（已敲定细节）

- 子图编译时显式传入 `checkpointer=False`（仅父图挂载 `checkpointer`）。
- 父图流式执行默认启用 `durability="exit"`（单次正常请求 checkpoint `put` 写入次数 ≤ 2，实测由 5 降至 1）。
- **真实 `PostgresSaver` + SSE 断连验证口径**（集成测试，使用本机 PostgreSQL + `ingest_test_*` 临时 schema）：
  1. **正常落库与多轮续聊**：完成一轮对话后，`history_from_checkpointer` 与 `history_via_graph` 读出的用户/助手消息（含 `citations`、`trace_id`）一致；同 thread 第二轮能读到第一轮历史且不残留上轮临时状态；改造前格式写入的存量 thread 历史读取与续聊正常。
  2. **写放大计数**：使用计数包装器统计单次正常请求 `put` 次数 ≤ 2。
  3. **SSE 中途断连**：客户端在收到 `meta` 或首个 `token` 后主动关闭流（触发 `GeneratorExit` / `_ChatEventStream.close()`），验证：
     - 服务端无未捕获异常、连接池无泄漏、`chat_sessions` 会话锁正常释放（同会话下一次请求不返回 409）；
     - 不产生损坏 checkpoint，不破坏该 thread 既有已完成历史；
     - 断连后同一 `session_id` 发起新请求可正常完成并持久化。
  4. **中途节点异常**：节点抛出异常时，已有历史不受损，失败轨迹正常落库。
- **回退默认 `async` 的判定条件**：满足以下任一情况，则父图移除 `durability="exit"`、回退 LangGraph 默认 `durability="async"`，并在实现报告中记录复现现象与默认 `async` 下的单请求 `put` 写入次数：
  - `durability="exit"` 在真实 `PostgresSaver` 下导致正常完成后 `history_from_checkpointer` / `history_via_graph` 丢消息或结果不一致；
  - SSE 中途断连或节点异常导致 `PostgresSaver` 事务/连接异常、会话锁残留、checkpoint 损坏或同 thread 后续请求失败；
  - LangGraph `1.3.5` 在 `subgraphs=True` + `durability="exit"` 组合下出现框架级异常或丢流事件。

## 验收标准

- **AC-1（清除手写编排）**：在仓库根执行 `grep -rnE "ThreadPoolExecutor|for .* in range\(.*MAX_(AGENTIC_ITERS|CHITCHAT_TRIES)\)|time\.monotonic\(\)|last_usage" backend/src/rag_agent/agent/nodes backend/src/rag_agent/agent/graphs` 无匹配（若存在纯数据变换 helper 的普通 `for`，不得命中上述模式且须在评审中确认）。
- **AC-2（依赖注入与 `@traced` 签名）**：父图与子图均以 `context_schema=AgentDeps` 构建，依赖节点为顶层 `(state, runtime: Runtime[AgentDeps])` 函数、纯节点为 `(state)` 函数，`backend/src/rag_agent/agent/nodes` 中无 `make_*` 闭包工厂残留；`@traced` 单双参调用及异常挂载 `NODE_ATTR` 均有单测覆盖通过。
- **AC-3（节点与子图独立单测）**：新增 `backend/tests/unit/test_agent_nodes.py`（直接单测各节点与条件边路由函数）与 `backend/tests/unit/test_agent_subgraphs.py`（独立 compile Agentic 与 Adaptive 子图后执行 `invoke`/`stream`），覆盖主路径与边界条件，执行 `cd backend && uv run pytest tests/unit/test_agent_nodes.py tests/unit/test_agent_subgraphs.py` 全部通过。
- **AC-4（Agentic 子图与用量修复）**：单测验证 Agentic 每轮 `agentic_decide`、`agentic_tool`、`agentic_audit` 均有独立 `@traced` 步骤；多轮调用的 `steps` usage 合计等于各次模型调用用量之和（不再只记最后一轮）；墙钟超时使用 `deadline_at` 判定；覆盖 finish、迭代/工具预算耗尽、连续重复动作、决策异常降级分支。
- **AC-5（Chitchat 回边与用量修复）**：单测验证 `reply_chitchat` 空回复时先发 `reset` 再触发条件回边重试，达到 `MAX_CHITCHAT_TRIES` 后路由至 `chitchat_fallback` 输出 `CHITCHAT_FALLBACK`；多次尝试的 `reply_chitchat` 步骤均记录当次 `usage`，合计不漏记。
- **AC-6（Adaptive 子图并发、降级与确定性）**：单测验证 Adaptive 子图：(1) 乱序完成时按 `order` 保序归并；(2) 支持自定义 `action.id`；(3) 同 `id` 重试覆盖旧 lane（含重试结果为失败的情况）；(4) `reranked_results` 按 `chunk_id` 保序去重；(5) 单路异常时输出 `{order, id, type, query, ok: False, hits: [], error}` 且该步轨迹标 `status="degraded"`，其余路正常完成；(6) 并发执行峰值 `≤ 4`；(7) 相同输入重复执行 20 次输出完全一致。
- **AC-7（状态清理与既有路径不变）**：`lanes`、`retry_lane_ids`、`adaptive_retry`、`react_steps` 已从 `AgentState` 与 `initialize.py` 重置字典中移除；`standard` 路径节点序列、检索重试及 `initialize` 其余重置字段语义保持不变（由 `test_agent_graph.py` 覆盖通过）。
- **AC-8（子图流与 Trace / Usage 一致性）**：单测验证 `runtime.stream_chat` 在 `subgraphs=True` 下转发所有 `custom` 事件、仅对叶子节点发 `node` 事件且不重复上报子图边界节点；在成功、降级、子图中途抛异常三条路径下，runtime `steps`、父 `state["trace"]`、`trace_record["steps"]` 与 `_save_failed_trace` 落库 `steps` 一致，且 `usage` 不重不漏。
- **AC-9（递归上限与最深路径）**：`runtime.py` 显式传入 `recursion_limit = 64`；单测构造 5 轮 Agentic + 1 轮生成校验重试的最深路径不触发 `GraphRecursionError`，且超限时仍触发 `GraphRecursionError` 并转为 `error` 事件。
- **AC-10（持久化与真实 PostgresSaver / SSE 断连）**：子图均配置 `checkpointer=False`；单测验证存量旧 thread 历史读取与同 thread 续聊通过，计数 saver 断言单次正常请求 checkpoint 写入 `≤ 2`（若触发回退默认 `async` 则记录实测写放大）；集成测试（真实 `PostgresSaver`）验证正常持久化、多轮续聊、SSE 中途断连（无异常、不锁死会话、不损坏历史、同会话后续请求成功）及中途节点异常保护全部通过。
- **AC-11（前端标签与节点断言同步）**：`frontend/src/lib/nodes.ts` 的 `NODE_LABEL` 包含全部 8 个新叶子节点中文标签及 3 个保留的历史节点键；`backend/tests/unit/test_agent_graph.py` 中的节点序列断言已同步更新为新叶子节点名并通过。
- **AC-12（行为基线一致）**：离线运行多分支基线核对（`branch_baseline` / `fact_runtime`，`standard`、`adaptive`、`agentic` 三模式），答复、引用、证据判定、缺口与来源顺序与改造前基线一致（`cd backend && uv run pytest tests/unit/test_qa_branch_baseline.py tests/unit/test_qa_fact_eval.py` 全绿，且复跑 `--compare` 核对无非预期差异）。
- **AC-13（全量门禁与三切片完成）**：三个实施切片全部完成；后端执行 `cd backend && uv run ruff check . && uv run ruff format --check . && uv run pytest` 全绿（含可用环境下的集成测试）；前端执行 `cd frontend && npm run lint && npm run typecheck && npm run build` 全绿。

## 待确认问题

无。Intake 评审结论为 READY，四项待敲定细节（新叶子节点中文标签清单、`recursion_limit = 64` 及校准依据、Adaptive 单路异常降级结构与 `degraded` 标记、`durability="exit"` 的真实 PostgresSaver + SSE 断连验证与回退判定条件）均已在本 spec 中明确落地。
