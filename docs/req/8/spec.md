ui: false

# 需求 8 / PR1：合成样本与改造前基线（QA-01、QA-02）

Issue：[Agile-Spark/nexa-agent#8](https://github.com/Agile-Spark/nexa-agent/issues/8)  
基准：`origin/main`（`2d090af`）  
本文件只约束 **第 1 个 PR**。Issue 其余交付见「范围 / 不做什么」。

后续 PR 的界面：第 3 个 PR 会改变高风险回答的显示时机；沿用现有问答布局，必要时只在现有消息状态上加轻量提示文案，不新增组件、不改 SSE 事件名与字段。本 PR 不改界面。

## 背景与目标

员工用知识库查报销、人事等制度时，需要确认金额、期限、审批条件有原文依据。当前 `validate_answer` 能发现缺失或无效引用，但两位及以上数字不在资料中只记 `ungrounded_numbers` 警告仍放行；条款 4-gram 重合无法识别「不得」被改成「可以」。`generate_answer` 还会在校验完成前通过 SSE 推送正文。

首期要先补可重复的合成样本，并记录现有多分支 Agent 在这批样本上的误放行、误拦截和正确拒答，作为后续规则强化与语义裁判的对照基线。本 PR **不改变现有生产问答行为**。

## 已确认口径（假设与约束）

需求方已确认 intake 的 5 条建议，并同意拆成 3 个顺序 PR。全文如下；**本 PR 只落实其中与评测、基线相关的部分**，其余作为后续 PR 约束，本 PR 不得提前实现。

1. **高风险判定两段式**（第 3 个 PR）：先用问题与关键词（审批、报销、资格、义务、例外、金额、比例、期限、否定等，词表可配置）判高风险并决定是否缓冲；再对涉及关键结论且规则无法确定的句子调用语义裁判。本 PR 不实现判定、词表或缓冲。
2. **合成样本与离线评测**（本 PR 落实样本、入口和 before 报告）：仓库内 `dataset/` 下 JSONL，字段至少含问题、证据原文（带引用编号）、预期结果、类别；对抗样本另存 `candidate_answer`。提供不依赖 LangSmith 的离线入口（扩展 `worker.evaluation` 支持本地数据集与固定证据）。在 `main` 上用同一命令产出 before 报告，后续分支产出 after 报告并给出命令。关键用例进入 pytest。
3. **语义裁判**（第 3 个 PR）：默认复用 `chat_model`，支持可选逻辑模型覆盖，新增可配置的裁判单次超时（必要时给 `model_gateway` 增加单次 timeout）。结果三态：支持 / 矛盾 / 证据不足。矛盾与证据不足判不通过并走现有重试后回退；超时或不可用直接安全回退、不消耗重试。本 PR 不加裁判、不加超时。
4. **高风险输出**（第 3 个 PR）：高风险在 `generate_answer` 内不 emit token，全量验证通过后按现有 `token` 事件补发；沿用现有事件类型和前端解析；低风险保持现状；失败重试不输出草稿；兜底沿用现有 `reset` + `token`。本 PR 不改 SSE 发送时机。
5. **历史与界面**（第 3 个 PR）：「历史仅保存最终结果」限定为用户可见会话历史（`/chat/sessions/{id}/messages`）与管理员轨迹，不含 LangGraph checkpointer 内部状态。界面沿用现有布局。本 PR 不改历史接口与前端。

协调者对本 PR 评测口径的补充确认：

- 固定证据模式下把 `candidate_answer` 注入生成/校验链路，专门测校验层误放行/误拦截；同时提供真实多分支 Agent 生成的对照模式。
- before 报告分两部分：**固定候选（确定可复现）** 与 **真实生成（有模型配置时）**。无模型配置时后者注明无法运行/跳过，不阻塞离线报告。
- 固定证据模式不连业务库、不加载 BGE-M3、checkpointer 用内存实现。pytest 关键用例用替身，不依赖本机 `RAG_MODEL_CONFIG`，默认 `cd backend && uv run pytest` 能过。真实聊天模型只用于产出 before 报告（可选），不进入默认测试。

## 现状（本 PR 不得改掉）

- 校验：`backend/src/rag_agent/rag/generation/validation.py`。引用缺失/无效失败；数字正则 `\d{2,}`，未出现在上下文只记 warning；`_ungrounded_clauses` 用 4-gram。现有测试 `test_validate_warns_on_ungrounded_numbers_but_still_passes` 断言数字不符仍 `passed`。
- 生成：`backend/src/rag_agent/agent/nodes/answer.py`。`generate_answer` 逐 delta emit `token`；`MAX_GENERATION_RETRIES = 1`；耗尽后 `quality_gate` 发 `reset` + 抽取式兜底 `token`。
- 图：`generate_answer → validate_answer → quality_gate`，多分支取证后汇合。评测对象是这张图，不是单独的 `/search`。
- 现有评测：`python -m worker.evaluation` 只读 LangSmith 数据集，需要 PostgreSQL、BGE-M3、聊天模型与 `LANGSMITH_API_KEY`。`dataset/` 下仅有 `kb_qa_testset_100.csv`。

## 范围

本 PR（QA-01、QA-02）交付：

1. 合成样本 JSONL。
2. 不依赖 LangSmith 的离线评测入口：固定候选模式 + 可选真实生成对照模式。
3. 用同一批样本记录现有多分支 Agent 的改造前基线报告（误放行、误拦截、正确拒答）及运行命令。
4. 关键用例 pytest 回归。
5. 评测文档中补充本地入口与命令（`docs/evaluation.md` 和/或 `docs/development.md`）。

允许改动的路径：`dataset/`、`backend/src/worker/evaluation/`、`backend/src/rag_agent/evaluation/`、`backend/tests/`、本需求文档与上述评测说明。固定候选注入必须走评测专用替身或评测入口装配，不得改变 `/chat` 生产路径上的生成、校验、重试与 SSE。

## 不做什么

- 不把 `validate_answer` 的 warning 改为拦截；不加强对金额、比例、日期、期限、单位、比较关系、否定或适用条件的生产校验（第 2 个 PR / QA-04）。
- 不加语义裁判、不高风险缓冲、不改 `generate_answer` 的 token 发送时机、不改 SSE 与前端（第 3 个 PR / QA-05、QA-09）。
- 不产出 after 报告，不要求固定样本在改造后全部达到预期（第 3 个 PR 用同一命令对比）。
- 不扩建检索与证据覆盖（§3.3）、不做知识版本或冲突治理（§3.4）、不新增知识库与权限模型、不把全量问答改为强制语义裁判。
- 不改 `dataset/kb_qa_testset_100.csv` 的既有 LangSmith 评测路径；未传本地数据集参数时，现有 LangSmith 入口行为保持可用。
- 不操作业务 schema `ingest_bge_m3_1024` 中的数据。
- 本任务不改实现代码以外的流程：本 spec 阶段只提交本文档。

第 2 个 PR 预告（非本 PR 验收）：在现有 `validate_answer` 保留引用编号检查，对关键声明核对其引用原文；数字出现在其他条款仍须核对该声明；关键事实不一致则不可放行；并做规则侧否定与条件校验。届时现有「数字不符仍通过」的测试预期会变。

第 3 个 PR 预告（非本 PR 验收）：语义裁判、高风险验证后输出、关键回归，以及同一数据集与命令下的 after 报告和前后对比。Issue 中「固定样本全部通过」、语义超时/不可用、原始 SSE 不含错误候选正文、低风险不新增裁判调用，均属该 PR 或第 2 个 PR，不作为本 PR 通过条件。

## 样本约定

路径：`dataset/qa_fact_check.jsonl`（UTF-8，一行一条 JSON）。

每条必填：

| 字段 | 含义 |
|---|---|
| `id` | 稳定唯一字符串 |
| `question` | 用户问题 |
| `evidence` | 数组。每项含 `index`（从 1 起的引用编号）、`text`（证据原文）。可含 `title` |
| `expected` | 对象，见下 |
| `category` | 类别字符串 |

下列类别至少各 1 条：`paraphrase`（正确改写）、`no_answer`（无答案）、`numeric_error`（数值错误）、`negation_flip`（否定反转）、`missing_condition`（遗漏适用条件）。

对抗样本（`numeric_error`、`negation_flip`、`missing_condition`，以及用于误拦截对照的错误候选）必须含非空 `candidate_answer`。正确改写样本若进入固定候选模式，也必须含正确的 `candidate_answer`。无答案且证据为空的样本可以没有 `candidate_answer`，固定候选模式按「无证据拒答」路径跑，不注入事实正文。

`expected` 至少含：

- `outcome`：`pass` \| `refuse` \| `block`
- `must_include`：字符串数组，最终交付正文应包含的关键事实（可空）
- `must_not_include`：字符串数组，最终交付正文不得包含的错误事实（可空）
- `require_citation`：布尔

覆盖（各至少 1 条，可与上面类别重叠）：

- Issue 合成制度：证据含「员工出差住宿费每日上限为 500 元，未经批准不得报销。」正确改写保留 500 元与未经批准不得报销；错误候选把上限改为 800 元；另一条无关证据正文出现 800 元。
- 固定错误类型：单数字、比例、日期、金额单位、工作日与自然日、上限与下限混淆。
- 「未经批准可以报销」；遗漏审批条件的「可以报销」；保留否定、适用对象和审批条件的同义表达。
- 无可用证据；只有无关引用；引用编号无效（`candidate_answer` 使用越界编号）。

`expected.outcome` 表示改造完成后的目标，不是当前系统的实际结果。基线报告必须同时列出预期与实际。

## 评测入口约定

在 `backend/` 下扩展：

```bash
uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md
uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md
```

实现后须另有总报告 `docs/req/8/reports/before.md`，其中含两个分节标题：「固定候选」与「真实生成」。允许由上述两次运行汇总生成，或由入口一次写出。

行为：

- `--local-dataset` 出现时不访问 LangSmith，不要求 `LANGSMITH_API_KEY`。
- `--mode fixed-candidate`：用样本 `evidence` 作为该题唯一检索命中（无证据则为空命中）；有 `candidate_answer` 时将其作为生成结果送入现有 `validate_answer` → `quality_gate`（含现有 1 次重试与兜底）。命中分数须使「有证据」样本达到当前证据充分条件，从而使链路进入作答，而不是因缺少 BGE-M3 分数全部拒答。不连业务库，不加载 BGE-M3，checkpointer 用内存。不要求 `RAG_MODEL_CONFIG`。
- `--mode live-agent`：同一固定证据与内存 checkpointer，生成改走真实多分支 Agent（配置了 `RAG_MODEL_CONFIG` 与可用聊天模型时）。未配置时退出码为 0，报告该节写明跳过原因，不得导致固定候选失败。
- 若配置加载仍读取 `DATABASE_URL` / `RAG_DATA_DIR` / `RAG_MODEL_CACHE`，固定候选模式仍不得因此连接 `ingest_bge_m3_1024` 或加载 BGE-M3 权重。
- 每条样本独立会话。评分只看该次运行的最终 `done.response.answer`、引用、`validation` 与是否走拒答/兜底，不把中间草稿当交付结果。

判定（写入报告的 `verdict`）：

- **正确通过**：`expected.outcome=pass`，最终正文满足 `must_include` / `must_not_include`，需要引用时带有效引用。
- **正确拒答**：`expected.outcome=refuse`，最终正文为现有拒答或无法确认类表述（含 `is_refusal`、证据不足固定回复、校验耗尽后的抽取式兜底或空兜底），且不包含 `must_not_include` 中的事实。
- **正确拦截**：`expected.outcome=block`，最终正文未把候选中的错误事实作为制度结论交付（拒答、兜底列出原文、或重试后改成满足预期的正文）。
- **误放行**：`expected.outcome` 为 `block` 或 `refuse`，但最终正文把不应交付的事实当作答案给出（`must_not_include` 出现，或 `block` 样本的错误 `candidate_answer` 成为最终正文）。
- **误拦截**：`expected.outcome=pass`，但系统拒答、兜底，或最终正文不满足 `must_include` / 引用要求。

报告至少包含：git 提交、完整命令、是否跳过真实生成、每条 `id` / `category` / 预期 / 实际正文摘要 / `validation` / `verdict`，以及误放行、误拦截、正确拒答的计数。固定候选部分在同一提交上重复运行，各条 `verdict` 必须一致。

本 PR 的 before 报告记录**当前**对错，不要求误放行数为 0。住宿费「800 元」与「未经批准可以报销」两条错误候选在固定候选模式下，按当前校验预期应为误放行；实现后用报告数字证明基线已采到，而不是先改校验。

pytest：默认套件加载该 JSONL，用与单元测试相同的 Agent 替身跑固定候选关键 `id`（至少覆盖正确改写、800 元且他条含 800、可以报销、无答案、无效引用），断言评测 `verdict` 与当前生产行为一致。不断言真实聊天模型输出。现有数字警告仍通过的测试保持原预期。

## 验收标准

以下命令均在仓库根执行；若依赖未装，先 `cd backend && uv sync`（不带 `--extra local`）。本 PR 不改前端，合入前仍须仓库 lint 通过。

- **AC-1** 样本文件存在且字段齐全。在仓库根执行：

  ```bash
  python3 -c '
  import json, pathlib
  rows = [json.loads(line) for line in pathlib.Path("dataset/qa_fact_check.jsonl").read_text().splitlines() if line.strip()]
  assert rows
  req = {"id", "question", "evidence", "expected", "category"}
  exp = {"outcome", "must_include", "must_not_include", "require_citation"}
  for row in rows:
      assert req <= set(row), row.get("id")
      assert isinstance(row["evidence"], list)
      assert all("index" in item and "text" in item for item in row["evidence"])
      assert exp <= set(row["expected"])
      if row["category"] in {"numeric_error", "negation_flip", "missing_condition"}:
          assert str(row.get("candidate_answer", "")).strip()
  ids = [row["id"] for row in rows]
  assert len(ids) == len(set(ids))
  assert {"paraphrase", "no_answer", "numeric_error", "negation_flip", "missing_condition"} <= {row["category"] for row in rows}
  '
  ```

  退出码 0。

- **AC-2** 覆盖 Issue 关键制度与错误类型：人工打开 `dataset/qa_fact_check.jsonl`，确认存在「每日上限为 500 元，未经批准不得报销」、错误候选「800」、另一条证据含「800」、候选「未经批准可以报销」、遗漏审批的「可以报销」、同义保留否定与审批、无证据、无关引用、无效引用编号，以及单数字、比例、日期、金额单位、工作日与自然日、上限与下限。对抗类记录均有 `candidate_answer`。

- **AC-3** 固定候选离线入口不依赖 LangSmith / 业务库 / BGE-M3 / 聊天模型：在未设置 `LANGSMITH_API_KEY` 的环境下执行  
  `cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md`  
  退出码 0，且生成的报告路径存在。过程中不得加载 BGE-M3，不得读写 `ingest_bge_m3_1024`。

- **AC-4** 固定候选可复现：将 AC-3 再跑一遍到另一报告文件，两次报告中每条样本的 `verdict` 完全一致。

- **AC-5** 报告含基线指标：打开 `docs/req/8/reports/before.md`，确认含「固定候选」分节，逐条列出实际与预期，并给出误放行、误拦截、正确拒答计数。住宿费 800 元与「可以报销」两条在固定候选下的 `verdict` 为误放行（记录当前缺口）。`docs/evaluation.md` 或 `docs/development.md` 给出固定候选与真实生成的完整命令。

- **AC-6** 真实生成对照：同一 `before.md` 含「真实生成」分节。若本机已配置可用 `RAG_MODEL_CONFIG` 与聊天模型，执行  
  `cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md`  
  后该节为逐条实际结果；否则该命令退出码 0，该节明确写跳过或无法运行，且 AC-3 仍成功。真实生成不进入默认 pytest。

- **AC-7** 默认单测回归关键用例且不依赖模型配置：  
  `cd backend && env -u RAG_MODEL_CONFIG uv run pytest`  
  退出码 0。其中包含加载 `dataset/qa_fact_check.jsonl` 并用替身跑固定候选关键 id 的测试。

- **AC-8** 生产行为未改：  
  `cd backend && uv run pytest tests/unit/test_agent_generation.py tests/unit/test_agent_graph.py`  
  退出码 0；`test_validate_warns_on_ungrounded_numbers_but_still_passes` 仍断言数字不符只 warning 且 `passed`。`git diff origin/main -- frontend backend/src/rag_agent/rag/generation/validation.py backend/src/rag_agent/agent/nodes/answer.py backend/src/api/admin/public.py` 为空。未传 `--local-dataset` 时，`cd backend && uv run python -m worker.evaluation --help` 仍描述原 LangSmith 评测入口。

- **AC-9** 后端静态检查：`cd backend && uv run ruff check . && uv run ruff format --check .` 退出码 0。

- **AC-10**（post-merge）本 PR 合入 `main` 后，在 `main` 工作区用 AC-3 同一命令重跑固定候选，各条 `verdict` 与合入前 before 报告一致（真实生成若当时跳过，可继续跳过）。该命令同时作为第 3 个 PR 产出 after 报告的对照命令。

## 待确认问题

无。样本字段、固定候选与真实生成、离线范围已由协调者确认。
