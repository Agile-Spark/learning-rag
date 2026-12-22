# AGENTS.md

learning-rag：RAG 学习工作区。当前主线是「知识库管理后台」：`backend/`（FastAPI + pgvector）+ `oss/`（React 管理后台）。详细说明见各目录 README，这里只写容易踩坑的事。需求与决策见 `docs/requirements/kb-admin/`。

## 结构

- `backend/`：**后端项目根**（uv，Python 3.12，ruff 配置在 `pyproject.toml`）
  - `src/rag_ingest/`：API（`api.py`）、worker（`worker.py`）、解析/切分/向量化、迁移（`db/migrate.py`）；`tests/` 含 unit / integration / model
- `oss/`：管理后台前端，Vite + React + TS + Tailwind + HeroUI，npm；`/api` 代理到 `localhost:8000` 并去掉前缀
- `frontend/`：早期的前端脚手架，与 `oss/` 独立

## 命令（均已实测可跑）

```bash
# 后端：必须在 backend/ 下
uv sync && uv run ruff check . && uv run ruff format --check . && uv run pytest
uv sync --extra local   # 真实 BGE-M3（worker、/search、pytest -m model）才需要
uv run uvicorn rag_ingest.api:app --port 8000

# 管理后台：在 oss/ 下
npm ci && npm run lint && npm run typecheck && npm run build
npm run dev # /api 代理到 localhost:8000
```

## 易踩的坑

- 所有 uv / pytest / ruff 命令只在 `backend/` 下运行；仓库根没有 Python 项目。
- 集成测试和真实库命令要连本机 PostgreSQL（`/tmp` socket），沙箱里会被拒，需要放开权限；没有 `DATABASE_URL` 时集成测试自动 skip。
- 必填环境变量见 `backend/.env.example`（含 `RAG_ADMIN_TOKEN`、`RAG_KB_NAME`、`RAG_SPLITTER_PROFILE`）；真实运行的 `backend/.env` 已 gitignore，不要提交。本地模型放 `models/`，数据放 `data/`，都不入库。
- 数据库由人创建并装好 `vector` 扩展，程序只检查不创建；库内表结构在启动时自动迁移。运行时 schema 固定 `ingest_bge_m3_1024`，测试只用 `ingest_test_*` 临时 schema。
- 全局只有一个 worker（`python -m rag_ingest.worker`，由 API 按需拉起）；已有任务时触发返回 409，不排队。
- 向量与检索走 LlamaIndex（`src/rag_ingest/llama/`）：向量表 `{schema}.data_chunks` 由 `PGVectorStore` 自己建，`documents` 表由 `DocumentStore` 管；标题/类别只存 `documents`，检索时回填。迁移 v2 会删旧 `chunks` 表并把文档重置为 `pending`，需重新处理。
- 换行 LF/CRLF 混用：编辑时保持原文件换行，避免整文件 diff。
- `curl` / `httpx` 访问 localhost 时若系统设了代理会返回 502，加 `--noproxy '*'` 或 `trust_env=False`。

## 硬性约束

- 不提交任何密钥、`.env`、模型权重；默认分支 `main`。
- 不处理 `learning-agent` 仓库。
- 后端改动前后各跑一遍 ruff 与 pytest；前端改动必须跑 lint / typecheck / build。
- 删除或重建 `ingest_bge_m3_1024` 里的数据前，先向主人列出将删除的对象。
