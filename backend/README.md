# rag-ingest 后端

兴化 `xinghua-002109` 制度 PDF 落库管道。运行时 embedder 只有本地 BGE-M3，向量写入 `ingest_bge_m3_1024`。FakeEmbedder 只是测试夹具（`tests/support/`），不在运行时代码里。

## 安装

需要本机已有 Python 3.12、PostgreSQL，且目标库已安装 `vector` 扩展。命令均在 `backend/` 下执行。

```bash
uv sync
```

默认 `uv sync` 不安装 torch / sentence-transformers，单元与集成测试用夹具即可跑。运行真实模型（`ingest`、`search`、`pytest -m model`）需要：`uv sync --extra local`。

虚拟环境在 `backend/.venv`。不要在 `backend/` 内创建名为 `models/` 或 `env` 的目录或文件。

## 环境变量

应用自动加载 `backend/.env`，可用 `RAG_ENV_FILE` 指定路径，已导出的环境变量优先。可参考 `.env.example` 编写 `backend/.env`（该文件已被 git 忽略，不要提交）。

| 变量 | 要求 |
|---|---|
| `DATABASE_URL` | 必填，无默认值。缺失即报错。 |
| `RAG_DATA_DIR` | 必填，指向主检出 `data/`。路径不存在即报错。 |
| `RAG_MODEL_CACHE` | 必填，指向主检出 `models/`。BGE-M3 权重目录为 `$RAG_MODEL_CACHE/BAAI/bge-m3`，只从本地加载，不联网下载。路径不存在即报错。 |
| `RAG_SCHEMA` | 已移除。运行时 schema 固定由 `BAAI/bge-m3` 与 1024 推导为 `ingest_bge_m3_1024`，不能覆盖；若仍被设置，只在日志里警告并忽略。测试需要临时 schema 时由夹具显式传入，不经运行时配置。写入前仍校验模型名与维度；`ingest_fake_1024`（M1 遗留）不可写，也不接入导入路径。 |
| `RAG_EMBED_DEVICE` | 可选，`auto`、`mps` 或 `cpu`，默认 `auto`：优先 MPS，MPS 不可用或失败则回退 CPU 并在 stderr 日志说明。 |
| `RAG_EMBED_BATCH_SIZE` | 可选，默认 `8`。实测 8/16/32：MPS 下 2440 块耗时 43.6/42.1/42.3 秒，进程峰值内存占用约 4.1/5.2/6.3 GB（含 MPS 统一内存），耗时几乎不变，故取最省内存的 8。 |
| `RAG_EMBED_BACKEND` | 已移除。若仍被设置，只在日志里提示并忽略。 |
| `RAG_ENV_FILE` | 可选。指向任意 `.env` 绝对路径，供 worktree 使用主检出里的文件。指向的文件不存在时清晰报错。默认的 `backend/.env` 不存在则静默跳过。 |

模型路径约定：`RAG_MODEL_CACHE` 指向主检出的 `models/`（不是 `models/BAAI/bge-m3`），程序在其下固定查找 `BAAI/bge-m3`，即 `$RAG_MODEL_CACHE/BAAI/bge-m3`。没有 `RAG_LOCAL_MODEL_PATH` 之类的变量。

本机开发示例（无密码；可写入被忽略的 `backend/.env`，或在命令行 export。已导出的变量不会被 `.env` 覆盖）：

```bash
export DATABASE_URL='postgresql:///enterprise-rag?host=/tmp'
export RAG_DATA_DIR='/absolute/path/to/learning-rag/data'
export RAG_MODEL_CACHE='/absolute/path/to/learning-rag/models'
```

Orca worktree 没有 `data/`、`models/`，必须把上述两个路径指到主检出。

## 复跑命令

真实模型命令需要先 `uv sync --extra local`，并导出 `RAG_DATA_DIR`、`RAG_MODEL_CACHE`（见上）。只从本地权重加载，建议同时 `export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`。

```bash
# lint 与测试（默认标记集：不跑真实模型，集成测试只写临时 schema）
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit
uv run pytest tests/integration

# 真实模型测试（R12 验证，位于 tests/model/；缺依赖、缺权重、缺库或 ingest_bge_m3_1024 为空时跳过，默认不跑；只读该 schema）
# 可选 R12_REPORT_DIR=<目录>：把近义召回、token 抽查、MPS/CPU 对比等实测数据写成 JSON
uv run pytest -m model -s tests/model

# 建表（可重复执行；只检查 vector 扩展，不会 CREATE EXTENSION）
uv run rag-ingest init-db
uv run rag-ingest init-db

# 用 BGE-M3 导入 64 份到 ingest_bge_m3_1024（stdout 为 JSON 摘要，日志在 stderr）；重跑应全部 skipped
uv run rag-ingest ingest
uv run rag-ingest ingest
uv run rag-ingest status

# 调试检索：只返回 top_k 块、分数、文档标识、条号与页码，不做问答
uv run rag-ingest search "员工迟到怎么处理" --top-k 5

# 只解析不写库
uv run rag-ingest parse --path "$RAG_DATA_DIR/rag-materials/xinghua-002109/现行制度/考勤管理制度.pdf"

# 健康检查。现有 frontend 把 /api 代理到 8000 并去掉 /api 前缀，因此后端提供 GET /health。
uv run uvicorn rag_ingest.api:app --port 8000
# 另开终端：curl -s http://127.0.0.1:8000/health
```

实测（Apple Silicon，MPS，批大小 8）：64 份入库约 125 秒（含模型加载，墙钟），2440 块；进程峰值 RSS 约 1.0 GB，峰值内存占用（`/usr/bin/time -l` 的 peak memory footprint，含 MPS 统一内存）约 4.2 GB。重跑全部 skipped，约 7 秒。

R12 近义召回的查询与期望固定在 `tests/support/r12_queries.py`（先于检索结果提交，事后不改）。判定：期望的制度与条号同时出现在 top 5 内即命中；测试只记录命中率与未命中项，不设通过线。

集成测试只使用带随机后缀的 `ingest_test_*` 临时 schema（通过夹具注入 FakeEmbedder），结束后自动删除，不写入 `ingest_fake_1024`，不触碰 `ingest_bge_m3_1024`。连不上 PostgreSQL 或没有 `vector` 时，集成测试 skip。
