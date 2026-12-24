# nexa-agent 多业务扩展设计方案

草案 v0.1 · 2026-12-23 · 基于 Agile-Spark/nexa-agent 提交 bb3b9d5

## 1. 摘要

当前的 LangGraph 图就是“企业制度问答”这一个业务，平台能力与业务逻辑写在一起。本方案把它拆成三层：业务无关的**平台主图**、每个业务一个的**子图**、各业务共用的**能力层**。现有问答成为第一个业务 `policy_qa`。

目标：

- 新增业务时，只新增一个目录并在注册表加一行，不改主图、runtime 和 API。
- 流程相同、知识库不同的业务（如 HR 问答、法务问答）只靠配置接入。
- 业务之间的状态、知识库、权限相互隔离。
- 现有问答的行为和历史会话保持可用。

本期不做：动态插件加载、拆分微服务、多 Agent 自由协作、一个问题同时调用多个业务、多实例部署扩容。

## 2. 现状与问题

现有链路：`initialize → fast_route → plan_request / prepare_standard → standard / adaptive / agentic 取证 → 生成与校验 → 落轨迹`。证据评估、降级处理和节点轨迹做得比较扎实，应当保留。问题在扩展边界：

| 位置 | 现状 | 影响 |
| --- | --- | --- |
| `graphs/rag_qa.py`、`runtime.py` | 单张扁平图，runtime 写死 `build_rag_graph` | 所有业务挤在一张图里 |
| `state.py`、`initialize.py` | 40 多个字段共用一个 State，每轮手动清空 | 字段污染、漏清串轮 |
| `fast_route`、`planning/types.py` | 意图是封闭枚举，提示词写死“企业制度” | 新业务会被判为超范围 |
| `AgentDeps` | 依赖全部面向 RAG | 每个业务都要加字段 |
| 响应体、历史、`ChatRequest.category`、`agent_traces` | RAG 的数据形状，没有业务标识 | API、前端、看板连带修改 |
| `documents` 表与检索 | 没有知识库维度；`knowledge_ids` 只写不读 | 无法按业务隔离知识 |
| `content_sha256 UNIQUE` | 全库去重 | 同一文件不能进两个知识库 |
| 鉴权 | 共享 admin token，`user_id` 固定为 `admin` | 无法按人授权 |

`standard / adaptive / agentic` 是问答内部的检索策略，不作为业务扩展点。

## 3. 总体架构

```text
                  API（/chat、/chat/resume、/agents）
                                 |
  平台主图   intake -> dispatch -+-> policy_qa（子图） -+-> finalize -> persist_trace
                                 +-> hr_qa（同一模板） -+
                                 +-> 业务 B（子图）    -+
                                 +-> chitchat/fallback -+
                                 |
  能力层     模型网关 | 检索 | 引用生成与校验 | 工具 | 人机确认 | 追踪
                                 |
  基础设施   PostgreSQL（checkpoint、documents、向量、轨迹）
```

职责划分：

| 层 | 负责 | 不允许 |
| --- | --- | --- |
| 平台主图 | 会话、路由、权限、收尾、轨迹 | 出现任何业务字段或业务提示词 |
| 业务子图 | 自己的流程、状态、提示词 | 引用其他业务的代码 |
| 能力层 | 可复用的无业务状态能力 | 依赖某个业务的 State |

目录结构：

```text
rag_agent/agent/
  kernel/        graph.py state.py contract.py dispatch.py mount.py runtime.py tracing.py
  agents/
    registry.py
    policy_qa/   spec.py graph.py state.py routers.py prompts.py react.py nodes/
  capabilities/  retrieval/ answering/ tools/
```

## 4. 核心契约

### 4.1 业务声明

```python
@dataclass(frozen=True)
class AgentSpec:
    id: str                          # "policy_qa"，同时是主图节点名
    name: str                        # 展示名
    description: str                 # 给路由模型看
    examples: tuple[str, ...]        # 路由示例
    permission: str                  # 使用该业务所需权限
    params_model: type[BaseModel]    # 私有参数的校验模型
    node_labels: Mapping[str, str]   # 节点中文名，下发给前端
    build: Callable[[Platform], CompiledStateGraph]


@dataclass(frozen=True)
class Platform:
    settings: Settings
    chat: ChatClient
    rewrite_chat: ChatClient
    reranker: RerankClient | None
    agent_model: BaseChatModel       # 支持工具调用，复用网关的 Router
    search_for: Callable[[str], SearchService]   # 按 kb_id 取检索服务
    docs: DocStoreFactory
```

注册表是一个显式列表，启动时校验 `id` 唯一：

```python
def build_registry() -> tuple[AgentSpec, ...]:
    return (
        qa_spec(id="policy_qa", kb_id="default", name="制度问答"),
        # qa_spec(id="hr_qa", kb_id="hr", name="HR 问答"),
    )
```

### 4.2 输入与输出

```python
class AgentInput(TypedDict):
    question: str
    history: list[ChatMessage]
    params: dict
    user_id: str

class AgentResult(TypedDict):
    status: Literal["answered", "refused", "out_of_scope"]
    answer: str
    artifacts: dict     # 业务产物：citations、表单、单据号等

class AgentOutput(TypedDict):
    result: AgentResult
    trace: list[dict]
```

子图用 `StateGraph(PrivateState, input_schema=AgentInput, output_schema=AgentOutput)` 声明，私有字段不对外暴露。

### 4.3 主图状态

```python
class KernelState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]   # 键名保持不变，兼容旧会话
    request_id: str
    user_id: str
    session_id: str
    question: str
    started_at: float
    trace_id: str
    agent_id: str          # 本次请求显式指定，每次都传（可为空串）
    params: dict           # 同上，避免沿用上一轮的值
    active_agent: str      # 跨轮保留，用于追问路由
    result: AgentResult
    response: dict
    trace_record: dict
    trace: Annotated[list[dict], merge_trace]
```

## 5. 主图与子图挂载

子图包在函数节点里挂载，父子之间只通过契约传值：

```python
def mount(spec: AgentSpec, platform: Platform):
    graph = spec.build(platform)   # 不单独传 checkpointer，沿用父图的

    def node(state: KernelState) -> dict:
        out = graph.invoke({
            "question": state["question"],
            "history": history_of(state),
            "params": state.get("params", {}),
            "user_id": state["user_id"],
        })
        return {
            "result": out["result"],
            "active_agent": spec.id,
            "trace": [{**r, "agent": spec.id} for r in out["trace"]],
        }

    return node


def build_kernel(platform, specs, checkpointer):
    b = StateGraph(KernelState)
    b.add_node("intake", intake)
    b.add_node("dispatch", make_dispatch(platform, specs))
    b.add_node("chitchat", make_chitchat(platform, specs))
    b.add_node("fallback", make_fallback(specs))
    b.add_node("finalize", finalize)
    b.add_node("persist_trace", make_persist_trace(platform))
    for spec in specs:
        b.add_node(spec.id, mount(spec, platform))
        b.add_edge(spec.id, "finalize")
    b.add_edge(START, "intake")
    b.add_edge("intake", "dispatch")
    b.add_conditional_edges("dispatch", pick_target,
                            [*(s.id for s in specs), "chitchat", "fallback"])
    b.add_edge("chitchat", "finalize")
    b.add_edge("fallback", "finalize")
    b.add_edge("finalize", "persist_trace")
    b.add_edge("persist_trace", END)
    return b.compile(checkpointer=checkpointer)
```

不直接 `add_node(子图)` 的原因见附录 A：父子共享追加型字段时，轨迹会重复。

### 5.1 流式输出

```python
for ns, mode, chunk in graph.stream(
    inp, config, stream_mode=["updates", "custom"], subgraphs=True
):
    agent = ns[0].split(":")[0] if ns else "kernel"
    if mode == "custom":
        yield to_sse(chunk, agent=agent)     # token / reset / node
    elif not ns:                             # 响应与中断只读根图
        handle_root_update(chunk)
```

- 必须加 `subgraphs=True`，否则子图内的 token 事件收不到。
- 节点事件改为 `traced()` 直接 `emit({"type": "node", ...})`，不再从 `updates` 里取 `trace[-1]`。
- `__interrupt__` 的值是元组，且父子两层各出现一次；只处理根图那条。现有代码对它调用 `update.get` 会报错。

## 6. 路由设计

`dispatch` 按顺序判断，命中即停：

1. 请求带 `agent_id`：校验存在且有权限后直接使用，否则报错，不静默改派。
2. 命中寒暄正则：走 `chitchat`。
3. 用户只有一个可用业务：直接使用。
4. 调路由模型：输入问题、最近历史、`active_agent`、各业务的描述与示例，输出 `{"agent_id": "..." | "chitchat" | "none"}`。
5. 模型失败或解析失败：沿用 `active_agent`，没有则用默认业务，轨迹标记 `degraded`。

要点：

- 候选列表先按用户权限过滤，再交给模型；模型输出再校验一次。
- `active_agent` 只是参考，不锁定会话，用户可以中途换业务。
- 原 `fast_route` 拆开：选业务在主图；范围判断、问题改写和复杂度判断在子图首节点 `triage`（见 7.3）。多业务时比单业务多一次路由调用。
- `out_of_scope` 的回复列出用户当前可用的业务，不再写死“企业制度”。

## 7. 第一个业务：policy\_qa

问答子图先精简再扩展：简单问题检索一次直接作答，复杂或证据不足的问题进入受限的 ReAct 取证循环。`standard / adaptive / agentic` 三种模式和 `plan` 节点取消。

### 7.1 现有流程的问题

- 检索链有两套实现：图里的 `dense → sparse → fusion → rerank` 节点，与 `tools/passages.py` 的 `search_passages()`。
- adaptive 的重试无效：重试发出的检索词和参数与第一次相同。
- agentic 路径的拒答几乎失效：只要检索到内容，证据评分不过也会按“部分覆盖”继续作答。
- 证据打分过松：重排默认关闭，此时 BM25 前 3 名且与问题有任意两字重合即算充分。实测向量分 0.05 的无关条文也能通过。
- 引用校验过松：原文中找不到的数字只记警告；不带引用的句子不逐句检查；引用句与原文有任意 4 字重合即通过。

### 7.2 目标流程

```text
triage   ──超范围──────────────> refuse
triage   ──简单──> retrieve ──> evaluate
triage   ──复杂──> react ─────> evaluate
evaluate ──每一项都有依据──────> generate ──> check
evaluate ──缺项且未进过循环────> react
evaluate ──循环后仍缺项────────> refuse
check    ──通过────────────────> 下发回答
check    ──重生成一次仍不过────> refuse
```

- `retrieve`：向量与 BM25 并行召回，融合、重排。两路命中数写进轨迹摘要。
- `evaluate`：按问题的每个要点分别判断。任一要点缺依据就不作答，不给部分答案。
- `check`：校验不通过时重生成一次，再不通过则拒答。取消摘录原文兜底。

### 7.3 triage

`triage` 是子图的第一个节点，一次模型调用完成范围判断、问题改写和复杂度判断：

```json
{"in_scope": true, "query": "补全指代后的独立问题", "complex": true,
 "items": ["A 制度的审批权限", "B 制度的审批权限"]}
```

- `items` 是回答问题必须覆盖的要点。`react` 的每个查询标明所属要点，`evaluate` 按要点而不是按查询判断，换词重试失败不会导致误拒。
- 对比、列举、多条件、跨文档的问题记为复杂。有对话历史不等于复杂，追问改写完整后可以走简单路径。
- 复杂问题直接进循环。只看首次检索分数会漏判，例如对比两份制度时只命中一份也可能得高分。
- 使用 `rewrite_chat` 模型。调用或解析失败时重试一次，仍失败则回复暂时无法处理，不猜测要点。

### 7.4 ReAct 取证

`react` 是一个子图，用 LangChain 的 `create_agent` 生成，不手写执行步骤。循环、消息维护、工具并行执行和参数校验由它负责；项目只写工具、状态字段和少量中间件。子图只收集证据，能否作答仍由外层的 `evaluate` 决定。

```text
evaluate 之前的节点 ──> react（包装节点） ──> evaluate
                          └ create_agent 子图
                              model ──有工具调用──> tools（并行） ──> model
                              model ──无调用 / 超限 / 超时──> 结束
```

输入是改写后的问题、要点列表、对话历史和首次检索的命中。输出只有带要点序号的命中，模型最后的文字丢弃。

```python
class EvidenceState(AgentState):
    hits: Annotated[list[dict], merge_hits]   # 按 (item, chunk_id) 去重，支持并行写入

@dataclass
class EvidenceContext:                        # 运行时注入，模型看不见
    kb_id: str
    category: str
    search: Callable
    deadline: float

@tool
def search_passages(query: str, item: int,
                    runtime: ToolRuntime[EvidenceContext]) -> Command:
    """按要点检索制度条文。item 是要点序号。"""
    ctx = runtime.context
    hits = ctx.search(query, kb_id=ctx.kb_id, category=ctx.category)
    return Command(update={
        "hits": [{**h, "item": item} for h in hits],
        "messages": [ToolMessage(render(hits), tool_call_id=runtime.tool_call_id)],
    })

class Deadline(AgentMiddleware):
    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        if time.monotonic() >= runtime.context.deadline:
            return {"jump_to": "end"}

def build_react(platform):
    return create_agent(
        platform.agent_model,
        [search_passages, search_in_docs, list_documents],
        system_prompt=EVIDENCE_PROMPT,
        state_schema=EvidenceState,
        context_schema=EvidenceContext,
        middleware=[
            Deadline(),
            ModelCallLimitMiddleware(run_limit=5, exit_behavior="end"),
            ToolCallLimitMiddleware(run_limit=8),
            TraceMiddleware(),                # 节点事件与用量
        ],
    )

def make_react(platform):
    agent = build_react(platform)

    def node(state: QAState) -> dict:
        out = agent.invoke(
            {"messages": task_messages(state), "hits": state.get("hits", [])},
            context=evidence_context(platform, state),
        )
        return {"hits": out["hits"], "explored": True}

    return node
```

- 原有的 JSON 决策提示词、解析、迭代循环和重复调用判断全部删除。重复调用由次数上限兜住。
- 子图不单独传 checkpointer，取证过程的消息不进入会话历史。
- `Deadline` 只在模型调用前检查，模型请求本身还要设超时。
- 检索或模型异常时回复暂时无法核实，不用已拿到的部分证据作答。
- 调用次数 5 和 8 是初始值，按评测调整。
- 新增依赖 `langchain` 和 `langchain-litellm`。模型用 `ChatLiteLLMRouter` 复用网关现有的 LiteLLM Router。
- 生产使用的对话模型必须支持工具调用，接入前需确认。

### 7.5 节点去向

| 现有节点 | 去向 |
| --- | --- |
| `initialize` | 主图 `intake`；业务字段的重置逻辑删除 |
| `fast_route` | 拆为主图 `dispatch` 与子图 `triage` |
| `plan_request`、`prepare_standard` | 删除；改写并入 `triage` |
| `dense_retrieval`、`sparse_retrieval`、`fusion`、`rerank` | 合并为 `retrieve` |
| `execute_adaptive`、`evaluate_adaptive` | 删除；并行检索由 `react` 承担 |
| `execute_agentic` | 替换为子图 `react` |
| `evaluate_retrieval` | `evaluate` |
| `assemble_context`、`generate_answer` | 合并为 `generate`，实现移入 `capabilities/answering` |
| `validate_answer`、`quality_gate` | 合并为 `check` |
| `reply_chitchat` | 主图 `chitchat` |
| `reply_fixed` | 子图 `refuse`，只处理本业务的无依据与超范围 |
| `format_response` | 拆分：子图产出 `AgentResult`，主图 `finalize` 写历史 |
| `persist_trace` | 主图 |

子图私有状态每次调用从空开始，不会带到下一轮（附录 A 已验证），原先的手动清空不再需要。`finalize` 写入的 `AIMessage.additional_kwargs` 增加 `agent_id` 和 `artifacts`。

问答模板参数化：`qa_spec` 接收 `kb_id`、领域名称、拒答文案、证据阈值，提示词里的“企业制度”改为变量。

### 7.6 拒答原则

宁可不答，也不能让用户误信一个依据不足的回答。以下情况一律拒答：

| 环节 | 规则 |
| --- | --- |
| 证据打分 | 只认重排分数，重排在生产环境必开；删除仅凭 BM25 放行的分支 |
| 重排不可用 | 回复暂时无法核实，不降级为启发式打分 |
| 要点覆盖 | 任一要点缺依据即拒答 |
| 引用 | 每个事实句都带引用；数字（含一位数和中文数字）须能在所引原文找到 |
| 模型自述不足 | 回答中出现“资料中没有提到”一类表述，整条改为拒答 |
| 流式输出 | 校验通过前不向用户下发文字，只显示处理进度 |

拒答时说明缺哪个要点的依据。重排分数与向量分的量纲不同，现有阈值 0.6 不能沿用，须用无答案题重新标定。

这些规则挡不住“引对了条文、理解错了意思”。回答旁应始终能展开原文；是否再加一次模型复核，看评测中的此类错误率决定。

## 8. 知识库隔离与数据迁移

### 8.1 迁移 v4

- `documents` 增加 `kb_id TEXT NOT NULL DEFAULT 'default'`。
- 去重约束从 `content_sha256` 改为 `(kb_id, content_sha256)`，上传查重同步修改。
- `agent_traces` 增加 `agent_id TEXT NOT NULL DEFAULT 'policy_qa'`。
- `agent_traces.status` 的检查约束增加 `interrupted`。
- 新增 `agent_sessions(session_id, user_id, created_at)` 记录会话归属。

只追加新版本，不改已发布的迁移。向量不需要重算。

### 8.2 检索改造

现在的做法是先在全库召回，再按 `doc_id` 过滤。多知识库混在一起后，小库的内容可能排不进候选，结果为空。改法：

- 向量路：查询时带 `doc_id` 过滤条件（LlamaIndex `MetadataFilters`）。
- BM25 路：`Bm25Corpus` 按 `kb_id` 分别建索引。
- 文档列举与标题解析（`list_documents`、`resolve_titles`）都要求传 `kb_id`。
- **失败即关闭**：缺少 `kb_id` 直接报错，知识库为空返回空结果，绝不退化为不过滤。现有 `allowed_doc_ids` 用 `None` 表示不过滤，需要改掉。

待验证：HNSW 索引上的条件过滤发生在索引扫描之后，过滤比例高时仍可能召回不足。pgvector 0.8 起提供 iterative index scan，需确认部署版本并用真实数据测召回；不达标再考虑按知识库分表或分区。

## 9. API 与前端

| 接口 | 说明 |
| --- | --- |
| `GET /agents` | 当前用户可用的业务：id、名称、描述、示例 |
| `POST /chat` | 增加 `agent_id`、`params`；`category` 过渡期映射到 `params.category` |
| `POST /chat/resume` | `{session_id, decision}`，恢复待确认的流程 |
| 知识库管理接口 | 上传、列表、检索调试增加 `kb_id` |

SSE 事件：

| 事件 | 内容 |
| --- | --- |
| `route` | 新增。`agent_id`、选择原因 |
| `node` | 增加 `agent`、`label` |
| `interrupt` | 新增。`agent`、待确认内容 |
| `done` | `response` 为 `{agent_id, status, answer, artifacts}` |
| `meta / token / reset / error` | 格式不变；`token` 在校验通过后才下发 |

兼容：过渡期 `policy_qa` 的 `citations`、`contexts` 等仍放在 `response` 顶层，前端和评测 worker 切换完再移除。

前端：节点名称改用事件里的 `label`，`lib/nodes.ts` 只作兜底；按 `agent_id` 选择结果渲染组件，未知业务按纯文本显示。

## 10. 写操作与人机确认

问答只读；报销、工单这类业务有副作用，需要统一规则：

```python
def prepare(state):   # 生成草稿和幂等键，无副作用
    return {"draft": build_draft(state), "idem_key": uuid4().hex}

def confirm(state):
    decision = interrupt({"draft": state["draft"]})
    return {"approved": decision["approved"]}

def execute(state):   # 单独节点，带幂等键调用外部系统
    ...
```

- 恢复时，外层包装节点和发生中断的节点会从头重跑，所以 `interrupt()` 之前不能有副作用。
- 会话处于待确认状态时，`POST /chat` 返回 409，要求先确认或取消。实测直接发新问题会静默丢弃待确认项。
- `/chat/resume` 重新校验会话归属和业务权限。
- 中断的这一轮走不到 `persist_trace`，由 runtime 记一条 `interrupted` 轨迹。

## 11. 安全与权限

接入第二个业务前必须完成：

- 用真实身份替换固定的 `admin`，`user_id` 由服务端鉴权得出，不接受客户端传入。
- 权限按业务（`AgentSpec.permission`）和知识库两级校验。
- 会话的历史、轨迹、用量、删除接口都校验归属。
- 共享历史会把一个业务的回答带进另一个业务的提示词。取历史时按用户当前权限过滤 `agent_id`。
- 工具参数在服务端校验；检索到的文本只当数据，不能触发写操作。

## 12. 可靠性与可观测

- 同一 `session_id` 的并发请求用会话级锁串行化。
- 每个业务设置超时、模型调用上限和 `recursion_limit`。
- 单个业务构建失败时启动即报错，不静默缺失。
- 轨迹与用量按 `agent_id` 聚合：请求量、延迟、降级率、拒答率、token。
- LangSmith 的 `run_name` 和 tags 带上业务标识。

评测分两层：

- **路由**：建一套带标注的问题集，包含跨业务易混淆问题和追问，统计选对率。
- **业务**：每个业务维护自己的问答集。`policy_qa` 用现有 `dataset/kb_qa_testset_100.csv`（事实 33、条件 29、列举 20、流程 18），并补充跨文档对比、多轮追问、库中无答案三类题。改造前后对比 RAGAS 指标、拒答正确率、P95 延迟和 token 用量。

## 13. 实施计划

每个阶段单独合并，可单独回退（含迁移的阶段需先备份）。

| 阶段 | 内容 | 验收标准 |
| --- | --- | --- |
| 0 基线 | 记录单测、集成测试、评测结果；补充三类评测题 | 单测基线：170 通过、4 跳过 |
| 1 搬迁 | 问答代码移入 `agents/policy_qa`，依赖与状态拆分 | 行为不变，现有测试只改导入路径即通过 |
| 2 主图 | 契约、注册表、挂载、流式改造 | token 与节点事件完整，轨迹无重复，旧会话可续聊 |
| 3 问答精简 | `triage`、合并节点、新建子图 `react` | 无答案与依据不全的题零作答，错误拒答率在约定范围内 |
| 4 知识库隔离 | 迁移 v4、检索按 `kb_id` 过滤 | 跨库零串扰，召回不低于基线 |
| 5 接口与权限 | 身份、归属校验、新接口、前端 | 越权访问全部被拒 |
| 6 第二个业务 | 接入一个流程不同的业务 | 主图、runtime、API 零改动 |

阶段 2 会改变节点名（如 `initialize` 变为 `intake`），`test_agent_graph.py` 的路径断言需同步更新。

阶段 6 是对抽象的检验。如果必须改主图，先修契约再继续接业务。

## 14. 风险与待定问题

| 风险 | 应对 |
| --- | --- |
| 路由选错业务 | 前端允许手动指定；用路由评测集把关 |
| 拒答过多，用户不愿使用 | 单独统计有答案题的错误拒答率；靠改进召回和标定阈值降低，不靠放宽规则 |
| `triage` 漏列要点或把复杂问题判成简单 | 用对比与列举题单独评测；宁可多判复杂 |
| 回答出现得更晚 | 先显示处理进度；对比 P95 |
| 复杂问题延迟高于现在的 adaptive | 循环内并行检索；阶段 3 对比 P95，不达标则保留旧路径 |
| 抽象过早定型 | 第二个业务选带写操作的，尽早暴露缺口 |
| 多一次路由调用带来延迟 | 单业务或指定业务时跳过；路由用小模型 |
| BM25 索引常驻内存，随知识库增长 | 监控内存，必要时换数据库侧全文检索 |
| 迁移修改唯一约束 | 先在临时 schema 演练 |

需要你决定：

1. 第二个业务是什么，是否有写操作？
2. 身份来源是什么（企业 SSO、网关透传还是自建账号）？
3. 业务之间的知识是否必须强隔离，还是允许部分共享？
4. 是否会出现一个问题需要两个业务配合？若常见，需要在本方案上增加编排层。
5. 有答案的问题被错误拒答，比例多高可以接受？

## 附录 A：验证情况

在 LangGraph 1.3.5（仓库锁定版本）上用小型示例图实测：

| 结论 | 结果 |
| --- | --- |
| 直接挂载子图且共享追加型字段 | 轨迹重复 |
| 不加 `subgraphs=True` | 子图的自定义事件丢失 |
| 函数包装挂载，私有字段跨轮 | 不保留 |
| 中断后 `Command(resume=...)` | 可恢复；中断前的节点不重跑，包装节点与中断节点重跑 |
| 待确认时发送新问题 | 原待确认项被丢弃 |
| 旧图的会话换新图读取 | `messages` 保留 |

旧会话兼容只在内存 checkpointer 上验证过，上线前需用 Postgres checkpointer 复测。第 2 节和 7.1 来自代码阅读，其中 adaptive 重试和证据打分两处问题实测过。第 3 节起是设计提议，代码片段为示意，尚未在项目中实现；集成测试和模型测试未运行。

ReAct 子图另用原型验证（`langchain` 1.7.1、`langchain-litellm` 0.12.0，`langgraph` 和 `litellm` 保持锁定版本）：3 个工具调用并行执行；次数与时间上限生效；两层嵌套下工具事件可透传；`kb_id` 不出现在模型可见的工具参数里；现有 Router 可直接返回工具调用。模型用的是假模型和模拟返回，未连接真实供应商。

## 附录 B：新增一个业务的步骤

流程与问答相同：

1. 建知识库并上传文档。
2. 注册表加一行 `qa_spec(...)`。
3. 配置权限，补充路由评测用例。

流程不同：

1. 新建 `agents/<id>/`，写私有 State、节点和子图。
2. 声明 `AgentSpec`，实现 `AgentInput` 到 `AgentOutput`。
3. 写操作按第 10 节处理。
4. 加入注册表，补单测、路由用例和业务评测集。
5. 需要专门展示时，前端增加一个结果组件。
