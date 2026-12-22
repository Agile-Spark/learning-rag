# rag_recall

基于 FAISS 的 PDF 问答与召回增强示例。

各子模块统一结构：`main.py` 示例入口 + 核心类；聊天模型通过 `libs.provider.create_provider`，提示词通过 `libs.format.render_template`（见 `common/prompts/`）。嵌入默认 `embedding_backend="local"`（sentence-transformers），也可改为 `provider` 走远程 embedding。

## 功能

| 目录 | 核心类 / 入口 | 说明 |
|------|----------------|------|
| `basic/` | `BasicChatPDF` / `main.py` | PDF 切分入库 + 基础相似度检索问答 |
| `multi_query/` | `MultiQueryChatPDF` / `main.py` | 多查询变体扩展召回 |
| `hybrid/` | `HybridChatPDF` / `main.py` | BM25 + 向量混合检索 |
| `hybrid/` | `HybridRerankChatPDF` / `main_rerank.py` | 混合检索后再用 BGE Reranker 精排 |

## 数据目录

- `assets/客户经理考核办法.pdf`：示例 PDF
- `data/vector_db/`：基础 / 多查询向量库
- `data/vector_db_hybrid/`：混合检索向量库及 chunks
- `models/`：本地 rerank 模型缓存
- `common/`：路径、Embeddings 适配、PDF 向量库工具与共享提示词

## 运行

在 `backend/` 目录执行（配置 `.env` 中的 `DEEPSEEK_API_KEY` / `DASHSCOPE_API_KEY` 等）：

```bash
uv run python src/rag_recall/basic/main.py
uv run python src/rag_recall/multi_query/main.py
uv run python src/rag_recall/hybrid/main.py
uv run python src/rag_recall/hybrid/main_rerank.py
```
