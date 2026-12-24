# 10 数据所有权、约束与迁移

[架构目录](README.md) · [完整表清单](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s26>) · [事务归属](02-backend-architecture.md#arch-004)

<a id="arch-013"></a>
## ARCH-013 · 单数据库、多 Schema，一条业务迁移链（已确认）

推荐以 PostgreSQL 的约束和短事务保证关键不变量。Schema 是所有权边界而非独立数据库，允许发布用例在同一连接更新知识与任务。业务引用使用限定表名，不依赖池连接遗留的 `search_path`。下图只画主要归属关系；引用到来源的历史标识不是外键。

```mermaid
erDiagram
  USERS ||--o{ SESSIONS : owns
  SESSIONS ||--o{ MESSAGES : contains
  SESSIONS ||--o{ RUNS : executes
  RUNS ||--o{ RUN_STEPS : records
  MESSAGES ||--o{ CITATION_REFS : cites
  KBS ||--o{ DOCUMENTS : contains
  KBS ||--o{ FILES : stores
  DOCUMENTS ||--o{ DOCUMENT_VERSIONS : versions
  FILES ||--o{ DOCUMENT_VERSIONS : supplies
  DOCUMENT_VERSIONS ||--o{ INDEX_REVISIONS : builds
  INDEX_REVISIONS ||--o{ CHUNKS : contains
  CHUNKS ||--o| EMBEDDINGS : embeds
  JOBS ||--o{ JOB_ITEMS : contains
```

### 所有权和关键约束

建议实体 ID 使用 UUID，序号与领取代次用整数，时间用带时区时间戳。业务关系和需过滤的状态用显式列；配置快照及经校验的扩展结果可用 JSONB，不将整张图或请求对象序列化入库。

| Schema / 所有者 | 必须保证 | 主要查询或索引 |
|---|---|---|
| `identity` / Identity | 登录名唯一，用户角色关系去重，登录会话可失效；授权主体、动作、资源联合唯一 | 由用户及角色查询授权；资源删除反查 ACL |
| `conversation` / Conversation | 会话内消息序号唯一；Run 输入、输出必须同会话；父步骤同 Run；引用序号在消息内唯一 | 本人最近会话、活动 Run、请求去重、过期租约、步骤排序 |
| `knowledge` / Knowledge | 目录父子、标签和文件同库；库内文件摘要唯一；目录内原名唯一，根目录也约束 | 目录树、标签反查、候选查找、当前指针、阶段复用键 |
| `knowledge` / 构建产物 | 版本属于指定文档，索引属于指定版本；父子块同索引 | 索引内序号、来源位置、产物引用 |
| `retrieval` / RAG | Child 对应 `vector(1024)`，所属库及生效组合可校验 | 按有效范围检索；向量索引选择以隔离数据实测为准 |
| `jobs` / Jobs | 请求人在操作范围内幂等；同文档最多一个在途构建，清理记录独立 | 队列顺序、项代次、租约和批内汇总 |
| `checkpoint` / Runtime | 原生表独立管理，不承载历史正文 | 按服务端生成的隔离键读取及清理 |

```sql
-- 约束草图，不是针对现有数据库的脚本
CREATE UNIQUE INDEX uq_run_request ON conversation.runs (session_id, request_id);
CREATE UNIQUE INDEX uq_active_run ON conversation.runs (session_id)
  WHERE status IN ('accepted', 'running', 'cancelling');
CREATE UNIQUE INDEX uq_step_order ON conversation.run_steps (run_id, sequence);
CREATE UNIQUE INDEX uq_kb_file ON knowledge.files (kb_id, sha256);
```

- `documents` 的两个当前指针必须同空或同非空。用复合外键 `(id, active_version_id)` 对应版本的 `(document_id, id)`，`(active_version_id, active_revision_id)` 对应索引的 `(version_id, id)`，目标列组建唯一约束。先建空指针文档，再建候选并发布，不能仅检查两个 ID 各自存在。
- 对 `messages`、`runs` 建同会话复合引用；通过用例约束角色和重新生成目标。`citation_refs` 到消息是强关系，到来源只是历史标识，不级联删除历史，也不阻止清理知识数据。
- 只对当前有用的访问路径加索引。评测集、评测实验、供应商配置均不建业务表。向量表只有一个建表所有者，适配器不得绕过迁移私自创建另一套表。

### 迁移与写入保护

由人预建数据库和 `vector`。工作区 `migrations/` 统一 Alembic 版本，T02 先落骨架，各业务任务再添加自己的变更。原生 Checkpoint 初始化使用单独命令和限定 Schema，业务进程只检查版本。执行前校验目标库、Schema 名单和权限，版本不匹配拒绝就绪。

隔离测试只能写 `ingest_test_<唯一后缀>_<业务名>`，包括版本表、向量和 Checkpoint。重复初始化不得重复建表；失败先核对已提交版本和对象，再修复继续。禁止将旧 `ingest_bge_m3_1024` 当作迁移目标。本次不执行任何 SQL。

**验证：** T02、T08、T13、T15、T17、T22 → [A05–A06](../requirements/assistant-platform/acceptance.md#a05)、[A17–A18](../requirements/assistant-platform/acceptance.md#a17)、[A36](../requirements/assistant-platform/acceptance.md#a36)、[A46](../requirements/assistant-platform/acceptance.md#a46)。增加跨会话、跨文档错误组合的数据库拒绝用例。
