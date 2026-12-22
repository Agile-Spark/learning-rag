# rag-ingest 后端

知识库管理后台的后端：PDF 上传、解析、切分、向量化并写入 PostgreSQL + pgvector。一个数据库就是一个知识库；所有操作经 HTTP 接口，由 `oss/` 管理后台触发，没有 CLI。运行时 embedder 只有本地 BGE-M3，向量写入 `ingest_bge_m3_1024`。FakeEmbedder 只是测试夹具（`tests/support/`），不在运行时代码里。

需求与决策见 `docs/requirements/kb-admin/`。

## 安装

需要本机已有 Python 3.12、PostgreSQL，且目标库已由管理员创建并安装 `vector` 扩展（应用自己的 DDL 不会 `CREATE EXTENSION`，缺失即启动报错；LlamaIndex 的 PGVectorStore 建表时会执行 `CREATE EXTENSION IF NOT EXISTS`，扩展已存在时是空操作）。命令均在 `backend/` 下执行。

```bash
uv sync
```

默认 `uv sync` 不安装 torch / sentence-transformers，单元与集成测试用夹具即可跑。运行真实模型（worker、`/search`、`pytest -m model`）需要：`uv sync --extra local`。

虚拟环境在 `backend/.venv`。不要在 `backend/` 内创建名为 `models/` 或 `env` 的目录或文件。

## 环境变量

应用自动加载 `backend/.env`，可用 `RAG_ENV_FILE` 指定路径，已导出的环境变量优先。可参考 `.env.example` 编写 `backend/.env`（该文件已被 git 忽略，不要提交）。

| 变量 | 要求 |
|---|---|
| `DATABASE_URL` | 必填，无默认值。库由人创建并装好 `vector` 扩展。 |
| `RAG_DATA_DIR` | 必填，指向主检出 `data/`。路径不存在即报错。上传的 PDF 存放在 `$RAG_DATA_DIR/uploads/<doc_id>.pdf`。 |
| `RAG_MODEL_CACHE` | 必填，指向主检出 `models/`。BGE-M3 权重目录为 `$RAG_MODEL_CACHE/BAAI/bge-m3`，只从本地加载，不联网下载。 |
| `RAG_KB_NAME` | 必填，知识库名称，供后台展示。 |
| `RAG_SPLITTER_PROFILE` | 必填，`auto`、`articles`、`sections` 或 `generic`。`auto` 按文档内容择一：至少 3 行「第X条」用 articles，至少 3 行「一、」用 sections，否则 generic。 |
| `RAG_ADMIN_TOKEN` | 必填，管理后台共享 token。除 `/health` 外所有接口需请求头 `Authorization: Bearer <token>`。 |
| `RAG_KB_DESCRIPTION` | 可选，知识库描述。 |
| `RAG_COMPANY_ID` | 可选，写入块元数据 `company_id`。 |
| `RAG_MAX_UPLOAD_MB` | 可选，单个上传文件上限，默认 `50`。 |
| `RAG_EMBED_DEVICE` | 可选，`auto`、`mps` 或 `cpu`，默认 `auto`：优先 MPS，不可用或失败则回退 CPU。 |
| `RAG_EMBED_BATCH_SIZE` | 可选，默认 `8`。实测 8/16/32 耗时几乎不变，故取最省内存的 8。 |
| `RAG_SCHEMA`、`RAG_EMBED_BACKEND` | 已移除，仍被设置时只在日志里警告并忽略。schema 固定由 `BAAI/bge-m3` 与 1024 推导为 `ingest_bge_m3_1024`。 |
| `RAG_ENV_FILE` | 可选。指向任意 `.env` 绝对路径，供 worktree 使用主检出里的文件。文件不存在时清晰报错。 |

Orca worktree 没有 `data/`、`models/`，必须把 `RAG_DATA_DIR`、`RAG_MODEL_CACHE` 指到主检出。

## 运行

```bash
uv sync --extra local
uv run uvicorn rag_ingest.api:app --port 8000
# curl -s http://127.0.0.1:8000/health
```

启动时自动执行库内迁移（`ingest_bge_m3_1024.documents` / `chunks` / `schema_migrations`），可重复启动；若该 schema 里是旧版结构会报错并要求先清理。启动时还会把上次 worker 异常中断遗留的 `queued` / `processing` 文档置为 `failed`。

前端 `oss/` 的 Vite 代理把 `/api` 转发到 8000 并去掉前缀；接口同时挂在根路径和 `/api` 下。

## 接口

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 健康检查，免 token。 |
| `GET /settings` | 知识库设置（只读）、文档数、块数、状态计数、是否有任务在执行。 |
| `GET /documents` | 文档列表，支持 `status`、`page`、`page_size`。 |
| `POST /documents` | 上传 PDF（multipart：`file`，可选 `title`、`category`）。只收 PDF，校验魔数与大小，按内容 SHA256 去重（重复返回 409）。 |
| `GET /documents/{id}` | 文档详情。 |
| `PATCH /documents/{id}` | 修改 `title` / `category`。只改 `documents` 表，检索与块预览时再回填，无需重新向量化。 |
| `DELETE /documents/{id}` | 先删向量库里的块，再删文档记录与文件；`queued` / `processing` 时返回 409。 |
| `POST /documents/process` | 请求体 `{"doc_ids": [...]}`，202 返回并按需启动一个 worker 逐份处理；已有任务在执行返回 409，不排队。 |
| `GET /documents/{id}/chunks` | 块预览，分页。 |
| `POST /search` | 调试检索：只返回 top_k 块、分数、元数据，不做问答。请求体 `mode`：`vector`（默认）、`bm25`、`hybrid`（向量 + BM25，RRF 融合）。 |

文档状态：`pending`（已上传）→ `queued` → `processing` → `ok` / `failed`。

## worker

全局同一时刻只有一个 worker，进程为 `python -m rag_ingest.worker`，由 API 在触发处理后按需启动。它加载一次模型，循环处理所有 `queued` 文档，某份失败只标记该份并继续，处理完退出。互斥靠 PostgreSQL advisory lock（进程崩溃自动释放）。重新处理已有文档是「删旧写新」：先完成解析与向量化，再 `vector_store.delete(doc_id)` 并写入新块。向量化失败时旧块不受影响；删除与写入之间失败不做补偿，文档标记 `failed`，修复后重新处理即可。

## 复跑命令

```bash
# lint 与测试（默认标记集：不跑真实模型，集成测试只写临时 schema）
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit
uv run pytest tests/integration

# 真实模型测试（R12 验证，位于 tests/model/；缺依赖、缺权重、缺库或 ingest_bge_m3_1024 为空时跳过，默认不跑；只读该 schema）
# 可选 R12_REPORT_DIR=<目录>：把近义召回、token 抽查、MPS/CPU 对比等实测数据写成 JSON
uv run pytest -m model -s tests/model
```

R12 近义召回的查询与期望固定在 `tests/support/r12_queries.py`（先于检索结果提交，事后不改）。判定：期望的制度（文档标题）与条号同时出现在 top 5 内即命中；测试只记录命中率与未命中项，不设通过线。

集成测试只使用带随机后缀的 `ingest_test_*` 临时 schema（通过夹具注入 FakeEmbedder 与进程内 worker），结束后自动删除，不触碰 `ingest_bge_m3_1024`。连不上 PostgreSQL 或没有 `vector` 时，集成测试 skip。

## LlamaIndex 架构

入库与检索都按 LlamaIndex 的标准组件组织（代码在 `src/rag_ingest/llama/`）：

| 环节 | 组件 |
|---|---|
| 读取 | `PdfReader(BaseReader)`：每页一个 `Document`，页码与 OCR 标记在 metadata |
| 清洗 | `PageCleaner(TransformComponent)`：沿用原清洗规则，按 `doc_id` 分组跨页处理 |
| 切分 | `LegalNodeParser(NodeParser)`：包装 articles / sections / generic 三种切分器，节点 id 为 `{doc_id}:{chunk_index}` |
| 向量化 | `LlamaEmbedding(BaseEmbedding)`：适配本地 BGE-M3；节点 metadata 全部排除在向量化文本之外，向量化的就是块正文 |
| 流程 | `IngestionPipeline` |
| 向量库 | `PGVectorStore`：表 `{schema}.data_chunks`，HNSW 余弦索引，由 LlamaIndex 首次使用时创建 |
| 向量检索 | `VectorStoreIndex.from_vector_store(...).as_retriever()` |
| 关键词检索 | 自定义 `ZhBm25Retriever(BaseRetriever)`（中文分词 + 内存 BM25） |
| 融合 | `RrfFusionRetriever(QueryFusionRetriever)`：按 node_id 做 RRF，并保留各路名次与分数 |
| 检索后处理 | `HydrateDocInfo(BaseNodePostprocessor)`：从 `documents` 回填标题、类别、来源文件名、内容哈希 |

`documents` 表仍由应用自己管理（上传、状态机、队列、`chunk_count`）；向量库里的节点只有正文和 `chunk_index / chapter / article_no / page / ocr_needed / company_id / splitter`。标题与类别只存在 `documents`，所以修改它们不需要重建向量。

迁移 v2 会删除旧的 `chunks` 表并把所有文档重置为 `pending`，需要在管理后台重新「处理」一遍（或像迁移时那样一次性入队）。

## 检索方式

- `vector`：LlamaIndex 向量检索，pgvector 余弦相似度（`score` = 1 − 余弦距离）。
- `bm25`：进程内存 BM25，标题与正文一起建索引。首次检索时按文档读出全部节点（只读 `text` 与 `metadata_` 两列，不取向量）构建；每次检索前用一条轻量 SQL 比对数据版本（已入库文档的块数合计 + 最近更新时间），入库、删除、改标题后自动重建，所以 worker 在别的进程里改数据也无需重启 API。`bm25` 模式不会加载 embedding 模型。
- `hybrid`：两路各取 `max(top_k×5, 50)`（上限 200）个候选，用 RRF（`Σ 1/(60+名次)`）融合，`score` 为 RRF 分数；每条结果总是带 `vector_rank/vector_score/bm25_rank/bm25_score`，没命中的那一路为 `null`。
- 分词器由 `RAG_BM25_TOKENIZER` 选择：`bigram`（默认）或 `jieba`。内存 BM25 适合万级以下的块；更大规模应换成数据库侧的 BM25 扩展。
- 同一组 R12 查询对比三种方式：`R12_REPORT_DIR=/tmp/r12 uv run pytest -m model -k by_search_mode -s`（只记录，不设阈值）。
