# rag_recall

基于 LangChain + FAISS + DashScope 的 PDF 问答与召回增强示例。

## 功能

| 目录 | 脚本 | 说明 |
|------|------|------|
| `basic/` | `chatpdf_faiss.py` | PDF 切分、向量入库、基础相似度检索问答 |
| `multi_query/` | `demo.py` | MultiQueryRetriever 独立演示 |
| `multi_query/` | `chatpdf.py` | ChatPDF + 多查询扩展召回 |
| `hybrid/` | `search.py` | BM25 + 向量混合检索 |
| `hybrid/` | `search_rerank.py` | 混合检索后再用 BGE Reranker 重排 |

## 数据目录

- `data/vector_db/`：基础向量库
- `data/vector_db_hybrid/`：混合检索向量库及 chunks
- `models/`：本地 rerank 模型缓存
- 项目根下的示例 PDF 供入库使用

## 运行

```bash
uv run python src/rag_recall/basic/chatpdf_faiss.py
uv run python src/rag_recall/multi_query/demo.py
uv run python src/rag_recall/multi_query/chatpdf.py
uv run python src/rag_recall/hybrid/search.py
uv run python src/rag_recall/hybrid/search_rerank.py
```

需要环境变量 `DASHSCOPE_API_KEY`。
