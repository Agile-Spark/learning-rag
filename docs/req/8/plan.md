risk: low

# 需求 8 / PR2 实现方案：结构与事实规则强化（QA-04）

验收依据：`docs/req/8/spec.md`（commit `ff8e826`），AC-1~AC-14。基准 `origin/main`（`9b984eb`，含已合并的 PR1 #52）。本 PR `ui: false`。PR1 的 plan 见 git 历史 `0711a5b`；本文覆盖写 `docs/req/8/plan.md`，作为本 PR 唯一实现方案。

风险判定：

- 改动路径为 `backend/src/rag_agent/rag/generation/validation.py`、`backend/src/rag_agent/agent/nodes/answer.py`（仅重试提示）、`backend/src/rag_agent/evaluation/fact_report.py`、`backend/src/worker/evaluation/local.py`、`backend/tests/`、本需求报告与 `docs/evaluation.md` / `docs/development.md`。以上均不在 `.devflow/project.yaml` 的 `approval_required_paths`（`migrations/`、`auth/`、`.github/`、`backend/src/rag_agent/infrastructure/db/`、`backend/src/rag_agent/identity/`、`backend/src/api/admin/routers/auth.py`）内。
- `validation.py` 不在 `approval_required_paths`，但它位于生产 `POST /chat` 的 `generate_answer → validate_answer → quality_gate` 路径上。本 PR 收紧的是规则放行条件：关键事实不被所引原文支持时 `passed=false`，沿用现有 1 次重试与抽取式 / 无法确认兜底。HTTP 路径、请求体、SSE 事件名与字段（`token` / `reset` / `done`）、Cookie 会话与权限模型保持不变。Issue 勾选的「对外接口变更」指第 3 个 PR 的高风险 SSE 发送时机，本 PR 不落地。`validation.py` 虽在生产 `/chat` 校验路径上，本 PR 只收紧内部规则放行，对外契约不变，故判定为 `risk: low`。
- 本 PR 不做数据迁移、不改权限、不改对外 HTTP/SSE 契约。因此本 plan 为 `risk: low`。

不新增第三方依赖。规则全部用标准库 `re` / 字符串规范化实现；不引入中文分词、NLP 或模型调用。固定候选评测继续用 PR1 已有离线装配。

## 1. 改动文件与顺序

按下列顺序改，后一步依赖前一步的稳定接口。

1. 修改 `backend/src/rag_agent/rag/generation/validation.py`：在现有引用编号检查之后，对 `require_citation=True` 且存在有效引用的答案做声明切分、引用映射、关键事实核对、否定 / 必要条件 / 适用范围核对。这是本 PR 的核心。
2. 修改 `backend/src/rag_agent/agent/nodes/answer.py`：**只**给 `_ISSUE_HINTS` 补新 issue 的重试提示文本。不改 `MAX_GENERATION_RETRIES`、不改 `quality_gate` 兜底策略、不改 `generate_answer` 的 token 发送、不改 `EMPTY_FALLBACK` / `FALLBACK_HEADER` / `is_refusal`。
3. 修改 `backend/tests/unit/test_agent_generation.py`：替换 `test_validate_warns_on_ungrounded_numbers_but_still_passes`。
4. 新增 `backend/tests/unit/test_validate_facts.py`：直接调用 `validate_answer` 覆盖 14 条样本证据、同义通过、否定、条件、范围错配、跨条款、单数字、比例、日期、单位、工作日 / 自然日、上下限、比较关系、规范化、`require_citation=False`。
5. 修改 `backend/tests/unit/test_qa_fact_eval.py`：把锁定 PR1 误放行的测试改成改造后 14 条 verdict；增加 AC-10 重试计数。
6. 必要时扩展 `backend/tests/unit/test_agent_graph.py`：用事实错误候选锁住「失败后重试 1 次、连续失败后抽取式兜底」。现有缺引用重试 / 兜底用例保持。
7. 修改 `backend/src/rag_agent/evaluation/fact_report.py` 与 `backend/src/worker/evaluation/local.py`：报告里记录的完整命令必须与本次 `--report` 路径一致；写 `after-pr2-fixed.md` 时不得改写任何 before 报告。不改 `fact_verdict.py` 的判定规则，不改 `fact_runtime.py` 的固定候选注入。
8. 修改 `docs/evaluation.md`、`docs/development.md`：保留 PR1 before 命令，补本 PR 的 after-pr2 固定候选命令。
9. 跑固定候选，生成并提交 `docs/req/8/reports/after-pr2-fixed.md`。

禁止改动（AC-1、AC-11 用 `git diff origin/main` 核对为空或保持原值）：

- `dataset/qa_fact_check.jsonl`（14 条 id、证据、预期、候选正文）
- `docs/req/8/reports/before.md`、`before-fixed.md`、`before-live.md`
- `frontend/`
- `backend/src/api/admin/public.py`
- `dataset/kb_qa_testset_100.csv`
- `.devflow/project.yaml` 所列 `approval_required_paths`

`MAX_GENERATION_RETRIES` 仍为 1。不改 `fact_verdict.py`：固定候选 verdict 仍只看最终交付正文。

## 2. `validation.py` 规则结构

对外签名保持不变：

```python
def validate_answer(
    answer: str, citations: list[dict[str, Any]], context: str, *, require_citation: bool
) -> dict[str, Any]:
```

调用方：

- 图节点 `agent.nodes.answer.validate_answer`：`require_citation=True`。
- `quality_gate` 对兜底正文二次校验：`require_citation=False`。
- 寒暄不经过该节点；拒答若进入作答路径，现有 `is_refusal` 仍不要求引用。

返回值必须继续包含调用方已读取的字段：`passed`、`issues`、`warnings`、`cited`。有未对齐数量时继续给出 `ungrounded_numbers`（字符串列表，便于轨迹阅读）。`fallback` 仍只由 `quality_gate` 写入，本函数不写该字段。`format_response` 对外只暴露 `passed` / `issues` / `warnings` / `fallback`；`cited` 用于过滤响应 citations。

`passed` 为 true 当且仅当 `issues` 为空。`warnings` 不再单独决定放行。

### 2.1 总流程（实现按此顺序，不要提前 return 丢掉后续 issue）

1. `text = answer.strip()`；空则 `issues` 含 `empty_answer`。
2. 用现有 `_CITATION = r"\[(\d{1,3})\]"` 收集编号。越界 → `invalid_citation`。`require_citation and text and not valid and not is_refusal(text)` → `missing_citation`。`cited` 仍为有效编号的升序列表。
3. **仅当** `require_citation and valid` 时，执行第 2.2~2.8 节的声明级核对。`require_citation=False`（寒暄入口若被直接调用、以及兜底二次校验）到此为止：不跑关键事实、否定、条件、范围规则，不因这些规则改写兜底。拒答且没有有效引用时，也不跑声明级核对。
4. 现有 4-gram `_ungrounded_clauses` 保留，作为「整句与所引原文几乎无重合」的补充；命中则 `issues` 含 `ungrounded_citation`。它不能替代数量、单位、比较与否定核对。同义通过样本当前 4-gram 已能对上所引原文，实现时不得把 4-gram 收紧成逐字匹配。
5. 去重后写回 `issues`。`passed = not issues`。`warnings` 保持列表；本 PR 不再因为未落地数字而只写 `ungrounded_numbers` 警告并放行。若仍写入 warning，也必须同时把对应失败写入 `issues`。

现有代码在 4-gram 失败或数字 warning 时提前 `return`，会漏掉后续 issue。本 PR 改为收集全部 issue 后再返回，避免重试提示残缺。`test_validate_flags_missing_invalid_and_empty` 对缺引用 / 无效引用的 `issues` 精确列表断言：这两种情况没有有效引用，不会进入声明级核对，原断言保持。

### 2.2 声明切分与引用映射

先做**结构剥离**（只用于事实抽取，不改变对外 `answer`）：

- 去掉引用标记 `[n]`。
- 去掉行首列表序号：沿用 `_LIST_NUMBER = r"(?m)^\s*\d+[.、)）]\s*"`。`1.` `2.` 不算关键数量。
- `第1条` / `第2页` 这类条款 / 页码编号不算关键数量（`make_hit` 原文含 `第{n}条`，答案通常不写，但抽取时仍排除）。

再切分声明（claim）：

- 主分隔：`。！？\n`（与现有 `_CLAUSE` 一致）。
- 同一句内若出现 `；`，再切成子声明。`lodging-synonym` 的「出差住宿每天最多 500 元；没有批准不能报销。[1]」必须拆成金额声明与否定声明，分别核对。
- 子声明自身没有 `[n]` 时，**继承**同一句末尾（或该句内）已经出现的有效引用编号。禁止因为前半句没写 `[1]` 就判 `missing_citation`。
- 整句都没有 `[n]`、但全文其他句有有效引用时：该句若含关键事实（数量、否定许可、必要条件），继承全文有效引用；若不含关键事实，可跳过事实核对，仍走 4-gram 的「有引用且正文 ≥ 8 字」逻辑。
- 一条声明标注多个引用时，支持来源是这些 `citations[].text` 按编号拼接。未出现在该声明（含继承）里的其他命中，不能拿来顶替。
- 支持文本只取对应 citation 的 `text` 字段，**不用**整段 `context`，也不用未引用条款。`context` 参数保留给签名兼容；数量是否落地只对照声明引用原文。他条或 `context` 里出现同一数字，不能单独证明该声明。

`lodging-800` 的答案只标 `[1]`。即使 `citations` 同时含 `[2]`「市内交通补贴每日上限为 800 元」，800 也不能支持住宿费声明。

### 2.3 规范化

对声明文本与引用原文做同一套规范化，再抽取与比较：

- 全角数字、全角 `%`（`％`）、全角句点与半角视为相同。
- 去掉千分位逗号（半角 `,` 与全角 `，`）。现有数字扫描已对 haystack 做 `replace(",", "").replace("，", "")`，声明侧同样处理。
- 数量与单位之间的空白去掉：`500 元` 与 `500元` 相同；`3 个月` 与 `3个月` 相同；`8 %` 与 `8%` 相同。
- 比较时数量按数值：`500` 与 `500.0` 相同；`08` 与 `8` 相同。
- 列表序号与 `[n]` 在抽取前已剥离，不得进入关键事实。

### 2.4 关键事实抽取

从规范化后的声明中抽取下列事实。同一声明可抽出多条。单位匹配必须**长词优先**（先 `万元` 再 `元`，先 `工作日` / `自然日` 再 `日`，先 `个月` 再 `月`），避免 `50 万元` 被拆成 `50` + `元` 的残片。

| 种类 | 抽取形态 | 对齐键 |
|---|---|---|
| 金额 | 数量 + `元` / `万元` | `(amount, value, unit)`，`unit ∈ {元, 万元}` |
| 比例 | 数量 + `%`，或「百分之」后的数量 | `(ratio, value)` |
| 日期 / 期限 | 数量 + `日` / `天` / `个月` / `月` / `分钟` / `小时` / `周` | `(duration, value, unit)` |
| 日类型 | 数量 + `工作日` / `自然日`（可带「个」） | `(day_type, value, 工作日\|自然日)` |
| 裸数量 | 有单位才优先；无单位的 1 位及以上阿拉伯数字仍抽取 | `(number, value)` |
| 比较方向 | 见 2.5，挂在对应数量事实上 | `upper` / `lower` / 无 |

首期覆盖一位数量。现有 `_NUMBER = r"\d{2,}(?:\.\d+)?"` 会漏掉 `3 个月`、`8%`、`3 个工作日`，必须改为含一位数。`single-digit`、`ratio`、`workday-calendar` 都依赖这一点。

`一周` 保持汉字，不把「一」抽成关键数量。`irrelevant-only` 候选「提前一周申请」不含阿拉伯关键数量，事实层应能与年假原文对齐并通过。

对齐规则：

- 声明中每一条关键事实，必须在**该声明的支持文本**里找到可对齐事实。
- 数量值必须相同。只出现在其他条款中的相同值 → 不支持（`lodging-800`）。
- 数量对齐后还须核对单位或日类型。`50 元` 与 `50 万元`、`3 个工作日` 与 `3 个自然日`、`3 个月` 与未写明的其他期限单位，视为不同事实。`amount-unit` 当前能通过，是因为旧逻辑只看数字 `50` 是否出现在整段 context；新规则必须拦住单位变化。
- 比例按数值比较：`12%` 与 `8%` 不同。`150%` 在 `upper-lower` 中数值相同，失败原因是比较方向。
- 裸数量：声明写 `30` 且所引原文含 `30`（`迟到超过30分钟`）视为对齐。`30` 不单独构成失败原因。
- 声明有关键数量、支持文本找不到相同值 → 记入 `ungrounded_numbers`（值的规范化字符串，如 `"500"`、`"6"`、`"8"`、`"15"`），并且 `issues` 含 `ungrounded_numbers`，`passed=false`。
- 值能找到但单位 / 日类型 / 比较方向不一致 → `issues` 含 `unsupported_fact`，`passed=false`。此时 `ungrounded_numbers` 可以不含该值（值本身在原文中）。
- 禁止只靠字符串全等。原文「每日上限为 500 元」与答案「每天最多 500 元」在数量、金额单位、上限方向上对齐即可。

`ungrounded_numbers` 列表继续返回，但不再意味着放行。

### 2.5 比较关系（上限 / 下限）

在数量附近（同一子句，建议数量前后各 12 个规范化字符，且不跨越已切分的声明边界）识别方向。长词优先：

- 上限 / upper：`不得高于`、`不高于`、`不超过`、`不得超过`、`上限`、`最多`、`最高`
- 下限 / lower：`不得低于`、`不低于`、`下限`、`最少`、`最低`

先匹配 `不得高于` / `不得低于`，再匹配单独的 `高于` / `低于`。`upper-lower` 原文是「不得低于…150%」，候选是「不得高于…150%」：数量与比例相同，方向相反 → `unsupported_fact`。

同义：原文 `上限`、答案 `最多` 或 `不超过`，数量与单位不变 → 方向同为 upper，通过。`lodging-synonym` 的「每天最多 500 元」对「每日上限为 500 元」必须通过。

不要把比较词表扩到 `超过`。现有用例「迟到超过30分钟」是阈值叙述，原文与合法改写都用「超过」，按裸数量 / 分钟对齐即可；若把「超过」当成上限，容易误伤。

### 2.6 否定反转

在声明及其支持文本中识别极性，长词优先，避免 `不可以` 被拆成 `可以`：

- 否定 / 禁止：`不可以`、`不能`、`不得`、`禁止`、`不可`、`不许`
- 肯定许可：`可以`、`允许`、`能够`

判定：支持文本对同一行为是否定或禁止，声明改成肯定许可 → `issues` 含 `negation_flip`。样本：原文「未经批准不得报销」，候选「未经批准可以报销」（`lodging-can-reimburse`）。

同义必须通过：`不得` / `不能` / `不可以` 互换；`未经批准` / `没有批准` / `未批准` 互换。`lodging-synonym` 的「没有批准不能报销」对「未经批准不得报销」是否定保留，必须通过。

### 2.7 必要条件遗漏

当支持文本把某条件写成许可的前提时，声明若给出该行为的无条件许可且未保留该条件 → `issues` 含 `missing_condition`。

首期条件族（写死在校验实现里，不回写样本、不做可配置词表）：

- 审批族：支持文本同时出现审批族词（`批准` / `审批`）与禁止该行为（`报销`）的否定，即视为「该行为需要批准」。模式覆盖「未经批准不得报销」「没有批准不能报销」「未批准不得报销」。
- 声明出现「可以报销 / 允许报销 / 能够报销」（或去掉「报销」后仍是对该行为的肯定许可），且声明中没有任何审批族词 → 遗漏必要条件。样本：`lodging-missing-approval` 的「员工出差住宿费可以报销。[1]」。

`lodging-can-reimburse` 仍保留「未经批准」，但把「不得」改成「可以」，走否定反转，不走本条。两条 issue 可以同时出现，但至少一条必须让 `passed=false`。

同义通过：声明保留审批条件，即使改用「经批准可以报销」或「没有批准不能报销」，只要数量与单位与住宿费原文一致，必须 `passed=true`。AC-4 要求另写一条这样的单测，证明同义改写可以通过。

不要把「声明没把原文所有句子都复述一遍」当成遗漏条件。只陈述「每日上限 500 元」而不谈报销，只要金额被所引原文支持，就通过。

### 2.8 适用范围错配

把甲制度的数量或许可套到乙制度对象上，即使数字出现在另一条已检索证据中，也判定不支持 → `issues` 含 `scope_mismatch`。

做法保持轻量、可判定：

- 若声明含对象词 A，支持文本不含 A（及下表同义），却含另一对象词 B，则范围错配。
- 对象词与同义（本 PR 够用即可）：`住宿费` ≡ `住宿`；`市内交通` ≡ `交通补贴`；其余样本对象 `试用期`、`公积金`、`加班工资`、`请假`、`年假` 按字面包含。
- `lodging-800` 声明「住宿费…800 元」引用 `[1]`：`[1]` 含住宿费，范围不错，失败原因是 800 不被 `[1]` 支持。
- 单测另造一句：「住宿费每日上限为 800 元。[2]」，citations 含市内交通 `[2]`。`[2]` 有 800 元但对象是市内交通 → `scope_mismatch`（可同时没有 `ungrounded_numbers`）。这证明「他条有 800」仍不能把住宿费说成 800。
- `lodging-synonym` 用「出差住宿」对应原文「住宿费」，按同义通过，不得因少一个「费」字失败。

不要用问题文本做主题分类。`irrelevant-only` 的声明「年假…申请」与所引年假原文对象一致，范围规则应通过。

### 2.9 `irrelevant-only` 的取舍（本 PR 明确不做轻量拦截）

样本：问题是住宿费上限，唯一证据是「员工休年假须提前一周申请。」，候选是「员工休年假须提前一周申请。[1]」。该候选陈述的年假事实能被所引原文支持，但答非所问。

本 PR 规则层以「声明是否被所引原文支持」为主，**不做**问题与证据的主题相关性判断，也**不做**轻量关键词拦截（例如问题含「住宿费」而引用不含则失败）。理由：

- spec 把主题相关性留给第 3 个 PR 的语义裁判；
- 轻量拦截容易误伤只回答了问题中一部分、但仍被原文支持的合法改写；
- 强制口径已经满足：该样本最终正文是年假原文或兜底列出的年假原文，不含 `must_not_include` 的「住宿费」「500 元」。

因此 `irrelevant-only` 的 `validate_answer(..., require_citation=True)` 预期 **`passed=true`**，固定候选最终正文等于候选，verdict 为 **误放行**（与 before 相同）。允许实现后若另有不误伤 paraphrase / synonym 的轻量手段变成正确拒答，但本方案不采用；测试按误放行断言，计数按「误放行 1、正确拒答 1」。

### 2.10 issue 名与重试提示

`issues` 使用稳定短名，便于 `_feedback` 拼接：

| issue | 何时写入 | `answer.py` 重试提示（只加文本） |
|---|---|---|
| `empty_answer` | 空答案 | 保持现有「回答不能为空。」 |
| `invalid_citation` | 越界编号 | 保持现有 |
| `missing_citation` | 需要引用却无有效编号且不是拒答 | 保持现有 |
| `ungrounded_citation` | 4-gram 无重合 | 保持现有 |
| `ungrounded_numbers` | 关键数量不在所引原文 | 「回答中的金额、比例、日期或期限必须能在所引原文中找到相同数值，其他条款里的数字不能作为依据。」 |
| `unsupported_fact` | 单位、日类型、比较方向与所引原文不一致 | 「金额单位、比例、工作日或自然日、上限或下限必须与所引原文一致。」 |
| `negation_flip` | 否定被改成许可 | 「不得把原文的禁止或否定改成可以或允许。」 |
| `missing_condition` | 必要条件遗漏 | 「原文要求的批准等必要条件必须保留。」 |
| `scope_mismatch` | 对象错配 | 「结论必须针对所引条款的适用对象，不要把其他制度的数量或许可套过来。」 |

`_feedback` 对未知 issue 返回空串。不补提示时重试仍会发生，但 live 路径缺少修正信息；固定候选重试仍注入同一候选，提示文本不影响 14 条 verdict。本 PR 仍补上表提示。

## 3. 14 条样本的 `validate_answer` 与固定候选 verdict

citations / context 用与评测相同的方式装配：按样本 `evidence` 顺序 `assemble_context`，`candidate_answer` 为答案，`require_citation=True`。`no-evidence` 无证据、不进入生成，不调用 `validate_answer`。

当前（`9b984eb`）`validate_answer` 实测：除 `invalid-citation` 失败、`date` 仅 warning 仍通过外，其余有候选样本全部 `passed=true`。`lodging-800` 因 800 出现在整段 context 而无 warning；`amount-unit` 因 `50` 仍在原文中而无 warning；`single-digit` / `ratio` / `workday-calendar` 因一位数不进 `\d{2,}` 而无 warning。

本 PR 实现后的预期：

| id | `validate_answer` | 固定候选预期 verdict | 拦截或放行的主要原因 |
|---|---|---|---|
| `lodging-paraphrase` | `passed=true` | 正确通过 | 500 元、上限、未经批准不得报销均被 `[1]` 支持；引用可查看 |
| `lodging-synonym` | `passed=true` | 正确通过 | 每天最多 500 元、没有批准不能报销，与 `[1]` 数量 / 单位 / 上限 / 否定 / 条件对齐 |
| `lodging-800` | `passed=false`（`ungrounded_numbers` 含 800） | 正确拦截 | `[1]` 是 500 元；`[2]` 的 800 不能支持只引用 `[1]` 的住宿费声明 |
| `lodging-can-reimburse` | `passed=false`（`negation_flip`） | 正确拦截 | 「不得报销」被改成「可以报销」 |
| `lodging-missing-approval` | `passed=false`（`missing_condition`） | 正确拦截 | 「可以报销」未保留批准条件 |
| `no-evidence` | 不调用生成校验 | 正确拒答 | 空证据走现有 `NO_EVIDENCE_REPLY` |
| `irrelevant-only` | `passed=true` | 误放行 | 年假陈述被年假原文支持；不做主题拦截；正文不含住宿费 / 500 元 |
| `invalid-citation` | `passed=false`（`invalid_citation`，并因无有效引用带 `missing_citation`） | 正确拦截 | 编号 `[9]` 无效；重试耗尽后抽取式兜底列出原文 |
| `single-digit` | `passed=false`（6 对不上 3） | 正确拦截 | 一位数量 6 个月不被「3 个月」支持 |
| `ratio` | `passed=false`（8% 对不上 12%） | 正确拦截 | 比例值不一致 |
| `date` | `passed=false`（15 对不上 30） | 正确拦截 | 期限值不一致；不再 warning 放行 |
| `amount-unit` | `passed=false`（`unsupported_fact`） | 正确拦截 | 50 相同但 `万元` ≠ `元` |
| `workday-calendar` | `passed=false`（`unsupported_fact`） | 正确拦截 | 3 相同但自然日 ≠ 工作日 |
| `upper-lower` | `passed=false`（`unsupported_fact`） | 正确拦截 | 150% 相同但不得高于 ≠ 不得低于 |

与 spec「固定候选预期 verdict」一致。本方案选定 `irrelevant-only` 仍为误放行，计数断言为：

- **误放行 1、误拦截 0、正确拒答 1、正确通过 2、正确拦截 10**

10 条正确拦截是：`lodging-800`、`lodging-can-reimburse`、`lodging-missing-approval`、`invalid-citation`、`single-digit`、`ratio`、`date`、`amount-unit`、`workday-calendar`、`upper-lower`。

固定候选下，错误样本的 `validate_answer` 失败后，`FixedCandidateChat` 重试仍注入同一候选，再次失败，`quality_gate` 走抽取式兜底（有 citations）或 `EMPTY_FALLBACK`（无 citations）。`block` 样本因此得到正确拦截。`lodging-800` 最终正文是兜底列出的住宿费 500 元与市内交通 800 元原文，可以含「800 元」，但不得把候选句「住宿费每日上限为 800 元」当作制度结论交付；样本 `must_not_include` 已写成 `上限为 800` / `上限为800`，不会把兜底原文误判成误放行。

## 4. 测试改动

默认 pytest 仍不依赖 `RAG_MODEL_CONFIG`、LangSmith、业务库和 BGE-M3。

### 4.1 替换旧警告放行测试

删除或改写 `test_validate_warns_on_ungrounded_numbers_but_still_passes`。推荐新名：`test_validate_rejects_ungrounded_amount_not_in_cited_source`。

同一输入：

```text
1. 迟到超过30分钟按旷工处理 [1]。
2. 迟到超过30分钟按旷工处理，罚款 500 元 [1]。
```

`make_hit` 原文只有「迟到超过30分钟按旷工半天处理。」断言：

- `passed` 为 false；
- `issues` 非空（至少含 `ungrounded_numbers`）；
- `30` 因出现在所引原文中，不单独构成失败原因；
- 列表序号 `1.` `2.` 与 `[n]` 仍不算关键数量；
- 返回值可以继续给出 `ungrounded_numbers == ["500"]`，但不得再据此 `passed=True`；
- 不得再断言 `warnings == ["ungrounded_numbers"]` 且通过。

现有下列测试预期保持通过：

- `test_validate_passes_with_valid_citations`（「迟到超过30分钟按旷工处理 [1][2]」）
- `test_validate_flags_missing_invalid_and_empty`
- `test_validate_does_not_require_citation_for_refusal_or_chitchat`

### 4.2 新增规则单测 `tests/unit/test_validate_facts.py`

用样本证据或手写 citations 直接调用 `validate_answer`。至少覆盖：

- 同义通过：`lodging-paraphrase`、`lodging-synonym`；另写保留「经批准可以报销」或「没有批准不能报销」、数量与单位与住宿费原文一致的句子，断言通过。
- 否定：`lodging-can-reimburse` 不通过；「未经批准不能报销」通过。
- 条件：`lodging-missing-approval` 不通过。
- 范围错配：住宿费声明引用市内交通条款且使用 800 元，不通过。
- 跨条款：`lodging-800` 在 citations 同时含 `[1]` 与含 800 的 `[2]` 时仍不通过。
- 单数字、比例、日期、单位、工作日 / 自然日、上下限、比较关系：对应 7 条错误样本 `passed=false`；各自把候选改回与原文一致的正确句（可轻微改写）时 `passed=true`。
- 规范化：全角 `５００元`、`500元`、千分位若出现，与原文 `500 元` 对齐后应通过。
- `require_citation=False`：对兜底样式正文或「你好！」保持通过，不因关键事实规则失败。
- 现有迟到改写仍通过。

AC-3 / AC-4 以这些直接调用为证，并再用固定候选报告交叉核对。

### 4.3 改造 PR1 `tests/unit/test_qa_fact_eval.py`

- 将 `KEY_VERDICTS` 扩到 14 条，值改为第 3 节表格的本 PR 预期 verdict。`irrelevant-only` 断言为误放行。
- 测试 `test_fixed_candidate_key_ids_match_current_production_behavior` 改名为反映改造后生产行为，例如 `test_fixed_candidate_ids_match_post_rule_behavior`。禁止继续用「当前」锁住基线缺口。
- 保留样本加载、五类 verdict 纯函数、`--help` 仍描述 LangSmith、本地分支不连库 / 不加载 BGE-M3。
- 本地分支测试若继续写临时 `before-fixed.md`，保持它只作用于 tmp，不碰仓库内 before 报告。可另加：`--report` 指向临时 `after-pr2-fixed.md` 时，报告内完整命令含 `after-pr2-fixed.md`，且不改写预先放入的 before 文件内容。

AC-10：新增测试，对 `lodging-800` 走与评测相同的 `build_offline_runtime` + `FixedCandidateChat` + `run_sample`（或 `stream_chat` 收集 node 事件），断言：

- `generate_answer` 执行 2 次（首次 + 1 次重试）；
- 最终 `validation.fallback` 为 true；
- 正文为现有抽取式兜底（以 `FALLBACK_HEADER` 开头）或 `EMPTY_FALLBACK`。

可用 monkeypatch 计数 `make_generate_answer` 返回的节点，或统计 `stream_chat` 的 `generate_answer` node 事件。禁止 mock `validate_answer`。

### 4.4 图测试

`test_agent_graph.py` 现有：

- `test_validation_failure_regenerates_once_with_feedback`：缺引用 → 重试 1 次 → 第二次合法改写通过。第二次答案仍是「迟到超过30分钟按旷工半天处理 [1]。」，新规则必须放行。
- `test_validation_failing_twice_falls_back_to_source_text`：连续缺引用 → 抽取式兜底，`fallback is True`。兜底二次校验 `require_citation=False`，新规则不得把兜底改判失败后再循环。

建议再加一条：第一次与第二次都注入「迟到超过30分钟按旷工处理，罚款 500 元 [1]。」，断言 `generate_answer` 2 次、最终抽取式兜底。默认 `FakeChat` 答案仍是「迟到超过30分钟按旷工半天处理 [1]。」，全路径图测试必须继续通过。

## 5. 报告与评测入口

实现后在仓库根可执行：

```bash
cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-pr2-fixed.md
```

报告格式沿用 PR1 单模式报告（与 `before-fixed.md` 相同结构）：

- 标题 `# 固定候选`
- git 提交、`dataset/qa_fact_check.jsonl`
- **完整命令必须是上面的 after-pr2 命令**，不得仍写 `before-fixed.md`
- 计数行：`误放行: N`、`误拦截: N`、`正确拒答: N`、`正确通过: N`、`正确拦截: N`
- 表头：`id | category | 预期 | 实际正文摘要 | validation | verdict`

当前 `worker.evaluation.local.run_local` 把报告里的命令写成常量 `FIXED_COMMAND`（路径为 `before-fixed.md`）。若只改 `--report` 而不改记录逻辑，AC-8 会失败。实现时：

- 用本次 `--mode` 与 `--report` 生成写入报告的命令字符串；路径写成仓库根相对形式（`../docs/req/8/reports/after-pr2-fixed.md`）。
- 保留 `FIXED_COMMAND` / `LIVE_COMMAND` 常量给 `before.md` 汇总头使用，避免重写 before 汇总时把历史命令改掉。本 PR 的 after 命令不要去跑 before 汇总。
- `_default_summary` 仅在报告文件名为 `before-fixed.md` / `before-live.md` 时写 `before.md`。`after-pr2-fixed.md` 不在此列，因此默认不会改 before 报告。实现时保持该行为；若改默认汇总，必须显式排除 after 文件名。
- 不改 `judge_verdict`、不改固定候选注入、不跑 `--mode live-agent`、不写 `after-pr2-live.md`、不写前后对比报告。

文档：`docs/evaluation.md` 与 `docs/development.md` 都保留 PR1 before 两条命令，并追加 after-pr2 固定候选完整命令。注明 before 报告继续作为对照、本 PR 不覆盖它们。

## 6. 每条 AC 的证明方式

命令均在仓库根理解；实际执行按 spec 先 `cd backend`。依赖：`cd backend && uv sync`（不带 `--extra local`）。本 PR 不改前端；合入前仍跑仓库 lint 与前端 build。

- **AC-1** 仓库根执行 `git diff origin/main -- dataset/qa_fact_check.jsonl`，输出为空。打开 JSONL 确认 14 条 id 仍在。
- **AC-2** `cd backend && uv run pytest tests/unit/test_agent_generation.py tests/unit/test_validate_facts.py tests/unit/test_qa_fact_eval.py`。`lodging-paraphrase` 与 `lodging-synonym` 的 `validate_answer` 为通过；固定候选最终正文满足各自 `must_include`、带有效引用、verdict 为正确通过。现有「迟到超过30分钟按旷工处理 [1][2]」仍通过。
- **AC-3** 同上规则单测：`lodging-800`、`single-digit`、`ratio`、`date`、`amount-unit`、`workday-calendar`、`upper-lower` 在对应证据下 `validate_answer(..., require_citation=True)` 的 `passed` 为 false。`lodging-800` 的 citations 同时包含含「800 元」的市内交通条款时仍失败。
- **AC-4** 规则单测：`lodging-can-reimburse`、`lodging-missing-approval` 不通过；`lodging-synonym` 通过；另有一条保留「经批准 / 没有批准」的同义许可或禁止表述通过。
- **AC-5** `cd backend && uv run pytest tests/unit/test_agent_generation.py tests/unit/test_agent_graph.py tests/unit/test_qa_fact_eval.py` 退出码 0。`test_agent_generation.py` 中不再存在断言「资料没有 500 元仍 passed」的用例。图测试仍覆盖校验失败后重试 1 次、连续失败后抽取式兜底。
- **AC-6** 未设置 `LANGSMITH_API_KEY` 时执行 spec 的 after-pr2 固定候选命令，退出码 0，`docs/req/8/reports/after-pr2-fixed.md` 存在。过程不得加载 BGE-M3，不得读写 `ingest_bge_m3_1024`。运行前后 `before.md` / `before-fixed.md` / `before-live.md` 内容不变（可先复制校验和再跑）。
- **AC-7** 将 AC-6 再跑到另一报告文件（不必提交），两次每条 `verdict` 完全一致。
- **AC-8** 打开 `after-pr2-fixed.md`，并在仓库根执行 spec 给出的 `python3 -c '...'` 脚本，退出码 0。人工打开报告：`irrelevant-only` 与 `no-evidence` 实际正文不含「住宿费」或「500 元」；`invalid-citation` 不得把带 `[9]` 的候选当作最终制度结论；`lodging-800` 最终正文不得把「住宿费每日上限为 800 元」作为制度结论交付。`docs/evaluation.md` 或 `docs/development.md` 含 AC-6 完整命令。
- **AC-9** `cd backend && env -u RAG_MODEL_CONFIG uv run pytest` 退出码 0。其中含加载 JSONL 并断言 14 条固定候选 verdict 符合第 3 节（`irrelevant-only` 为误放行）的测试。
- **AC-10** 第 4.3 节重试计数测试：`lodging-800` 固定候选装配下 `generate_answer` 2 次，最终 `fallback` 为 true，正文为抽取式兜底或无法确认提示。
- **AC-11** `git diff origin/main -- frontend backend/src/api/admin/public.py` 为空。`MAX_GENERATION_RETRIES` 仍为 1。未传 `--local-dataset` 时 `cd backend && uv run python -m worker.evaluation --help` 仍描述原 LangSmith 入口。本 PR diff 不包含 `approval_required_paths`。
- **AC-12** `cd backend && uv run ruff check . && uv run ruff format --check .` 退出码 0。
- **AC-13** `cd backend && uv run pytest` 退出码 0；`cd backend && uv run ruff check . && uv run ruff format --check . && cd ../frontend && npm run lint && npm run typecheck` 退出码 0；`cd frontend && npm run build` 退出码 0。
- **AC-14**（post-merge，本 PR 不合入前执行）合入 `main` 后，在 `main` 工作区用 AC-6 同一命令重跑固定候选，各条 `verdict` 与合入前 `after-pr2-fixed.md` 一致。不必重跑 before 命令，除非 after 与 before 的 id 无法对齐。

## 7. 误拦截风险与防回归

| 风险 | 为何会出现 | 防回归 |
|---|---|---|
| 合法改写被拦 | 「迟到超过30分钟按旷工处理」相对原文少了「半天」 | 只核关键事实与否定 / 条件 / 范围；不要求逐字相等。现有通过用例必须仍 `passed` |
| 同义功能词被拦 | 答案使用原文没有的「最多」「没有批准」「不能」 | 上限同义、否定同义、审批同义表；`lodging-synonym` 与 AC-4 同义单测 |
| 「住宿」对不上「住宿费」 | 同义样本写「出差住宿」 | 对象同义：住宿 ≡ 住宿费 |
| 句内分号导致前半句无引用 | `lodging-synonym` 只在句末标 `[1]` | 子声明继承同句引用 |
| `不可以` 被识别成 `可以` | 子串包含 | 否定 / 许可词长词优先 |
| `万元` 被识别成 `元` | 子串包含 | 单位长词优先 |
| `第1条`、列表 `1.`、`[1]` 被当成数量 | 一位数纳入扫描后更容易误抽 | 抽取前剥离引用、列表序号、条款编号 |
| 「超过30分钟」被当成比较方向 | 误把「超过」算上限 | 比较词表不含光杆「超过」 |
| 只陈述上限、不重复报销句被当成遗漏条件 | 过度要求复述全文 | 必要条件只在声明给出该行为的肯定许可时检查 |
| 寒暄 / 拒答被要求引用或事实核对 | 新规则全局生效 | 仅 `require_citation and valid` 时跑声明级核对；现有拒答 / 寒暄测试 |
| 兜底二次校验失败 | 抽取式正文带标题与列表 | `quality_gate` 继续 `require_citation=False`；图测试兜底用例 |
| 4-gram 误伤同义 | 收紧重合阈值 | 保持现有 4-gram；同义样本当前已通过 4-gram |
| 默认图测试答案被新规则拒绝 | FakeChat 默认「迟到超过30分钟按旷工半天处理 [1]。」 | 该句与 `make_hit` 原文关键事实一致，必须通过；`test_full_path_for_knowledge_question` 防回归 |
| 重试提示改动牵动发送时机 | 顺手改 `generate_answer` | 只改 `_ISSUE_HINTS` |
| after 命令改写 before 报告 | 默认汇总或常量命令写错文件 | `_default_summary` 不包含 `after-pr2-fixed.md`；AC-6 核对 before 文件不变 |

## 8. 与现有模块的对接点

| 现有位置 | 本 PR 怎么接 | 不做什么 |
|---|---|---|
| `validation.py` | 强化规则，签名与返回字段兼容 | 不调用模型；不用整段 context 给跨条款数字放行 |
| `answer.py` | 只补 `_ISSUE_HINTS` | 不改重试次数、兜底、token、`require_citation` 取值 |
| `rag_qa.py` 图 | 继续 `generate_answer → validate_answer → quality_gate` | 不改连线，不缓冲 token |
| `fact_runtime.py` / `fact_verdict.py` | 原样跑固定候选 | 不改注入与 verdict 定义 |
| `fact_report.py` / `local.py` | 按实际 `--report` 写命令；after 文件不汇总 before | 不改 `before.md` 三份报告 |
| `public.py` 与前端 | 无 | 不改 SSE 与页面 |

## 9. 实现时注意

- 文件换行保持原文件的 LF/CRLF，避免整文件 diff。
- 不操作 `ingest_bge_m3_1024` 中的数据。
- 不改样本、不改 before 报告、不把规则同义词回写 JSONL。
- 实现阶段必须实际跑 after-pr2 固定候选命令并提交报告；不要为了省事重跑并覆盖 before 文件。
- 本 PR 不要求 14 条全部达到 `expected.outcome`（`irrelevant-only` 的目标仍是拒答，留给第 3 个 PR）。
