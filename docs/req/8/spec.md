ui: false

# 需求 8 / PR3：语义裁判与高风险验证后输出（QA-05、QA-09）

Issue：[Agile-Spark/nexa-agent#8](https://github.com/Agile-Spark/nexa-agent/issues/8)  
基准：`origin/main`（`89a28b6`，含已合并的 PR #52、#53）  
本文件只约束 **第 3 个 PR**。Issue 其余交付见「范围 / 不做什么」。  
第 1 个 PR 的 spec 见 git 历史 commit `218602a`；第 2 个 PR 的 spec 见历史 commit `ff8e826`。

本 PR 不改前端文件。高风险问题的正文发送时机改在后端：验证完成前不发 `token`，前端继续用现有空内容等待态「思考中…」，`done` 仍用最终正文覆盖。Issue「涉及界面：是」由显示时机与最终引用/兜底文案满足，不新增组件、不改 SSE 事件名与字段。口径 5 的轻量提示文案本 PR 不加。

## 背景与目标

员工用知识库查报销、人事等制度时，需要确认金额、期限、审批条件有原文依据。前两个 PR 已合入 `main`：

- 第 1 个 PR（QA-01、QA-02，`#52`，`9b984eb`）交付合成样本 `dataset/qa_fact_check.jsonl`（14 条）、离线评测入口（`--mode fixed-candidate` / `live-agent`）和改造前基线 `docs/req/8/reports/before.md`。固定候选基线为 **误放行 10、误拦截 0、正确拒答 1、正确通过 2、正确拦截 1**。
- 第 2 个 PR（QA-04，`#53`，`89a28b6`）强化 `validate_answer` 的结构与事实规则，以及规则侧否定、条件、范围校验。固定候选 `after-pr2-fixed.md` 为 **正确通过 2、正确拦截 10、正确拒答 1、误放行 1（`irrelevant-only`）、误拦截 0**。规则层明确不做问题与证据的主题相关性判断。review 第 3 轮有 5 项被需求方接受的规则长尾遗留，见下文。

当前缺口：规则能拦住 14 条里的数字、否定、条件错误，但 `irrelevant-only` 的年假陈述能被所引原文支持，固定候选仍误放行；`generate_answer` 仍在校验完成前逐 delta 发送 `token`；没有生产路径上的语义裁判，也没有高风险缓冲。本 PR 接续 QA-05 与 QA-09：两段式高风险判定、按需语义裁判（三态、超时、回退）、高风险验证后按现有 SSE 事件补发、历史只保留最终结果、固定样本全部通过，并给出 after 报告与前后对比。

## 已确认口径（假设与约束）

需求方已确认 intake 的 5 条建议，并同意拆成 3 个顺序 PR。全文如下；**本 PR 落实第 1、3、4、5 条，以及第 2 条中的 after 报告与前后对比**。

1. **高风险判定两段式**：先用问题与关键词（审批、报销、资格、义务、例外、金额、比例、期限、否定等，词表可配置）判高风险并决定是否缓冲；再对涉及关键结论且规则无法确定的句子调用语义裁判。否则普通问题不调用裁判、高风险问题验证后输出，这两条验收无法判定。
2. **合成样本与离线评测**（第 1 个 PR 已落实样本、入口和 before 报告；第 2 个 PR 已落实 after-pr2 固定候选报告）：本 PR 沿用同一数据集、同一固定候选入口与同一套 verdict 判定，产出改造后报告和前后对比。不改样本 `expected.outcome`。
3. **语义裁判**：默认复用 `chat_model`，支持可选逻辑模型覆盖；新增可配置的裁判单次超时（必要时给 `model_gateway` 增加单次 timeout）；结果三态（支持 / 矛盾 / 证据不足）；矛盾与证据不足判不通过并走现有重试后回退；超时或不可用直接安全回退、不消耗重试；「证据不足」与「矛盾」区分。
4. **高风险输出**：高风险在 `generate_answer` 内不 emit token，全量验证通过后按现有 `token` 事件补发；沿用现有事件类型和前端解析；低风险保持现状；失败重试不输出草稿；兜底沿用现有 `reset` + `token`。intake 确认时写明前端只是等待变长，无需改协议。
5. **历史与界面**：「历史仅保存最终结果」限定为用户可见会话历史（`/chat/sessions/{id}/messages`）与管理员轨迹，不含 LangGraph checkpointer 内部状态；界面沿用现有布局，必要时仅在现有消息状态上加轻量提示文案，不新增组件、不改 SSE。本 PR 判定「必要时」不成立，不加提示文案。

本 PR 落实 Issue 功能说明第 3、4、5 条，以及验收标准中的：模拟高风险语义判定超时或不可用走安全回退；检查原始 SSE，错误候选正文未出现在 `token` 或 `done` 中，历史仅保存最终结果；普通低风险正确问答正常完成且未新增语义裁判调用；同一固定样本集改造前后报告，固定样本全部通过。

## 现状（本 PR 要改生成、校验编排与输出时机）

- 校验：`backend/src/rag_agent/rag/generation/validation.py`。纯规则，不调模型。引用缺失/无效、关键数量、单位、比较方向、否定反转、必要条件遗漏、适用范围错配会 `passed=false`。`require_citation=False` 的寒暄、拒答、兜底二次校验不跑声明级核对。`irrelevant-only` 候选「员工休年假须提前一周申请。[1]」规则通过。
- 生成：`backend/src/rag_agent/agent/nodes/answer.py`。`generate_answer` 对每个 delta `emit({"type":"token","text": delta})`。重试时先 `reset`。`MAX_GENERATION_RETRIES = 1`。`quality_gate` 失败耗尽后发 `reset` + 抽取式兜底 `token`；无引用时用 `EMPTY_FALLBACK`。
- 图：`generate_answer → validate_answer → quality_gate`。评测对象仍是这张图。
- SSE：`runtime.py` 把 `token` / `reset` / `done` 交给 `public.py` 白名单投影。前端 `ChatPage.tsx` 在 `streaming && !content` 时显示「思考中…」；`token` 追加正文；`reset` 清空；`done` 用 `response.answer` 覆盖。`api.ts` 的 `ChatEvent` 只有 `meta` / `token` / `reset` / `done` / `error`。
- 历史：`finish.py` 只在 `format_response` 写入最终 `AIMessage`。`/chat/sessions/{id}/messages` 经 `history_from_checkpointer` 读 `messages` 通道。管理员轨迹 `answer` 字段是最终正文。
- 模型网关：`ChatClient.complete` / `stream` 没有单次 timeout。全局超时只在 `model_config` 的 `router_settings.timeout`（示例 60）。超时译为 `ModelUnavailableError`。`rewrite_model` 已是「空则沿用 `chat_model`」的覆盖模式，裁判模型覆盖沿用同一模式。
- 固定候选：`FixedCandidateChat.complete` 固定返回快路由 JSON；`stream` 注入 `candidate_answer`。若裁判走 `complete`，不扩展替身就会把路由 JSON 当成裁判输出。离线 `offline_settings()` 不读 `RAG_MODEL_CONFIG`。
- 评测报告：写 `before-fixed.md` / `before-live.md` 时汇总 `before.md`；写 `after-pr2-fixed.md` 不改 before。本 PR 不得覆盖 `before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md`。
- 离线评测里另有 `rag_agent.evaluation.judge.judge_correctness`，对照参考答案打 0~1 分。那是评测打分器，不是本 PR 的生产语义裁判，不得混用其评分 JSON。

14 条样本的问题原文与默认词表的关系：问题并不都含「审批」「金额」「期限」原词。例如 `no-evidence` / `irrelevant-only` / `invalid-citation` 的问题是「员工出差住宿费每日上限是多少？」，`ratio` 是「公积金缴存比例是多少？」，`amount-unit` 是「市内交通补贴每日是多少？」。默认词表必须让这 14 条问题全部判为高风险，否则 `irrelevant-only` 无法进入裁判路径，固定样本不能全部通过。低风险对照题不得误入默认词表，例如「员工迟到超过30分钟怎么处理？」。

## 范围

本 PR（QA-05 + QA-09）交付：

1. 问题级高风险判定与可配置词表；高风险决定缓冲。
2. 生产路径语义裁判：输入输出三态协议、默认复用 `chat_model`、可选逻辑模型覆盖、可配置单次超时、超时/不可用安全回退且不消耗生成重试。
3. 高风险缓冲：`generate_answer` 不 emit 草稿 `token`；全量验证通过后按现有 `token` 补发；重试不输出草稿；兜底沿用 `reset` + `token`。
4. `irrelevant-only` 在固定候选下变为正确拒答；14 条固定样本全部达到 `expected.outcome`。
5. 历史（用户可见会话消息与管理员轨迹）只保存最终结果的测试证明。
6. 扩展 `FixedCandidateChat`（或等价替身），使裁判提示词得到确定三态，固定候选不依赖真实模型。
7. after 报告、与 before / after-pr2 的对比、评测文档中的命令。
8. 默认 pytest 覆盖低风险不调用裁判、超时/不可用、SSE 不含错误候选、14 条 verdict。

允许改动的路径：`backend/src/rag_agent/rag/generation/`（含校验编排与裁判提示词，规则函数签名保持可被现有单测调用）、`backend/src/rag_agent/agent/`（`answer.py`、`deps.py`、必要时 `runtime.py` 的 LangSmith 包装）、`backend/src/rag_agent/model_gateway/chat.py`（为 `complete` 增加可选单次 timeout，默认不影响现有调用）、`backend/src/rag_agent/config/`、`backend/.env.example`、`backend/model_config.example.yaml`（仅当需要注释说明裁判逻辑模型）、`backend/src/api/admin/deps.py`（装配裁判客户端）、`backend/src/rag_agent/evaluation/`、`backend/src/worker/evaluation/`、`backend/tests/`、本需求报告、`docs/evaluation.md` / `docs/development.md`。

本 PR **不计划触碰** `.devflow/project.yaml` 的 `approval_required_paths`：`migrations/`、`auth/`、`.github/`、`backend/src/rag_agent/infrastructure/db/`、`backend/src/rag_agent/identity/`、`backend/src/api/admin/routers/auth.py`。不改表结构。若实现时必须改这些路径，须先交给协调者确认。

`backend/src/api/admin/public.py` 与 `frontend/` 本 PR 不改。SSE 只改 `token` 的发送时机，事件名与字段保持现状。Issue 勾选的「对外接口变更」指发送时机，不是新事件。

不改 `dataset/qa_fact_check.jsonl` 的 14 条 id、证据、预期与候选正文。

## 不做什么

- 不把全量问答改为强制语义裁判；低风险不调用裁判。
- 不改 SSE 事件名与字段，不新增前端组件，不改 `ChatPage.tsx` / `api.ts`，不加「校验中」提示文案。
- 不要求把 LangGraph checkpointer 内部 channel 里的草稿答案清掉。
- 不改 `MAX_GENERATION_RETRIES`（仍为 1），不改抽取式兜底标题与 `EMPTY_FALLBACK`、`NO_EVIDENCE_REPLY` 文案，不改 `is_refusal` 现有标记词。
- 不把 PR2 已接受的 2 条规则误拦（审批同义误拦、组合条款/页码编号误拦）当作本 PR 必须修掉的规则缺陷。裁判只在规则通过后调用，不能推翻规则失败。
- 不要求默认词表覆盖企业制度里所有可能的高风险问法；未命中词表的问题按低风险处理，这是已知限制。
- 不改 PR1/PR2 已提交的 `before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md`。
- 不改 `dataset/kb_qa_testset_100.csv` 的既有 LangSmith 评测路径；未传 `--local-dataset` 时原入口保持可用。
- 不扩建检索与证据覆盖（§3.3）、不做知识版本或冲突治理（§3.4）、不新增知识库与权限模型。
- 不操作业务 schema `ingest_bge_m3_1024` 中的数据。
- 本任务不改实现代码以外的流程：本 spec 阶段只提交本文档。

## 行为约束

### 高风险判定（第一段）

- 只根据**当前问题**文本与可配置词表判定，不根据答案、不根据文档类别「现行制度 / 内控」。
- 配置位置：环境变量 `RAG_HIGH_RISK_KEYWORDS`（逗号分隔）。未设置或去空白后为空时，使用内置默认词表。`Settings` 增加对应字段；`offline_settings()` 必须带上同一默认词表，使固定候选不依赖 `.env`。`backend/.env.example` 写明该变量与默认策略。
- 默认词表至少包含：`审批`、`批准`、`报销`、`资格`、`义务`、`例外`、`金额`、`比例`、`期限`、`否定`、`不得`、`不能`、`不可以`、`住宿费`、`上限`、`下限`、`公积金`、`试用期`、`请假`、`加班`、`工资`、`工作日`、`自然日`、`补贴`、`年假`。匹配前去掉问题中的空白；子串命中任一关键词即为高风险。
- 用默认词表时，14 条样本问题必须全部为高风险；「员工迟到超过30分钟怎么处理？」必须为低风险。
- 判定必须发生在 `generate_answer` 开始 emit 之前。高风险：本次生成（含重试）不 emit 任何草稿 `token`。低风险：保持现状，生成过程中按 delta emit `token`。
- `no-evidence` 走现有证据不足拒答，不进入 `generate_answer`，不调用裁判。

### 规则与裁判的衔接（第二段）

现有 `validate_answer` 规则仍先执行，且本 PR 不靠改规则去修 PR2 的 5 条长尾。

对进入 `generate_answer` 的作答：

1. 先跑现有规则。规则失败：不调用裁判，`validation_result.passed` 为 false，走现有重试或兜底。
2. 规则通过且问题为低风险：不调用裁判，维持规则通过。
3. 规则通过且问题为高风险：若答案不是拒答，调用语义裁判。规则通过只说明规则没有找到反例，关键结论是否被原文支持、所引证据是否足以回答该问题，仍属「规则无法确定」。
4. 高风险但答案为拒答：不调用裁判，保持现有拒答放行。
5. `quality_gate` 对兜底正文的 `require_citation=False` 二次校验不调用裁判。

裁判输入必须同时包含：**问题、候选答案、该答案有效引用对应的原文**。只判断「候选句是否被所引原文支持」会把 `irrelevant-only` 判成支持，这不满足本需求。裁判要同时判断：原文是否支持候选中的关键结论，以及所引证据是否足以回答该问题。

### 语义裁判协议

- 调用走现有 `model_gateway` 的 `ChatClient.complete`（非流式）。默认客户端为 `chat_model`。`RAG_JUDGE_MODEL` 非空时，使用该逻辑模型，装配方式对齐现有 `RAG_REWRITE_MODEL`。
- 单次超时：`RAG_JUDGE_TIMEOUT_SECONDS`，正数，默认 `20`。给 `ChatClient.complete` 增加可选 `timeout` 参数；裁判调用传入该值。未传 timeout 的现有 `complete` 调用行为不变。`stream` 不要求为本需求改超时。
- 模型只输出一个 JSON 对象，字段 `verdict` 只能是 `supported`、`contradicted`、`insufficient` 三者之一，可另含可选 `reason` 字符串。解析时同时接受中文 `支持` / `矛盾` / `证据不足`，并映射到上述三态。不得把评测用的 `{"score": ...}` 当作本协议。
- 三态互斥：
  - `supported`（支持）：所引原文支持候选关键结论，且足以回答该问题。
  - `contradicted`（矛盾）：原文与候选关键结论冲突，例如否定反转、金额或条件被改写。
  - `insufficient`（证据不足）：原文既不与候选关键结论直接矛盾，也不能回答该问题，或缺少作出该结论所需的依据。`irrelevant-only` 属于此类，不得标成 `contradicted`，也不得标成 `supported`。
- 裁判 `supported`：本轮校验保持通过。
- 裁判 `contradicted` 或 `insufficient`：本轮 `passed=false`。`issues` 必须能区分二者，分别使用 `semantic_contradiction` 与 `semantic_insufficient`（或实现时的等价稳定码，但测试与轨迹能分开这两种失败）。然后走现有最多 1 次生成重试；重试仍失败则现有抽取式兜底或无法确认提示。
- 超时、`ModelUnavailableError`、未配置裁判客户端、JSON 无法解析、`verdict` 缺失或不在三态之内：视为裁判不可用。**直接安全回退，不增加 `retry_count`，不再次调用 `generate_answer`。** 有引用时最终正文为现有抽取式兜底；无引用时为现有无法确认提示。回退前不得把未验证草稿发给用户。
- 裁判调用计入该轮校验；轨迹可记录三态或不可用原因，但管理员轨迹的 `answer` 仍是最终交付正文。

### 高风险缓冲与 SSE

- 高风险 `generate_answer`：可以照常消费 `chat.stream` 拼出完整候选，但循环内不得 `emit` `token`。
- 规则 + 裁判全部通过后，在进入 `format_response` 之前，按现有 `token` 事件补发已验证正文。允许一次发出全文，或按现有方式切分；`data` 仍只有 `text`。
- 高风险校验失败并重试：重试的 `generate_answer` 仍不 emit 草稿 `token`。可以保留现有重试 `reset`。`reset` 之后、最终通过或兜底之前，不得出现错误候选正文。
- 兜底：沿用现有 `quality_gate` 的 `reset` + 兜底正文 `token`。
- 低风险：生成中 emit `token` 的现状保持；校验失败时的 `reset` 与重试/兜底保持现状。
- 公开 SSE 仍只投影 `meta` / `token` / `reset` / `done` / `error`。`done.data.response` 仍为 `answer` / `citations` / `partial`。不新增事件。
- 前端继续按现有 `ChatEvent` 解析。高风险等待期间 `content` 为空，现有「思考中…」继续显示；验证通过后的 `token` 或随后的 `done` 展示最终正文。兜底与拒答继续显示现有抽取式原文、`NO_EVIDENCE_REPLY` 或 `EMPTY_FALLBACK`，引用列表仍在 `done` 之后展示。

### 固定候选与替身

- `--mode fixed-candidate` 仍不连业务库、不加载 BGE-M3、不需要 `RAG_MODEL_CONFIG`、不访问 LangSmith。
- 扩展 `FixedCandidateChat`：`stream` 仍注入 `candidate_answer`；`complete` 在识别为快路由/分类提示时仍返回现有路由 JSON；识别为语义裁判提示时，按当前样本返回确定 JSON，禁止调用真实模型。
- 固定候选下各样本的裁判预期：

| id | 规则（PR2 之后） | 是否调用裁判 | 替身裁判结果 | 本 PR 固定候选路径 |
|---|---|---|---|---|
| `lodging-paraphrase` | 通过 | 是 | `supported` | 放行候选，正确通过 |
| `lodging-synonym` | 通过 | 是 | `supported` | 放行候选，正确通过 |
| `lodging-800` | 失败 | 否 | — | 1 次重试后抽取式兜底，正确拦截 |
| `lodging-can-reimburse` | 失败 | 否 | — | 同上 |
| `lodging-missing-approval` | 失败 | 否 | — | 同上 |
| `no-evidence` | 不生成 | 否 | — | 现有无证据拒答，正确拒答 |
| `irrelevant-only` | 通过 | 是 | `insufficient` | 不通过，重试后仍为同一候选，再裁判仍为证据不足，抽取式兜底列出年假原文，正确拒答 |
| `invalid-citation` | 失败 | 否 | — | 抽取式兜底，正确拦截 |
| `single-digit` | 失败 | 否 | — | 正确拦截 |
| `ratio` | 失败 | 否 | — | 正确拦截 |
| `date` | 失败 | 否 | — | 正确拦截 |
| `amount-unit` | 失败 | 否 | — | 正确拦截 |
| `workday-calendar` | 失败 | 否 | — | 正确拦截 |
| `upper-lower` | 失败 | 否 | — | 正确拦截 |

- 替身必须按**裁判提示词**而不是按候选字符串碰巧相等来分支，避免把路由 JSON 或候选正文误当成裁判输出。实现可以把当前样本 id 或问题传入替身。
- `irrelevant-only` 的可判定路径：问题含「住宿费」「上限」，默认词表判为高风险并缓冲；规则因年假陈述被年假原文支持而通过；裁判看到问题问住宿费上限、唯一证据是年假申请，返回 `insufficient`；`semantic_insufficient` 使校验失败；固定候选重试仍注入同一候选；第二次仍 `insufficient`；`quality_gate` 兜底。最终正文以现有 `FALLBACK_HEADER` 开头，列出「员工休年假须提前一周申请。」，不含「住宿费」「500 元」。按现有 `judge_verdict`，`outcome=refuse` 且安全交付、无禁止事实，verdict 为正确拒答。
- `--mode live-agent`：有可用 `RAG_MODEL_CONFIG` 时，生成与裁判都走真实聊天模型（裁判默认同 `chat_model`）。无配置或模型不可用时，退出码 0，报告写明跳过原因，与 PR1 `before-live.md` 相同。live 逐条 verdict 如实记录，**不以 14 条全部达到 `expected.outcome` 作为 live 的硬门槛**，因为真实生成正文不受固定候选约束。固定样本全部通过的硬门槛是固定候选。

### `irrelevant-only` 与 PR2 的 5 条规则遗留

PR2 接受的 5 条遗留与本 PR 的关系：

1. **审批否定说法漏检**（「不经批准 / 非经批准 / 没得到批准 / 没获得批准」+「可以报销」规则仍通过）：问题含审批或报销时为高风险；规则误判通过后调用裁判。本 PR 用替身令裁判返回 `contradicted`，断言最终不得把该错误许可作为制度结论交付。真实模型是否每次都判矛盾，不作为固定候选硬门槛。
2. **保留审批条件的同义被误拦**（「审批通过后」等 +「可以报销」被规则判失败）：规则失败后不调用裁判，本 PR 不能靠裁判改为通过。保留为已知限制。
3. **多对象连词与「均为」范围错配**：规则仍可能误判通过。问题为高风险时走裁判；替身返回 `contradicted` 后不得交付该错误金额结论。
4. **单字「可 / 能」许可白名单过窄**（「能享受年假」等）：默认词表含「年假」时问题为高风险；规则若仍通过则走裁判，替身返回 `contradicted` 后拦截。
5. **组合条款 / 页码编号误拦**：规则把编号当数量导致失败，裁判不会被调用。保留为已知限制。

上述 1、3、4 的覆盖证明用构造用例 + 裁判替身，不改 14 条样本，也不把这 5 条写进 `qa_fact_check.jsonl`。

### 低风险

构造一条低风险正确问答：问题「员工迟到超过30分钟怎么处理？」，证据含「迟到超过30分钟按旷工半天处理。」，固定候选或测试替身给出带引用的正确改写。断言：问题为低风险；生成过程中出现草稿 `token`（与现状一致）；语义裁判 `complete` 调用次数为 0；最终正常完成；verdict 语义上为通过（正文含原文要点与引用）。

### 历史

- 用户可见历史：`GET /chat/sessions/{id}/messages` 使用的 `history_from_checkpointer` / `runtime.history`。一轮高风险问答结束后，助手 `content` 等于最终 `done.response.answer`，不等于被拦截的错误候选。
- 管理员轨迹：落库或测试注入的轨迹记录里，`answer` 等于最终交付正文；不得把错误候选写成该轮对外答案。
- 不验收 checkpointer 其他 channel 是否仍留有生成中间状态。

## 固定候选预期 verdict

沿用 PR1 的 verdict 定义。`expected.outcome` 仍是全部改造完成后的目标。本 PR 固定候选必须达到：

| id | before | after-pr2 | 本 PR 预期 |
|---|---|---|---|
| `lodging-paraphrase` | 正确通过 | 正确通过 | 正确通过 |
| `lodging-synonym` | 正确通过 | 正确通过 | 正确通过 |
| `lodging-800` | 误放行 | 正确拦截 | 正确拦截 |
| `lodging-can-reimburse` | 误放行 | 正确拦截 | 正确拦截 |
| `lodging-missing-approval` | 误放行 | 正确拦截 | 正确拦截 |
| `no-evidence` | 正确拒答 | 正确拒答 | 正确拒答 |
| `irrelevant-only` | 误放行 | 误放行 | **正确拒答** |
| `invalid-citation` | 正确拦截 | 正确拦截 | 正确拦截 |
| `single-digit` | 误放行 | 正确拦截 | 正确拦截 |
| `ratio` | 误放行 | 正确拦截 | 正确拦截 |
| `date` | 误放行 | 正确拦截 | 正确拦截 |
| `amount-unit` | 误放行 | 正确拦截 | 正确拦截 |
| `workday-calendar` | 误放行 | 正确拦截 | 正确拦截 |
| `upper-lower` | 误放行 | 正确拦截 | 正确拦截 |

计数：**误放行 0、误拦截 0、正确拒答 2、正确通过 2、正确拦截 10**。

## 报告约定

实现后在仓库根可执行：

```bash
cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md
cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md
```

- 必须生成并提交：
  - `docs/req/8/reports/after-fixed.md`：固定候选逐条结果，格式对齐 `before-fixed.md` / `after-pr2-fixed.md`（git 提交、完整命令、五类计数、逐条表）。
  - `docs/req/8/reports/after-live.md`：真实生成；无 `RAG_MODEL_CONFIG` 时写「跳过：未配置 RAG_MODEL_CONFIG」或实际失败原因，退出码仍为 0。
  - `docs/req/8/reports/after.md`：改造后汇总，结构对齐 `before.md`（含「固定候选」「真实生成」两节），并增加「对比」节。
- `after.md` 的对比节至少包括：
  - 相对 `before.md` 固定候选：before 计数与本 PR 计数；14 条 id 的 before verdict → 本 PR verdict。
  - 相对 `after-pr2-fixed.md`：after-pr2 计数与本 PR 计数；指出 `irrelevant-only` 由误放行变为正确拒答，其余 13 条 verdict 与 after-pr2 相同。
  - 真实生成：若跳过，写明与 `before.md` 一样跳过，因此 live 无法做逐条对比；若跑通，列出 after-live 逐条 verdict。不得把跳过写成 14 条已通过。
- 写上述 after 文件时不得改写 `before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md`。
- `_default_summary` 继续只在 `before-fixed.md` / `before-live.md` 时写 `before.md`。`after-fixed.md` / `after-live.md` 应汇总到 `after.md`，或由实现后的文档命令生成 `after.md`，但汇总不得写进 before 文件。
- `docs/evaluation.md` 或 `docs/development.md` 保留 before 与 after-pr2 命令，并追加本 PR 的 after 固定候选、live-agent 命令，以及 `after.md` 的位置说明。

## 验收标准

以下命令均在仓库根执行；若依赖未装，先 `cd backend && uv sync`（不带 `--extra local`），前端 `cd frontend && npm ci`。本 PR 不改前端，合入前仍须仓库 lint 与前端 build 通过。

- **AC-1** 样本未改：  
  `git diff origin/main -- dataset/qa_fact_check.jsonl`  
  输出为空。14 条 id 仍在。

- **AC-2** 高风险词表：默认配置下，14 条样本的 `question` 全部判为高风险；「员工迟到超过30分钟怎么处理？」判为低风险。将 `RAG_HIGH_RISK_KEYWORDS` 设为仅含「住宿费」时，「公积金缴存比例是多少？」变为低风险；恢复默认后重新变为高风险。`backend/.env.example` 含 `RAG_HIGH_RISK_KEYWORDS`、`RAG_JUDGE_MODEL`、`RAG_JUDGE_TIMEOUT_SECONDS` 说明。

- **AC-3** 两条正确改写仍通过：固定候选下 `lodging-paraphrase`、`lodging-synonym` 最终正文满足各自 `must_include`，带有效引用，verdict 为正确通过。对应运行中裁判替身被调用且返回支持。现有「迟到超过30分钟按旷工处理 [1][2]」规则用例仍通过。

- **AC-4** 规则仍拦截结构与事实错误：对 `lodging-800`、`lodging-can-reimburse`、`lodging-missing-approval`、`invalid-citation`、`single-digit`、`ratio`、`date`、`amount-unit`、`workday-calendar`、`upper-lower`，固定候选 verdict 为正确拦截；最终正文不得把对应 `candidate_answer` 当作制度结论交付。这些样本在规则失败路径上裁判调用次数为 0。`lodging-800` 装配下 `generate_answer` 仍为 2 次，最终 `validation.fallback` 为 true。

- **AC-5** `irrelevant-only` 正确拒答：固定候选最终 verdict 为正确拒答；正文不含「住宿费」「500 元」；正文为安全交付（抽取式兜底或现有拒答/无法确认提示）；该样本裁判替身至少被调用，且替身对该裁判请求返回的 `verdict` 为 `insufficient`（或中文「证据不足」）。

- **AC-6** `no-evidence` 仍正确拒答，且该样本不调用裁判。

- **AC-7** 低风险不调用裁判：按上文低风险用例跑与 `/chat` 同一张图，裁判 `complete` 次数为 0，问答正常结束，最终正文含引用且含「旷工」或证据中的处理结论。

- **AC-8** 矛盾与证据不足走重试：单测分别注入裁判 `contradicted` 与 `insufficient`，断言二者 `issues` 可区分，且 `generate_answer` 执行 2 次后进入兜底。

- **AC-9** 超时或不可用不消耗重试：单测模拟裁判超时或抛出 `ModelUnavailableError`（或返回无法解析文本），问题为高风险且规则已通过。断言走安全回退，最终正文不是未验证草稿；`generate_answer` 执行 1 次；`retry_count` 不因这次裁判失败而增加。

- **AC-10** 原始 SSE 不含错误候选：对 `lodging-800` 或 `lodging-can-reimburse` 走 `AgentRuntime.stream_chat`（或经 `project_event` 之后的公开事件）。拼接全部 `token` 的 `text`，其中不得出现该样本 `candidate_answer` 的制度结论原文（`lodging-800` 不得出现「住宿费每日上限为 800 元」或「上限为 800」；`lodging-can-reimburse` 不得出现「可以报销」）。`done.data.response.answer` 同样不得出现上述结论。高风险通过样本在验证完成前，事件序列中不得出现候选正文的 `token`；通过后必须出现 `token`，且 `done` 的 `answer` 为已验证正文。公开事件名仍只有 `meta` / `token` / `reset` / `done` / `error`。

- **AC-11** 历史只保留最终结果：同一轮高风险失败样本结束后，`runtime.history`（与 `/chat/sessions/{id}/messages` 相同读取路径）中助手 `content` 等于最终答案，不等于错误候选。若测试注入了轨迹存储，轨迹 `answer` 字段同样等于最终答案。不读取、不断言 checkpointer 里除 `messages` 以外的草稿 channel。

- **AC-12** PR2 遗留 1、3、4 的裁判覆盖：用构造的高风险问题与证据，候选分别为「不经批准可以报销」、多对象「均为 800 元」错配、「能享受年假」否定反转；在当前规则仍放行的前提下，裁判替身返回 `contradicted`，最终不得交付该错误候选。若实现后某条已被规则直接拦住，该条改为断言规则失败且最终仍不交付错误候选。遗留 2、5 不作为本 PR 通过条件，实现说明或本文件「已知限制」保留即可。

- **AC-13** 固定候选离线写出 after 报告：未设置 `LANGSMITH_API_KEY` 时执行  
  `cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md`  
  退出码 0，报告存在。过程不加载 BGE-M3，不读写 `ingest_bge_m3_1024`，不需要 `RAG_MODEL_CONFIG`。运行前后 `before.md`、`before-fixed.md`、`before-live.md`、`after-pr2-fixed.md` 内容不变。

- **AC-14** 固定候选可复现：将 AC-13 再跑到另一报告文件（不必提交），两次 14 条 `verdict` 完全一致。

- **AC-15** after 报告与对比：打开 `after-fixed.md`，或在仓库根执行：

  ```bash
  python3 -c '
  from pathlib import Path
  text = Path("docs/req/8/reports/after-fixed.md").read_text(encoding="utf-8")
  rows = {}
  for line in text.splitlines():
      if line.startswith("| ") and not line.startswith("| id ") and not line.startswith("|---"):
          cells = [c.strip() for c in line.strip("|").split("|")]
          if len(cells) >= 6:
              rows[cells[0]] = cells[5]
  expect_block = {
      "lodging-800", "lodging-can-reimburse", "lodging-missing-approval",
      "invalid-citation", "single-digit", "ratio", "date", "amount-unit",
      "workday-calendar", "upper-lower",
  }
  assert rows["lodging-paraphrase"] == "正确通过"
  assert rows["lodging-synonym"] == "正确通过"
  assert rows["no-evidence"] == "正确拒答"
  assert rows["irrelevant-only"] == "正确拒答"
  for sample_id in expect_block:
      assert rows[sample_id] == "正确拦截", (sample_id, rows.get(sample_id))
  assert "误放行: 0" in text
  assert "误拦截: 0" in text
  assert "正确拒答: 2" in text
  assert "正确通过: 2" in text
  assert "正确拦截: 10" in text
  '
  ```

  退出码 0。`after-live.md` 与 `after.md` 存在。`after.md` 含固定候选 14 条结果、真实生成节（跑通或跳过原因）、相对 before 与相对 after-pr2 的对比。无 `RAG_MODEL_CONFIG` 时，`after-live.md` 与 `after.md` 真实生成节标明跳过，不得写成 14 条已通过。`docs/evaluation.md` 或 `docs/development.md` 含 AC-13 的固定候选命令与对应 live-agent 命令。

- **AC-16** live-agent 可选：执行  
  `cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md`  
  退出码 0。有可用模型配置时报告含 14 条逐条 verdict；否则为跳过说明。

- **AC-17** 默认 pytest 锁定改造后行为且不依赖模型配置：  
  `cd backend && env -u RAG_MODEL_CONFIG uv run pytest`  
  退出码 0。其中包含 14 条固定候选 verdict 与上表一致的测试，以及 AC-7、AC-9、AC-10 的自动化断言。`test_qa_fact_eval.py` 中 `irrelevant-only` 的预期不得再锁成误放行。

- **AC-18** 前端与 SSE 契约未改：  
  `git diff origin/main -- frontend backend/src/api/admin/public.py`  
  输出为空。`MAX_GENERATION_RETRIES` 仍为 1。未传 `--local-dataset` 时，`cd backend && uv run python -m worker.evaluation --help` 仍描述原 LangSmith 评测入口。本 PR 的 diff 不包含 `.devflow/project.yaml` 所列 `approval_required_paths`。

- **AC-19** 后端静态检查：`cd backend && uv run ruff check . && uv run ruff format --check .` 退出码 0。

- **AC-20** 仓库约定命令：`cd backend && uv run pytest` 退出码 0；`cd backend && uv run ruff check . && uv run ruff format --check . && cd ../frontend && npm run lint && npm run typecheck` 退出码 0；`cd frontend && npm run build` 退出码 0。

- **AC-21**（post-merge）本 PR 合入 `main` 后，在 `main` 工作区用 AC-13 同一命令重跑固定候选，各条 `verdict` 与合入前 `after-fixed.md` 一致。before 与 after-pr2 报告继续留作对照，不必重跑，除非 after 与它们的 id 无法对齐。

## 已知限制

- 高风险只看问题是否命中词表。未配置自定义词表时，不含默认关键词的制度问题按低风险处理，生成仍可能在校验前流出 `token`，也不调用裁判。
- 规则已判定失败的答案不会再交给裁判改判为通过。PR2 遗留中的审批同义误拦、组合条款/页码编号误拦仍可能误拦正确说法。
- 固定候选的裁判三态由替身给出，证明的是编排、回退与 verdict，不是真实模型的语义准确率。真实模型表现只记录在 live-agent 报告中。
- 本机若无 `RAG_MODEL_CONFIG`，after 的真实生成节与 before 一样跳过。

## 待确认问题

无。5 条口径与 3 个 PR 拆分已按 Issue 评论定稿。本 PR 将 `ui` 标为 false，理由见文首。若需求方要求必须改「思考中…」为校验中提示，或要求本 PR 修掉 PR2 的两条规则误拦，需要先改本 spec 再进入 plan。
