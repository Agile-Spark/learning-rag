# backend

learning-rag 的 Python 后端：统一用 uv 管理依赖，示例代码在 `src/` 下按主题拆分。以下命令均在 `backend/` 目录执行。

## 子项目

| 目录 | 说明 |
|------|------|
| [`libs/provider/`](libs/provider/README.md) | 统一模型 Provider（DeepSeek / 通义千问），密钥走 `.env` |
| [`libs/format/`](libs/format/README.md) | Jinja2 提示词模板引擎（模板 + 结构化变量 → 最终文本） |
| [`libs/helpers/`](libs/helpers/README.md) | 公用辅助（如解析模型返回中的 JSON） |
| [`src/rag_embedding/`](src/rag_embedding/README.md) | 知识库问题生成、对话沉淀、健康度检查、版本对比 |
| [`src/rag_recall/`](src/rag_recall/README.md) | PDF 问答、多查询召回、BM25+向量混合检索与重排 |
| [`src/rag_rerank/`](src/rag_rerank/README.md) | 本地 BGE Reranker / GTE-Qwen2 相似度示例 |
| [`src/rag_enterprise_knowledge/`](src/rag_enterprise_knowledge/README.md) | 企业年报 RAG 流水线（CLI + Streamlit） |

## 环境

```bash
uv sync
cp .env.example .env   # 在 backend/ 下，填入 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY
```

Python 版本见 `.python-version`（当前为 3.12）。

```python
from libs.provider import create_provider

provider = create_provider("qianwen")  # 或 "deepseek"
print(provider.chat("你好"))
```

## FastAPI 与测试

```bash
uv run uvicorn app.main:app --reload --port 8000   # 接口：/health、/providers、/render、/parse-json（文档 /docs）
uv run pytest                                       # 冒烟测试（离线，无需密钥）
```

## 运行示例

```bash
uv run python src/rag_embedding/health/main.py
uv run python src/rag_recall/basic/main.py
uv run python src/rag_rerank/bge_reranker.py
cd src/rag_enterprise_knowledge && uv run python cli.py --help
```

各子项目的功能说明与更多命令见对应目录下的 `README.md`。

## License

[MIT](../LICENSE) © 2026 Agile-Spark
