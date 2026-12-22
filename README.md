# nexa-agent

An extensible enterprise AI Agent framework.

RAG 学习工作区：Python 后端（共享库 + 多个 RAG 示例 + FastAPI）与 React 前端。

## 目录结构

```
nexa-agent/
├── backend/                     # Python 后端（uv 项目，Python 3.12）
│   ├── app/                     # FastAPI 应用（/health、/providers、/render、/parse-json）
│   ├── tests/                   # pytest 冒烟测试（离线、无需密钥）
│   ├── libs/                    # 共享库：provider（DeepSeek/千问）、format（Jinja2 模板）、helpers（JSON 解析）
│   ├── src/
│   │   ├── rag_embedding/       # 知识库问题生成 / 对话沉淀 / 健康度检查 / 版本对比
│   │   ├── rag_recall/          # PDF 问答、多查询召回、BM25+向量混合检索与重排
│   │   ├── rag_rerank/          # 本地 BGE Reranker / GTE-Qwen2 示例
│   │   └── rag_enterprise_knowledge/  # 企业年报 RAG 流水线（CLI + Streamlit），含示例数据
│   ├── pyproject.toml / uv.lock / .python-version / .env.example
│   └── README.md
├── frontend/                    # React 19 + TypeScript + Vite + Tailwind v4 + HeroUI v3（npm）
├── .cursor/hooks/               # Cursor 钩子：编辑后记录文件、结束时对改动的 Python 文件跑 ruff
├── LICENSE
└── README.md
```

各子项目的详细说明见对应目录下的 `README.md`。

## 快速开始

### 后端（backend/）

```bash
cd backend
uv sync                                   # 安装依赖（含 dev 组：pytest、httpx、ruff）
cp .env.example .env                      # 填入 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY（.env 已被 gitignore）
uv run uvicorn app.main:app --reload --port 8000   # FastAPI，文档见 http://localhost:8000/docs
uv run pytest                             # 冒烟测试
uv run ruff check . && uv run ruff format --check .
```

### 前端（frontend/，包管理器：npm）

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173 ，/api/* 代理到 localhost:8000
npm run lint
npm run typecheck
npm run build
```

### Streamlit（企业年报问答，原样保留）

```bash
cd backend/src/rag_enterprise_knowledge
uv run streamlit run app/streamlit_ui.py   # 问答需要 DASHSCOPE_API_KEY 等密钥
uv run python cli.py --help
```

### 各示例（均在 `backend/` 下执行；需要对应密钥的示例见各子项目 README）

```bash
uv run python src/rag_embedding/versioning/main.py      # 本地 embedding，无需密钥（首次会联网下载模型）
uv run python src/rag_embedding/conversation/main.py    # 需要 DEEPSEEK_API_KEY
uv run python src/rag_embedding/question_gen/main.py
uv run python src/rag_embedding/health/main.py
uv run python src/rag_recall/basic/main.py              # 需要 DEEPSEEK_API_KEY
uv run python src/rag_recall/multi_query/main.py
uv run python src/rag_recall/hybrid/main.py
uv run python src/rag_recall/hybrid/main_rerank.py      # 另需本地 BGE reranker 模型
uv run python src/rag_rerank/bge_reranker.py            # 写死 /root/autodl-tmp，本机需先改路径
```

## 已知问题（仅记录，尚未处理）

- `rag_enterprise_knowledge/core` 仍直接读取 `OPENAI_API_KEY` / `GEMINI_API_KEY` / `JINA_API_KEY`，没有使用 `libs.provider`。
- 多个示例入口硬编码模型名 `deepseek-v4-1-flash-economy-261017`，与 `libs.provider` 默认的 `deepseek-chat` 不一致，可用性未验证。
- `rag_rerank/*.py` 写死 `/root/autodl-tmp/models`，`rag_recall` 的重排依赖本地模型目录（已被 gitignore）。
- 未配置 mypy / pyright；临时运行会有大量类型噪音（缺标注、无 stub 的第三方库、`sys.path` 动态 import）。
- 仓库内多数 Python/配置文件使用 CRLF 换行，少数为 LF，目前保持原样。

## License

[MIT](LICENSE) © 2026 Agile-Spark
