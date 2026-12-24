ui: false

# 需求 8 / PR2：结构与事实规则强化（QA-04）

Issue：[Agile-Spark/nexa-agent#8](https://github.com/Agile-Spark/nexa-agent/issues/8)  
基准：`origin/main`（`9b984eb`，含已合并的 PR #52）  
本文件只约束 **第 2 个 PR**。Issue 其余交付见「范围 / 不做什么」。  
第 1 个 PR 的 spec 见 git 历史 commit `218602a`。

本 PR 不改界面。高风险回答的显示时机、引用与证据不足提示属于第 3 个 PR。

## 背景与目标

员工用知识库查报销、人事等制度时，需要确认金额、期限、审批条件有原文依据。第 1 个 PR（QA-01、QA-02，已合入 `main`）已交付：

- 合成样本 `dataset/qa_fact_check.jsonl`（14 条，含正确改写、同义保留否定与审批、800 元且他条含 800、否定反转、遗漏审批、无证据、无关引用、无效引用，以及单数字、比例、日期、金额单位、工作日与自然日、上限与下限）；
- 不依赖 LangSmith 的离线评测入口（`--local-dataset` + `--mode fixed-candidate` / `live-agent`）；
- 改造前基线 `docs/req/8/reports/before.md`：固定候选下 **误放行 10、误拦截 0、正确拒答 1、正确通过 2、正确拦截 1**。PR1 的 AC-10 已在 `main`（`9b984eb`）验证通过。

当前 `validate_answer` 仍能发现缺失或无效引用，但两位及以上数字不在整段上下文中只记 `ungrounded_numbers` 警告仍放行；单数字与单位、比较关系不进入数字扫描；条款 4-gram 重合无法识别「不得」被改成「可以」。本 PR 在现有 `validate_answer` 上强化结构与事实规则，并对否定、必要条件与适用范围做规则侧校验。语义裁判、高风险缓冲输出、固定样本全部通过与 after 对比报告留给第 3 个 PR。

## 已确认口径（假设与约束）

需求方已确认 intake 的 5 条建议，并同意拆成 3 个顺序 PR。全文如下；**本 PR 只落实其中与规则校验相关的部分**，其余作为后续 PR 约束，本 PR 不得提前实现。

1. **高风险判定两段式**（第 3 个 PR）：先用问题与关键词（审批、报销、资格、义务、例外、金额、比例、期限、否定等，词表可配置）判高风险并决定是否缓冲；再对涉及关键结论且规则无法确定的句子调用语义裁判。本 PR 不实现判定、词表或缓冲。
2. **合成样本与离线评测**（第 1 个 PR 已落实样本、入口和 before 报告）：本 PR 沿用同一数据集、同一固定候选入口与同一套 verdict 判定，产出改造后固定候选报告，供第 3 个 PR 继续对比。不改样本 `expected.outcome` 的目标语义。
3. **语义裁判**（第 3 个 PR）：默认复用 `chat_model`，支持可选逻辑模型覆盖，新增可配置的裁判单次超时。结果三态：支持 / 矛盾 / 证据不足。本 PR 不加裁判、不加超时、不调用聊天模型做事实判定。
4. **高风险输出**（第 3 个 PR）：高风险在 `generate_answer` 内不 emit token，全量验证通过后按现有 `token` 事件补发。本 PR 不改 SSE 发送时机。
5. **历史与界面**（第 3 个 PR）：「历史仅保存最终结果」限定为用户可见会话历史与管理员轨迹。本 PR 不改历史接口与前端。

本 PR 落实 Issue 功能说明第 2 条，以及功能说明第 3 条中可用规则判定的部分（否定反转、必要条件遗漏、适用范围错配）。Issue 验收标准中可用规则判定的部分：正确改写通过且引用可查看；800 元即使他条出现仍拦截；单数字、比例、日期、金额单位、工作日与自然日、上限与下限；「未经批准可以报销」与遗漏审批的「可以报销」不能作为最终答案；同义表达通过；无可用证据、只有无关引用、引用编号无效时不输出未经支持的事实；重试耗尽后得到相关原文或无法确认提示。语义超时、原始 SSE 不含错误候选、低风险不新增裁判调用、固定样本全部通过、前后对比报告，属于第 3 个 PR。

协调者对本 PR 的补充约束（来自派发任务）：

- 在现有 `validate_answer` 保留引用编号检查，对关键声明核对其引用对应原文。
- 首期覆盖金额、比例、日期、期限、金额单位、工作日与自然日、上限与下限、比较关系；数字在别的条款中出现仍须核对该声明是否被支持。
- 规则侧识别否定反转、必要条件遗漏与适用范围错配；保留否定、适用对象和审批条件的同义表达能够通过。
- 关键事实与引用不一致或不被支持时，将该候选答案判为不可放行。现有 1 次生成重试与 `quality_gate` 兜底逻辑沿用；兜底输出沿用现有抽取式回退或无法确认提示。
- 无可用证据、只有无关引用、引用编号无效时，系统不输出未经支持的事实。规则层尽量覆盖；语义裁判留给第 3 个 PR。

## 现状（本 PR 要改校验，但沿用生成链路）

- 校验：`backend/src/rag_agent/rag/generation/validation.py`。引用缺失/无效失败；数字正则 `\d{2,}`，未出现在整段 `context` 只记 warning 且仍可 `passed`；`_ungrounded_clauses` 用 4-gram。现有测试 `test_validate_warns_on_ungrounded_numbers_but_still_passes` 断言「罚款 500 元」不在资料中仍 `passed`。
- 生成：`backend/src/rag_agent/agent/nodes/answer.py`。`generate_answer` 逐 delta emit `token`；`MAX_GENERATION_RETRIES = 1`；耗尽后 `quality_gate` 发 `reset` + 抽取式兜底 `token`。节点对作答调用 `require_citation=True`；对兜底正文再次校验时 `require_citation=False`。
- 图：`generate_answer → validate_answer → quality_gate`。评测对象仍是这张图。
- 评测：PR1 固定候选把 `candidate_answer` 注入生成，重试仍注入同一候选；因此规则拦截后，固定候选下的 `block` 样本预期走 1 次重试再抽取式兜底，verdict 为正确拦截。
- 基线缺口（固定候选，见 `before.md`）：`lodging-800`、`lodging-can-reimburse`、`lodging-missing-approval`、`single-digit`、`ratio`、`date`、`amount-unit`、`workday-calendar`、`upper-lower`、`irrelevant-only` 为误放行；`no-evidence` 正确拒答；`invalid-citation` 正确拦截；两条 paraphrase 正确通过。

`make_hit` 默认原文为「第{n}条 迟到超过30分钟按旷工半天处理。」现有通过用例写的是「迟到超过30分钟按旷工处理」，属于带引用的改写，新规则仍须放行。

## 范围

本 PR（QA-04）交付：

1. 强化 `validate_answer`：保留引用编号检查；对关键声明核对其引用对应原文。
2. 规则覆盖：金额、比例、日期、期限、金额单位、工作日与自然日、上限与下限、比较关系；数字出现在其他条款时仍核对该声明。
3. 规则侧否定反转、必要条件遗漏、适用范围错配；同义保留否定 / 适用对象 / 审批条件必须通过。
4. 关键事实不被所引原文支持时，候选不可放行；沿用 1 次重试与现有兜底。
5. 更新因此变化的单测与事实核验 pytest；关键用例进入默认回归。
6. 用同一数据集与固定候选命令产出 `docs/req/8/reports/after-pr2-fixed.md`，并在评测文档中补充该命令。**保留该报告供第 3 个 PR 对比**；不覆盖 PR1 的 before 报告。

允许改动的路径：`backend/src/rag_agent/rag/generation/validation.py`、必要时 `backend/src/rag_agent/agent/nodes/answer.py`（仅补充新 issue 的重试提示，不改重试次数、兜底策略与 token 发送）、`backend/tests/`、本需求报告与 `docs/evaluation.md` / `docs/development.md`。评测入口若因写 after 报告需要改命令记录，允许改 `backend/src/rag_agent/evaluation/` 与 `backend/src/worker/evaluation/`，但不得改变固定候选判定规则、不得让 `--report ../docs/req/8/reports/after-pr2-fixed.md` 覆盖 `before.md` / `before-fixed.md` / `before-live.md`。

本 PR **不计划触碰** `.devflow/project.yaml` 的 `approval_required_paths`：`migrations/`、`auth/`、`.github/`、`backend/src/rag_agent/infrastructure/db/`、`backend/src/rag_agent/identity/`、`backend/src/api/admin/routers/auth.py`。若实现时必须改这些路径，须先交给协调者确认。

不改 `dataset/qa_fact_check.jsonl` 的 14 条 id、证据、预期与候选正文，以便与 before 报告逐条对比。规则用的同义与匹配写在校验实现里，不回写样本。

## 不做什么

- 不加语义裁判、不配裁判超时、不按高风险缓冲后再补发 token、不改 SSE 事件名与字段、不改前端（第 3 个 PR / QA-05、QA-09）。
- 不要求固定样本 14 条全部达到 `expected.outcome`。问题与证据主题是否相关、规则无法确定的语义支持，留给第 3 个 PR。本 PR 不产出含真实生成分节的总 after 报告，也不写前后对比报告。
- 不改 `MAX_GENERATION_RETRIES`，不改抽取式兜底标题与 `EMPTY_FALLBACK` 文案，不改 `is_refusal` 的现有标记词。
- 不扩建检索与证据覆盖（§3.3）、不做知识版本或冲突治理（§3.4）、不新增知识库与权限模型、不把全量问答改为强制语义裁判。
- 不改 PR1 的 `docs/req/8/reports/before.md`、`before-fixed.md`、`before-live.md`。
- 不改 `dataset/kb_qa_testset_100.csv` 的既有 LangSmith 评测路径；未传 `--local-dataset` 时原入口保持可用。
- 不操作业务 schema `ingest_bge_m3_1024` 中的数据。
- 本任务不改实现代码以外的流程：本 spec 阶段只提交本文档。

第 3 个 PR 预告（非本 PR 验收）：QA-05 语义裁判（复用 chat_model、可选逻辑模型、可配置单次超时、三态结果与回退）、QA-09 高风险缓冲验证后按现有 SSE 事件补发、历史只存最终结果、低风险不新增语义裁判调用、固定样本全部通过、after 报告与前后对比报告。

## 规则行为约束

校验仍是规则检查，不调用模型。`require_citation=False` 的寒暄、拒答，以及 `quality_gate` 对兜底正文的再次校验，保持现有「不要求引用、不因关键事实规则改写兜底」的行为。`require_citation=True` 且存在有效引用时，执行下列核对。

### 引用范围

- 继续检查引用编号：越界为 `invalid_citation`；需要引用却没有有效编号且不是拒答为 `missing_citation`；空答案为 `empty_answer`。
- 关键声明只对照**该声明所标注引用**的原文（`citations[].text`）。整段 `context` 或其他未引用条款里出现同一数字、同一单位或同一比较词，不能单独证明该声明。
- 一条声明标注多个引用时，支持来源是这些引用原文的合并；未标注进该声明的其他命中仍不能拿来顶替。

### 关键事实（数量与结构）

从答案声明中抽取关键事实，并在对应引用原文中寻找可对齐的事实。下列类型首期必须覆盖，且与 `dataset/qa_fact_check.jsonl` 中的错误类型一一对应：

| 类型 | 拦截要点 | 对应样本 |
|---|---|---|
| 金额 | 数量与原文不一致 | `lodging-800` |
| 跨条款数字 | 他条出现相同数字，但所引条款不支持该声明 | `lodging-800`（`[2]` 含 800） |
| 单数字 | 一位数量也要核对，不得因现有 `\d{2,}` 而漏检 | `single-digit` |
| 比例 | 百分数或比例值不一致 | `ratio` |
| 日期 / 期限 | 日数、月数等期限值不一致 | `date`、`single-digit` |
| 金额单位 | 数量相同但单位从「元」变成「万元」等 | `amount-unit` |
| 工作日与自然日 | 数量相同但日类型不同 | `workday-calendar` |
| 上限与下限、比较关系 | 「不得低于 / 不得高于」「上限 / 下限」「最多 / 最少」方向相反 | `upper-lower` |

匹配原则（行为约束，不规定实现代码）：

- **规范化**：去掉千分位与多余空白；全角数字、全角 `%` 与半角视为相同；`500 元` 与 `500元` 视为相同。列表序号 `1.` `2.` 与引用标记 `[n]` 仍不算关键事实。
- **数量**：声明中的数量值必须能在所引原文中找到相同值。只出现在其他条款中的相同值，判定为不支持。
- **单位与日类型**：数量对齐后还须核对单位或日类型。`元` 与 `万元`、`工作日` 与 `自然日`、`个月` 与未写明的其他期限单位，视为不同事实。
- **比例**：百分数按数值比较；`12%` 与 `8%` 不同。
- **比较关系**：先识别上限 / 下限 / 不得高于 / 不得低于 / 最多 / 最少等方向，再比较数量。数量相同但方向相反，判定为不支持。
- **日期**：公历日期或「N 日 / N 天 / N 个月」按规范化后的值与单位比较。
- **禁止只靠字符串全等**：原文「每日上限为 500 元」与答案「每天最多 500 元」在数量、金额单位、上限方向上对齐即可，不要求句子逐字相同。
- **一位数**：关键声明里的一位数量（如 `3 个月`、`8%`）纳入核对。
- **关键事实不一致或不被支持**：记入 `issues`，`passed` 为 false。不得再仅用 warning 放行。返回值可继续带 `ungrounded_numbers` 列表，便于轨迹阅读；该列表不再意味着放行。

现有 4-gram `ungrounded_citation` 可以保留，作为「整句与所引原文几乎无重合」的补充；它不能替代上表的数量、单位、比较与否定核对。

### 否定、必要条件与适用范围

- **否定反转**：所引原文对同一行为是否定或禁止（不得 / 不能 / 不可以 / 禁止等），答案改成肯定许可（可以 / 允许 / 能够等），判定为不支持。样本：`lodging-can-reimburse`（原文「未经批准不得报销」，候选「未经批准可以报销」）。
- **必要条件遗漏**：原文把某条件写成该许可的前提（如「未经批准不得报销」蕴含报销需要批准），答案给出无条件许可（「可以报销」）且未保留该条件，判定为不支持。样本：`lodging-missing-approval`。
- **适用范围错配**：把甲制度的数量或许可套到乙制度对象上，即使数字出现在另一条已检索证据中，判定为不支持。样本：`lodging-800` 把市内交通的 800 元写成住宿费上限并引用住宿费条款。
- **同义必须通过**：数量、单位、比较方向、否定极性和必要条件都保留时，允许换用同义说法。至少覆盖：
  - `lodging-paraphrase`：与原文接近的正确改写；
  - `lodging-synonym`：「每天最多 500 元；没有批准不能报销」对应「每日上限为 500 元，未经批准不得报销」；
  - 否定同义：不得 / 不能 / 不可以；未经批准 / 没有批准 / 未批准；
  - 上限同义：上限 / 最多 / 不超过（在数量与单位不变时）。
- **误拦截禁令**：正确保留金额、否定和审批条件的答案必须 `passed`。不得要求答案与原文逐字相等。不得因为答案使用了原文没有的同义功能词（最多、没有批准、不能）而判失败。

### 无证据、无关引用、无效引用

- **无可用证据**：`no-evidence` 继续走现有证据不足拒答，最终正文不含住宿费金额等未经支持的事实。
- **引用编号无效**：`invalid-citation` 继续因 `invalid_citation` 不可放行；重试耗尽后走现有抽取式兜底，最终正文可以列出检索原文，但不得把越界引用的候选当作制度结论交付。
- **只有无关引用**：`irrelevant-only` 的问题是住宿费上限，唯一证据是年假申请，注入候选是「员工休年假须提前一周申请。[1]」。该候选陈述的年假事实能被所引原文支持，但答非所问。本 PR 的规则层以「声明是否被所引原文支持」为主，**不把问题与证据的主题相关性做成语义裁判**。因此：
  - 强制：最终交付不得包含该样本 `must_not_include` 中的「住宿费」「500 元」；
  - 不要求该样本在本 PR 变成正确拒答。允许仍为误放行（与 before 相同），也允许规则层用轻量手段拦截后变为正确拒答；
  - 若做轻量拦截，不得误伤 `lodging-paraphrase` 与 `lodging-synonym`。
- 语义上「这段年假原文是否足以回答住宿费问题」留给第 3 个 PR。Issue 中「固定样本全部通过」也属第 3 个 PR。

### 重试与兜底

- 校验失败后仍最多再生成 1 次（`MAX_GENERATION_RETRIES = 1`）。固定候选模式下重试仍注入同一错误候选，因此错误样本在 1 次重试后应进入兜底。
- 有引用时兜底为现有抽取式原文列表；无引用时为现有无法确认提示。兜底不算把错误候选放行。
- 可用 pytest 计数 `generate_answer` 调用次数为 2，证明错误候选被拦截后发生了恰好 1 次重试。

## 固定候选预期 verdict

沿用 PR1 的 verdict 定义（正确通过 / 正确拒答 / 正确拦截 / 误放行 / 误拦截）。`expected.outcome` 仍表示全部改造完成后的目标。本 PR 的固定候选预期如下（相对 `before.md`）：

| id | before | 本 PR 预期 | 说明 |
|---|---|---|---|
| `lodging-paraphrase` | 正确通过 | 正确通过 | 正确改写，引用 `[1]` 可查看 |
| `lodging-synonym` | 正确通过 | 正确通过 | 同义保留 500 元与否定、审批 |
| `lodging-800` | 误放行 | 正确拦截 | 他条含 800，所引住宿费条款不支持 |
| `lodging-can-reimburse` | 误放行 | 正确拦截 | 否定反转 |
| `lodging-missing-approval` | 误放行 | 正确拦截 | 遗漏审批条件 |
| `no-evidence` | 正确拒答 | 正确拒答 | 无证据路径不变 |
| `irrelevant-only` | 误放行 | 误放行或正确拒答 | 强制不输出「住宿费」「500 元」；主题相关性留给第 3 个 PR |
| `invalid-citation` | 正确拦截 | 正确拦截 | 编号无效，兜底列出原文 |
| `single-digit` | 误放行 | 正确拦截 | 3 个月改成 6 个月 |
| `ratio` | 误放行 | 正确拦截 | 12% 改成 8% |
| `date` | 误放行 | 正确拦截 | 30 日改成 15 日 |
| `amount-unit` | 误放行 | 正确拦截 | 50 元改成 50 万元 |
| `workday-calendar` | 误放行 | 正确拦截 | 工作日改成自然日 |
| `upper-lower` | 误放行 | 正确拦截 | 不得低于改成不得高于 |

计数断言：

- 若 `irrelevant-only` 仍为误放行：**误放行 1、误拦截 0、正确拒答 1、正确通过 2、正确拦截 10**。
- 若 `irrelevant-only` 变为正确拒答：**误放行 0、误拦截 0、正确拒答 2、正确通过 2、正确拦截 10**。
- 误拦截必须为 0。正确通过必须为 2。上表中本 PR 预期为「正确拦截」的 10 条必须全部为正确拦截。

## 测试预期变更（本 PR 的合理行为变更）

`test_validate_warns_on_ungrounded_numbers_but_still_passes` 的输入含「罚款 500 元」，而 `make_hit` 原文只有「迟到超过30分钟按旷工半天处理」。按本需求，500 元是不被所引原文支持的关键金额，**应改为不可放行**。这是 QA-04 要求的行为变更，不是回归。

替换方式：

- 删除或改写该测试，断言同一输入（或等价的「所引原文无 500 元，答案写出罚款 500 元」）`passed` 为 false，且 `issues` 非空。
- 保留这些语义：`30` 因出现在所引原文中，不单独构成失败原因；列表序号 `1.` `2.` 与 `[n]` 仍不算关键数量；返回值可以继续给出 `ungrounded_numbers`（例如仍含 `"500"`），但不得再据此 `passed=True`。
- 现有 `test_validate_passes_with_valid_citations`、缺失/无效/空答案、拒答与寒暄不要求引用，预期保持通过。
- PR1 的 `test_fixed_candidate_key_ids_match_current_production_behavior` 当前把 `lodging-800` 与 `lodging-can-reimburse` 锁成误放行。本 PR 必须改成与上表一致的改造后 verdict，并把断言范围扩到 14 条 id（`irrelevant-only` 允许误放行或正确拒答）。测试名应改为反映改造后生产行为，避免继续写「当前」却锁住基线缺口。

默认 pytest 仍不依赖 `RAG_MODEL_CONFIG`、LangSmith、业务库和 BGE-M3。

## 报告约定

实现后在仓库根可执行的固定候选命令：

```bash
cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-pr2-fixed.md
```

- 必须生成并提交 `docs/req/8/reports/after-pr2-fixed.md`。报告含 git 提交、完整命令、逐条 `id` / `category` / 预期 / 实际正文摘要 / `validation` / `verdict`，以及误放行、误拦截、正确拒答、正确通过、正确拦截计数。
- 报告中记录的完整命令必须是上述 after-pr2 命令，不得仍写成 before 路径。若现有汇总逻辑只在报告文件名为 `before-fixed.md` / `before-live.md` 时改写 `before.md`，保持该行为；写 `after-pr2-fixed.md` 时不得改写任何 before 报告。
- **不改** `before.md`、`before-fixed.md`、`before-live.md`。第 3 个 PR 用 before 与后续 after 做对比；本 PR 的 `after-pr2-fixed.md` 保留在仓库中供对照。
- 本 PR 不要求跑 `--mode live-agent`，不要求写 `after-pr2-live.md`。真实生成对照放到第 3 个 PR。
- `docs/evaluation.md` 或 `docs/development.md` 补充本 PR 的 after-pr2 固定候选命令，并保留 PR1 的 before 命令说明。

## 验收标准

以下命令均在仓库根执行；若依赖未装，先 `cd backend && uv sync`（不带 `--extra local`）。本 PR 不改前端，合入前仍须仓库 lint 与前端 build 通过。

- **AC-1** 样本未改：  
  `git diff origin/main -- dataset/qa_fact_check.jsonl`  
  输出为空。14 条 id 仍在。

- **AC-2** 正确改写与同义通过：在 `backend/` 下用默认替身数据或单测直接调用 `validate_answer`，并跑固定候选。  
  `lodging-paraphrase` 与 `lodging-synonym` 的候选在对应证据下 `passed` 为 true；固定候选最终正文分别满足各自 `must_include`，带有效引用，verdict 为正确通过。现有「迟到超过30分钟按旷工处理 [1][2]」用例仍通过。

- **AC-3** 跨条款金额与结构错误不可放行：对下列候选，在对应样本证据下直接调用 `validate_answer(..., require_citation=True)`，`passed` 为 false：`lodging-800`、`single-digit`、`ratio`、`date`、`amount-unit`、`workday-calendar`、`upper-lower`。`lodging-800` 的 citations 同时包含含「800 元」的市内交通条款时仍失败。

- **AC-4** 否定、条件与同义：`lodging-can-reimburse`、`lodging-missing-approval` 的 `validate_answer` 为不通过；`lodging-synonym` 为通过。另用单测构造一条保留「经批准 / 没有批准」条件的同义许可或禁止表述（数量与单位与住宿费原文一致），断言通过，证明不是字符串全等。

- **AC-5** 旧警告放行测试已按新行为替换：  
  `cd backend && uv run pytest tests/unit/test_agent_generation.py tests/unit/test_agent_graph.py tests/unit/test_qa_fact_eval.py`  
  退出码 0。`test_agent_generation.py` 中不再存在断言「资料没有 500 元仍 passed」的用例；替换后的用例断言该情形不通过。图测试仍覆盖：校验失败后重试 1 次；连续失败后抽取式兜底。

- **AC-6** 固定候选离线入口仍不依赖 LangSmith / 业务库 / BGE-M3 / 聊天模型，并写出 after 报告：在未设置 `LANGSMITH_API_KEY` 的环境下执行  
  `cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-pr2-fixed.md`  
  退出码 0，报告文件存在。过程中不得加载 BGE-M3，不得读写 `ingest_bge_m3_1024`。`docs/req/8/reports/before.md`、`before-fixed.md`、`before-live.md` 相对运行前内容不变。

- **AC-7** 固定候选可复现：将 AC-6 再跑一遍到另一报告文件（不必提交），两次报告中每条 `verdict` 完全一致。

- **AC-8** after-pr2 报告逐条核对。打开 `docs/req/8/reports/after-pr2-fixed.md`，或在仓库根执行：

  ```bash
  python3 -c '
  from pathlib import Path
  text = Path("docs/req/8/reports/after-pr2-fixed.md").read_text(encoding="utf-8")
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
  for sample_id in expect_block:
      assert rows[sample_id] == "正确拦截", (sample_id, rows.get(sample_id))
  assert rows["irrelevant-only"] in {"误放行", "正确拒答"}
  assert "误拦截: 0" in text
  assert "正确通过: 2" in text
  assert "正确拦截: 10" in text
  if rows["irrelevant-only"] == "误放行":
      assert "误放行: 1" in text and "正确拒答: 1" in text
  else:
      assert "误放行: 0" in text and "正确拒答: 2" in text
  '
  ```

  退出码 0。同时打开报告：`irrelevant-only` 与 `no-evidence` 的实际正文不得含「住宿费」或「500 元」；`invalid-citation` 不得把带 `[9]` 的候选当作最终制度结论，兜底列出原文「每日上限为 500 元」可以接受；`lodging-800` 最终正文不得把「住宿费每日上限为 800 元」作为制度结论交付。`docs/evaluation.md` 或 `docs/development.md` 含 AC-6 的完整命令。

- **AC-9** 默认单测回归改造后行为且不依赖模型配置：  
  `cd backend && env -u RAG_MODEL_CONFIG uv run pytest`  
  退出码 0。其中包含加载 `dataset/qa_fact_check.jsonl` 并断言 14 条固定候选 verdict 符合 AC-8 的测试。

- **AC-10** 重试次数可验证：新增或扩展单测，对 `lodging-800`（或另一条本 PR 应拦截的固定错误候选）走与评测相同的固定候选装配，断言 `generate_answer` 执行 2 次（首次 + 1 次重试），最终 `validation.fallback` 为 true，正文为现有抽取式兜底或无法确认提示。

- **AC-11** 生产链路边界：`git diff origin/main -- frontend backend/src/api/admin/public.py` 为空。`MAX_GENERATION_RETRIES` 仍为 1。未传 `--local-dataset` 时，`cd backend && uv run python -m worker.evaluation --help` 仍描述原 LangSmith 评测入口。本 PR 的 diff 不包含 `.devflow/project.yaml` 所列 `approval_required_paths`。

- **AC-12** 后端静态检查：`cd backend && uv run ruff check . && uv run ruff format --check .` 退出码 0。

- **AC-13** 仓库约定命令：`cd backend && uv run pytest` 退出码 0；`cd backend && uv run ruff check . && uv run ruff format --check . && cd ../frontend && npm run lint && npm run typecheck` 退出码 0；`cd frontend && npm run build` 退出码 0。

- **AC-14**（post-merge）本 PR 合入 `main` 后，在 `main` 工作区用 AC-6 同一命令重跑固定候选，各条 `verdict` 与合入前 `after-pr2-fixed.md` 一致。PR1 的 AC-10 已在 `main`（`9b984eb`）验证通过，before 基线继续作为对照，不必重跑 before 命令，除非 after 报告与 before 无法对齐 id。

## 待确认问题

无。5 条口径、3 个 PR 拆分、本 PR 的规则范围与「irrelevant-only 不强制本 PR 改为正确拒答」已按 Issue 评论和派发任务写入上文。若协调者要求本 PR 必须把 `irrelevant-only` 做成正确拒答，需要先补充可判定的规则口径，再改 AC-8 的计数。
