# 验收记录

状态：M1 全栈自测通过；独立测试：未进行，主人要求先提 PR；业务验收：待主人 review。M2 需求已修订（R9、R12，见 requirement.md 与 decisions.md），修订后的 R9、R12 均未验收；下文 R1、R8、R9 的自测记录按 M1 旧口径写成，保留为历史记录，修订后需重新核对。

本记录只写全栈自测事实，不代替独立测试、项目经理或主人的验收结论。

## R1 落库

- 实测（M1 旧口径，M2 起运行时不再使用 fake）：`uv run rag-ingest ingest` 写入 `ingest_fake_1024`。JSON 摘要与库内计数均为文档 64、块 2440。
- 集成测试：`test_ingest_writes_documents_and_chunks`。
- OCR：`test_ocr_page_marked_and_skipped`。实测仅 `2026-04-30_公司2025年内部控制自我评价报告.pdf` 第 20 页标记 `ocr_needed` 并跳过，其余页入库。

## R2 切分

- 单元测试：`test_article_split_keeps_article_no_and_limit`、`test_section_split_and_merge_short`、`test_removes_page_numbers_and_toc`。
- 实测：现行制度 50 份行首「第X条」标题 2013 条全部切出，块长最大 1500。盘点约 2110 是全文「第X条」出现次数；差额 97 为正文引用外部法条，不是条标题。

## R3 元数据

- 单元测试：`test_chunk_metadata_keys`。
- 集成测试：导入后抽查 `chunks.metadata` 含来源、文档标识、类别、披露日、内容哈希、块序号、标题路径、页码、公司标识、`ocr_needed`。

## R4 幂等

- 集成测试：`test_second_ingest_skips_unchanged`。
- 实测：第二次 `rag-ingest ingest` 的 skipped 为 64，文档数与块数不变。`.env` 加载提交后再次复跑，结果仍为 skipped 64、documents 64、chunks 2440。

## R5 更新

- 集成测试：`test_content_change_replaces_chunks`、`test_replace_failure_rolls_back`。

## R6 删除

- 单元测试：`test_missing_root_rejected`、`test_empty_root_rejected`。
- 集成测试：`test_removed_file_is_deleted_on_rerun`、`test_missing_root_does_not_delete`、`test_empty_root_does_not_delete`、`test_other_source_root_not_deleted`。

## R7 失败隔离

- 集成测试：`test_one_corrupt_file_does_not_stop_others`。

## R8 一致性

- 单元测试：`test_fake_cannot_write_real_schema`、`test_wrong_dim_rejected`、`test_wrong_model_rejected`。
- 集成测试：`test_fake_store_rejects_real_schema`、`test_init_db_idempotent`。

## R9 可替换

以下为 M1 旧口径的自测记录。修订后的 R9 要求 FakeEmbedder 仅作测试夹具并放在测试目录、不用于运行时和 dry-run、不在 CLI 配置中暴露；当前代码未按修订后的 R9 调整，待 M2 实现后重新自测，此处不判定通过。

- 单元测试：`test_fake_embedder_deterministic_normalized_1024`。
- 实测（M1 旧口径）：FakeEmbedder 写入 `ingest_fake_1024`，未创建 `ingest_bge_m3_1024`。

## R10 工程与测试

- `uv run ruff check .` 与 `uv run ruff format --check .` 通过。
- `.env` 加载提交后：`uv run pytest tests/unit` 为 33 passed；`uv run pytest tests/integration` 为 14 passed。
- 默认 `uv sync` 未安装 torch。
- 缺 `DATABASE_URL` 时 CLI 报错；`init-db` 可重复执行。
- backend 内无名为 `models/` 或 `env` 的目录。
- 配置自动加载 `backend/.env`，可用 `RAG_ENV_FILE` 指定路径，已导出的环境变量优先。单元测试覆盖环境变量覆盖 `.env`、仅有 `.env` 可读、`RAG_ENV_FILE` 缺失报错、默认文件缺失不报错。

## R11 /health

- 单元测试：`test_health_ok_without_db`。
- 集成测试：`test_health_ok`、`test_health_api_prefix_ok`。
- 实测：启动后端后，`GET /health` 与经现有 frontend 代理的 `GET /api/health` 均返回 `{"status":"ok"}`。未改 frontend。未做浏览器点击。

## R12 真实模型

M2，未做。需求已修订（BGE-M3 为唯一运行时 embedder，补充近义召回夹具、调试检索命令、token 抽查等要求，见 requirement.md），尚未验收。

## 未测到的项

- R12 真实 BGE-M3、正式 schema、token 抽查、MPS/CPU。
- 缺 `vector` 扩展的失败路径只做了源码检查，未在共享库上卸载扩展。
- 未做浏览器点击。
- 独立测试未进行。
