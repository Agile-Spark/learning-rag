# 知识库管理后台（OSS 触发）

状态：**已确认并已实现**（主人，2026-12-22；授权：当前分支 `main`、允许写本机 `enterprise-rag`、允许执行 Q10 清理；推送、PR、合并、发布未授权）。决定记录见 [decisions.md](decisions.md)，验收标准见 [acceptance.md](acceptance.md)；**与决定冲突时以 decisions.md 为准**。

## 背景

现状见 [ingest-xinghua](../ingest-xinghua/requirement.md)：摄取只能通过 CLI 触发，按 `manifest.json` 整批处理；API 只有 `/health`。`frontend/` 已有管理后台前端骨架。

## 目标

1. 摄取的触发入口从 CLI 迁到 **前端管理后台**，前端通过 backend HTTP API 操作。
2. 在后台对知识库里的**文档做增删改查**，并**手动触发**一份或多份文档的处理。

## 非目标

- 检索问答、重排序、对话界面（只保留调试检索）。
- 清单、数据源、目录同步、排队、定时。
- 部门权限、多租户、账号登录（先共享 token）。
- 后台新建、删除、修改知识库。
- 云端 embedding、稀疏向量、OCR 识别、文档历史版本。

## 概念

- 系统只服务**一个知识库**，对应**一个 PostgreSQL 数据库**，由人预先创建；系统只负责库内 DDL。没有 `kb_id`。
- 标识：`doc_id`（文档）→ `chunk_id`（块）。
- 「前端」指仓库内 `frontend/` 管理后台（原 `oss/`），不是对象存储。

## 方案

```mermaid
flowchart LR
    OSS[前端后台] -->|HTTP /api| API[backend API]
    API -->|上传| FS[data/ 文件]
    API -->|点「处理」选中 N 份：无任务在跑才启动| W[一个 worker：逐份循环]
    API -->|有任务在跑| E[409 报错提示]
    W --> PIPE[每份：解析 → 清洗 → 切分 → 向量化 → 写入向量库]
    PIPE --> PG[(PostgreSQL + pgvector)]
    API --> PG
```

### 1. pipeline

一次触发 = 启动**一个** worker，worker 对选中的文档**循环执行 pipeline，逐份串行处理**。单份 pipeline：

1. 解析 PDF（沿用 `PdfLoader`）。
2. 清洗（沿用 `TextCleaner`）。
3. 按 `RAG_SPLITTER_PROFILE` 切分（`auto` / `articles` / `sections` / `generic`；`auto` 按内容择一，见 decisions.md Q12）。
4. 给每块附元数据。
5. BGE-M3 向量化。
6. 向量化完成后删除该文档的旧块并写入新块（LlamaIndex `PGVectorStore`）；向量化失败旧数据保持，删除与写入之间失败则标记 failed，修复后重跑。

没有清单，没有批末删除。模型在一次 worker 运行里只加载一次，处理完所有选中文档后退出。

### 2. 触发与互斥

- 触发只有一种：人在后台选中一份或多份文档，点「处理」（首次处理和重新处理是同一个动作）。上传本身只保存文件，不自动处理。批量选择、「全选」等逻辑在 frontend 前端；后端接口接收一组 `doc_id`。
- **同一时刻只允许一个 worker 在执行**。触发时若已有 worker 在跑，直接返回 409 并提示「已有任务在执行」，不排队。
- 一次触发里的文档按顺序逐份处理；**某份失败只标记该份 `failed` 并继续下一份**，不中断整批。
- 判断「是否在执行」靠 PostgreSQL advisory lock：worker 进程持有，进程崩溃时自动释放，不会留下「永远执行中」的状态。
- worker 是按需启动的子进程，处理完退出，不常驻。
- 崩溃恢复：下次触发或应用启动时，若锁空闲但仍有 `queued` / `processing` 的文档，统一置为 `failed`，原因写「worker 异常中断」。

### 3. 文档

| 操作 | 说明 |
|---|---|
| 上传 | multipart，只收 PDF；校验类型和大小；落盘 `data/`；按内容 SHA256 去重，已存在则提示；建文档记录，状态 `pending` |
| 列表/详情 | 分页、按状态筛选；显示状态、块数、错误原因、OCR 标记；块预览（只读） |
| 处理 | 选中一份或多份，触发一个 worker 逐份处理，见上 |
| 编辑元数据 | 标题、类别；不重算向量 |
| 删除 | 删文档、块和文件；该文档正在处理时拒绝 |

文档状态：`pending`（待处理）→ `queued`（已选中、等本次 worker 轮到）→ `processing`（处理中，同一时刻只有一份）→ `ok` / `failed`。触发时 API 把选中的文档置为 `queued`，worker 取到哪份就置为哪份 `processing`。状态和错误原因直接存在 `documents` 里，**不另建任务表**。

### 4. 设置（环境变量，只读）

名称、描述、切分策略、公司标识来自环境变量，后台只读展示（Q12）。切分策略改了只影响之后处理的文档，旧文档要用的话手动点「重新处理」。

### 5. API 草案（`/api` 下）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/settings` | 设置与统计概览（只读） |
| GET/POST | `/documents` | 列表 / 上传 |
| GET/PATCH/DELETE | `/documents/{doc_id}` | 详情 / 改元数据 / 删除 |
| POST | `/documents/process` | 请求体为 `doc_ids` 列表，启动一个 worker 逐份处理；有任务在跑返回 409 |
| GET | `/documents/{doc_id}/chunks` | 块预览 |
| POST | `/search` | 调试检索（只返回 top_k 块与分数） |
| GET | `/health` | 已有 |

除 `/health` 外都要 admin token（Q6）。

### 6. 前端页面

知识库概览（只读）、文档列表（多选、上传、状态、处理按钮、块预览、删除）、调试检索。有 `queued` / `processing` 的文档时轮询状态，并显示整体进度（已完成 / 选中总数）。

### 7. CLI 与 DDL

- 摄取类 CLI（`ingest`、`parse`、`search` 等）和 `init-db` 全部废弃。
- 应用启动时执行版本化幂等 DDL（`schema_migrations` 记录版本，advisory lock 串行化）；`vector` 扩展缺失时报错退出；库内 schema 固定为 `ingest_bge_m3_1024`。
- 数据库本身由人预先创建。

### 8. 对现有代码的影响

- `pipeline.ingest()` 的清单循环、批末删除、`resolve_import_root`、`manifest.py` 去掉；保留「处理一份文档」的主体。
- 新增 `generic` 切分器；切分按 `RAG_SPLITTER_PROFILE` 分派，不再按 `kind`。
- `doc_id` 不再由 manifest 字段拼接，改为上传时生成；元数据里依赖 manifest 的字段（披露日、`source_url`）改为可选。
- `COMPANY_ID` 改为环境变量 `RAG_COMPANY_ID`，`COMPANY_DIR`、`ALLOWED_KINDS` 去掉；新环境变量写入 `backend/.env.example`。
- 数据：`ingest_bge_m3_1024`、`ingest_fake_1024` 全部清理后重建（Q10）；`drop-schema`、`LEGACY_FAKE_SCHEMA` 相关逻辑去掉。
- 新增正式 FastAPI 应用；修正 `frontend/README.md`、`AGENTS.md` 里指向不存在的 `app.main:app`、`libs/` 的旧描述。
- 新增安全面：token 鉴权、上传大小限制、文件名清洗、路径穿越防护。

## 授权边界

本需求确认，不等于实现授权。动手前须由主人给出授权，至少明确：分支与 worktree、是否允许写本机 `enterprise-rag`、是否允许执行 Q10 的清理（执行前先列出对象清单并等待确认）。推送、开 PR、合并、发布仍不在授权内。

## 验收

见 [acceptance.md](acceptance.md)。
