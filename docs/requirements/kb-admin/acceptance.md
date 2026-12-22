# 验收记录

状态：需求已确认，已实现并完成实现者自测；**未经独立测试与主人验收**。

本记录只写验收标准。实现后由实现者补全栈自测事实，不代替独立测试、项目经理或主人的验收结论。

## K1 文档上传

- 只接受 PDF；非 PDF、超过大小上限的文件被拒绝并给出原因。
- 文件名经清洗，路径穿越类文件名不能写出 `data/` 之外。
- 上传成功：文件落在 `data/` 下，建文档记录，状态 `pending`，不自动处理。
- 内容 SHA256 与已有文档相同：提示已存在，不新增记录。

## K2 处理（pipeline）

- 选中一份文档点「处理」：解析、清洗、切分、向量化、写入向量库（LlamaIndex），完成后状态 `ok`，块数与库内一致。
- 按 `RAG_SPLITTER_PROFILE` 切分：`articles`、`sections`、`generic` 三种策略各有测试；`generic` 对既无「第X条」也无层级标题的 PDF 能切出块，每块不超过 1500 字。
- 重新处理同一份文档：旧块被「删旧写新」替换，无残留；向量化失败时旧块保持不变且仍可检索；删除与写入之间失败不做补偿，文档标记 failed，修复后重新处理。
- OCR 页面标记 `ocr_needed` 并跳过，其余页照常入库。
- 向量为 1024 维且已归一化；写入前校验模型名与维度，不一致拒绝（沿用 R8）。

## K3 批量与互斥

- 一次选中多份触发：只启动**一个** worker，逐份串行处理，模型只加载一次。
- 兴化 64 份清理后重建：一次选中 64 份触发，完成后文档数、块数与库内一致。
- 一批里某份失败：该份状态 `failed` 并显示原因，其余继续处理。
- 全局只允许一个 worker：已有 worker 在跑时，任何新的「处理」触发返回 409 并提示「已有任务在执行」，不启动第二个 worker、不排队。
- 触发时选中的文档置 `queued`，worker 取到哪份置哪份 `processing`；同一时刻 `processing` 至多一份。
- 崩溃恢复：worker 进程被杀后锁自动释放；下次触发或应用启动时，残留的 `queued` / `processing` 被置为 `failed`，原因为「worker 异常中断」，之后可再次触发。

## K4 文档管理

- 列表：分页，按状态筛选；显示状态、块数、错误原因、OCR 标记。
- 详情与块预览：块只读、分页。
- 编辑标题、类别：只改 `documents` 与 `chunks.metadata`，不重算向量。
- 删除：文档、块和文件一并删除，无残留；该文档处于 `queued` / `processing` 时拒绝删除。

## K5 调试检索

- `POST /search` 只返回 top_k 块与分数，不做问答。
- 沿用 R12 的近义召回夹具与通过线（至少 10 条，前 5 命中不少于 8 条），在重建后的库上复测，如实记录命中率。（实测见下）

## K6 设置（只读）

- `GET /settings` 返回名称、描述、切分策略、公司标识、embedding 模型与维度，以及文档数、块数；没有修改接口。
- `RAG_KB_NAME`、`RAG_SPLITTER_PROFILE` 缺失或非法时启动即报错；新变量已写入 `backend/.env.example`。

## K7 鉴权

- 除 `/health` 外，所有接口无有效 admin token 一律拒绝。
- token 来自环境变量，不硬编码，不提交。

## K8 DDL 与启动

- 数据库由人预先创建；应用启动时自动建表、建索引，版本记录在 `schema_migrations`。
- 空库启动即建好全部结构；重复启动不报错、不重复执行；API 与 worker 同时启动由 advisory lock 串行化，不冲突。
- 缺 `vector` 扩展：启动失败并给出明确提示；程序不创建扩展。
- 库内 schema 固定为 `ingest_bge_m3_1024`，仍只接受 `BAAI/bge-m3` 与 1024 维。
- 不再存在 `init-db`；`ingest`、`parse`、`search` 等 CLI 已移除。

## K9 清理（Q10，实现阶段执行）

- 清理前先向主人列出将删除的对象（`ingest_bge_m3_1024`、`ingest_fake_1024` 两个 schema 及其全部表和数据），确认后才执行。
- 清理后库中不遗留这两个 schema 的任何数据；应用启动的 DDL 能在清理后的库上重新建表。
- `drop-schema`、`LEGACY_FAKE_SCHEMA` 相关代码与测试已一并移除。

## K10 前端页面

- 概览（只读）、文档列表（多选、上传、状态、处理、块预览、删除）、调试检索可用。
- 有 `queued` / `processing` 文档时轮询状态，并显示整体进度（已完成 / 选中总数）。
- 触发遇到 409 时，页面显示清晰的提示，不静默失败。
- `npm run lint`、`npm run typecheck`、`npm run build` 通过。

## K11 工程与测试

- `uv sync` 默认不装 torch；`uv run ruff check .`、`uv run ruff format --check .` 通过。
- 单元测试不依赖模型和库；集成测试只用临时 schema 并自动清理；FakeEmbedder 仍只在测试目录。
- 覆盖：上传校验与去重、互斥 409、批量中途失败继续、崩溃恢复、替换失败回滚、`generic` 切分、鉴权、DDL 幂等。
- 无硬编码连接串、密钥、路径；`DATABASE_URL` 缺失即清晰报错。
- `frontend/README.md`、`AGENTS.md` 里过时的启动命令与目录描述已修正。

## 实现后补充

以下是实现者在 2026-12-22 的自测事实，不代替独立测试与主人验收。

**代码与工程**

- 后端：`uv run ruff check .`、`uv run ruff format --check .` 通过；`DATABASE_URL` 与 `RAG_DATA_DIR` 已设置时 `uv run pytest` 共 79 通过、3 跳过（跳过项为 `tests/unit/test_pdf_loader.py` 里依赖真实资料目录的用例，设置 `RAG_DATA_DIR` 后 `tests/unit` 55 全部通过）、5 个 `model` 标记用例默认不跑。
- 新增集成测试（临时 `ingest_test_*` schema，自动清理）：`test_kb_api.py`（鉴权、上传校验与去重、批量处理只起一个 worker、409 互斥、批内失败继续、缺文件失败、重新处理替换块、崩溃恢复、worker 启动失败回滚、启动恢复、删除规则、改元数据、检索、设置）、`test_migrate.py`（迁移幂等、并发启动串行、旧结构拒绝、缺 `vector` 报错）、替换失败回滚（库层）。
- frontend：`npm run lint`、`npm run typecheck`、`npm run build` 通过。
- CLI（`cli.py`、`pipeline.py`、`manifest.py`、`report.py`、`001_init.sql`）已删除，`pyproject.toml` 去掉 `rag-ingest` 脚本；`vector` 扩展只检查（`tests/unit/test_no_create_extension.py` 覆盖）。

**K9 清理与 K3 重建（真实库 `enterprise-rag`，真实 BGE-M3）**

- 清理前库里只有 `ingest_bge_m3_1024`（`documents`、`chunks` 两张表，64 份、2440 块）；`ingest_fake_1024` 在执行前已不存在。已执行 `DROP SCHEMA ingest_bge_m3_1024 CASCADE`，未动 `vector` 扩展。
- 启动 API 后自动建好表与索引；通过 HTTP 上传兴化 64 份 PDF（类别取文件夹名，标题取文件名），一次 `POST /documents/process` 选中 64 份：返回 202，紧接着的第二次触发返回 409「已有任务在执行」。worker 单进程处理约 160 秒（含模型加载与轮询间隔），结果 64 份全部 `ok`、0 份 `failed`，共 2440 块，与旧流程一致（`auto` 对制度类选 `articles`、对报告类选 `sections`）。

**K5 复测（重建后的库）**

- `pytest -m model`：5 项通过。R12 近义召回 13/13 命中（top 5，制度标题与条号均一致），通过线为至少 10 条且命中不少于 8 条。向量 1024 维、已归一化，最大 token 数低于上限一半，文档数、块数与状态自洽。
- 通过 Vite 代理调用 `POST /api/search`：查询「员工迟到怎么处理」返回考勤管理制度第三十三条（0.7394）等。

**页面**

- 用浏览器打开 `http://127.0.0.1:5173/documents` 看到 64 份已完成文档，状态、块数、大小、操作按钮正常渲染。上传、处理、块预览、编辑、删除、概览与检索页在代码和后端接口层面自测，但没有逐项在浏览器里点过，特别是编辑、删除、409 提示和进度显示没有做浏览器端自动化。

**未测到或需注意**

- 没有测 `RAG_EMBED_DEVICE=cpu`、worker 被 `kill -9` 的真实崩溃（崩溃恢复用「无 worker + 过期 queued」模拟）、超过 50 MB 的真实大文件、并发多个浏览器同时触发。
- `RAG_ADMIN_TOKEN` 已写入本地被忽略的 `backend/.env`（随机值，不提交）。重建时临时使用过一个一次性 token 启动本地服务，服务已停止。
- 页面进度「已完成 / 选中总数」按前端记录的本批份数与后端 `queued` + `processing` 计数推算，刷新页面后不再显示分子分母，只显示「有任务在执行」。
- 根目录 `README.md` 仍是旧结构描述（含 `app/`、`libs/`），本次未改。
