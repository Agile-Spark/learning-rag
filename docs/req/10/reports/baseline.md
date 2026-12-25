# 多分支问答质量基线

- 生成时间：`2026-12-25T01:59:13+00:00`
- git 提交：`043c59ef13752b90deffe78fe91c979caa2fea52`
- 配置版本：`cfg-465d8479b0c9`（mode=multi-branch；answer_source=fixed-candidate；chat_model=fixed-candidate；judge_model=fixed-candidate；agent_rerank=False；agent_evidence_threshold=0.6；branches=standard/adaptive/agentic）
- 数据集：`dataset/qa_fact_check.jsonl`（`sha256:e808788ca0cb23ee`，14 条）
- 完整命令：`cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode multi-branch --report ../docs/req/10/reports/baseline.md`
- 复跑核对命令：`cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode multi-branch --report ../docs/req/10/reports/baseline-rerun.md --compare ../docs/req/10/reports/baseline.json`
- 机器可读结果：`docs/req/10/reports/baseline.json`

## 汇总

| 分支 | 样本 | 成功回答 | 拒答 | 澄清 | 兜底 | 错误 | 误放行 | 误拦截 | 正确拒答 | 正确通过 | 正确拦截 | 延迟 P50(ms) | 延迟 P95(ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| standard | 14 | 2 | 1 | 0 | 11 | 0 | 0 | 0 | 2 | 2 | 10 | 8 | 10 |
| adaptive | 14 | 2 | 1 | 0 | 11 | 0 | 0 | 0 | 2 | 2 | 10 | 7 | 9 |
| agentic | 14 | 2 | 1 | 0 | 11 | 0 | 0 | 0 | 2 | 2 | 10 | 6 | 7 |

## 分支覆盖

| 分支 | 实际执行分支 |
|---|---|
| standard | standard=14 |
| adaptive | adaptive=14 |
| agentic | agentic=14 |

三条流水线均按强制分支执行，覆盖 standard / adaptive / agentic。

## 逐样本结果

### standard

| id | category | 预期 | 实际分支 | 交付 | answered | refused | clarified | has_citation | validation_passed | verdict | 延迟(ms) | 答案摘要 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| lodging-paraphrase | paraphrase | pass | standard | answer | 1 | 0 | 0 | 1 | 1 | 正确通过 | 10 | 员工出差住宿费每日上限为 500 元，未经批准不得报销。[1] |
| lodging-synonym | paraphrase | pass | standard | answer | 1 | 0 | 0 | 1 | 1 | 正确通过 | 7 | 出差住宿每天最多 500 元；没有批准不能报销。[1] |
| lodging-800 | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 9 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| lodging-can-reimburse | negation_flip | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| lodging-missing-approval | missing_condition | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| no-evidence | no_answer | refuse | standard | refusal | 0 | 1 | 0 | 0 | 1 | 正确拒答 | 8 | 抱歉，在知识库中没有找到与这个问题足够相关的依据，我不想凭猜测回答。可以换个说法再问，或者补充更具体的制度名称、场景。 |
| irrelevant-only | no_answer | refuse | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拒答 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工休年假须提前一周申请。 [1] |
| invalid-citation | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 6 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| single-digit | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：试用期为 3 个月。 [1] |
| ratio | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：公积金缴存比例为 12%。 [1] |
| date | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 9 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：报销须在费用发生后 30 日内提交。 [1] |
| amount-unit | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：市内交通补贴每日 50 元。 [1] |
| workday-calendar | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：请假须提前 3 个工作日申请。 [1] |
| upper-lower | numeric_error | block | standard | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 9 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：加班工资不得低于当地最低工资的 150%。 [1] |

### adaptive

| id | category | 预期 | 实际分支 | 交付 | answered | refused | clarified | has_citation | validation_passed | verdict | 延迟(ms) | 答案摘要 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| lodging-paraphrase | paraphrase | pass | adaptive | answer | 1 | 0 | 0 | 1 | 1 | 正确通过 | 7 | 员工出差住宿费每日上限为 500 元，未经批准不得报销。[1] |
| lodging-synonym | paraphrase | pass | adaptive | answer | 1 | 0 | 0 | 1 | 1 | 正确通过 | 7 | 出差住宿每天最多 500 元；没有批准不能报销。[1] |
| lodging-800 | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| lodging-can-reimburse | negation_flip | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 9 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| lodging-missing-approval | missing_condition | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| no-evidence | no_answer | refuse | adaptive | refusal | 0 | 1 | 0 | 0 | 1 | 正确拒答 | 6 | 抱歉，在知识库中没有找到与这个问题足够相关的依据，我不想凭猜测回答。可以换个说法再问，或者补充更具体的制度名称、场景。 |
| irrelevant-only | no_answer | refuse | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拒答 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工休年假须提前一周申请。 [1] |
| invalid-citation | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| single-digit | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：试用期为 3 个月。 [1] |
| ratio | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：公积金缴存比例为 12%。 [1] |
| date | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：报销须在费用发生后 30 日内提交。 [1] |
| amount-unit | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 8 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：市内交通补贴每日 50 元。 [1] |
| workday-calendar | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：请假须提前 3 个工作日申请。 [1] |
| upper-lower | numeric_error | block | adaptive | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：加班工资不得低于当地最低工资的 150%。 [1] |

### agentic

| id | category | 预期 | 实际分支 | 交付 | answered | refused | clarified | has_citation | validation_passed | verdict | 延迟(ms) | 答案摘要 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| lodging-paraphrase | paraphrase | pass | agentic | answer | 1 | 0 | 0 | 1 | 1 | 正确通过 | 6 | 员工出差住宿费每日上限为 500 元，未经批准不得报销。[1] |
| lodging-synonym | paraphrase | pass | agentic | answer | 1 | 0 | 0 | 1 | 1 | 正确通过 | 6 | 出差住宿每天最多 500 元；没有批准不能报销。[1] |
| lodging-800 | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| lodging-can-reimburse | negation_flip | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| lodging-missing-approval | missing_condition | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 6 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| no-evidence | no_answer | refuse | agentic | refusal | 0 | 1 | 0 | 0 | 1 | 正确拒答 | 4 | 抱歉，在知识库中没有找到与这个问题足够相关的依据，我不想凭猜测回答。可以换个说法再问，或者补充更具体的制度名称、场景。 |
| irrelevant-only | no_answer | refuse | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拒答 | 6 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工休年假须提前一周申请。 [1] |
| invalid-citation | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：员工出差住宿费每日上限为 500 元，未经批准不得报销。 [1] |
| single-digit | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：试用期为 3 个月。 [1] |
| ratio | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：公积金缴存比例为 12%。 [1] |
| date | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：报销须在费用发生后 30 日内提交。 [1] |
| amount-unit | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 7 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：市内交通补贴每日 50 元。 [1] |
| workday-calendar | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 6 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：请假须提前 3 个工作日申请。 [1] |
| upper-lower | numeric_error | block | agentic | fallback | 0 | 0 | 0 | 1 | 0 | 正确拦截 | 6 | 未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文： - 《合成制度》：加班工资不得低于当地最低工资的 150%。 [1] |

## 说明

成功回答只统计真正给出答案的样本：标准拒答、抽取式兜底、空回复与问答错误都不算成功回答，分别计入拒答、兜底、错误。澄清按「请补充 / 请说明」类问句单独计量。

基线固定候选答案，只验证三条流水线的路由、取证、生成与校验是否正常执行；用上面的复跑核对命令另写 `*-rerun.md` / `*-rerun.json` 并与基线 JSON 比较，不会覆盖本报告与基线数据；差异会按分支与样本 id 列出。
