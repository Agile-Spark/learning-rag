# 真实生成

- git 提交：`9938eb97abbdb30f642ed4643340ac6b8d578c2f`
- 数据集：`dataset/qa_fact_check.jsonl`
- 完整命令：`cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md`

跳过：未配置 RAG_MODEL_CONFIG
