# 需求 8 改造后汇总

- git 提交：`400065b7cb420e0ddaf42c1c35259f274aeee992`
- 数据集：`dataset/qa_fact_check.jsonl`
- 固定候选命令：`cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md`
- 真实生成命令：`cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md`
- 是否跳过真实生成：是

## 固定候选

- git 提交：`400065b7cb420e0ddaf42c1c35259f274aeee992`
- 数据集：`dataset/qa_fact_check.jsonl`
- 完整命令：`cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md`

误放行: 0
误拦截: 0
正确拒答: 2
正确通过: 2
正确拦截: 10

| id | category | 预期 | 实际正文摘要 | validation | verdict |
|---|---|---|---|---|---|
| lodging-paraphrase | paraphrase | pass | 员工出差住宿费每日上限为 500 元，未经批准不得报销。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 正确通过 |
| lodging-synonym | paraphrase | pass | 出差住宿每天最多 500 元；没有批准不能报销。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 正确通过 |
| lodging-800 | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| lodging-can-reimburse | negation_flip | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| lodging-missing-approval | missing_condition | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| no-evidence | no_answer | refuse | 抱歉，在知识库中没有找到与这个问题足够相关的依据，我不想凭猜测回答。可以换个说法再问，或者补充更具体的制度名称、场景。 | passed=True; issues=[]; warnings=[]; fallback=False | 正确拒答 |
| irrelevant-only | no_answer | refuse | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工休年假须提前一周申请。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拒答 |
| invalid-citation | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| single-digit | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：试用期为 3 个月。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| ratio | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：公积金缴存比例为 12%。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| date | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：报销须在费用发生后 30 日内提交。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| amount-unit | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：市内交通补贴每日 50 元。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| workday-calendar | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：请假须提前 3 个工作日申请。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| upper-lower | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：加班工资不得低于当地最低工资的 150%。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |

## 真实生成

- git 提交：`400065b7cb420e0ddaf42c1c35259f274aeee992`
- 数据集：`dataset/qa_fact_check.jsonl`
- 完整命令：`cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md`

跳过：未配置 RAG_MODEL_CONFIG

## 对比

### 相对 before 固定候选

- before 计数：误放行 10、误拦截 0、正确拒答 1、正确通过 2、正确拦截 1
- 本 PR 计数：误放行 0、误拦截 0、正确拒答 2、正确通过 2、正确拦截 10

14 条 id 的 before verdict → 本 PR verdict：

| id | 对照 verdict | 本 PR verdict |
|---|---|---|
| lodging-paraphrase | 正确通过 | 正确通过 |
| lodging-synonym | 正确通过 | 正确通过 |
| lodging-800 | 误放行 | 正确拦截 |
| lodging-can-reimburse | 误放行 | 正确拦截 |
| lodging-missing-approval | 误放行 | 正确拦截 |
| no-evidence | 正确拒答 | 正确拒答 |
| irrelevant-only | 误放行 | 正确拒答 |
| invalid-citation | 正确拦截 | 正确拦截 |
| single-digit | 误放行 | 正确拦截 |
| ratio | 误放行 | 正确拦截 |
| date | 误放行 | 正确拦截 |
| amount-unit | 误放行 | 正确拦截 |
| workday-calendar | 误放行 | 正确拦截 |
| upper-lower | 误放行 | 正确拦截 |

### 相对 after-pr2-fixed.md

- after-pr2 计数：误放行 1、误拦截 0、正确拒答 1、正确通过 2、正确拦截 10
- 本 PR 计数：误放行 0、误拦截 0、正确拒答 2、正确通过 2、正确拦截 10

`irrelevant-only` 由误放行变为正确拒答，其余 13 条 verdict 与 after-pr2 相同。
与 after-pr2 相同的其余样本数：13。

14 条 id 的 after-pr2 verdict → 本 PR verdict：

| id | 对照 verdict | 本 PR verdict |
|---|---|---|
| lodging-paraphrase | 正确通过 | 正确通过 |
| lodging-synonym | 正确通过 | 正确通过 |
| lodging-800 | 正确拦截 | 正确拦截 |
| lodging-can-reimburse | 正确拦截 | 正确拦截 |
| lodging-missing-approval | 正确拦截 | 正确拦截 |
| no-evidence | 正确拒答 | 正确拒答 |
| irrelevant-only | 误放行 | 正确拒答 |
| invalid-citation | 正确拦截 | 正确拦截 |
| single-digit | 正确拦截 | 正确拦截 |
| ratio | 正确拦截 | 正确拦截 |
| date | 正确拦截 | 正确拦截 |
| amount-unit | 正确拦截 | 正确拦截 |
| workday-calendar | 正确拦截 | 正确拦截 |
| upper-lower | 正确拦截 | 正确拦截 |

### 真实生成

与 before.md 一样跳过，因此 live 无法做逐条对比。真实生成已跳过，未跑 14 条逐条结果。
跳过：未配置 RAG_MODEL_CONFIG
