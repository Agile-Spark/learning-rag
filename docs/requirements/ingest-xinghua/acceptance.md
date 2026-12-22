# 验收记录

状态：M1、M2 全栈自测完成；独立测试：未进行；业务验收：待主人 review。

本记录只写全栈自测事实，不代替独立测试、项目经理或主人的验收结论。

## R1 落库

- M2 实测：`uv run rag-ingest ingest` 写入 `ingest_bge_m3_1024`（BGE-M3，MPS，批大小 8）。JSON 摘要 success 64、skipped 0、failed 0、deleted 0，文档 64、块 2440；SQL 直接计数同为 64、2440，与运行报告一致，也与 M1 在 `ingest_fake_1024` 的 64、2440 一致（切分未改动）。
- 集成测试：`test_ingest_writes_documents_and_chunks`（FakeEmbedder 夹具，临时 schema）。
- OCR：`test_ocr_page_marked_and_skipped`。M2 库内复核：`ingest_bge_m3_1024` 中 `ocr_needed` 文档 1 份（公司2025年内部控制自我评价报告），其第 20 页无块。
- M1 历史：M1 曾落到 `ingest_fake_1024`（同为 64、2440）。M2 起运行时不再使用 fake。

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

- 单元：`tests/unit/test_schema_bind.py`——`ingest_bge_m3_1024` 只接受 `BAAI/bge-m3` 与 1024 维（`test_real_model_binds_real_schema`、`test_non_real_model_cannot_write_real_schema`、`test_wrong_model_rejected`、`test_wrong_dim_rejected`）；`ingest_fake_1024` 与未知 schema 拒绝写入（`test_legacy_fake_schema_not_writable`、`test_unknown_schema_rejected`）；非法 schema 名拒绝；`ingest_test_*` 临时 schema 接受夹具模型名。
- 单元：`test_config.py` 的 `test_removed_rag_schema_is_ignored_with_warning`：运行时 schema 固定推导为 `ingest_bge_m3_1024`，`RAG_SCHEMA` 被设置只警告并忽略。
- 集成：`test_non_real_model_rejected_for_real_schema`、`test_legacy_fake_schema_not_writable`、`test_init_db_idempotent`。
- 写入前校验模型名与维度沿用 `assert_schema_binding`（`DocumentStore` 与 `build_vector_store`）。

## R9 可替换

- Embedder 协议保留（`protocols.py`）。运行时 embedder 仅 BGE-M3（`embedders/local.py`）。
- 单元 `tests/unit/test_runtime_has_no_fake.py`：运行时包内无 fake 模块；运行时源码无 `FakeEmbedder` 与 dry-run 字样；CLI 帮助无 fake、`--backend`、dry。
- FakeEmbedder 位于 `tests/support/fake_embedder.py`，单元 `test_fake_embedder_deterministic_normalized_1024` 从该处导入。集成测试通过 `fake_embedder` 夹具注入，只写 `ingest_test_*` 临时 schema。
- `RAG_EMBED_BACKEND` 已移除，被设置只警告并忽略（`test_removed_embed_backend_is_ignored_with_warning`）。
- `drop-schema` 子命令保留，只允许 `ingest_fake_1024`，不接入导入路径，**未执行**。
- 实测：`ingest_bge_m3_1024` 内全部文档 `embedding_model` 为 `BAAI/bge-m3`、`embedding_dim` 为 1024。

## R10 工程与测试

- `uv run ruff check .` 与 `uv run ruff format --check .` 通过。
- M2 收尾后默认 `uv sync`（无 torch）：`uv run pytest tests/unit` 为 53 passed、1 skipped（需 sentence-transformers 的用例）；`uv run pytest tests/integration` 为 17 passed；`uv run pytest` 为 70 passed、1 skipped、5 deselected（`model` 标记默认不跑）。`uv sync --extra local` 后 `uv run pytest` 为 71 passed，`uv run pytest -m model` 为 5 passed。
- 默认 `uv sync` 未安装 torch 与 sentence-transformers（`uv pip list` 核对）。
- 缺 `DATABASE_URL` 时 CLI 报错；`init-db` 可重复执行。
- backend 内无名为 `models/` 或 `env` 的目录。
- 配置自动加载 `backend/.env`，可用 `RAG_ENV_FILE` 指定路径，已导出的环境变量优先。单元测试覆盖环境变量覆盖 `.env`、仅有 `.env` 可读、`RAG_ENV_FILE` 缺失报错、默认文件缺失不报错。

## R11 /health

- 单元测试：`test_health_ok_without_db`。
- 集成测试：`test_health_ok`、`test_health_api_prefix_ok`。
- 实测：启动后端后，`GET /health` 与经现有 frontend 代理的 `GET /api/health` 均返回 `{"status":"ok"}`。未改 frontend。未做浏览器点击。

## R12 真实模型

运行时 embedder 为 BGE-M3，落库到 `ingest_bge_m3_1024`。以下为实测事实，不代替独立测试与主人验收。

- 落库：64 份、2440 块；第二次重跑 skipped 64、文档 64、块 2440，约 7 秒。
- 向量：`vector_dims` 全为 1024；SQL 中 `vector_norm` 范围 0.99999992 到 1.0000001。测试 `test_vectors_are_1024_dim_and_l2_normalized`（5 条抽样，范数容差 1e-4）。
- 耗时：64 份入库墙钟约 125 秒，含解析、模型加载、向量化、写库（MPS，批大小 8，单次实测）。
- 峰值内存，两种口径：`/usr/bin/time -l` 的 maximum resident set size 约 1.03 GiB（1106722816 字节，仅进程驻留内存）；peak memory footprint 约 4.2 GB（4200269624 字节，含 MPS 统一内存）。
- 批大小：MPS 下 2440 块，批 8/16/32 编码耗时 43.6/42.1/42.3 秒，peak memory footprint 约 4.1/5.2/6.3 GB，每个配置只跑 1 次，默认取 8。CPU 只测了 200 块（批 8 为 18.6 秒、RSS 约 3.0 GB）。
- MPS 与 CPU：`test_mps_and_cpu_output_same_dimension`，5 条抽样两设备输出维度均为 1024，一致；逐条余弦相似度约 0.999999999999（仅供参考）。
- token 抽查：`test_chunk_token_counts_well_below_limit`，BGE-M3 分词器，全部 2440 块（含特殊符号）：最小 8、最大 1020、均值 123.3、p50 79、p90 277、p95 373、p99 567，最大值约为 8192 的 12.5%。测试断言「最大不超过 4096」，该阈值是实现者对「明显小于 8192」的取法，需求未量化。
- 数量一致：`test_store_counts_match_run_report`，重跑报告 documents 64、chunks 2440、skipped 64、failed 0，与 SQL 直接计数一致，与 M1 的 64、2440 一致。
- 近义召回：`tests/support/r12_queries.py` 固定 13 条查询与期望（制度、条号），在检索结果出现之前单独提交（提交 `2160a28`）。判定：期望制度与条号同时出现在 top 5 内。结果 **13/13 命中**，无未命中项（`住房公积金管理办法 第七条` 排第 3，其余排第 1）。需求通过线为「10 条里前 5 命中至少 8 条」；实测 13/13，达到需求规定通过线，但覆盖面有限。局限：
  - 查询由实现者读条文后改写，难度偏低。
  - 只覆盖 6 份制度，无内控报告类文档，无跨制度的歧义型查询。
  - 需要独立测试用对抗性查询复核。
  - 通过线是在查询固定并跑完之后才写入文档的，查询与期望未因此改动。
- 真实模型测试位于 `tests/model/`，标记 `model`，默认不跑，缺依赖、缺权重、缺库或落库为空时 skip。
- `ingest_fake_1024` 保留（64、2440），未删除；按需求待 M2 验收通过、先向主人报告后再删。

## 未测到的项

- CPU 上完整 64 份入库的耗时与峰值内存，只在批大小实验中测了 200 块。
- 批大小实验每个配置只跑 1 次，没有重复与方差。
- MPS 与 CPU 一致性只抽了 5 条文本。
- 近义召回覆盖面有限：13 条查询、6 份制度，无对抗性与歧义型查询，无内控报告类文档。
- 缺 `vector` 扩展的失败路径只做了源码检查，未在共享库上卸载扩展。
- R11 的浏览器点击未做，M2 没有重做 `/api/health` 代理实测。
- 独立测试未进行。
