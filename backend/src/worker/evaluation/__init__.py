"""评测 worker：取 LangSmith 数据集、跑问答 Agent、上报 experiment。

规则检查、裁判与 RAGAS 指标在 rag_agent.evaluation。用法见 python -m worker.evaluation --help。
也可用 --local-dataset 对仓库内 JSONL 做离线事实核验。
"""
