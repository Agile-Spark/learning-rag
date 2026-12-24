# 13 前端工程与交互状态

[架构目录](README.md) · [页面行为清单](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s25>) · [传输协议](12-api-architecture.md)

<a id="arch-016"></a>
## ARCH-016 · 单工程双布局，共用 Agent Client（已确认）

保留 npm、Vite、React、TypeScript 及现有 UI 基础。建议按路由划分工作台和管理端，复用登录、权限、请求错误处理和事件协议。先用局部状态与纯 reducer 表达流式交互，不为两个助手各写一套请求层，也不强制引入新状态框架。

```text
frontend/src/
  app/                       路由、登录恢复、工作台与管理布局
  shared/auth/               当前主体、目录刷新、退出清理
  shared/api/                JSON、错误归一、请求取消
  shared/agent-client/       SSE 解码、事件分发、Run 状态查询
  shared/ui/                 通用反馈与受限 Markdown
  workspace/                 会话列表、对话、知识问答、引用面板
  admin/                     授权、知识库、文档、任务、检索测试
```

### 一条消息如何恢复

| 状态 | 客户端动作 | 退出条件 |
|---|---|---|
| 编辑中 | 校验模型、文本及必要选库；生成一次请求标识 | 点击发送后锁住该会话发送入口 |
| 提交中 | 按响应状态和 Content-Type 分流；失败不自动重发 | SSE、已存在 Run 的 JSON、流前拒绝或未知结果 |
| 生成中 | 按 Run 和序号合并正文；按 `step_id` 更新步骤；暂存引用元数据 | 用户主动停止、收到终态、连接中断 |
| 停止中 | 调用停止接口，仍视为活动，不抢先解锁 | 以服务端取消或已完成的结果为准 |
| 连接丢失或重开 | 先按已知 ID 或请求键查询；活动时有限频率刷新状态 | 读到终态后刷新正式消息和步骤，不续接 Token |
| 已结束 | 失败、取消的草稿标未完成，不补写历史 | 重新生成使用原输入标识和新请求键 |

客户端使用支持 POST 的流式读取，先增量解码 UTF-8，再处理换行、空行和多行 `data`。忽略心跳和未知非终态扩展。切页只中止读取，不能调用停止；用主体、会话、Run 和订阅代次拒绝迟到事件。登出、换号清空目录、草稿、查询缓存和引用片段。

### 页面边界

- `/workspace/chat` 提供历史、换模型、停止和重新生成，不显示库或工具入口。`/workspace/knowledge` 扩展多选、有效范围提示、折叠步骤、澄清以及引用面板。来源只能由后端绑定生成；引用失效保留标题。禁止执行模型生成的脚本或原始 HTML。
- `/admin/access` 解释直接和角色授权。深链接刷新先恢复主体，再决定能否加载页面。仅有管理权时不请求正文、分块或调试数据。路由守卫不能替代 API 鉴权。
- `/admin/knowledge/:id` 逐文件限并发上传，分别统计新增、版本、跳过、失败、取消和待决策。批量操作只处理待决项，重试不重复上传成功项。保存配置不会自动提交任务。删除弹窗绑定影响快照，目标变更重新确认。
- `/admin/jobs` 区分当前可用版本、候选失败、配置过期与任务进度。`/admin/retrieval` 展示真实排序与降级，区分空命中、无权限和故障。所有关键操作覆盖加载、空态、拒绝、重试及键盘访问。

**验证：** T06、T12、T20、T23 → [A13–A14](../requirements/assistant-platform/acceptance.md#a13)、[A25–A26](../requirements/assistant-platform/acceptance.md#a25)、[A41–A42](../requirements/assistant-platform/acceptance.md#a41)、[A47–A48](../requirements/assistant-platform/acceptance.md#a47)。本章是交互架构，不代表视觉稿已确认。
