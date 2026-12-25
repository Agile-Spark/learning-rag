# 固定候选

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
