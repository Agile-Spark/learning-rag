# AGENTS.md

nexa-agent：An extensible enterprise AI Agent framework（RAG 学习工作区）。当前主线是「知识库管理后台」：`backend/`（FastAPI + pgvector）+ `frontend/`（React 管理后台）。详细说明见各目录 README，这里只写容易踩坑的事。需求与决策见 `docs/requirements/kb-admin/`。

## 结构

- `backend/`：**后端项目根**（uv，Python 3.12，ruff 配置在 `pyproject.toml`）
  - `src/api/admin/`：管理后台 FastAPI 应用（`app.py` 装配、`deps.py` 依赖、`routers/` 按领域拆分）；`src/worker/ingestion/`：入库 worker。两者是应用层，只依赖 `rag_agent`，新增应用/worker 就在 `api/`、`worker/` 下加子包
  - `src/rag_agent/`：领域库。`rag/`（ingestion 入库、retrieval 检索、adapters 适配 LlamaIndex、generation 上下文/提示词/校验）、`model_gateway/`（Chat / Embedding / Reranker 统一入口，LiteLLM）、`models/`（领域模型，注意不是权重目录）、`knowledge/`（documents 表与入库任务）、`document/`、`infrastructure/`（db 迁移在 `infrastructure/db/migrate.py`）、`config/`、`observability/`；`agent/`（LangGraph 问答 Agent，`tools/` 占位）、`evaluation/` 暂为占位；`tests/` 含 unit / integration / model
- `frontend/`：管理后台前端，Vite + React + TS + Tailwind + HeroUI，npm；`/api` 代理到 `localhost:8000` 并去掉前缀

## 命令（均已实测可跑）

```bash
# 后端：必须在 backend/ 下
uv sync && uv run ruff check . && uv run ruff format --check . && uv run pytest
uv sync --extra local   # 真实 BGE-M3（worker、/search、pytest -m model）才需要
uv run uvicorn api.admin.app:app --port 8000

# 管理后台：在 frontend/ 下
npm ci && npm run lint && npm run typecheck && npm run build
npm run dev # /api 代理到 localhost:8000
```

## 易踩的坑

- 所有 uv / pytest / ruff 命令只在 `backend/` 下运行；仓库根没有 Python 项目。
- 集成测试和真实库命令要连本机 PostgreSQL（`/tmp` socket），沙箱里会被拒，需要放开权限；没有 `DATABASE_URL` 时集成测试自动 skip。
- 必填环境变量见 `backend/.env.example`（含 `RAG_ADMIN_TOKEN`、`RAG_KB_NAME`、`RAG_SPLITTER_PROFILE`）；真实运行的 `backend/.env` 已 gitignore，不要提交。本地模型放 `models/`，数据放 `data/`，都不入库。
- 数据库由人创建并装好 `vector` 扩展，程序只检查不创建；库内表结构在启动时自动迁移。运行时 schema 固定 `ingest_bge_m3_1024`，测试只用 `ingest_test_*` 临时 schema。
- 模型调用统一经 `model_gateway`，底层是进程内的 LiteLLM SDK（`litellm.Router`，配置见 `backend/model_config.example.yaml`，用 `RAG_MODEL_CONFIG` 指定）。embedding 默认进程内 BGE-M3（`RAG_EMBEDDING_PROVIDER=local`），改成 `litellm` 后经 Router 调用，且必须是 BGE-M3 / 1024 维（维度不符直接报错）。Chat / Reranker 只能走 LiteLLM。LiteLLM 部分只离线测过（chat 用 `mock_response`），没连过真实供应商。
- `rag_agent/models/` 是代码包，`.gitignore` 对它做了放行；权重目录是仓库根的 `/models/`，不要把权重放进 `backend/`。
- 问答走 `POST /chat`（SSE），图在 `rag_agent/agent/graphs/rag_qa.py`；需要在 `.env` 配 `RAG_MODEL_CONFIG`（chat 模型，`RAG_CHAT_MODEL` 对应 `model_name`），否则 503。会话记忆用 LangGraph Postgres checkpointer，`checkpoints*` 表和 `agent_traces`（迁移 v3）都在业务 schema 里，对话测试数据也会写进去。
- LangSmith 追踪默认关闭，`.env` 里设 `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY` 开启（`observability/langsmith.py`，由 `AgentRuntime.create` 调用）；开启后问题与原文会发往 LangSmith。
- `uv sync` 不带 `--extra local` 会把 torch / transformers / sentence-transformers 从 `backend/.venv` 卸掉，跑真实 BGE-M3 的服务会起不来；改依赖后要用 `uv sync --extra local`。
- `build_vector_store` 在构造时就初始化 `PGVectorStore`（建表、建索引）：它的惰性初始化不是线程安全的，Agent 的向量路与 BM25 路并行时会撞车，不要改回惰性。
- 全局只有一个 worker（`python -m worker.ingestion`，由 API 按需拉起）；已有任务时触发返回 409，不排队。
- 向量与检索走 LlamaIndex（`src/rag_agent/rag/`）：向量表 `{schema}.data_chunks` 由 `PGVectorStore` 自己建，`documents` 表由 `DocumentStore` 管；标题/类别只存 `documents`，检索时回填。迁移 v2 会删旧 `chunks` 表并把文档重置为 `pending`，需重新处理。
- 换行 LF/CRLF 混用：编辑时保持原文件换行，避免整文件 diff。
- `curl` / `httpx` 访问 localhost 时若系统设了代理会返回 502，加 `--noproxy '*'` 或 `trust_env=False`。

## 硬性约束

- 不提交任何密钥、`.env`、模型权重；默认分支 `main`。
- 不处理 `learning-agent` 仓库。
- 后端改动前后各跑一遍 ruff 与 pytest；前端改动必须跑 lint / typecheck / build。
- 删除或重建 `ingest_bge_m3_1024` 里的数据前，先向主人列出将删除的对象。
