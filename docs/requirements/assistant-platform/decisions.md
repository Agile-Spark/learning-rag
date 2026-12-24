# 多场景 AI 助手平台 · 94 项决策与实施映射

[确认需求](requirement.md) · [详细设计](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md>) · [任务卡](tasks.md) · [验收用例](acceptance.md)

**依据与用法。** D01–D92 按编号保留 [v0.2 决策摘要](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.2.md>) 的表格结论，D93–D94 汇总该稿第 9、10 节。不是早期选项和讨论的逐字稿。点章节看实现建议，点任务或验收编号看工作内容与验证方式。映射是实施建议，不表示对应任务已完成。仅列主要关联，全部依赖以任务表为准。

## 哪些后续决定覆盖早期设想

- **D01、D16、D27–31：** 最终定位为多场景 AI 助手平台（B），业务逻辑独立写代码。纯大模型对话替代通用工具助手，不能因为曾讨论工具就安排首期开发。
- **D42、D94：** 选择新架构重建，不兼容旧数据和接口；未授权清理旧环境。
- **D51–56、D93：** 八种格式是目标，首期五种；只要求基础结构分块与父子、相邻扩展，不要求自动 OCR 或所有策略。
- **D64：** 提示词使用 Jinja2，不另建在线编辑中心。
- **D71、D81–87：** 评测集仅用项目文件管理，CLI + Ragas + 可选 LangSmith；Job 基础设施不扩展成评测队列。评测标准证据与历史对话证据不是同一数据。
- **D25、D89：** 断线继续执行（B），不是取消，也不恢复实时流。**D90–D94：** 多 Python 包（D）、前端单工程（A）、多 Schema（C）、完整核心 MVP（C）、分阶段重建（C）。

“分期”只验收该项首期部分；“后续”“暂缓”“跳过”不建首期任务，也不计为漏项。D60 首期验独立判断与安全输出，不验合并快路径。

## 产品与 Agent 边界

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D01 | 面向最终用户的多场景 AI 助手平台，不以发布通用 Agent SDK 为目标。 | 首期 | [01](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s01>) | [T00](tasks.md#t00)、[T26](tasks.md#t26) | [A01](acceptance.md#a01)、[A54](acceptance.md#a54) |
| D02 | Code First：原生 Python + LangGraph，不自创工作流 DSL。 | 首期 | [03](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s03>)、[05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>) | [T01](tasks.md#t01)、[T07](tasks.md#t07) | [A04](acceptance.md#a04)、[A15](acceptance.md#a15) |
| D03 | 独立 Agent 可直接运行，不强制平台主图。Supervisor 是后续可选的独立 Agent。 | 分期 | [05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>)、[07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | [T07](tasks.md#t07)、[T21](tasks.md#t21) | [A15](acceptance.md#a15)、[A43](acceptance.md#a43) |
| D04 | `AgentSpec` 声明契约和原生 Graph 工厂，Runtime 编译顶层图，不强制继承 `BaseAgent`。 | 首期 | [05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>) | [T07](tasks.md#t07) | [A15](acceptance.md#a15)、[A16](acceptance.md#a16) |
| D05 | 统一运行协议，业务自有强类型输入和输出；Chat 协议可选。运行状态与业务结果分离。 | 首期 | [05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>)、[24](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s24>) | [T07](tasks.md#t07)、[T10](tasks.md#t10) | [A15](acceptance.md#a15)、[A22](acceptance.md#a22) |
| D06 | 支持无状态与有状态执行。Runtime 管理 Checkpointer，业务决定哪些 State 保留或重置。 | 首期 | [05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>)、[09](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s09>) | [T07](tasks.md#t07)、[T09](tasks.md#t09) | [A16](acceptance.md#a16)、[A20](acceptance.md#a20) |
| D07 | 后续协作可使用原生 Subgraph、Agent Invocation、Agent as Tool；后者复用 Invocation。 | 后续 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |
| D08 | 协作上下文默认隔离，数据显式传递，可按需延续子会话。平台传递身份、权限上限、预算和追踪信息。 | 后续 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |
| D09 | 公共能力显式注入，由应用组装。不引入通用依赖注入容器。 | 首期 | [03](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s03>)、[04](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s04>) | [T01](tasks.md#t01)、[T07](tasks.md#t07) | [A04](acceptance.md#a04)、[A15](acceptance.md#a15) |
| D10 | 知识库、检索服务独立，RAG 能力可组合。Agent 与知识库多对多。 | 首期 | [03](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s03>)、[21](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s21>) | [T18](tasks.md#t18)、[T21](tasks.md#t21) | [A37](acceptance.md#a37)、[A43](acceptance.md#a43) |
| D11 | 物理 File 与逻辑 Document 分离；Document 仅属一个库。库内去重、跨库可重复，不提前建设跨库文件去重和向量复用。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>)、[26](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s26>) | [T14](tasks.md#t14) | [A29](acceptance.md#a29)、[A30](acceptance.md#a30) |
| D12 | 平台管模型资源，知识库管解析、分块、索引，Agent 管检索策略。首期沿用 BGE-M3 / 1024 维。 | 首期 | [11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>)、[17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>)、[21](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s21>) | [T03](tasks.md#t03)、[T13](tasks.md#t13)、[T18](tasks.md#t18) | [A08](acceptance.md#a08)、[A28](acceptance.md#a28)、[A38](acceptance.md#a38) |
| D13 | 后续工具使用原生 LangChain Tool、轻量注册和统一执行治理；允许业务私有工具，不强制所有公共能力工具化。 | 后续 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |
| D14 | MCP 可选，优先 Client，Server 按需。内部调用不绕行 MCP。 | 后续 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |
| D15 | 先交付独立专业助手，再考虑由 Supervisor 提供统一智能入口。 | 分期 | [01](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s01>)、[07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | [T11](tasks.md#t11)、[T21](tasks.md#t21) | [A23](acceptance.md#a23)、[A43](acceptance.md#a43) |
| D16 | 一个业务场景一个独立代码实现，产品中的 Assistant 与 Agent 一一对应，不另建助手实例层。改变知识库范围不创建新 Agent。 | 首期 | [01](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s01>)、[05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>) | [T07](tasks.md#t07)、[T11](tasks.md#t11)、[T21](tasks.md#t21) | [A15](acceptance.md#a15)、[A23](acceptance.md#a23)、[A43](acceptance.md#a43) |

## 身份、会话和首发助手

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D17 | Session 固定绑定一个 Agent。授权范围内可切换模型、知识库，不能把当前会话直接改成另一业务。 | 首期 | [08](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s08>)、[15](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s15>)、[16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>) | [T08](tasks.md#t08)、[T11](tasks.md#t11)、[T21](tasks.md#t21) | [A17](acceptance.md#a17)、[A23](acceptance.md#a23)、[A43](acceptance.md#a43) |
| D18 | History 保存对话记录，Context 是本次模型输入，Memory 是长期记忆，State 是业务执行状态。首期恢复历史、使用近期消息并控制 Token；摘要和长期记忆后置。 | 分期 | [09](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s09>)、[14](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s14>) | [T09](tasks.md#t09)、[T12](tasks.md#t12) | [A19](acceptance.md#a19)、[A20](acceptance.md#a20)、[A26](acceptance.md#a26) |
| D19 | 单组织、多用户，不做多租户 SaaS。 | 首期 | [01](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s01>)、[10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>) | [T05](tasks.md#t05) | [A11](acceptance.md#a11)、[A12](acceptance.md#a12) |
| D20 | 内部统一身份，首期本地账号密码、管理员创建用户，SSO/OIDC 后续再接。 | 分期 | [10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>) | [T05](tasks.md#t05)、[T06](tasks.md#t06) | [A11](acceptance.md#a11)、[A13](acceptance.md#a13) |
| D21 | RBAC 控制功能，ACL 控制资源，可授权给用户或角色。后端强制校验，不引入复杂 ABAC。 | 首期 | [10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>) | [T05](tasks.md#t05)、[T06](tasks.md#t06) | [A12](acceptance.md#a12)、[A14](acceptance.md#a14) |
| D22 | 平台管理模型，Agent 声明能力约束，用户切换主模型，节点可使用辅助模型；沿用 Model Gateway / LiteLLM，不做智能路由。 | 首期 | [11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>) | [T03](tasks.md#t03)、[T06](tasks.md#t06)、[T11](tasks.md#t11) | [A07](acceptance.md#a07)、[A14](acceptance.md#a14)、[A23](acceptance.md#a23) |
| D23 | 工作台与管理后台分开组织、共享基础设施。场景可以有独立页面，不强制统一聊天界面。 | 首期 | [25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T06](tasks.md#t06)、[T12](tasks.md#t12)、[T23](tasks.md#t23) | [A13](acceptance.md#a13)、[A25](acceptance.md#a25)、[A47](acceptance.md#a47) |
| D24 | 公共 Agent Client 消费统一运行事件和业务扩展事件；首期 SSE。不暴露内部 State、完整 Prompt 或原始思维链。 | 首期 | [24](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s24>)、[25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T10](tasks.md#t10)、[T12](tasks.md#t12)、[T23](tasks.md#t23) | [A22](acceptance.md#a22)、[A25](acceptance.md#a25)、[A47](acceptance.md#a47) |
| D25 | Session、Run、Step 分离。先做实时运行、持久化和取消；通用后台调度、Interrupt/Resume 后置。断线行为以 89 为准。 | 分期 | [06](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s06>)、[08](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s08>) | [T08](tasks.md#t08)、[T10](tasks.md#t10) | [A18](acceptance.md#a18)、[A21](acceptance.md#a21)、[A22](acceptance.md#a22) |
| D26 | 同一 Session 至多一个活动 Run，重复提交不排队；不同会话可并发，单次 Run 内节点可并行。未来等待 Interrupt 的 Run 仍占用会话。 | 分期 | [06](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s06>)、[26](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s26>) | [T08](tasks.md#t08)、[T10](tasks.md#t10) | [A17](acceptance.md#a17)、[A22](acceptance.md#a22) |
| D27 | 首期仅交付独立实现的 `general_chat` 与 `knowledge_qa`。 | 首期 | [15](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s15>)、[16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>) | [T11](tasks.md#t11)、[T21](tasks.md#t21)、[T26](tasks.md#t26) | [A23](acceptance.md#a23)、[A43](acceptance.md#a43)、[A54](acceptance.md#a54) |
| D28 | `general_chat` 是纯大模型对话：多轮、切换主模型、流式、历史、上下文预算、Markdown/代码、停止和重新生成。不含工具、联网、附件、多模态、MCP 和文件生成。 | 首期 | [15](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s15>)、[25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T11](tasks.md#t11)、[T12](tasks.md#t12) | [A23](acceptance.md#a23)、[A24](acceptance.md#a24)、[A25](acceptance.md#a25)、[A26](acceptance.md#a26) |
| D29 | 暂缓：通用工具的管理员配置、用户选择及授权策略。 | 暂缓 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |
| D30 | 暂缓：时间、计算、搜索、抓取、文件操作等通用工具清单。 | 暂缓 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |
| D31 | 跳过：未确定个人文件空间方案，不计入交付。 | 跳过 | [07](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s07>) | — | — |

## 知识问答与证据

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D32 | Strict RAG：只用本次可访问的知识库证据作答，禁止用模型自身知识兜底。 | 首期 | [16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T21](tasks.md#t21)、[T22](tasks.md#t22) | [A43](acceptance.md#a43)、[A45](acceptance.md#a45) |
| D33 | 部分有证据则部分回答，说明缺口；检索未命中不等于事实不存在。 | 首期 | [22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T22](tasks.md#t22)、[T23](tasks.md#t23) | [A45](acceptance.md#a45)、[A47](acceptance.md#a47) |
| D34 | Hybrid RAG：标准检索、自适应增强及后续受限自主取证共用同一张 `knowledge_qa` 图，不维护三套完整流程。 | 分期 | [16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>) | [T21](tasks.md#t21)、[T22](tasks.md#t22) | [A43](acceptance.md#a43)、[A45](acceptance.md#a45) |
| D35 | 用户多选知识库限定上限，Agent 在其中路由；不确定时检索全部已选且获授权的库。未选先提示，不能解释为不限范围。 | 首期 | [10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>)、[16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>)、[21](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s21>) | [T18](tasks.md#t18)、[T21](tasks.md#t21) | [A37](acceptance.md#a37)、[A43](acceptance.md#a43) |
| D36 | 切换知识库保留可用历史语义，重置临时取证状态并重新检索。Run 保存模型及资源元数据，证据留存以 77 为准。 | 首期 | [09](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s09>)、[16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>) | [T09](tasks.md#t09)、[T21](tasks.md#t21) | [A20](acceptance.md#a20)、[A43](acceptance.md#a43) |
| D37 | 行内引用、原文片段及定位。模型只选本次证据编号，后端校验并填充真实来源；首期不做生成后独立逐事实语义校验。 | 首期 | [22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>)、[24](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s24>) | [T22](tasks.md#t22)、[T23](tasks.md#t23) | [A46](acceptance.md#a46)、[A47](acceptance.md#a47) |
| D38 | 可折叠业务步骤、流式答案和实时引用，不展示内部思维链。 | 首期 | [08](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s08>)、[25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T10](tasks.md#t10)、[T23](tasks.md#t23) | [A22](acceptance.md#a22)、[A47](acceptance.md#a47) |
| D39 | 资料冲突时根据适用条件或明确替代关系解释；无法裁决则并列展示冲突和各自引用。 | 首期 | [22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T22](tasks.md#t22) | [A45](acceptance.md#a45) |
| D40 | 优先用可用上下文消歧，缺关键条件才追问；支持候选项和自然语言，限制连续澄清次数。 | 首期 | [16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T21](tasks.md#t21)、[T23](tasks.md#t23) | [A44](acceptance.md#a44)、[A47](acceptance.md#a47) |
| D41 | 普通澄清结束当前 Run，用户回复开启新 Run。仅真正暂停任务时使用 Interrupt/Resume。 | 首期 | [06](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s06>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T21](tasks.md#t21) | [A44](acceptance.md#a44) |

## 知识库、文档和解析

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D42 | 不兼容旧 API，不要求迁移旧文件、向量、会话或 Checkpoint。此决策不授权删除或重建现有数据。 | 首期 | [02](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s02>)、[30](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s30>) | [T00](tasks.md#t00)、[T02](tasks.md#t02)、[T26](tasks.md#t26) | [A01](acceptance.md#a01)、[A06](acceptance.md#a06)、[A53](acceptance.md#a53) |
| D43 | 平台统一管理知识库，不提供个人、团队或部门归属模式。 | 首期 | [17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>) | [T13](tasks.md#t13) | [A27](acceptance.md#a27) |
| D44 | 知识库是最小授权单元。`knowledge.use` 允许问答和查看实际引用片段；`read` 对应完整阅读及列表，`download` 对应下载，`manage` 对应管理，均为 `knowledge.*` 独立权限。管理权不自动授予内容访问权。 | 首期 | [10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>)、[17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>) | [T05](tasks.md#t05)、[T20](tasks.md#t20) | [A12](acceptance.md#a12)、[A42](acceptance.md#a42) |
| D45 | 多级目录与多标签。文档位于根目录或单个文件夹；目录、标签可用于检索过滤，不作为 ACL。管理属性变化不重新向量化。 | 首期 | [17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>) | [T13](tasks.md#t13)、[T18](tasks.md#t18) | [A27](acceptance.md#a27)、[A37](acceptance.md#a37) |
| D46 | Document 与 DocumentVersion 分离。新内容创建候选版本，处理成功原子切换，失败保留当前生效版本。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>) | [T14](tasks.md#t14)、[T17](tasks.md#t17) | [A30](acceptance.md#a30)、[A36](acceptance.md#a36) |
| D47 | IndexRevision 与内容版本分离，保存处理配置快照。仅重建索引不产生文档版本，失败不影响旧索引服务。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>)、[20](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s20>) | [T17](tasks.md#t17) | [A36](acceptance.md#a36) |
| D48 | 平台默认配置、知识库配置、文档级允许字段覆盖。入库配置与检索策略分开；不可任意更换 Embedding 模型或维度。 | 首期 | [17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>) | [T03](tasks.md#t03)、[T13](tasks.md#t13) | [A08](acceptance.md#a08)、[A28](acceptance.md#a28) |
| D49 | 配置变更显示影响范围，可仅保存或经管理员确认重建部分、全部受影响文档。配置过期与处理状态独立。 | 首期 | [17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>)、[25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T13](tasks.md#t13)、[T20](tasks.md#t20) | [A28](acceptance.md#a28)、[A42](acceptance.md#a42) |
| D50 | 分阶段保存文件、解析、标准化、分块和向量产物；按输入、配置指纹和处理器版本复用，保留来源位置与预览。首期做基础增量处理。 | 首期 | [19](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s19>)、[20](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s20>) | [T16](tasks.md#t16)、[T17](tasks.md#t17) | [A33](acceptance.md#a33)、[A35](acceptance.md#a35) |
| D51 | 目标八种格式。按 93 修订，首期 PDF、MD、TXT、HTML、DOCX；XLSX、CSV、PPTX 后置。表格用于知识提取，不做数据分析。 | 分期 | [19](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s19>)、[29](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s29>) | [T16](tasks.md#t16) | [A33](acceptance.md#a33)、[A34](acceptance.md#a34) |
| D52 | 后续 OCR：原生文本优先，按页检测与手动覆盖，支持 `off/auto/force`，记录质量、异常及处理方式。 | 后续 | [19](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s19>) | — | — |
| D53 | 后续统一 OCR Service，Provider 可替换，不强制走 LiteLLM，不自动向云端降级。尚未指定具体引擎。 | 后续 | [19](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s19>) | — | — |
| D54 | 不同格式独立解析器，统一 DocumentParser 协议和 ParsedDocument，按需增强，不要求独立部署解析服务。 | 首期 | [19](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s19>) | [T16](tasks.md#t16) | [A33](acceptance.md#a33)、[A34](acceptance.md#a34) |
| D55 | 结构与内容特征驱动的分块，按需提供自动、通用、结构、条款、表格、幻灯片和自定义策略。保留标题及定位；首期不做 AI 语义分块。 | 分期 | [20](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s20>) | [T17](tasks.md#t17) | [A35](acceptance.md#a35) |
| D56 | Child 为主要检索单元，Parent 与相邻块补充上下文。去重、控制预算、精确引用，不默认多层向量化。 | 首期 | [20](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s20>)、[21](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s21>) | [T17](tasks.md#t17)、[T18](tasks.md#t18) | [A35](acceptance.md#a35)、[A37](acceptance.md#a37) |

## 检索、模型与提示词

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D57 | 组合式 Retrieval Service。Dense、BM25 并行，RRF 融合，支持元数据过滤。各路强制权限范围，保留分数和排名用于检索测试、评测。 | 首期 | [21](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s21>) | [T18](tasks.md#t18) | [A37](acceptance.md#a37)、[A38](acceptance.md#a38) |
| D58 | 重排经模型网关，策略 `disabled`、`optional`、`required`。知识问答默认 `optional`，服务异常可降级，不能放松证据约束。重排分数不代表证据充分。 | 首期 | [11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>)、[21](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s21>) | [T18](tasks.md#t18) | [A38](acceptance.md#a38) |
| D59 | 确定性证据校验 + LLM 证据评估 + 业务代码决策。区分充分、部分、不足、冲突、歧义。 | 首期 | [13](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s13>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T04](tasks.md#t04)、[T22](tasks.md#t22) | [A10](acceptance.md#a10)、[A45](acceptance.md#a45) |
| D60 | 目标支持简单问题合并评估和生成，先校验决策再流式输出；不可靠时切换到独立评估。复杂问题分开评估和生成。 | 分期 | [16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T22](tasks.md#t22) | [A45](acceptance.md#a45)、[A46](acceptance.md#a46) |
| D61 | 简单问题直接检索，多轮问题按需消解指代、改写。后续支持拆解及按缺口扩展。保留原始问题和改写轨迹，不改关键条件、不扩大授权范围。 | 分期 | [16](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s16>) | [T21](tasks.md#t21) | [A43](acceptance.md#a43)、[A44](acceptance.md#a44) |
| D62 | 平台提供总执行预算，业务补充自身约束。覆盖耗时、模型调用、Token、步骤、并行、重试；为最终回答预留资源，识别无效循环。后续子 Agent 共享预算，并行分支预留和结算。不做计费中心。 | 分期 | [14](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s14>) | [T09](tasks.md#t09) | [A19](acceptance.md#a19) |
| D63 | 统一 Context Builder，Agent 和节点决定组装内容。系统指令、历史、用户输入、证据、任务上下文分区预算，切换模型时重算并记录裁剪原因。不直接发送完整 State。 | 首期 | [09](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s09>)、[14](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s14>) | [T09](tasks.md#t09) | [A19](acceptance.md#a19)、[A20](acceptance.md#a20) |
| D64 | 使用 Jinja2 管理独立 `.j2` 模板，公共指令与业务、节点提示词分开，Git 管理版本。流程和权限由 Python 控制，不建设在线 Prompt 中心。 | 首期 | [12](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s12>) | [T04](tasks.md#t04) | [A09](acceptance.md#a09) |
| D65 | Pydantic Schema 是结构化输出的权威定义。统一适配原生结构化输出、Tool Calling、JSON Mode 和按需 Prompt JSON；统一解析、校验、有限重试。关键节点可拒绝弱降级，业务负责语义校验。自然语言保留流式。 | 首期 | [13](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s13>) | [T04](tasks.md#t04)、[T22](tasks.md#t22) | [A10](acceptance.md#a10)、[A45](acceptance.md#a45) |
| D66 | 模型资源仅通过 YAML 和环境变量管理，模型授权独立。无数据库模型配置、供应商及凭证管理后台。 | 首期 | [11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>) | [T03](tasks.md#t03) | [A08](acceptance.md#a08) |
| D67 | 主模型仅允许同模型有限重试，不自动跨模型切换。辅助模型只允许 YAML 显式声明的备用模型，并满足能力、权限、预算约束。流式开始后不切换拼接。Embedding 限兼容服务，重排执行 58 的策略。 | 首期 | [11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>)、[14](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s14>) | [T03](tasks.md#t03)、[T18](tasks.md#t18) | [A07](acceptance.md#a07)、[A38](acceptance.md#a38) |
| D68 | Agent 代码声明模型角色和能力要求，YAML 绑定实际模型和备用模型，不同角色可复用模型。 | 首期 | [05](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>)、[11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>) | [T03](tasks.md#t03)、[T07](tasks.md#t07) | [A08](acceptance.md#a08)、[A15](acceptance.md#a15) |
| D69 | 不增加知识库与模型之间的额外白名单、信任域或 DLP。部署方负责模型可信性和数据边界；仍校验用户的 Agent、知识库、模型权限和模型能力。 | 首期 | [10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>)、[11](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s11>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T03](tasks.md#t03)、[T05](tasks.md#t05)、[T25](tasks.md#t25) | [A07](acceptance.md#a07)、[A12](acceptance.md#a12)、[A52](acceptance.md#a52) |

## 任务、上传、发布及删除

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D70 | PostgreSQL 持久化队列 + 单个常驻 Ingestion Worker。多批次顺序消费，可在任务内批处理；不因其他批次运行拒绝提交。不引入外部消息队列或多 Worker 调度。 | 首期 | [23](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s23>) | [T15](tasks.md#t15) | [A31](acceptance.md#a31)、[A32](acceptance.md#a32) |
| D71 | 共享轻量 Job 基础设施，入库任务与 AgentRun 的业务模型分开。公共排队、领取、取消及异常恢复按需实现。按 86 修订，不设评测队列和 Evaluation Worker。 | 首期 | [06](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s06>)、[23](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s23>)、[27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>) | [T15](tasks.md#t15)、[T24](tasks.md#t24) | [A31](acceptance.md#a31)、[A49](acceptance.md#a49) |
| D72 | 新文档及新版本上传后均待处理。管理员单个、批量或全部手动提交；无上传即入库开关。成功自动生效，不另加审核。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>)、[23](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s23>) | [T14](tasks.md#t14)、[T15](tasks.md#t15)、[T17](tasks.md#t17) | [A29](acceptance.md#a29)、[A31](acceptance.md#a31)、[A36](acceptance.md#a36) |
| D73 | 单文件、多文件、拖拽和文件夹上传，保留目录，支持标签、进度、取消、重试、汇总。前端受控并发，后端逐文件接收。分片、断点续传、秒传、对象存储直传暂缓。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>)、[25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T14](tasks.md#t14)、[T20](tasks.md#t20) | [A29](acceptance.md#a29)、[A41](acceptance.md#a41) |
| D74 | 库内 SHA256 相同直接跳过；同目录同名但内容不同可选新版本、重命名保留两份或跳过，支持批量应用。跨目录同名异内容独立。提供显式新版本入口，标题与原始文件名分开。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>) | [T14](tasks.md#t14)、[T20](tasks.md#t20) | [A29](acceptance.md#a29)、[A30](acceptance.md#a30)、[A41](acceptance.md#a41) |
| D75 | 文档单个或批量永久删除，二次确认，先停止关联任务。清理版本、不再引用的文件及处理产物、索引、向量和标签关联，保留目录及标签本身；失败可重试，不设回收站。 | 首期 | [23](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s23>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T19](tasks.md#t19) | [A39](acceptance.md#a39) |
| D76 | 稳定状态只保留生效文档版本和索引。候选构建期间可共存；失败保留原生效版本及待重试候选。成功切换后清理不再引用的旧产物，不提供旧版本浏览、下载或回滚。 | 首期 | [18](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s18>)、[20](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s20>) | [T17](tasks.md#t17)、[T19](tasks.md#t19) | [A36](acceptance.md#a36)、[A39](acceptance.md#a39) |
| D77 | 历史问答仅保留回答及引用元数据，如库、文档、版本、索引、块标识、标题、页码和章节。不保存原文或检索证据快照。查看时重新鉴权，旧内容失效不可用新版本冒充。 | 首期 | [09](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s09>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T09](tasks.md#t09)、[T22](tasks.md#t22)、[T23](tasks.md#t23) | [A20](acceptance.md#a20)、[A46](acceptance.md#a46)、[A48](acceptance.md#a48) |
| D78 | 非空库也可永久删除。展示影响范围、输入名称确认后进入 `deleting`，立即禁止业务访问；异步清理任务、文档、文件、索引、目录、标签和 ACL，失败可重试。历史会话和引用元数据保留，原文失效。 | 首期 | [23](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s23>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T19](tasks.md#t19)、[T23](tasks.md#t23) | [A40](acceptance.md#a40)、[A48](acceptance.md#a48) |
| D79 | 无启停、发布、归档或回收站。创建后按授权可用；`deleting` 只是删除中的临时状态。 | 首期 | [17](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s17>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T13](tasks.md#t13)、[T19](tasks.md#t19) | [A27](acceptance.md#a27)、[A40](acceptance.md#a40) |
| D80 | 每次 Run 重新鉴权，自动移除已撤权库并提示。历史回答仍可看，涉及撤权库的回答不得进入新上下文，引用原文禁止读取。全部失权则提示重选。 | 首期 | [09](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s09>)、[10](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s10>)、[22](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s22>) | [T09](tasks.md#t09)、[T21](tasks.md#t21)、[T23](tasks.md#t23) | [A20](acceptance.md#a20)、[A43](acceptance.md#a43)、[A48](acceptance.md#a48) |

## 评测、观测与断线

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D81 | 共用评测执行、结果汇总及对比基础能力，业务 Agent 可选提供自己的样本结构、指标及评分规则。管理能力按 85、86 收缩。 | 首期 | [27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>) | [T24](tasks.md#t24)、[T25](tasks.md#t25) | [A49](acceptance.md#a49)、[A50](acceptance.md#a50)、[A51](acceptance.md#a51) |
| D82 | 目标覆盖检索、重排、生成、引用、端到端和性能。首期重点是基础检索和端到端评测，不为每个图节点建设单独的评测模块。 | 分期 | [27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>)、[29](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s29>) | [T24](tasks.md#t24)、[T25](tasks.md#t25) | [A50](acceptance.md#a50)、[A51](acceptance.md#a51) |
| D83 | 数据集归属单个 Agent，一个 Agent 可有多个数据集。Pydantic 定义样本结构和各类评测的必填字段。按 85 修订，逻辑模型不落数据库。 | 首期 | [27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>) | [T24](tasks.md#t24) | [A49](acceptance.md#a49) |
| D84 | 标准证据由文档标识、证据文本、可选页码或章节组成。可评估多个块联合覆盖，不绑定运行时 Chunk ID。文档更新后检查有效性，删除后标记失效。无需完整知识库快照，标准证据需独立控制访问。 | 首期 | [27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T24](tasks.md#t24) | [A50](acceptance.md#a50) |
| D85 | 在项目中用文件和 Git 维护评测集。首期不做数据集后台、CRUD、数据库表、导入导出、自动生成和审核。真实敏感样本不提交到仓库。 | 首期 | [27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>) | [T24](tasks.md#t24) | [A49](acceptance.md#a49) |
| D86 | CLI 执行，先用 LangSmith 与 Ragas，保留业务规则校验及本地报告。无评测 API、数据库任务、独立 Worker 或自研实验平台。LangSmith 的启停遵循 87。 | 首期 | [27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>) | [T24](tasks.md#t24)、[T25](tasks.md#t25) | [A49](acceptance.md#a49)、[A51](acceptance.md#a51)、[A52](acceptance.md#a52) |
| D87 | 本地持久化业务记录、模型、用量、耗时和错误摘要。LangSmith 默认关闭、按环境启用，负责可选技术追踪和实验分析；其故障不得阻断正常业务或本地评测。 | 首期 | [08](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s08>)、[27](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s27>)、[28](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s28>) | [T08](tasks.md#t08)、[T25](tasks.md#t25) | [A18](acceptance.md#a18)、[A52](acceptance.md#a52) |
| D88 | 独立轻量 `RunStep` 持久化用户可见的标题、状态、顺序、摘要、耗时等；业务主动选取步骤，可表达父子关系。不把图中每个 Node 映射为 Step。 | 首期 | [08](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s08>)、[24](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s24>) | [T08](tasks.md#t08)、[T23](tasks.md#t23) | [A18](acceptance.md#a18)、[A47](acceptance.md#a47) |
| D89 | SSE 断开后原 Run 继续，完成后保存结果；再次进入可查看状态和最终结果，不恢复实时流、不回放 Token。主动停止与断开连接是不同操作。不承诺进程重启续跑。 | 首期 | [06](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s06>)、[24](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s24>) | [T10](tasks.md#t10)、[T12](tasks.md#t12) | [A21](acceptance.md#a21)、[A26](acceptance.md#a26) |

## 工程、范围与交付

| 决策 | 最终结论 | 范围 | 章节 | 任务 | 验收 |
|---|---|---|---|---|---|
| D90 | 后端 Monorepo 多 Python Package。应用、公共能力和独立 Agent 分包，独立声明依赖、独立测试，由应用组装。优先进程内调用，不要求拆微服务或发布 PyPI。 | 首期 | [04](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s04>) | [T01](tasks.md#t01) | [A03](acceptance.md#a03)、[A04](acceptance.md#a04) |
| D91 | 前端保留单个 Vite + React + TypeScript 工程，工作台和管理后台按路由、布局及业务模块隔离，共用 UI、认证、API Client 和 Agent Client。 | 首期 | [25](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) | [T06](tasks.md#t06)、[T12](tasks.md#t12)、[T20](tasks.md#t20)、[T23](tasks.md#t23) | [A13](acceptance.md#a13)、[A25](acceptance.md#a25)、[A42](acceptance.md#a42)、[A47](acceptance.md#a47) |
| D92 | PostgreSQL + pgvector 单数据库、多业务 Schema；统一 Alembic 管项目业务表，迁移与应用启动分离。LangGraph Checkpoint 使用独立 Schema 和原生初始化机制。允许必要的跨 Schema 事务与关联。 | 首期 | [26](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s26>) | [T02](tasks.md#t02) | [A05](acceptance.md#a05)、[A06](acceptance.md#a06) |
| D93 | C：首期交付核心功能完整版本。以 v0.2 第 9 节范围表为准，含两个助手、身份、平台运行、知识管理、五种格式、严格问答和研发评测。 | 首期 | [29](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s29>) | [T00](tasks.md#t00)、[T26](tasks.md#t26) | [A01](acceptance.md#a01)、[A54](acceptance.md#a54) |
| D94 | C：新架构重建 + 选择性复用 + 分阶段交付。按阶段独立设计、开发、测试和验收，不为旧接口或旧存储形状保留临时兼容层。 | 首期 | [02](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s02>)、[30](<../../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s30>) | [T00](tasks.md#t00)、[T26](tasks.md#t26) | [A01](acceptance.md#a01)、[A02](acceptance.md#a02)、[A53](acceptance.md#a53)、[A54](acceptance.md#a54) |
