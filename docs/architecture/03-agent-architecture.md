# 03 场景 Agent 与注册契约

[架构目录](README.md) · [需求基线：AgentSpec](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s05>) · [运行时](04-runtime-architecture.md)

<a id="arch-006"></a>
## ARCH-006 · 显式注册原生图，按需适配聊天（已确认）

**已定边界：** 不同场景是不同代码实现。用户选择助手，会话绑定其 key。平台不从问题猜测应该运行哪张图。首期只有纯大模型对话和知识库问答，不实现通用工具型 Agent。

**建议：** 每个业务包导出一个 `make_spec` 工厂。Runtime 定义不可变的 `AgentSpec`，包含 `key`、展示名、输入和结果 Pydantic 类型、模型角色、状态模式、原生 `build_graph` 工厂及可选 `chat_adapter`。在 v0.3 草图上增加可选 `prepare`，用于执行前的业务校验。无需基类、反射扫描或数据库脚本。

```python
# apps/api 组装示意；仅绑定进程级无请求状态的依赖
registry.register(chat.make_spec(chat_model=gateway.chat))
registry.register(knowledge.make_spec(
    chat_model=gateway.chat, structured=gateway.structured,
    retriever=search, authorize=identity.authorize_kbs,
))
registry.compile_all(checkpointer=checkpoint_store)
```

| 阶段 | 公共层 | 业务包 |
|---|---|---|
| 注册 | 校验 key 唯一、Schema、声明的角色和模板；编译顶层图 | 返回未编译图；按需组织节点、条件边和子图 |
| 准备 | 校验身份、会话绑定和模型，按输入类型解析，调用 `prepare` | 拒绝额外字段；问答计算有效库，空范围时返回重选提示，不调用模型 |
| 执行 | 为每次调用新建 `RunContext`，提供预算、取消、受控事件和临时空间 | 节点只使用注入的能力与本轮参数；并行写入明确合并规则 |
| 收尾 | 按输出类型验证后调用可选适配器，交给用例提交 | `ChatAdapter` 生成用户消息、引用绑定、澄清选项；结构化任务可不生成消息 |

### 两张图的差异

- `general_chat`：输入只接受非空 `text`，由平台送入安全历史；渲染系统约束 → 主模型流式生成 → 返回正式文本。无工具定义、文件解析、知识库或检索依赖。更换主模型只重算输入预算。
- `knowledge_qa`：输入另有 `knowledge_base_ids`；授权后进入[知识问答图](08-rag-architecture.md)。输出包含 `answer_status`、文本、证据编号及可选缺口或澄清信息。检索策略只存在于业务代码中。
- 复用的是模型、历史、安全事件等能力，不是固定的工作流。图工厂可捕获服务，不得捕获当前用户、可变消息数组、取消信号或数据库事务。

### 如何接入第三个场景

1. 在 `agents/` 新建独立包，编写输入、输出、状态、图与 `.j2` 文件，明确使用的模型角色和端口。先用假依赖跑单包测试。
2. 在需要的入口显式注册并授予访问权；只有需要工作台交互时才实现聊天投影或专属界面。新增场景不修改 Runtime 的条件分支。
3. 用仅返回 `{labels: [...]}` 的测试图证明平台不读取 `answer`。重复 key、遗漏必需依赖在启动时报错；运行中非法输出不能保存为成功。

**取舍：** 新包需发布应用才能上线，换来依赖可审查、接口有类型、测试可复现。首期不预建 Supervisor、MCP、跨 Agent 委托或插件市场。

**验证：** T07、T11、T21 → [A15–A16](../requirements/assistant-platform/acceptance.md#a15)、[A23](../requirements/assistant-platform/acceptance.md#a23)、[A43](../requirements/assistant-platform/acceptance.md#a43)。
