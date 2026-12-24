# nexa-agent

An extensible enterprise AI Agent framework.

nexa-agent 是一个面向企业的 **RAG 知识库问答系统**，同时也是一个 RAG / Agent 的学习工作区。当前主线由三部分组成：

- **知识库管理后台**：上传 PDF，经解析、清洗、切分、向量化后写入 PostgreSQL + pgvector；提供文档管理、检索调试。
- **问答 Agent**：基于 LangGraph 的 15 节点问答图，混合检索（向量 + BM25）、可选重排、证据评估、答案校验，流式输出带引用的答案。
- **评测与观测**：本地执行轨迹（`agent_traces`）、可选 LangSmith 追踪，以及基于 LangSmith 数据集的批量评测。

> 如何在本机把项目跑起来：见 **[开发指南（docs/development.md）](docs/development.md)**。

## 核心能力

| 能力 | 说明 |
|---|---|
| 文档入库 | PDF → 清洗 → 按「第X条 / 一、/ 通用」自动选择切分策略 → BGE-M3（1024 维）向量化 → pgvector |
| 混合检索 | 向量检索 + 中文 BM25，RRF 融合，可选 Reranker 重排 |
| 问答 Agent | 意图识别、问题改写、检索计划、证据评估、引用校验、失败重试与降级，多轮会话记忆 |
| 模型接入 | `model_gateway` 统一 Chat / Embedding / Reranker，底层为进程内 LiteLLM Router，可配多部署、重试、降级 |
| 可观测 | 每次问答的节点轨迹落库，LangSmith 可选追踪 |
| 评测 | 100 条问答测试集，规则评估器 + LLM 裁判 + RAGAS，结果见下文「评测结果」 |

## 系统架构

```mermaid
flowchart LR
    User([用户 / 管理员]) --> FE

    subgraph FE["frontend · React 管理后台"]
        direction TB
        P1[智能问答]
        P2[文档管理]
        P3[检索调试]
        P4[概览]
    end

    FE -- "HTTP / SSE · Bearer Token<br/>(/api 由 Vite 代理)" --> API

    subgraph APP["应用层 backend/src"]
        direction TB
        API["api.admin<br/>FastAPI"]
        WK["worker.ingestion<br/>文档入库进程"]
        EV["worker.evaluation<br/>LangSmith 评测"]
    end

    API -- "按需拉起<br/>(全局仅 1 个)" --> WK

    subgraph LIB["领域库 rag_agent"]
        direction TB
        AG["agent<br/>LangGraph 问答图"]
        RAG["rag<br/>ingestion · retrieval · generation"]
        KN["knowledge<br/>documents 表 · 入库任务"]
        MG["model_gateway<br/>Chat · Embedding · Reranker"]
        INF["infrastructure<br/>db · 存储 · 本地 BGE-M3"]
        OBS["observability<br/>traces · LangSmith"]
        EVL["evaluation<br/>规则检查 · 裁判"]
    end

    API --> AG
    API --> RAG
    WK --> KN
    WK --> RAG
    EV --> AG
    EV --> EVL
    EVL --> MG
    AG --> RAG
    AG --> MG
    AG --> OBS
    RAG --> MG
    RAG --> INF
    KN --> INF

    subgraph EXT["外部依赖"]
        direction TB
        PG[("PostgreSQL + pgvector<br/>schema: ingest_bge_m3_1024")]
        FS[/"data/uploads<br/>原始 PDF"/]
        BGE[["本地 BGE-M3 权重<br/>models/BAAI/bge-m3"]]
        LLM{{"LLM / Rerank 供应商<br/>DeepSeek · 百炼 · OpenAI …"}}
        LS{{"LangSmith（可选）"}}
    end

    INF --> PG
    INF --> FS
    INF --> BGE
    MG -- "LiteLLM Router" --> LLM
    OBS --> LS
    AG -. "checkpointer / traces" .-> PG
```

分层约定：

- `api/`、`worker/` 是应用层，只依赖领域库 `rag_agent`；新增应用或 worker 就在对应目录下加子包。
- `rag_agent` 内部依赖方向：`knowledge → rag → model_gateway / infrastructure → models / config`。
- 所有模型调用都经 `model_gateway`；业务代码只认**逻辑模型名**（如 `chat-default`），具体供应商由 `model_config.yaml` 决定。

### 数据存储

同一个 PostgreSQL 库就是一个知识库，业务表都在固定 schema `ingest_bge_m3_1024` 内，启动时自动迁移：

| 对象 | 用途 |
|---|---|
| `documents` | 文档元数据、状态机（`pending → queued → processing → ok / failed`）、标题与类别 |
| `data_chunks` | 向量表，由 LlamaIndex `PGVectorStore` 创建，HNSW 余弦索引 |
| `agent_traces` | 每次问答的节点执行轨迹（耗时、摘要、降级标记、聊天模型 Token 用量） |
| `checkpoints*` | LangGraph Postgres checkpointer，按 `session_id` 保存多轮会话 |
| `schema_migrations` | 迁移版本 |

## 文档入库流程

在管理后台上传 PDF 后，点击「处理」，由 API 按需拉起 **唯一的** 入库 worker（PostgreSQL advisory lock 互斥，已有任务时返回 409）。

```mermaid
flowchart LR
    U[上传 PDF] --> V{"校验<br/>PDF 魔数 / 大小 / SHA256 去重"}
    V -- 重复 --> X409[409]
    V -- 通过 --> D[("documents<br/>status = pending")]
    D --> T["点击「处理」<br/>status = queued"]
    T --> W[worker 启动<br/>加载一次 BGE-M3]
    W --> R["PdfReader<br/>每页一个 Document"]
    R --> C["PageCleaner<br/>清洗 / 跨页处理"]
    C --> S["LegalNodeParser<br/>articles · sections · generic"]
    S --> E["BGE-M3 向量化<br/>1024 维"]
    E --> VS[("data_chunks<br/>pgvector + HNSW")]
    VS --> OK["status = ok"]
    R & C & S & E -. 失败 .-> F["status = failed<br/>继续处理下一份"]
```

## Agent 流程

问答走 `POST /chat`（SSE 流式），图定义在 `backend/src/rag_agent/agent/graphs/rag_qa.py`，节点实现在 `agent/nodes/`，分支判断在 `agent/routers/`。

```mermaid
flowchart TD
    Q([问题]) --> init[initialize]
    init --> route{fast_route}

    route -- chitchat --> light[reply_chitchat] --> fmt
    route -- out_of_scope --> fixed[reply_fixed] --> fmt
    route -- "简单 lookup" --> stdplan[prepare_standard]
    route -- "需规划" --> plan[plan_request]

    stdplan --> mode{mode}
    plan --> mode
    mode -- standard --> dense[dense_retrieval]
    mode -- standard --> sparse[sparse_retrieval]
    dense --> fusion[fusion]
    sparse --> fusion
    fusion --> rerank[rerank]
    rerank --> eval{evaluate_retrieval}
    eval -- 重试一次 --> stdplan
    eval -- 拒答 --> fixed
    eval -- 充足 --> ctx[assemble_context]

    mode -- adaptive --> adp[execute_adaptive] --> eval2{evaluate_adaptive}
    eval2 -- 只重试缺失路 --> adp
    eval2 -- 拒答 --> fixed
    eval2 -- 充足或部分可答 --> ctx

    mode -- agentic --> agt[execute_agentic]
    agt -- 拒答 --> fixed
    agt -- 有证据 --> ctx

    ctx --> gen[generate_answer]
    gen --> validate[validate_answer]
    validate --> gate{quality_gate}
    gate -- 重生成 --> gen
    gate -- 通过或兜底 --> fmt[format_response]
    fmt --> persist[persist_trace]
    persist --> Z([done])
```

要点：

- **分支拆开**：旁路、Standard、Adaptive、Agentic 各走自己的节点，生成与校验共用。
- **并行检索**：Standard 下向量路与 BM25 路并行，都完成后才融合。
- **证据不足拒答**：不足时先放宽召回并改回原问题重试一次；仍不足则不调用作答模型，直接拒答。
- **答案校验**：必须有引用，引用编号存在，且带引用的结论需能被对应原文支持。
- **降级而不中断**：快路由、规划、重排失败只在轨迹里标 `degraded`；只有生成失败才返回 `error` 事件。
- **会话记忆**：LangGraph Postgres checkpointer 按 `session_id` 保存历史，最近 8 条消息（4 轮）会进入提示词。
- 引用里的 `score` 是 RRF 融合分，不是相似度。

### SSE 事件时序

```mermaid
sequenceDiagram
    participant FE as 前端
    participant API as POST /chat
    participant G as LangGraph
    FE->>API: question, session_id?, category?
    API-->>FE: meta (request_id, session_id)
    API->>G: stream
    loop 每个节点
        G-->>API: 节点完成
        API-->>FE: node (状态 / 耗时 / 摘要)
    end
    G-->>API: 答案增量
    API-->>FE: token（可多次）
    opt 校验失败重新生成
        API-->>FE: reset（清掉草稿）
    end
    API-->>FE: done (response, trace_id, 耗时)
    Note over API,FE: 失败时发送 error (code, message)
```

## 评测结果

`worker.evaluation` 直接在进程内构造与 `/chat` 同一张图，用 LangSmith 数据集 `kb_qa_testset_100`（本地副本：`dataset/kb_qa_testset_100.csv`，100 条）批量评测。评估规则、裁判和 RAGAS 指标在 `rag_agent.evaluation`：`answered` / `has_citation` / `validation_passed` 为规则检查，`correctness` 由 LLM 裁判对照参考答案打 0~1 分；RAGAS 再补 `faithfulness`、`answer_relevancy`、`context_precision`、`context_recall`、`answer_correctness`。这些分数写进同一次 LangSmith 实验，做组合验证。评测进程可按 `--shard` / `--shards` 横向扩展。体系与 RAGAS 流程见 [docs/evaluation.md](docs/evaluation.md)。

2026-12-22 一次完整实验（100 / 100）：

| 指标 | 结果 |
|---|---|
| answered | 1.00 |
| correctness | 0.95 |
| has_citation | 0.97 |
| validation_passed | 1.00 |
| 延迟 P50 / P99 | 3.71s / 16.95s |

![LangSmith 评测实验](public/judge/langsmith-experiment-20261222.png)

> 该结果对应当时的模型与参数配置（`metadata` 已写入实验：聊天模型、改写模型、是否重排），换模型或参数后需重新评测。

## 目录结构

```
nexa-agent/
├── backend/                      # Python 后端（uv 项目，Python 3.12）
│   ├── src/
│   │   ├── api/admin/            # 管理后台 FastAPI 应用：app / deps / workers / routers
│   │   ├── worker/
│   │   │   ├── ingestion/        # 文档入库 worker：python -m worker.ingestion
│   │   │   └── evaluation/       # LangSmith 评测：python -m worker.evaluation
│   │   └── rag_agent/            # 领域库
│   │       ├── agent/            # LangGraph 问答 Agent（graphs / nodes / routers / state / runtime）
│   │       ├── rag/              # ingestion · retrieval · generation · adapters（LlamaIndex）
│   │       ├── model_gateway/    # Chat / Embedding / Reranker 统一入口（LiteLLM）
│   │       ├── models/           # 领域模型（注意：不是模型权重目录）
│   │       ├── knowledge/        # documents 表与入库任务
│   │       ├── document/         # 上传校验、文档 id
│   │       ├── infrastructure/   # 数据库迁移、文件存储、本地 BGE-M3
│   │       ├── observability/    # 日志、执行轨迹、LangSmith
│   │       ├── config/           # 配置加载
│   │       └── evaluation/       # 规则检查、正确性裁判与 RAGAS 指标
│   ├── tests/                    # unit / integration / model
│   ├── .env.example              # 环境变量示例
│   ├── model_config.example.yaml # 模型接入配置示例
│   └── README.md                 # 后端详细说明（环境变量、接口、检索、模型接入）
├── frontend/                     # React 19 + TS + Vite + Tailwind v4 + HeroUI v3（npm）
├── dataset/                      # 评测数据集（kb_qa_testset_100.csv、trusted_qa_v1.json）
├── docs/                         # 需求与决策（requirements/）、开发指南（development.md）
├── public/judge/                 # 评测结果截图
├── data/                         # 本地资料与上传文件（不入库）
├── models/                       # 本地模型权重（不入库）
├── .cursor/hooks/                # Cursor 钩子：编辑后记录文件、结束时对改动的 Python 文件跑 ruff
├── AGENTS.md                     # 协作约定与易踩的坑
├── LICENSE
└── README.md
```

## 技术栈

| 层 | 技术 |
|---|---|
| 前端 | React 19、TypeScript、Vite、Tailwind CSS v4、HeroUI v3、React Router 7 |
| 后端 | Python 3.12、FastAPI、uv、psycopg 3 |
| Agent | LangGraph（编排 + Postgres checkpointer） |
| RAG | LlamaIndex（读取 / 切分 / 检索 / 融合）、pgvector、jieba / bigram BM25 |
| 模型 | BGE-M3（本地 embedding）、LiteLLM Router（Chat / Rerank，DeepSeek、百炼等） |
| 观测评测 | LangSmith（可选）、`agent_traces` |

## 快速开始

完整步骤（环境要求、数据库准备、模型权重、环境变量、启动、测试、评测、常见问题）见 **[docs/development.md](docs/development.md)**。最短路径：

```bash
# 1. 后端（backend/ 下）：先按开发指南准备好 PostgreSQL、BGE-M3 权重、backend/.env、model_config.yaml
cd backend
uv sync --extra local
uv run uvicorn api.admin.app:app --port 8000

# 2. 前端（frontend/ 下，另开终端）
cd frontend
npm ci
npm run dev      # http://localhost:5173 ，/api 代理到 localhost:8000
```

首次使用先在 `backend/` 执行 `uv run python -m rag_agent.identity` 创建首位管理员，再打开页面登录。

## 更多文档

| 文档 | 内容 |
|---|---|
| [docs/development.md](docs/development.md) | 开发指南：环境、运行步骤、测试、评测、排错 |
| [docs/evaluation.md](docs/evaluation.md) | 评测体系：规则检查、正确性裁判、RAGAS 流程与组合验证 |
| [docs/docker.md](docs/docker.md) | Docker 部署：compose 一键拉起 db + backend + web |
| [backend/README.md](backend/README.md) | 后端：环境变量、HTTP 接口、检索方式、模型接入、worker、LangSmith |
| [frontend/README.md](frontend/README.md) | 前端：结构、约定、联调 |
| [docs/requirements/](docs/requirements/README.md) | 需求、决策、验收记录 |
| [AGENTS.md](AGENTS.md) | 协作约定与易踩的坑 |
