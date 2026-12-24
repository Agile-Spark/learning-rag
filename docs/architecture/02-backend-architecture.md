# 02 后端工程架构

[架构目录](README.md) · [系统边界](01-system-architecture.md) · [候选工程布局](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s04>)

**已定前提：** 后端为多 Python Package Monorepo；应用显式组装依赖，业务场景独立实现，使用原生 Python 与 LangGraph。这里讨论的是每个包的内部组织，而不是是否拆包。

<a id="arch-001"></a>
## ARCH-001 · Python Package 内部是否统一分层？

**已确认：C，按模块职责分层，统一架构原则，不强制统一目录。** 关联 D02、D04、D09、D16、D90。影响 T01 的工程模板、T07 的接入规范、T11 的纯对话实现及 T13、T17 的知识库实现。

**理由与边界：** Agent 用原生图表达执行流程；文档发布等复杂业务分离规则与用例；模型网关、检索等技术能力隔离外部适配器；简单公共能力保持扁平。各包独立声明依赖、独立测试，明确公共 API，禁止循环依赖和跨包引用私有实现。不强制统一基类，不为未使用的层创建空目录。

| 选项 | 约定 | 对本项目的影响 |
|---|---|---|
| A 统一轻量分层 | 业务能力包统一用 `schemas / services / repositories`，不用的层可省略；Agent 另按原生图组织 | 目录易找，常规增删改查直接；复杂发布规则要防止集中到一个大 Service |
| B 统一严格分层 | 各业务包按领域、应用用例、端口和适配器组织，依赖指向核心 | 隔离与测试边界统一；简单对话图也需额外封装和映射 |
| C 按职责分层（已选） | 统一公共入口、依赖方向和测试要求；Agent 按图组织，复杂业务包拆规则与用例，简单能力包保持扁平 | 避免为简单能力造层；必须明确什么情况下需要拆分，防止各包风格随意变化 |

### 落地示例（文件名和目录不作强制要求）

```text
nexa_agent_chat/               # 纯对话：让业务图本身表达流程
  spec.py                      # 注册契约
  graph.py                     # 组装图与生成节点
  schemas.py                   # 输入和结果
  prompts/system.j2            # 受版本管理的模板

nexa_knowledge/                # 知识管理：用文档版本发布举例
  documents/
    rules.py                   # 候选归属、允许切换条件等无 I/O 规则
    publish.py                 # 校验、切换当前指针、登记清理任务的用例
    ports.py                   # 用例需要的存储操作契约
```

- **保持简单**：纯对话没有自己的文档或会话存储，不为它创建空 Repository。只有图节点职责增加时才从 `graph.py` 拆出 `nodes/`。
- **什么时候拆**：同一规则由多个入口共用，或必须脱离数据库验证，就把规则提成纯函数或领域对象。涉及多步写入及失败回滚时，由一个用例协调，不让 API 与 Worker 各写一套。只有存在真实外部依赖时才定义需要的端口。
- **统一检查**：无论采用哪种结构，各包声明直接依赖，只通过公开入口跨包调用；Runtime 不依赖具体 Agent，业务规则不依赖 HTTP 请求。端口实现与事务归属见本章后两项建议。

### 如何检验选择是否合适

1. `general_chat` 能否用模拟网关独立执行，不初始化向量库、文件存储或入库 Worker？
2. 能否在不连接数据库的情况下验证候选版本不属于目标文档时禁止发布，并在隔离数据库中验证切换失败仍保留旧版？
3. 新增一个 Agent 是否只需建立独立业务包并在应用注册，而不修改 Runtime 的业务分支？

<a id="arch-002"></a>
## ARCH-002 · 跨包调用何时需要定义 `Protocol`？

**已确认：C，按替换需求使用 `Protocol`。** 关联 D09、D10、D90。沿用应用层显式注入、优先进程内调用的决定。这里仅讨论调用方依赖具体公开类型还是小接口，不改变实例由应用创建的原则。

| 选项 | 调用方依赖什么 | 取舍 |
|---|---|---|
| A 直接使用公开 API | 跨包直接引用公开函数或公开服务类，不额外要求 `Protocol` | 路径短；调用方可能依赖具体类上超出自身需求的方法 |
| B 跨包服务统一用 `Protocol` | 每个跨包服务都声明接口，调用方只引用接口 | 边界一致；只有一个实现的简单服务也要维护接口 |
| C 按替换需求使用 `Protocol`（已选） | 需要独立替换、模拟外部调用或限制可用方法的服务定义小接口；稳定的纯函数、数据类型直接导入 | 减少重复定义；评审时需说明哪些依赖值得隔离 |

**落地方式：** `general_chat` 只依赖流式对话能力，`knowledge_qa` 通过检索接口取证，两者都不导入具体供应商或向量库适配器。CLI 若要复用确定性的 `rrf_merge` 排名函数，可直接从检索包的公开入口导入。验证时替换网关或检索实现不改业务节点，复用排名函数不初始化模型或数据库。

### 接口由谁定义

公共能力提供者发布最小契约和数据类型；仅某个用例需要的存储操作由该用例所在包定义。不要让每个调用者重写同一套请求类型，也不设全局 `contracts` 大包。以下是接口草图，不是已实现 API。

```python
# nexa_rag 的公开入口。scope 由服务端签发，至少包含一个有效库。
class RetrievalPort(Protocol):
    async def search(self, request: SearchRequest, *, scope: AuthorizedScope) -> SearchResult: ...

# nexa_agent_knowledge 内部，依赖来自工厂；授权范围不从模型输出取值。
async def retrieve(query: str, scope: AuthorizedScope, retriever: RetrievalPort):
    return await retriever.search(SearchRequest(query=query), scope=scope)
```

| 使用场景 | 推荐依赖 | 不再加一层的情形 |
|---|---|---|
| 模型与检索 | 按需注入流式对话、结构化生成、Embedding、重排、检索接口 | 不把整个 Router 或供应商客户端传给图 |
| 解析与文件 | `DocumentParser`、受限的文件读写接口 | 解析结果、位置等直接用公开类型；尚无 OCR 消费者时不创建端口 |
| 复杂写用例 | 如发布用例只要求锁定目标、核对候选、切换指针等操作 | 不生成泛型 CRUD 基类或为每张表配一对接口 |
| 无外部状态 | 直接引用 `AgentSpec`、Pydantic 类型、枚举、Jinja2 渲染函数、RRF 和 Token 计算 | 只有需要替换的边界才抽象，不按文件数量设接口 |

<a id="arch-003"></a>
## ARCH-003 · uv Workspace 与显式组装（已确认）

Python 3.12，`backend/` 是工作区根，统一锁文件；各成员有 `pyproject.toml`、`src/`、`tests/`。沿用 v0.3 包清单，**将两个 API 入口合并为 `apps/api` 下两个路由模块**，避免 App 互相导入。迁移和数据集留在工作区，不编进业务包。

```text
backend/
  apps/api/src/nexa_api/{app.py,bootstrap.py,workspace/,admin/}
  apps/{ingestion-worker,evaluation-cli}/
  agents/{nexa-agent-chat,nexa-agent-knowledge}/
  packages/nexa-{runtime,identity,conversation,model-gateway,knowledge,rag,jobs}/
  packages/nexa-{evaluation,observability,infrastructure}/
  migrations/  evaluations/  tests/  pyproject.toml  uv.lock
```

| 导入方 | 可直接引用 | 不能引用 |
|---|---|---|
| App 的组装入口 | 所需包公开工厂、具体适配器的公开构造入口、业务 Spec | 其他 App、跨包私有文件 |
| Agent | Runtime 契约、所需能力的公开类型与端口 | 兄弟 Agent、HTTP、PG、供应商实现 |
| Runtime | 自身契约、通用类型；通过注入回调提交进度和结果 | 具体 Agent、会话表、知识业务判断 |
| Conversation、Identity、Knowledge、Jobs | 自己的用例和端口；自有 PG 适配器可用基础设施原语 | 其他包的表实现、路由、具体业务图 |
| RAG | 模型能力契约、授权范围类型、候选读取端口 | 更新文档当前指针、按用户请求直接授权 |
| Infrastructure | 连接、事务、文件存储等底层原语 | 业务规则、具体业务包和入口 |

跨域组合放在调用方的用例中：如 Knowledge 定义“登记清理”的需求，应用绑定 Jobs 的事务内写入方法。RAG 声明所需的可见版本读取操作，由应用接到 Knowledge 的只读入口。**运行时可调用注入对象，不意味着双方互相导入。**

### 资源生命周期

1. `create_app(settings)` 注册路由；启动钩子检查配置和数据库版本，创建进程级连接池与网关，按需初始化检索适配器，注册并编译图。导入包不读数据库、不启动线程、不加载权重。
2. 请求只创建主体、授权范围和用例参数。Run 拥有独立取消信号、预算与临时空间，不借用响应结束即释放的请求连接。Worker 和 CLI 各有自己的组装入口和资源所有权。
3. 关闭时先停止接收，再限时等待任务、释放订阅和客户端，最后关闭连接池。超时遗留按租约处理。无全局服务定位器，不引入通用 DI 容器。

<a id="arch-004"></a>
## ARCH-004 · 用例拥有事务，Repository 不提交（已确认）

应用用例经注入的事务工厂取得一次工作单元，所有参与写入的方法绑定同一连接。PG 实现放在相应业务包的 `adapters/`，复用 Infrastructure 的事务原语。HTTP 路由只传参数，不维持覆盖整个请求的数据库事务。

| 一次提交 | 必须一起完成 | 放在事务之外 |
|---|---|---|
| 受理对话 | 幂等检查、活动名额、输入消息和 Run | 启动图、订阅和模型请求 |
| 成功收尾 | 复核执行资格、答案、引用、用量、当前答案指针与终态 | 发最终 SSE；失败后读库核实 |
| 发布索引 | 核对任务令牌与候选、切换指针、增加代次、登记清理、项成功 | 解析、文件写入、向量计算与物理清理 |

并行分支不共享可变数据库会话。跨阶段用标识和版本校验，不长期持锁。提交结果不确定时先按业务键回读，不能盲目重复副作用。测试须在中间写入后注入失败，证明没有半份结果。

**验证：** T01、T03、T07、T11、T17、T18、T21。检查安装后导入、直接依赖和反向导入负例（[A03–A04](../requirements/assistant-platform/acceptance.md#a03)）；换假网关和假检索单测图；以 [A18](../requirements/assistant-platform/acceptance.md#a18)、[A36](../requirements/assistant-platform/acceptance.md#a36) 验证回滚。
