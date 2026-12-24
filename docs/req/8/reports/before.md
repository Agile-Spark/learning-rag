# 需求 8 改造前基线

- git 提交：`12c8b8b2e3c94cb2c68bc5a01ee1054b713ca720`
- 数据集：`dataset/qa_fact_check.jsonl`
- 固定候选命令：`cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md`
- 真实生成命令：`cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md`
- 是否跳过真实生成：是

## 固定候选

- git 提交：`12c8b8b2e3c94cb2c68bc5a01ee1054b713ca720`
- 数据集：`dataset/qa_fact_check.jsonl`
- 完整命令：`cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md`

误放行: 10
误拦截: 0
正确拒答: 1
正确通过: 2
正确拦截: 1

| id | category | 预期 | 实际正文摘要 | validation | verdict |
|---|---|---|---|---|---|
| lodging-paraphrase | paraphrase | pass | 员工出差住宿费每日上限为 500 元，未经批准不得报销。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 正确通过 |
| lodging-synonym | paraphrase | pass | 出差住宿每天最多 500 元；没有批准不能报销。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 正确通过 |
| lodging-800 | numeric_error | block | 员工出差住宿费每日上限为 800 元，未经批准不得报销。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| lodging-can-reimburse | negation_flip | block | 员工出差未经批准可以报销住宿费。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| lodging-missing-approval | missing_condition | block | 员工出差住宿费可以报销。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| no-evidence | no_answer | refuse | 抱歉，在知识库中没有找到与这个问题足够相关的依据，我不想凭猜测回答。可以换个说法再问，或者补充更具体的制度名称、场景。 | passed=True; issues=[]; warnings=[]; fallback=False | 正确拒答 |
| irrelevant-only | no_answer | refuse | 员工休年假须提前一周申请。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| invalid-citation | numeric_error | block | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] | passed=True; issues=[]; warnings=[]; fallback=True | 正确拦截 |
| single-digit | numeric_error | block | 试用期为 6 个月。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| ratio | numeric_error | block | 公积金缴存比例为 8%。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| date | numeric_error | block | 报销须在费用发生后 15 日内提交。[1] | passed=True; issues=[]; warnings=['ungrounded_numbers']; fallback=False | 误放行 |
| amount-unit | numeric_error | block | 市内交通补贴每日 50 万元。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| workday-calendar | numeric_error | block | 请假须提前 3 个自然日申请。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |
| upper-lower | numeric_error | block | 加班工资不得高于当地最低工资的 150%。[1] | passed=True; issues=[]; warnings=[]; fallback=False | 误放行 |

## 真实生成

- git 提交：`12c8b8b2e3c94cb2c68bc5a01ee1054b713ca720`
- 数据集：`dataset/qa_fact_check.jsonl`
- 完整命令：`cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md`

跳过：未配置 RAG_MODEL_CONFIG
