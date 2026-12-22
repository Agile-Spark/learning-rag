# 决定记录

确认出处：主 Item 56。

- 向量库采用 PostgreSQL + pgvector。草稿目标写明写入本机 PostgreSQL（库 enterprise-rag）+ pgvector，且「已定」写明向量库 PostgreSQL + pgvector。确认出处：主 Item 56。
- embedding 使用本地 BGE-M3。草稿「已定」写明 embedding 本地 BGE-M3（1024 维，归一化，余弦）。确认出处：主 Item 56。
- 一期使用兴化 xinghua-002109 的 64 份。草稿目标写明处理 data/rag-materials/xinghua-002109 下的 64 份制度类 PDF，且「已定」写明一期只用兴化 64 份。确认出处：主 Item 56。
- 部门权限不做，留待后续需求。草稿「已定」与「非目标」均写明部门权限不做。确认出处：主 Item 56。
- 历史版本不做。草稿「已定」与「非目标」均写明历史版本不做。确认出处：主 Item 56。
- BGE-M3 权重放在项目下 models/，并由 git 忽略。草稿「已定」写明 BGE-M3 权重放项目下 models/ 并忽略，仓库 `.gitignore` 已包含 `models/`。确认出处：主 Item 56。
- data/ 由 git 忽略，.workdir/ 一并忽略。草稿「已定」写明 data/ 忽略，仓库 `.gitignore` 已包含 `data/` 与 `.workdir/`。确认出处：主 Item 56。
- M0 并入 M1。草稿状态行写明 M0 已并入 M1（主人 2026-12-22）。确认出处：主 Item 56。
- M1 带最小 /health 与 /api 前缀。草稿 R11 写明最小 FastAPI /health 与 /api 前缀，使现有前端代理能通，主人已确认纳入。确认出处：主 Item 56。
- 允许在 enterprise-rag 内建测试用 schema（临时 schema 与 ingest_fake_1024），不新建其他数据库。草稿授权边界写明写本机 enterprise-rag（含测试用临时 schema 和 ingest_fake_1024），R9 写明 FakeEmbedder 使用自己的 schema。确认出处：主 Item 56。
- 后端 lint 使用 ruff。草稿 R10 写明 ruff 通过，仓库约定后端使用 ruff。确认出处：主 Item 56。
- 本次授权范围为本地开发（新分支、新 worktree），不含推送、开 PR、合并、发布。主人已确认本地开发授权，本次授权不含推送、开 PR、合并、发布。确认出处：主 Item 56。

## 澄清

以下澄清不改需求范围。确认出处：主 Item 56。

- R1 落库位置与复核：M1 的 R1 落到 ingest_fake_1024，用于验证解析、切分和计数；R12 再在 ingest_bge_m3_1024 重做一次落库并核对数量与运行报告一致；ingest_fake_1024 在 M2 验收后删除，删除前先向主人报告。确认出处：主 Item 56。
- R2 切分长度：M1 用字符数界定，超过 800 字的条二次切分，任何块不超过 1500 个汉字；R12 用 BGE-M3 分词器抽查真实 token 数。确认出处：主 Item 56。
- R6 删除判定：库内文档的来源根目录与本次导入根目录相同，且不在当前清单里才删；导入根目录不存在或为空时拒绝执行删除并报错；只删本次导入根范围内的文档；需有对应测试。确认出处：主 Item 56。
- R1 运行报告：命令行输出 JSON 摘要，含成功、跳过、失败、删除各自的清单与数量，以及文档总数和块总数。确认出处：主 Item 56。

## M2 修订决定

确认出处：主 Item 56。

- FakeEmbedder 的处置：仅留作测试夹具，放在测试目录；不再作为运行时可选项，不用于 dry-run，不在 CLI 配置里暴露；Embedder 接口保留；运行时 embedder 仅 BGE-M3；测试只用临时 schema；ingest_fake_1024 在 M2 验收通过后删除，删除前先向主人报告。据此修订 R9。确认出处：主 Item 56。
- R12 保持并补充：写入 ingest_bge_m3_1024；近义召回的查询与期望固定在测试夹具中，至少 10 条，前 5 块命中即通过，如实记录命中率；记录 64 份入库耗时和峰值内存；MPS 与 CPU 输出维度一致；用 BGE-M3 分词器抽查块的真实 token 数；64 份落库数量与运行报告一致；允许新增最小的调试检索命令（只返回 top_k 块与分数，不做问答）。确认出处：主 Item 56。
- R12 近义召回通过线：10 条近义查询里前 5 命中至少 8 条算通过；低于 8 条不自动判不通过，列出未命中项由主人决定。查询与期望仍须在看到检索结果前写定。确认出处：主 Item 56。
- 网关只评估，不接入。确认出处：主 Item 56。
- 等级为 L2。确认出处：主 Item 56。
- 授权下载 BGE-M3 权重，并写入 ingest_bge_m3_1024；授权仍不含推送、开 PR、合并、发布。确认出处：主 Item 56。

## 历史说明

- 上文澄清中「R1 落库位置与复核：M1 的 R1 落到 ingest_fake_1024」保留为 M1 历史说明。M2 起运行时不再使用 fake，该澄清中 ingest_fake_1024 仅指 M1 遗留的数据，M2 验收通过后删除。
- 上文决定中「允许在 enterprise-rag 内建测试用 schema（临时 schema 与 ingest_fake_1024）」及其中「R9 写明 FakeEmbedder 使用自己的 schema」为 M1 口径，已被上文 M2 修订决定取代，保留作历史。
