# rag-ingest 后端

兴化 `xinghua-002109` 制度 PDF 落库管道。M1 使用 FakeEmbedder 写入 `ingest_fake_1024`，不加载 BGE-M3 权重。

## 安装

需要本机已有 Python 3.12、PostgreSQL，且目标库已安装 `vector` 扩展。命令均在 `backend/` 下执行。

```bash
uv sync
```

默认 `uv sync` 不安装 torch / sentence-transformers。真实模型属于 M2：`uv sync --extra local`。

虚拟环境在 `backend/.venv`。不要在 `backend/` 内创建名为 `models/` 或 `env` 的目录或文件。

## 环境变量

应用自动加载 `backend/.env`，可用 `RAG_ENV_FILE` 指定路径，已导出的环境变量优先。可参考 `.env.example` 编写 `backend/.env`（该文件已被 git 忽略，不要提交）。

| 变量 | 要求 |
|---|---|
| `DATABASE_URL` | 必填，无默认值。缺失即报错。 |
| `RAG_DATA_DIR` | 必填，指向主检出 `data/`。路径不存在即报错。 |
| `RAG_MODEL_CACHE` | 必填，指向主检出 `models/`。路径不存在即报错。M1 不加载权重。 |
| `RAG_EMBED_BACKEND` | `fake` 或 `local`。M1 使用 `fake`。 |
| `RAG_SCHEMA` | 与 embedder 绑定。M1 使用 `ingest_fake_1024`。FakeEmbedder 禁止写入 `ingest_bge_m3_1024`。 |
| `RAG_ENV_FILE` | 可选。指向任意 `.env` 绝对路径，供 worktree 使用主检出里的文件。指向的文件不存在时清晰报错。默认的 `backend/.env` 不存在则静默跳过。 |

本机开发示例（无密码；可写入被忽略的 `backend/.env`，或在命令行 export。已导出的变量不会被 `.env` 覆盖）：

```bash
export DATABASE_URL='postgresql:///enterprise-rag?host=/tmp'
export RAG_DATA_DIR='/absolute/path/to/learning-rag/data'
export RAG_MODEL_CACHE='/absolute/path/to/learning-rag/models'
export RAG_EMBED_BACKEND=fake
export RAG_SCHEMA=ingest_fake_1024
```

Orca worktree 没有 `data/`、`models/`，必须把上述两个路径指到主检出。

## 复跑命令

```bash
# lint 与测试
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit
uv run pytest tests/integration

# 建表（可重复执行；只检查 vector 扩展，不会 CREATE EXTENSION）
uv run rag-ingest init-db
uv run rag-ingest init-db

# 导入 64 份（stdout 为 JSON 摘要）
uv run rag-ingest ingest
uv run rag-ingest status

# 只解析不写库
uv run rag-ingest parse --path "$RAG_DATA_DIR/rag-materials/xinghua-002109/现行制度/考勤管理制度.pdf"

# 健康检查。现有 frontend 把 /api 代理到 8000 并去掉 /api 前缀，因此后端提供 GET /health。
uv run uvicorn rag_ingest.api:app --port 8000
# 另开终端：curl -s http://127.0.0.1:8000/health
```

集成测试只使用带随机后缀的临时 schema，结束后自动删除，不写入 `ingest_fake_1024`，不触碰 `ingest_bge_m3_1024`。连不上 PostgreSQL 或没有 `vector` 时，集成测试 skip。
