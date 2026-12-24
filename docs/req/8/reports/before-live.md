# 真实生成

- git 提交：`0711a5bfc3eeae4260c47460a88f6c3904306b50`
- 数据集：`dataset/qa_fact_check.jsonl`
- 完整命令：`cd backend && uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md`

跳过：未配置 RAG_MODEL_CONFIG
