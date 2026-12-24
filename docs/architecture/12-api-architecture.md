# 12 HTTP API 与 SSE 协议

[架构目录](README.md) · [逐端点清单](<../nexa-agent 多场景 AI 助手平台设计方案 v0.3.md#s24>) · [执行状态机](04-runtime-architecture.md) · [客户端](13-frontend-architecture.md)

<a id="arch-015"></a>
## ARCH-015 · 首次 POST 直接流式返回，断开后只读状态（已确认）

建议同源代理 `/api`，下列路径相对此入口。流式提交与创建 Run 一次完成，不额外建立订阅服务。代价是客户端必须区分事件流、重复请求的 JSON 和流前错误。首期不兼容旧 `/chat`，不返回 `contexts`。

| API 组 | 主要契约 |
|---|---|
| `/auth/login`、`/auth/logout`、`/me` | 登录、退出和当前权限；登录凭据不放 URL |
| `/assistants`、`/models`、`/knowledge-bases` | 按操作筛选资源；列表返回 `items` 和 `next_cursor` |
| `/sessions`、`/sessions/{id}/messages` | 会话绑定助手；历史含正式消息、步骤和引用元数据 |
| `/sessions/{id}/runs`、`/runs/{id}`、`/runs/{id}/cancel` | POST 提交，GET 查询，POST 请求停止；建议增设 `GET /sessions/{id}/runs?request_id=…` 查丢失回执 |
| `/messages/{id}/citations/{ordinal}` | 只返回已绑定且当前可读的精确片段，禁止持久缓存 |
| `/admin/users`、`/admin/roles`、`/admin/grants` | 维护主体、角色和有效授权来源 |
| `/admin/kbs`、`/admin/documents`、`/admin/jobs` | 配置影响与保存分开；上传逐文件回执；人工提交返回任务 ID 和逐项受理结果；删除须确认影响 |
| `/admin/retrieval/test` | 复用授权检索，返回各路排名与定位，不写对话 |

### 请求与响应分支

`POST /sessions/s1/runs`，声明接受 `text/event-stream` 与 `application/json`。`input` 与 `regenerate_from` 互斥；后者是原输入消息标识。纯对话只接受 `input.text`。

```json
{"request_id":"req-17","model_id":"chat_a","input":{"text":"出差需要申请吗？","knowledge_base_ids":["k1"]}}
```

- 新请求受理并启动后返回 SSE。相同请求重放返回 JSON，如 `{"run_id":"r17","status":"running"}`，不能另开执行。未取得 Run ID 就断开时，先按会话和请求键查询，不自动重发。
- 流前失败用 JSON：`401` 登录失效，`403` 无功能权限，`404` 对象不可见，`409` 会话忙或请求键改参，`422` 输入或资源选择无效，`503` 必需依赖不可用。错误包含 `code`、安全 `message`、`request_id` 和 `retryable`。未受理不产生 Run。
- 已经开流后不再改 HTTP 状态。每帧以空行分隔，允许注释心跳；业务扩展按 Agent 命名空间命名，不能重定义通用终态；`seq` 只用于本连接排序，`sequence` 才是持久化步骤顺序。

```text
event: run.started
data: {"run_id":"r17","seq":1,"status":"running","effective_kb_ids":["k1"]}

event: step.updated
data: {"run_id":"r17","seq":2,"step_id":"st1","sequence":1,"title":"检索资料","status":"succeeded"}

event: citation
data: {"run_id":"r17","seq":3,"ordinal":1,"title":"差旅规定","page":3}

event: message.delta
data: {"run_id":"r17","seq":4,"text":"出差应事先申请。[E1]"}

event: run.done
data: {"run_id":"r17","seq":5,"status":"completed","message_id":"m18","answer_status":"answered"}

```

连接仍在时只发一个终态。完成或取消使用 `run.done`，取消为 `cancelled` 且无成功消息；执行失败使用 `run.error`，含 `status=failed`、安全错误码和可重试标志。终态只能来自已提交记录。取消请求受理可先返回 `cancelling`。手动重试执行须换新请求键；未知终态先查询而非推测。

**验证：** T08、T10、T12、T22 → [A17](../requirements/assistant-platform/acceptance.md#a17)、[A21–A22](../requirements/assistant-platform/acceptance.md#a21)、[A25–A26](../requirements/assistant-platform/acceptance.md#a25)、[A46](../requirements/assistant-platform/acceptance.md#a46)。记录原始响应类型、拆帧、取消和断开后数据库结果。
