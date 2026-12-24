# AGENTS.md

nexa-agent：可扩展的企业 AI Agent 框架（RAG 学习工作区）。当前主线是知识库管理后台：`backend/`（FastAPI + pgvector）+ `frontend/`（React）。细节见各目录 README，需求与决策见 `docs/requirements/kb-admin/`。这里只写容易踩坑的事。

## 结构

- `backend/`：后端项目根（uv，Python 3.12，ruff 配置在 `pyproject.toml`）
  - `src/api/admin/`（管理后台 API）、`src/worker/ingestion/`（入库 worker）、`src/worker/evaluation/`（评测 worker）：应用层，只依赖 `rag_agent`；新增应用/worker 在 `api/`、`worker/` 下加子包
  - `src/rag_agent/`：领域库。`rag/`（ingestion / retrieval / adapters / generation）、`model_gateway/`（Chat / Embedding / Reranker 统一入口）、`models/`（领域模型，非权重）、`knowledge/`、`document/`、`infrastructure/`（迁移在 `infrastructure/db/migrate.py`）、`config/`、`observability/`、`agent/`（LangGraph 问答）、`evaluation/`（规则检查、正确性裁判与 RAGAS 指标）
  - `tests/`：unit / integration / model
- `frontend/`：Vite + React + TS + Tailwind + HeroUI，npm；`/api` 代理到 `localhost:8000` 并去掉前缀

## 命令

```bash
# 后端（必须在 backend/ 下）
uv sync && uv run ruff check . && uv run ruff format --check . && uv run pytest
uv sync --extra local   # 真实 BGE-M3（worker、/search、pytest -m model）需要
uv run uvicorn api.admin.app:app --port 8000

# 前端（在 frontend/ 下）
npm ci && npm run lint && npm run typecheck && npm run build
npm run dev
```

## Docker 部署

`payload/docker/docker-compose.yml`（db + backend + web），配置复制 `payload/docker/.env.example` 为 `payload/docker/.env`；说明见 `docs/docker.md`。Dockerfile 在 `backend/`、`frontend/` 下，后端镜像默认装 CPU 版 torch（`TORCH_BACKEND`）。

## 易踩的坑

- 仓库根没有 Python 项目，uv / pytest / ruff 只在 `backend/` 下运行。
- `uv sync` 不带 `--extra local` 会卸掉 torch 等依赖，真实 BGE-M3 服务起不来；改依赖后用 `uv sync --extra local`。
- 集成测试和真实库命令要连本机 PostgreSQL（`/tmp` socket），沙箱会拒绝，需放开权限；无 `DATABASE_URL` 时集成测试自动 skip。
- 环境变量见 `backend/.env.example`；`backend/.env` 已 gitignore。本地模型放仓库根 `models/`（不要放进 `backend/`），数据放 `data/`，都不入库。
- 数据库由人创建并装好 `vector` 扩展，程序只检查不创建，表结构启动时自动迁移。运行时 schema 固定 `ingest_bge_m3_1024`，测试只用 `ingest_test_*` 临时 schema。
- 模型调用统一经 `model_gateway`（进程内 LiteLLM Router，配置见 `backend/model_config.example.yaml`，`RAG_MODEL_CONFIG` 指定）。Embedding 默认本地 BGE-M3（`RAG_EMBEDDING_PROVIDER=local`），改 `litellm` 时必须是 BGE-M3 / 1024 维；Chat / Reranker 只能走 LiteLLM。LiteLLM 仅离线测过（`mock_response`），没连过真实供应商。
- 业务接口用 Cookie 会话，不再使用 `RAG_ADMIN_TOKEN`。首位管理员：`cd backend && uv run python -m rag_agent.identity`。写请求校验 Origin 与 CSRF；轮询带 `X-Nexa-Poll: 1`，不续空闲时效。
- `POST /chat`（SSE）的图在 `rag_agent/agent/graphs/rag_qa.py`；未配 `RAG_MODEL_CONFIG` / `RAG_CHAT_MODEL` 返回 503。会话记忆用 Postgres checkpointer，`checkpoints*` 与 `agent_traces`（迁移 v3）以及 `users` / `auth_sessions` / `chat_sessions`（迁移 v4）在业务 schema 里，测试对话数据也会写入。个人线程键为 `chat:v1:<session_id>`。
- LangSmith 默认关闭；`.env` 设 `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY` 开启，开启后问题与原文会发往 LangSmith。
- `build_vector_store` 构造时就初始化 `PGVectorStore`：其惰性初始化非线程安全，Agent 向量路与 BM25 路并行会撞车，不要改回惰性。
- 全局只有一个 worker（`python -m worker.ingestion`，由 API 按需拉起）；已有任务时触发返回 409，不排队。
- 向量表 `{schema}.data_chunks` 由 `PGVectorStore` 管，`documents` 表由 `DocumentStore` 管；标题/类别只存 `documents`，检索时回填。迁移 v2 会删旧 `chunks` 表并将文档重置为 `pending`。
- 文件换行 LF/CRLF 混用：编辑时保持原换行，避免整文件 diff。
- 访问 localhost 若系统设了代理会返回 502，用 `curl --noproxy '*'` 或 `httpx` 的 `trust_env=False`。

## 硬性约束

- 不提交密钥、`.env`、模型权重；默认分支 `main`。
- 不处理 `learning-agent` 仓库。
- 后端改动前后各跑 ruff 与 pytest；前端改动必须跑 lint / typecheck / build。
- 删除或重建 `ingest_bge_m3_1024` 里的数据前，先向主人列出将删除的对象。
