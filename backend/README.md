# rag-agent 后端

知识库管理后台的后端：PDF 上传、解析、切分、向量化并写入 PostgreSQL + pgvector，并预留 Agent 与 LiteLLM 模型接入。一个数据库就是一个知识库；所有操作经 HTTP 接口，由 `frontend/` 管理后台触发，没有 CLI。向量固定是 BGE-M3 / 1024 维，写入 `ingest_bge_m3_1024`（embedding 默认进程内本地模型，也可以经 LiteLLM 调用，见「模型接入」）。FakeEmbedder 只是测试夹具（`tests/support/`），不在运行时代码里。

需求与决策见 `docs/requirements/kb-admin/`。

## 安装

需要本机已有 Python 3.12、PostgreSQL，且目标库已由管理员创建并安装 `vector` 扩展（应用自己的 DDL 不会 `CREATE EXTENSION`，缺失即启动报错；LlamaIndex 的 PGVectorStore 建表时会执行 `CREATE EXTENSION IF NOT EXISTS`，扩展已存在时是空操作）。命令均在 `backend/` 下执行。

```bash
uv sync
```

默认 `uv sync` 不安装 torch / sentence-transformers，单元与集成测试用夹具即可跑。运行真实模型（worker、`/search`、`pytest -m model`）需要：`uv sync --extra local`。

虚拟环境在 `backend/.venv`。不要在 `backend/` 根下创建名为 `models/` 或 `env` 的目录或文件（`src/rag_agent/models/` 是代码包，已在 `.gitignore` 放行，不受影响）。

## 目录结构

```
src/
├── api/                   # 应用层·HTTP：每个子包是一个独立的 FastAPI 应用
│   └── admin/             # 知识库管理后台（给 frontend 用）：uvicorn api.admin.app:app
│       ├── app.py         # create_app / lifespan / /health，装配路由
│       ├── deps.py        # 依赖注入：配置、鉴权、数据库、向量库、存储、检索服务
│       ├── workers.py     # 拉起 worker 子进程
│       └── routers/       # 按业务领域拆分：knowledge_base / documents / search / chat
├── worker/                # 应用层·后台进程：每个子包是一个独立入口
│   ├── ingestion/         # 文档入库：python -m worker.ingestion
│   └── evaluation/        # LangSmith 评测：python -m worker.evaluation
└── rag_agent/             # 领域库（api / worker 都只依赖它）
    ├── agent/                 # LangGraph 问答 Agent：state / deps / tracing / nodes / routers / graphs / runtime（tools 占位）
    ├── rag/
    │   ├── ingestion/         # PDF 读取、清洗、切分、NodeParser、入库流程
    │   ├── retrieval/         # BM25、分词、检索器、RRF 融合、SearchService
    │   ├── generation/        # 上下文组装、提示词、答案校验
    │   └── adapters/          # 接入 LlamaIndex：embedding、PGVectorStore 工厂
    ├── model_gateway/         # 模型接入（LiteLLM SDK）：client / chat / embedding / reranker / registry / routing / exceptions
    ├── models/                # 领域模型：schemas.py（页、块、Chat / Rerank 响应）、capabilities.py（能力与逻辑模型）
    ├── knowledge/             # documents 表、状态机、入库任务与 worker 逻辑
    ├── document/              # 上传校验、文档 id
    ├── infrastructure/        # db（连接、迁移）、文件存储、schema 绑定、本地 BGE-M3
    ├── evaluation/            # 规则检查、正确性裁判与 RAGAS 指标
    ├── observability/         # 日志初始化、Agent 执行轨迹（traces）
    └── config/                # 配置加载
```

依赖方向：`api / worker → rag_agent`；`rag_agent` 内部为 `knowledge → rag → model_gateway / infrastructure → models / config`。`models/` 在 `.gitignore` 里被放行（仓库根的 `/models/` 才是权重目录）。

## 模型接入（LiteLLM）

`model_gateway` 把 Chat、Embedding、Reranker 统一成一个入口 `ModelGateway(settings)`，底层是进程内的 [LiteLLM](https://docs.litellm.ai/) SDK：逻辑模型名 → 一个或多个部署，由 `litellm.Router` 做负载均衡、重试、降级和超时。不需要单独部署网关服务。

- **模型配置文件**：`RAG_MODEL_CONFIG` 指向一个 YAML，写法沿用 LiteLLM proxy 的 `config.yaml`（`model_list` + 可选 `router_settings`），示例见 `model_config.example.yaml`。同名的多个条目是同一个逻辑模型的多个部署；`model_info.mode` 决定能力（`chat` 默认、`embedding`、`rerank`）；`router_settings` 原样传给 `litellm.Router`。
- **密钥**：配置里用 `os.environ/NAME` 引用，值放在 `backend/.env`。启动时只把配置里引用到、且进程环境里还没有的变量从 `.env` 导出，不覆盖已有环境变量，也不会导出 `.env` 里无关的内容。
- **逻辑模型名**：`RAG_EMBEDDING_MODEL`（默认 `bge-m3`）、`RAG_CHAT_MODEL`（默认 `chat-default`）、`RAG_RERANK_MODEL`（默认 `rerank-default`），要和配置里的 `model_name` 一致。
- **embedding 来源**：`RAG_EMBEDDING_PROVIDER=local`（默认）在进程内跑本地 BGE-M3，配置文件里不要再定义同名的 embedding 模型；`litellm` 经 Router 调用，必须配置 `RAG_MODEL_CONFIG`。Chat 与 Reranker 只能走 LiteLLM。
- **向量库绑定 BGE-M3 / 1024 维**：LiteLLM 的 embedding 逻辑模型必须是输出 1024 维的 BGE-M3，维度不符直接报 `ModelResponseError`，不会写入；同维度的其他模型无法被发现，需要自己保证。
- **统一异常**：`ModelUnavailableError`（连不上、超时、429/5xx、缺本地依赖、没配 `RAG_MODEL_CONFIG`）、`ModelRequestError`（鉴权失败、模型不存在、参数错误等 4xx）、`ModelResponseError`（响应结构或维度不对）、`ModelNotRegisteredError`。`/search` 把第一个映射为 503，其余模型错误映射为 502；非 litellm 的异常（程序错误）原样抛出，不被吞掉。
- **Reranker**：Router 只有异步 `arerank`，所以 `Reranker` 同时提供 `arerank`（异步）和 `rerank`（同步，内部 `asyncio.run`，不能在已运行的事件循环里调用）。
- **测试情况**：chat 通过真实的 `litellm.Router` + `mock_response` 离线测过；embedding / rerank 用假 Router 测响应解析；异常翻译用真实的 litellm 异常对象。**没有连过真实的供应商**，配好真实模型后需要自己跑一次。

## 环境变量

应用自动加载 `backend/.env`，可用 `RAG_ENV_FILE` 指定路径，已导出的环境变量优先。可参考 `.env.example` 编写 `backend/.env`（该文件已被 git 忽略，不要提交）。

| 变量 | 要求 |
|---|---|
| `DATABASE_URL` | 必填，无默认值。库由人创建并装好 `vector` 扩展。 |
| `RAG_DATA_DIR` | 必填，指向主检出 `data/`。路径不存在即报错。上传的 PDF 存放在 `$RAG_DATA_DIR/uploads/<doc_id>.pdf`。 |
| `RAG_MODEL_CACHE` | 必填，指向主检出 `models/`。BGE-M3 权重目录为 `$RAG_MODEL_CACHE/BAAI/bge-m3`，只从本地加载，不联网下载。 |
| `RAG_KB_NAME` | 必填，知识库名称，供后台展示。 |
| `RAG_SPLITTER_PROFILE` | 必填，`auto`、`articles`、`sections` 或 `generic`。`auto` 按文档内容择一：至少 3 行「第X条」用 articles，至少 3 行「一、」用 sections，否则 generic。 |
| `RAG_APP_ENV` | 可选，`development`（默认）或 `production`。生产必须启用安全 Cookie，并关闭公开 API 文档。 |
| `RAG_TRUSTED_ORIGINS` | 可选，逗号分隔的浏览器 Origin。缺省含本机 `http://localhost:5173` 与 `http://localhost:8080`。 |
| `RAG_AUTH_COOKIE_SECURE` | 可选。开发默认 `false`（Cookie 名 `nexa_session`）；生产必须 `true`（`__Host-nexa_session`）。 |
| `RAG_ADMIN_TOKEN` | 已停用。即使设置也会被忽略，不能再凭共享令牌调用业务接口。 |
| `RAG_EMBEDDING_PROVIDER` | 可选，`local`（默认，进程内 BGE-M3）或 `litellm`（经 Router，必须同时配置 `RAG_MODEL_CONFIG`）。 |
| `RAG_MODEL_CONFIG` | 可选，LiteLLM 模型配置 YAML 的绝对路径（见 `model_config.example.yaml`）。使用 Chat / Reranker 或 `litellm` embedding 时必填。 |
| `RAG_AGENT_RERANK` | 可选，`true` 时问答流程在融合后调用 Reranker 重排，默认 `false`；需要 `RAG_MODEL_CONFIG` 里有 rerank 模型，失败时自动降级为不重排。 |
| `RAG_AGENT_EVIDENCE_THRESHOLD` | 可选，证据充分的阈值（0–1），默认 `0.6`：取 top_k 命中里最高的向量余弦相似度，低于它就不生成、直接答「知识库里没有足够依据」。 |
| `RAG_REWRITE_MODEL` | 可选，问题改写单独使用的逻辑模型；不设则沿用 `RAG_CHAT_MODEL`。名字要在 `model_config.yaml` 里注册，写错时 `/chat` 返回 503。适合给改写配一个更快、不带思考过程的模型，见下文「改写模型」。 |
| `RAG_EMBEDDING_MODEL` / `RAG_CHAT_MODEL` / `RAG_RERANK_MODEL` | 可选，逻辑模型名，默认 `bge-m3` / `chat-default` / `rerank-default`，需与配置里的 `model_name` 一致。 |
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
uv run uvicorn api.admin.app:app --port 8000
# curl --noproxy '*' -s http://127.0.0.1:8000/health
# 首次初始化首位管理员（交互式，密码隐藏输入；用户表非空则拒绝）：
# uv run python -m rag_agent.identity
```

启动时自动执行库内迁移（`ingest_bge_m3_1024.documents` / `chunks` / `schema_migrations`），可重复启动；若该 schema 里是旧版结构会报错并要求先清理。启动时还会把上次 worker 异常中断遗留的 `queued` / `processing` 文档置为 `failed`。

前端 `frontend/` 的 Vite 代理把 `/api` 转发到 8000 并去掉前缀；接口同时挂在根路径和 `/api` 下。

## 接口

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 健康检查，匿名可用。 |
| `POST /auth/login` | JSON 登录，需 `Origin` 白名单与 `X-Nexa-Request: 1`。成功设置 HttpOnly Cookie。 |
| `GET /auth/me` | 当前登录用户与 CSRF 令牌。 |
| `POST /auth/logout` | 退出当前登录，返回 204。 |
| `GET /settings` | 知识库设置（只读）、文档数、块数、状态计数、是否有任务在执行。 |
| `GET /documents` | 文档列表，支持 `status`、`page`、`page_size`。 |
| `POST /documents` | 上传 PDF（multipart：`file`，可选 `title`、`category`）。只收 PDF，校验魔数与大小，按内容 SHA256 去重（重复返回 409）。 |
| `GET /documents/{id}` | 文档详情。 |
| `PATCH /documents/{id}` | 修改 `title` / `category`。只改 `documents` 表，检索与块预览时再回填，无需重新向量化。 |
| `DELETE /documents/{id}` | 先删向量库里的块，再删文档记录与文件；`queued` / `processing` 时返回 409。 |
| `POST /documents/process` | 请求体 `{"doc_ids": [...]}`，202 返回并按需启动一个 worker 逐份处理；已有任务在执行返回 409，不排队。 |
| `GET /documents/{id}/chunks` | 块预览，分页。 |
| `POST /search` | 调试检索：只返回 top_k 块、分数、元数据，不做问答。请求体 `mode`：`vector`（默认）、`bm25`、`hybrid`（向量 + BM25，RRF 融合）。 |

| `POST /chat` | 智能问答，SSE。需登录。请求体仅 `question`、可选 `category`、续问时的 `session_id`；省略 ID 才新建。公开事件只有 `meta` / `token` / `reset` / `done` / `error`，引用不含分数或内部 ID。需要 chat 模型，未配置返回 503。 |
| `GET /chat/sessions` | 当前账号的会话列表与用量合计。 |
| `GET /chat/sessions/{session_id}/messages` | 本人会话历史。非本人或不存在为 404。 |
| `GET /chat/sessions/{session_id}/usage` | 本人会话用量。 |
| `DELETE /chat/sessions/{session_id}` | 删除本人空闲会话。忙时 409，完成后 204。 |
| `GET /chat/usage/stats` | 管理员：全局用量，只统计仍可见的个人会话。 |
| `GET /chat/traces/{trace_id}` | 管理员查看本人轨迹。员工 403，他人轨迹 404。 |
| `GET/POST /users` 等 | 管理员开户、启停、改角色、重置密码。没有自助注册。 |

文档状态：`pending`（已上传）→ `queued` → `processing` → `ok` / `failed`。

## 问答 Agent（LangGraph）

`rag_agent/agent/` 用 LangGraph 编排问答图，图定义在 `graphs/rag_qa.py`。分支按职责拆开：`planning/` 负责理解与校验，`tools/` 负责取证动作，`nodes/` 按旁路 / Standard / Adaptive / Agentic 分文件。

```
initialize → fast_route
  ├ chitchat → reply_chitchat → format_response
  ├ out_of_scope → reply_fixed → format_response
  └ knowledge_qa → plan_request 或 prepare_standard
        ├ standard → dense/sparse → fusion → rerank → evaluate_retrieval
        ├ adaptive → execute_adaptive → evaluate_adaptive
        └ agentic → execute_agentic
              → assemble_context → generate_answer → validate_answer → quality_gate
```

- 寒暄、超范围、证据不足走固定/轻量回复，不进入引用强校验。
- 简单 lookup 且无历史走 Standard；需要改写或规划时一次结构化输出得到需求与计划。`mode=agentic` 但 `needs_iteration=false` 时降到 Adaptive。
- Adaptive 并行执行计划动作，失败只重试缺失路。Agentic 通过白名单工具调用同一套检索与文档查询。
- 证据门：开启 Rerank 时看 rerank 分，否则向量分与高置信 BM25 取或。Standard 证据不足时放宽召回并改回原问题，最多重试一次。
- 答案校验：引用编号存在，且带引用的结论需能被对应原文支持。
- 轨迹在发出 `done` 之后落库；落库失败不影响已经返回的回答。

### 改写模型

需要规划时，`plan_request` 会一次产出改写、信息需求和取证计划。有对话历史时一定会走这一步。想让它更快，可以在 `model_config.yaml` 里另注册一个逻辑模型，再用 `RAG_REWRITE_MODEL` 指向它。例如对带思考过程的 deepseek，注册一个同一部署、关闭思考的变体：

```yaml
- model_name: rewrite-fast
  litellm_params:
    model: openai/deepseek-v4.1-flash-1017
    api_base: https://…/v1
    api_key: os.environ/DEEPSEEK_API_KEY
    extra_body: {thinking: {type: disabled}}   # 关闭思考，改写约 0.8s
```
```
RAG_REWRITE_MODEL=rewrite-fast
```

聊天模型、分类、作答不受影响，仍用 `RAG_CHAT_MODEL`。注意 `extra_body` 是 DeepSeek 的参数，不要加到同名里还有 OpenAI 部署的逻辑模型上。

## LangSmith 追踪（可选）

默认关闭。在 `backend/.env` 里设置 `LANGSMITH_TRACING=true` 和 `LANGSMITH_API_KEY` 即可开启（项目名默认 `nexa-agent`，用 `LANGSMITH_PROJECT` 改；私有部署用 `LANGSMITH_ENDPOINT`），重启后端生效。已在进程环境里的同名变量优先于 `.env`。

- 每次 `/chat` 是一条 `rag_qa` 运行，15 个节点是它的子运行；聊天与重排调用（走的是 LiteLLM，不是 LangChain）被包成 `llm` / `tool` 子运行，带输入输出、耗时、token 用量。
- 运行的 metadata 带 `session_id`、`request_id`、`user_id`、`category`：同一会话的多轮会归成 LangSmith 的一个 Thread；`request_id` 与 `agent_traces.request_id` 对得上，可以从本地轨迹找到 LangSmith 里的那次运行。
- 开启后问题、检索原文、答案都会发往 LangSmith；只想保留结构和耗时就设 `LANGSMITH_HIDE_INPUTS=true`、`LANGSMITH_HIDE_OUTPUTS=true`。
- 开了追踪却没有 API key 时自动关闭并在日志里告警；上报失败只会打日志，不影响问答。本地 `agent_traces` 照常写，两者互不依赖。

## worker

入库：全局同一时刻只有一个 worker，进程为 `python -m worker.ingestion`，由 API 在触发处理后按需启动。它加载一次模型，循环处理所有 `queued` 文档，某份失败只标记该份并继续，处理完退出。互斥靠 PostgreSQL advisory lock（进程崩溃自动释放）。重新处理已有文档是「删旧写新」：先完成解析与向量化，再 `vector_store.delete(doc_id)` 并写入新块。向量化失败时旧块不受影响；删除与写入之间失败不做补偿，文档标记 `failed`，修复后重新处理即可。

评测：`python -m worker.evaluation` 只负责取 LangSmith 数据集、跑问答图、上报 experiment。规则检查、正确性裁判和 RAGAS 指标在 `rag_agent.evaluation`。同一次实验会同时写入规则分、correctness 和 RAGAS 分，便于组合验证。RAGAS 的模型调用仍走 `model_gateway`。评测进程之间不互斥，可用 `--shard` / `--shards` 横向扩展；第一片打印实验名后，其余进程加 `--experiment` 写入同一实验。每个进程会各自加载一份 BGE-M3。`--no-ragas` 可关掉 RAGAS。体系说明见 [docs/evaluation.md](../docs/evaluation.md)。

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

入库与检索都按 LlamaIndex 的标准组件组织（代码在 `src/rag_agent/rag/`）：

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
