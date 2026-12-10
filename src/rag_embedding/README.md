# rag_embedding

知识库构建与运维相关示例：问题生成、对话沉淀、健康度检查、版本对比。

## 功能

| 目录 | 脚本 | 说明 |
|------|------|------|
| `question_gen/` | `bm25_optimize.py` | 用 LLM 生成问题，并结合 BM25 优化检索 |
| `conversation/` | `extract.py` | 从对话中提取知识点并沉淀 |
| `health/` | `check.py` | 检查知识库覆盖缺口与健康度 |
| `versioning/` | `compare.py` | 知识库多版本管理与检索效果对比 |

## 运行

在仓库根目录执行（需配置 `DASHSCOPE_API_KEY`）：

```bash
uv run python src/rag_embedding/question_gen/bm25_optimize.py
uv run python src/rag_embedding/conversation/extract.py
uv run python src/rag_embedding/health/check.py
uv run python src/rag_embedding/versioning/compare.py
```
