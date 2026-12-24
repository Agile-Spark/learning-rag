# nexa-agent 多场景 AI 助手平台 · 技术架构 v0.1 确认版

**评审状态：ARCH-001 至 ARCH-019 共 19 项架构决策已全部确认。** 本稿回答“如何实现”，不重新表决 [v0.3 产品方案](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md>) 与 [D01–D94 需求决策](../requirements/assistant-platform/decisions.md)。章节号用于阅读，`ARCH-xxx` 用于反馈，二者不一一对应。本版作为实施基线；示例代码与参数仍须在对应任务中验证。

## 架构方案概览

采用**模块化单体**。一个前端工程分工作台与管理后台，一个 FastAPI 宿主装配两组路由，一个常驻 Worker 消费入库任务。每个场景独立写原生 LangGraph 代码，Runtime 只管共性执行。共用 PostgreSQL、pgvector 和持久文件卷，评测通过 CLI 按需执行。

- **纯大模型对话** `general_chat`：会话 → 安全历史与预算 → 用户选择的主模型 → 正式回答。不加载知识库或工具。
- **知识库问答** `knowledge_qa`：授权选库 → 按需改写 → 双路检索 → 证据判断 → 有依据的回答、部分回答、拒答、冲突说明或澄清。无常识兜底。
- **入库与评测**：上传不入队，人工提交后构建候选，成功才发布。Git 管理评测文件，CLI 复用上述能力，Ragas 评分，LangSmith 默认关闭。不建评测管理系统。

## 五项关键取舍

| 决策 | 确认方案 | 收益和代价 |
|---|---|---|
| [ARCH-002](02-backend-architecture.md#arch-002) | **选 C**：外部依赖、需要替换或限制方法的服务用小 `Protocol`，稳定类型与纯函数直接导入 | 业务图能脱离真实服务测试，不必为每个函数维护两份声明；需要评审接口边界 |
| [ARCH-005](01-system-architecture.md#arch-005) | 两组 API 共用进程，入库独立 | 比两个 API 服务少一套运行资源；上传与对话共享故障范围，须验证并发影响 |
| [ARCH-007](04-runtime-architecture.md#arch-007) | 对话执行与 SSE 订阅分离，进程丢失只收尾 | 断线后仍能取最终结果；不提供逐字回放，进程崩溃需新 Run |
| [ARCH-010](07-knowledge-architecture.md#arch-010) | 同文档只留一个未解决的新内容候选，版本与索引一起切换 | 失败不影响旧版；第二次替换须先处理已有候选，构建期间需额外存储 |
| [ARCH-011](08-rag-architecture.md#arch-011) | 先独立判断证据，再按句校验引用；BM25 以库和索引代次隔离 | 便于验证引用和失权行为；增加调用与首段延迟，缓存容量须实测 |

## 16 个专题与决策索引

| 专题 | 决策与状态 | 核心落点 |
|---|---|---|
| [01 系统总体架构](01-system-architecture.md) | [ARCH-005](01-system-architecture.md#arch-005) 已确认 | 运行拓扑、三条路径与故障隔离 |
| [02 后端工程架构](02-backend-architecture.md) | [ARCH-001](02-backend-architecture.md#arch-001) **已确认 C** | 按职责分层，不强制统一目录 |
| 02 跨包接口 | [ARCH-002](02-backend-architecture.md#arch-002) **已确认 C** | 窄接口与直接依赖的分界 |
| 02 工作区和组装 | [ARCH-003](02-backend-architecture.md#arch-003) 已确认 | uv Workspace、导入方向与资源生命周期 |
| 02 数据访问 | [ARCH-004](02-backend-architecture.md#arch-004) 已确认 | 用例持有事务，Repository 不提交 |
| [03 Agent](03-agent-architecture.md) | [ARCH-006](03-agent-architecture.md#arch-006) 已确认 | 原生图注册、独立契约、第三个场景接入 |
| [04 Runtime](04-runtime-architecture.md) | [ARCH-007](04-runtime-architecture.md#arch-007) 已确认 | 幂等、互斥、取消和失效回收 |
| [05 会话与上下文](05-conversation-architecture.md) | [ARCH-008](05-conversation-architecture.md#arch-008) 已确认 | 历史、重生成、上下文及 Checkpoint 隔离 |
| [06 模型网关](06-model-gateway-architecture.md) | [ARCH-009](06-model-gateway-architecture.md#arch-009) 已确认 | 模型角色、Jinja2、结构化输出和预算 |
| [07 知识库](07-knowledge-architecture.md) | [ARCH-010](07-knowledge-architecture.md#arch-010) 已确认 | 五格式解析、阶段复用、发布与删除 |
| [08 RAG](08-rag-architecture.md) | [ARCH-011](08-rag-architecture.md#arch-011) 已确认 | 授权检索、证据判断和引用绑定 |
| [09 后台任务](09-job-architecture.md) | [ARCH-012](09-job-architecture.md#arch-012) 已确认 | 队列、领取代次和按项恢复 |
| [10 数据库](10-database-architecture.md) | [ARCH-013](10-database-architecture.md#arch-013) 已确认 | 所有权、关联约束与迁移保护 |
| [11 安全](11-security-architecture.md) | [ARCH-014](11-security-architecture.md#arch-014) 已确认 | 会话凭证、四权分离和运行中撤权 |
| [12 API](12-api-architecture.md) | [ARCH-015](12-api-architecture.md#arch-015) 已确认 | POST SSE、幂等响应、错误及恢复 |
| [13 前端](13-frontend-architecture.md) | [ARCH-016](13-frontend-architecture.md#arch-016) 已确认 | 双布局、共用 Client 与交互状态 |
| [14 可观测性](14-observability-architecture.md) | [ARCH-017](14-observability-architecture.md#arch-017) 已确认 | 本地诊断、业务步骤、外发白名单 |
| [15 评测](15-evaluation-architecture.md) | [ARCH-018](15-evaluation-architecture.md#arch-018) 已确认 | 文件样本、CLI、Ragas、LangSmith |
| [16 部署与恢复](16-deployment-architecture.md) | [ARCH-019](16-deployment-architecture.md#arch-019) 已确认 | 进程资源、初始化、故障演练与退回 |

## 从架构到实施

下表按交付阶段组织，不替代[任务卡的直接依赖](../requirements/assistant-platform/tasks.md)。每个任务对应两条[验收用例](../requirements/assistant-platform/acceptance.md)，专题末尾另列关联验证。先跑通独立纯对话，再接知识问答，以验证平台没有反向依赖 RAG。

| 阶段 | 任务范围 | 主读专题 | 验收入口 |
|---|---|---|---|
| 0 基线核验 | [T00](../requirements/assistant-platform/tasks.md#t00) | 01、16 | [A01–A02](../requirements/assistant-platform/acceptance.md#a01) |
| 1 工作区、迁移和模型 | [T01–T04](../requirements/assistant-platform/tasks.md#t01) | 02、06、10 | [A03–A10](../requirements/assistant-platform/acceptance.md#a03) |
| 2 身份与双入口 | [T05–T06](../requirements/assistant-platform/tasks.md#t05) | 11–13 | [A11–A14](../requirements/assistant-platform/acceptance.md#a11) |
| 3 执行底座 | [T07–T10](../requirements/assistant-platform/tasks.md#t07) | 03–06、10、12、14 | [A15–A22](../requirements/assistant-platform/acceptance.md#a15) |
| 4 纯对话闭环 | [T11–T12](../requirements/assistant-platform/tasks.md#t11) | 03、05–06、12–13 | [A23–A26](../requirements/assistant-platform/acceptance.md#a23) |
| 5 知识管理 | [T13–T20](../requirements/assistant-platform/tasks.md#t13) | 07–13 | [A27–A42](../requirements/assistant-platform/acceptance.md#a27) |
| 6 知识问答 | [T21–T23](../requirements/assistant-platform/tasks.md#t21) | 03–05、08、11–13 | [A43–A48](../requirements/assistant-platform/acceptance.md#a43) |
| 7 评测与交付 | [T24–T26](../requirements/assistant-platform/tasks.md#t24) | 14–16 | [A49–A54](../requirements/assistant-platform/acceptance.md#a49) |

**下一步：** 从 [T00 设计及基线核验](../requirements/assistant-platform/tasks.md#t00) 开始，按 [A01–A02](../requirements/assistant-platform/acceptance.md#a01) 记录复用结论、现有质量检查结果与隔离环境缺口。架构确认不等于任务验收，不授权修改旧库或发布。
