# 开发指南

本文说明如何在本机把 nexa-agent 跑起来：环境要求、一次性准备、启动步骤、日常开发命令、测试、评测与常见问题。项目介绍与架构见 [README](../README.md)，后端接口与环境变量全表见 [backend/README.md](../backend/README.md)。

## 1. 开发流程总览

1. 安装工具：uv、Node.js、PostgreSQL（第 2 节）
2. 准备 PostgreSQL：建库并安装 `vector` 扩展（3.2）
3. 准备 BGE-M3 权重：放到 `models/BAAI/bge-m3`（3.3、3.4）
4. 配置 `backend/.env` 和 `model_config.yaml`（3.5、3.6）
5. 安装后端依赖：`uv sync --extra local`（4.1）
6. 启动后端：`uvicorn`，端口 8000（4.1）
7. 启动前端：`npm run dev`，端口 5173（4.2）
8. 上传 PDF → 处理 → 问答（4.3）
9. 改代码 → lint / 测试（第 5 节）
10. 可选：LangSmith 追踪与批量评测（第 6 节）

## 2. 环境要求

| 依赖 | 版本 / 要求 | 说明 |
|---|---|---|
| macOS / Linux | — | 当前主要在 macOS（Apple Silicon，可用 MPS 加速 embedding）上开发 |
| [uv](https://docs.astral.sh/uv/) | 最新版 | Python 包与虚拟环境管理，Python 3.12 由 `backend/.python-version` 指定，uv 会自动拉取 |
| Python | 3.12 | 不要用系统自带的旧版本，交给 uv 管理 |
| Node.js | 22 LTS 及以上 | 前端 Vite 8 / React 19，包管理器统一用 **npm**（仓库里的 `pnpm-lock.yaml` 不使用） |
| PostgreSQL | 14+，带 `pgvector` 扩展 | 库由人创建并安装扩展，程序只检查不创建 |
| 磁盘 | 约 3 GB | BGE-M3 权重约 2 GB，加上 `torch` 等依赖 |
| 内存 | 8 GB 以上 | 入库 worker 与 API 各自会加载一份 BGE-M3 |
| 模型供应商密钥 | 至少一个 Chat 模型 | 如 DeepSeek、阿里云百炼；Reranker 可选 |
| LangSmith 账号 | 可选 | 仅追踪与评测时需要 |

> 没有模型密钥也可以跑 lint 和 `tests/unit`、`tests/integration`（测试用 FakeEmbedder，chat 用 mock），但无法真实问答。

## 3. 一次性准备

### 3.1 获取代码

```bash
git clone <仓库地址> nexa-agent
cd nexa-agent
```

### 3.2 准备 PostgreSQL 与 pgvector

以 macOS + Homebrew 为例：

```bash
brew install postgresql@17 pgvector
brew services start postgresql@17
```

创建库并安装扩展（**必须由人执行**，应用的 DDL 不会 `CREATE EXTENSION`）：

```bash
createdb enterprise-rag
psql enterprise-rag -c 'CREATE EXTENSION IF NOT EXISTS vector;'
```

`DATABASE_URL` 示例（本机 Unix socket，免密码）：

```
DATABASE_URL=postgresql:///enterprise-rag?host=/tmp
```

> socket 目录取决于你的安装方式，用 TCP 连接时写成 `postgresql://user:password@localhost:5432/enterprise-rag`。
> 表结构在后端启动时自动迁移，运行时 schema 固定为 `ingest_bge_m3_1024`，无需手工建表。

### 3.3 准备 BGE-M3 权重

embedding 默认在进程内运行本地 BGE-M3，运行时**只从本地路径加载，不联网下载**。权重放到仓库根的 `models/` 下（不是 `backend/`，也不要和代码包 `rag_agent/models/` 混淆）：

```
nexa-agent/models/BAAI/bge-m3/
├── config.json
├── modules.json
├── pytorch_model.bin
├── tokenizer.json
├── sentencepiece.bpe.model
└── 1_Pooling/ ...
```

可用 Hugging Face 或 ModelScope 下载，例如：

```bash
pip install -U huggingface_hub
huggingface-cli download BAAI/bge-m3 --local-dir models/BAAI/bge-m3
```

`models/` 与 `data/` 都已被 `.gitignore`，不会入库。

### 3.4 准备数据目录

`RAG_DATA_DIR` 指向的目录必须**已存在**，上传的 PDF 保存在 `$RAG_DATA_DIR/uploads/<doc_id>.pdf`。仓库根的 `data/` 即可：

```bash
mkdir -p data
```

`data/rag-materials/` 里有示例资料（北大荒、兴化股份的公开制度 PDF，285 份，详见该目录的 README），可以直接用来上传测试。

### 3.5 配置 `backend/.env`

```bash
cd backend
cp .env.example .env
```

按本机情况修改。**必填**项：

| 变量 | 说明 |
|---|---|
| `DATABASE_URL` | 见 3.2 |
| `RAG_DATA_DIR` | `data/` 的**绝对路径**，需已存在 |
| `RAG_MODEL_CACHE` | `models/` 的**绝对路径**，下面要有 `BAAI/bge-m3` |
| `RAG_KB_NAME` | 知识库名称，后台展示用 |
| `RAG_SPLITTER_PROFILE` | `auto`（推荐）/ `articles` / `sections` / `generic` |
| `RAG_TRUSTED_ORIGINS` | 可选，浏览器 Origin 白名单。本机开发缺省含 `http://localhost:5173` |
| `RAG_APP_ENV` / `RAG_AUTH_COOKIE_SECURE` | 可选。开发默认非安全 Cookie；生产必须 HTTPS 并启用安全 Cookie |

要使用问答（`/chat`）还需要：

| 变量 | 说明 |
|---|---|
| `RAG_MODEL_CONFIG` | `backend/model_config.yaml` 的绝对路径，没配时 `/chat` 返回 503 |
| `DEEPSEEK_API_KEY` 等 | 在 `model_config.yaml` 里用 `os.environ/NAME` 引用的密钥，值写在 `.env` 里 |

常用可选项：

```bash
RAG_CHAT_MODEL=chat-default            # 逻辑模型名，对应 model_config.yaml 的 model_name
RAG_REWRITE_MODEL=rewrite-fast         # 问题改写单独用更快的模型，不设则沿用 chat 模型
RAG_AGENT_RERANK=true                  # 融合后用 Reranker 重排（需配置 rerank 模型）
RAG_RERANK_MODEL=rerank-default
RAG_AGENT_EVIDENCE_THRESHOLD=0.6       # 证据充分阈值
RAG_BM25_TOKENIZER=jieba               # bigram（默认）| jieba
RAG_EMBED_DEVICE=auto                  # auto | mps | cpu

# LangSmith（默认关闭）。开启后问题与检索原文会发往 LangSmith
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2_...
LANGSMITH_PROJECT=nexa-agent
```

完整变量表见 [backend/README.md「环境变量」](../backend/README.md#环境变量)。`backend/.env` 已被 gitignore，**不要提交**任何密钥。

### 3.6 配置模型接入 `model_config.yaml`

```bash
cp model_config.example.yaml model_config.yaml   # 仍在 backend/ 下
```

编辑 `model_config.yaml`，至少保证有一个与 `RAG_CHAT_MODEL` 同名的 chat 模型。写法沿用 LiteLLM proxy 的 `config.yaml`，最小示例：

```yaml
model_list:
  - model_name: chat-default
    litellm_params:
      model: deepseek/deepseek-chat
      api_key: os.environ/DEEPSEEK_API_KEY

router_settings:
  num_retries: 2
  timeout: 60
```

然后在 `.env` 里设置 `RAG_MODEL_CONFIG=/绝对路径/nexa-agent/backend/model_config.yaml`。该文件可能包含供应商地址，已被 gitignore。

## 4. 运行项目

### 4.1 安装后端依赖并启动

所有 uv / pytest / ruff 命令只在 `backend/` 下运行，仓库根没有 Python 项目。

```bash
cd backend
uv sync --extra local        # 含 torch / sentence-transformers，真实 BGE-M3 必需
uv run uvicorn api.admin.app:app --port 8000
```

验证：

```bash
curl --noproxy '*' -s http://127.0.0.1:8000/health
```

启动时会自动完成：库内迁移、把上次异常中断遗留的 `queued / processing` 文档置为 `failed`。入库 worker 不需要手工启动，由 API 在触发「处理」时按需拉起（`python -m worker.ingestion`）。

> 注意：之后若执行不带 `--extra local` 的 `uv sync`，会把 torch 等从 `.venv` 卸掉，worker 与 `/search` 将起不来。改依赖后请始终用 `uv sync --extra local`。

### 4.2 安装前端依赖并启动

```bash
cd frontend
npm ci
npm run dev                  # http://localhost:5173
```

Vite 把 `/api/*` 代理到 `http://localhost:8000` 并去掉前缀。首次使用先在 `backend/` 执行 `uv run python -m rag_agent.identity` 初始化首位管理员，再用登录名和密码进入。会话靠 HttpOnly Cookie，前端内存保存 CSRF。

### 4.3 端到端体验

```mermaid
sequenceDiagram
    actor Dev as 开发者
    participant FE as 前端 :5173
    participant API as 后端 :8000
    participant WK as 入库 worker
    participant PG as PostgreSQL

    Dev->>FE: 使用管理员账号登录
    Dev->>FE: 「文档管理」上传 PDF
    FE->>API: POST /documents
    API->>PG: documents.status = pending
    Dev->>FE: 勾选文档 → 处理
    FE->>API: POST /documents/process
    API->>WK: 拉起子进程
    WK->>PG: 切分 + 向量化 → data_chunks，status = ok
    Dev->>FE: 「检索调试」验证 vector / bm25 / hybrid
    Dev->>FE: 「智能问答」提问
    FE->>API: POST /chat（SSE）
    API-->>FE: 精简 SSE（meta / token / done）+ 引用
```

1. 「文档管理」上传 PDF（只收 PDF，按内容 SHA256 去重，重复返回 409）。
2. 勾选文档点「处理」。同一时刻全局只有一个 worker，已有任务时再触发返回 409，不排队；首次加载 BGE-M3 较慢。
3. 状态变为 `ok` 后，可在「块预览」检查切分结果，在「检索调试」对比 `vector / bm25 / hybrid`。
4. 在「智能问答」提问，可看到流式答案和引用来源；管理员可另查本人执行轨迹。同一会话支持多轮。

接口调试需先登录拿到 Cookie 与 CSRF，不能再用共享 Bearer。登录示例：

```bash
curl --noproxy '*' -c /tmp/nexa.ck -b /tmp/nexa.ck \
  -H 'Origin: http://localhost:5173' \
  -H 'X-Nexa-Request: 1' \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"..."}' \
  http://127.0.0.1:8000/auth/login
```

## 5. 日常开发

### 5.1 代码改动检查

```bash
# 后端（backend/ 下）：改动前后各跑一遍
uv run ruff check .
uv run ruff format --check .
uv run pytest

# 前端（frontend/ 下）：改动必须全部通过
npm run lint
npm run typecheck
npm run build
```

仓库的 `.cursor/hooks` 会在 Cursor 里于会话结束时对改动过的 Python 文件自动跑 ruff。

### 5.2 测试分层

| 命令 | 范围 | 依赖 |
|---|---|---|
| `uv run pytest tests/unit` | 单元测试（切分、清洗、检索融合、Agent 图、生成校验等） | 无外部依赖 |
| `uv run pytest tests/integration` | 集成测试（接口、迁移、入库、`/chat`） | 本机 PostgreSQL + `vector`；未设 `DATABASE_URL` 时自动 skip |
| `uv run pytest -m model -s tests/model` | 真实 BGE-M3 近义召回等 | `uv sync --extra local` + 本地权重 + 已入库的 `ingest_bge_m3_1024`；默认不跑，只读该 schema |

- 集成测试只使用带随机后缀的 `ingest_test_*` 临时 schema（注入 FakeEmbedder 与进程内 worker），结束后自动删除，不触碰 `ingest_bge_m3_1024`。
- 沙箱环境里连 `/tmp` 下的 PostgreSQL socket 会被拒，需放开权限。
- 对话相关的集成测试数据会写进业务 schema 的 `checkpoints*` 与 `agent_traces` 表。

### 5.3 代码放哪里

| 想做的事 | 位置 |
|---|---|
| 新增 / 修改 HTTP 接口 | `backend/src/api/admin/routers/`（按领域拆分），依赖在 `deps.py` |
| 新增应用或后台进程 | `backend/src/api/<name>/` 或 `backend/src/worker/<name>/`，只依赖 `rag_agent` |
| 调整问答流程 | `rag_agent/agent/graphs/rag_qa.py`（连线）、`nodes/`（节点）、`routers/`（分支）、`state.py`（状态） |
| 调整切分 / 清洗 | `rag_agent/rag/ingestion/` |
| 调整检索 / 融合 | `rag_agent/rag/retrieval/` |
| 调整提示词 / 答案校验 | `rag_agent/rag/generation/` |
| 调整评测规则 / 裁判 / RAGAS | `rag_agent/evaluation/` |
| 接入新模型或供应商 | 改 `model_config.yaml`，业务代码只用逻辑模型名；不要绕过 `model_gateway` |
| 数据库结构变更 | `rag_agent/infrastructure/db/migrate.py` 加迁移，启动时自动执行 |
| 前端新增页面 | `frontend/src/routes.tsx` 加一项，接口调用统一走 `src/lib/api.ts` |

### 5.4 必须遵守的约定

- 不提交密钥、`.env`、模型权重；默认分支 `main`。
- 模型调用统一经 `model_gateway`；Chat / Reranker 只能走 LiteLLM。
- `build_vector_store` 在构造时就初始化 `PGVectorStore`（建表、建索引），它的惰性初始化不是线程安全的，Agent 的向量路与 BM25 路并行时会撞车，不要改回惰性。
- 删除或重建 `ingest_bge_m3_1024` 里的数据前，先列出将删除的对象并获得确认。
- 文件换行保持原样（LF / CRLF 混用），避免整文件 diff。
- 用 `curl` / `httpx` 访问 localhost 时，若系统设了代理会返回 502，加 `--noproxy '*'` 或 `trust_env=False`。

## 6. 观测与评测

### 6.1 执行轨迹

- 每次问答的节点耗时、摘要与聊天模型 Token 用量写入 `agent_traces` 表，可通过 `GET /chat/traces/{trace_id}` 查看；`done` 事件里带 `trace_id`。
- 会话历史：`GET /chat/sessions/{session_id}/messages`。会话用量：`GET /chat/sessions/{session_id}/usage`。用量看板：`GET /chat/usage/stats`。

### 6.2 LangSmith 追踪（可选）

在 `backend/.env` 设置 `LANGSMITH_TRACING=true` 与 `LANGSMITH_API_KEY` 后重启后端。每次 `/chat` 是一条 `rag_qa` 运行，15 个节点是其子运行；同一 `session_id` 会归为一个 Thread。只想保留结构和耗时，把 `LANGSMITH_HIDE_INPUTS` / `LANGSMITH_HIDE_OUTPUTS` 设为 `true`。

### 6.3 批量评测

评测体系、指标含义与 RAGAS 执行流程见 [evaluation.md](evaluation.md)。

评测在进程内构造与 `/chat` 同一张图，**不需要先启动 API**，但需要：PostgreSQL 中已入库资料、`uv sync --extra local`、聊天模型配置、`LANGSMITH_API_KEY`。规则检查、裁判与 RAGAS 指标在 `rag_agent.evaluation`，worker 只负责取数、跑问答、上报 LangSmith。同一次实验会同时给出规则分、correctness 和 RAGAS 分。评测进程之间不互斥，可以按分片横向扩展。

1. 把 `dataset/kb_qa_testset_100.csv` 在 LangSmith 里导入为数据集 `kb_qa_testset_100`（输入列 `Inputs`，参考输出列 `Reference Outputs`）。
2. 运行：

```bash
cd backend
uv run python -m worker.evaluation --limit 5      # 先小跑几条
uv run python -m worker.evaluation                # 跑完整数据集
```

3. 多进程分片时，先启动一片并记下打印出的实验名，其余进程写入同一实验：

```bash
uv run python -m worker.evaluation --shard 0 --shards 4
uv run python -m worker.evaluation --shard 1 --shards 4 --experiment <实验名>
```

每个评测进程会各自加载一份 BGE-M3。

可信问答固定评测集只做结构校验，不需要数据库、客户资料或聊天模型：

```bash
cd backend
uv run python -m rag_agent.evaluation.trusted_qa
```

常用参数：

| 参数 | 说明 |
|---|---|
| `--dataset` | LangSmith 数据集名，默认 `kb_qa_testset_100` |
| `--offset N` | 跳过前 N 条；分片时作用在该分片内 |
| `--limit N` | 只跑 N 条 |
| `--shard` / `--shards` | 当前分片编号与分片总数，多进程横向扩展时一起用 |
| `--prefix` | experiment 名称前缀，默认 `rag-qa` |
| `--experiment` | 写入已有 experiment，供其余分片汇合 |
| `--concurrency` | 单进程内并发问题数，默认 2 |
| `--judge-model` | 裁判模型（逻辑名），默认同聊天模型 |
| `--no-judge` | 不跑 `correctness` |
| `--no-ragas` | 不跑 RAGAS 指标 |
| `--keep-sessions` | 保留评测产生的会话与轨迹（默认跑完删除） |

结果到 LangSmith → Datasets & Experiments 查看。一次完整结果的截图见 [README「评测结果」](../README.md#评测结果)。

本地事实核验不依赖 LangSmith、业务库或 BGE-M3。固定候选与真实生成的完整命令：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/before-fixed.md
uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/before-live.md
```

多分支质量基线（强制 standard / adaptive / agentic，写出 Markdown 与同名 JSON）：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode multi-branch --report ../docs/req/10/reports/baseline.md
# 复跑核对：规则得分与基线不一致时按分支与样本 id 打印差异，退出码 1
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode multi-branch --report /tmp/baseline-rerun.md --compare ../docs/req/10/reports/baseline.json
```

未配置可用 `RAG_MODEL_CONFIG` 时，真实生成命令退出码为 0，并在 `docs/req/8/reports/before.md` 的「真实生成」节写明跳过。before 报告继续作为对照，后续改造不得覆盖它们。第 3 个 PR 的 after 报告使用同一数据集。

第 2 个 PR 规则强化后的固定候选命令：

```bash
cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-pr2-fixed.md
```

第 3 个 PR（语义裁判与高风险验证后输出）的固定候选与真实生成命令：

```bash
cd backend
env -u LANGSMITH_API_KEY uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate --report ../docs/req/8/reports/after-fixed.md
uv run python -m worker.evaluation --local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent --report ../docs/req/8/reports/after-live.md
```

两次运行会汇总到 `docs/req/8/reports/after.md`（含「固定候选」「真实生成」「对比」三节），不改写 before 与 after-pr2 报告。未配置 `RAG_MODEL_CONFIG` 时真实生成退出码为 0，报告写明跳过。高风险问题词表、裁判模型与单次超时由 `RAG_HIGH_RISK_KEYWORDS`、`RAG_JUDGE_MODEL`、`RAG_JUDGE_TIMEOUT_SECONDS` 配置，默认策略见 `backend/.env.example`。


## 7. 常见问题

| 现象 | 原因与处理 |
|---|---|
| 启动报 `vector` 扩展缺失 | 库里没装扩展，执行 `CREATE EXTENSION vector;`（程序不会自己建） |
| 启动报 `RAG_DATA_DIR` / `RAG_MODEL_CACHE` 路径不存在 | 这两项必须是已存在目录的绝对路径 |
| 报找不到 BGE-M3 | 权重必须在 `$RAG_MODEL_CACHE/BAAI/bge-m3`，运行时不会联网下载 |
| 处理文档后一直 `failed` / worker 起不来 | 多半 `.venv` 里没有 torch：执行 `uv sync --extra local` |
| 启动报旧版 schema 结构，要求先清理 | `ingest_bge_m3_1024` 里是旧结构；清理前先列出对象并确认，不要直接删 |
| `/chat` 返回 503 | 未配置 `RAG_MODEL_CONFIG`，或 `RAG_CHAT_MODEL` / `RAG_REWRITE_MODEL` 在 `model_config.yaml` 里没有同名 `model_name` |
| 触发处理返回 409 | 已有 worker 在运行，等其结束再触发 |
| 删除文档返回 409 | 文档处于 `queued / processing`，等处理完成 |
| `curl localhost` 返回 502 | 系统代理干扰，加 `--noproxy '*'` |
| 前端请求 401 | 未登录、登录过期、账号被停用或密码已重置；重新登录 |
| 前端请求连不上后端 | 确认后端在 8000 端口；Vite 的 `/api` 代理目标是 `localhost:8000` |
| 重排失败 | 不会中断问答，会自动降级为不重排，轨迹里标 `degraded`；检查 rerank 模型配置 |
| LiteLLM 真实供应商报错 | LiteLLM 部分只离线测过（chat 用 `mock_response`），配好真实模型后需要自己跑通一次 |

## 8. 相关文档

- [README](../README.md)：项目介绍、系统架构、Agent 流程
- [backend/README.md](../backend/README.md)：环境变量全表、HTTP 接口、检索方式、模型接入、worker
- [frontend/README.md](../frontend/README.md)：前端结构与联调
- [docs/requirements/](requirements/README.md)：需求、决策与验收记录
- [AGENTS.md](../AGENTS.md)：协作约定与易踩的坑
