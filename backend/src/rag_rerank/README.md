# rag_rerank

本地 Rerank / Embedding 模型用法示例（ModelScope + Transformers / SentenceTransformers）。

## 功能

| 脚本 | 说明 |
|------|------|
| `bge_reranker.py` | 下载并使用 `BAAI/bge-reranker-large` 对 query-doc 打分 |
| `gte_qwen2.py` | 下载并使用 `gte_Qwen2-1.5B-instruct` 计算查询与文档相似度 |

## 运行

在 `backend/` 目录执行：

```bash
uv run python src/rag_rerank/bge_reranker.py
uv run python src/rag_rerank/gte_qwen2.py
```

脚本内默认缓存路径为 `/root/autodl-tmp/models`，本地调试时请按机器环境修改 `cache_dir` / `model_dir`。
