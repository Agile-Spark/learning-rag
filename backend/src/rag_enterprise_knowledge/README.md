# rag_enterprise_knowledge

企业年报 RAG 流水线：PDF 解析、分块入库、混合检索、LLM 重排与问答；含 CLI、Streamlit 界面和 API 小示例。

## 功能概览

| 路径 | 说明 |
|------|------|
| `cli.py` | 流水线命令行：下载模型、解析 PDF、序列化表格、处理报告/问题 |
| `app/streamlit_ui.py` | Streamlit 问答界面 |
| `demos/sentiment_qwen.py` | DashScope 情感分析小示例 |
| `demos/dashscope_embedding.py` | DashScope Embedding 单条/批量示例 |
| `core/` | 核心库：解析、入库、检索、重排、问答、Prompt |
| `data/stock_data/` | 示例财报数据与问题集 |
| `docs/` | 模块说明、运行备注与 UI 参考图 |

更细的模块说明见 [docs/core_modules_overview.md](docs/core_modules_overview.md)。

## 环境

后端统一使用 uv，在 `backend/` 目录执行：

```bash
uv sync
# 将 env 复制为 .env 并填入 API Key（OpenAI / Gemini / DashScope 等）
```

## 常用命令

在含数据目录下执行 CLI（或自行传入数据路径逻辑）：

```bash
# 从 backend/ 进入子项目目录后运行
cd src/rag_enterprise_knowledge
uv run python cli.py --help
uv run python cli.py download-models
uv run streamlit run app/streamlit_ui.py
uv run python demos/sentiment_qwen.py
uv run python demos/dashscope_embedding.py
```

## 流水线阶段（core）

1. PDF 解析 → `pdf_parsing.py`
2. 表格序列化（可选）→ `tables_serialization.py`
3. 报告规整 → `parsed_reports_merging.py`
4. 文本分块 → `text_splitter.py`
5. 向量 / BM25 入库 → `ingestion.py`
6. 检索 + 重排 + 问答 → `retrieval.py` / `reranking.py` / `questions_processing.py`
7. 总调度 → `pipeline.py`
