# 个人身份、角色权限与会话隔离｜架构设计 v0.2

**状态：D1–D4 已确认，未实施。** 2026-12-24 · P0 · 源码基线 `bb3b9d5`（另含工作区已确认需求）。

[需求说明](../../requirements/identity-access/requirement.md) · [用户决定](../../requirements/identity-access/decisions.md) · [验收标准](../../requirements/identity-access/acceptance.md) · [实施顺序与验证计划](rollout.md) · [实施任务拆分](tasks.md)

## 1. 设计结论

保留现有 React、FastAPI、PostgreSQL 和 LangGraph，不增加认证微服务、Redis 或第二套问答引擎。浏览器用本地账号密码登录，服务端逐次查验登录状态；问答服务在读取任何对话前，先验证该对话属于当前用户。**角色决定能调用哪些功能，所有者决定能操作哪条对话。管理员也不例外。**

已确认的 Q1–Q4 是约束，不再重新选型：本地账号、员工和系统管理员两种角色、单库共享知识、旧共享数据原样隔离。§9 汇总已确认的 D1–D4。接口名、表结构等实现细节仍为设计方案，不是已上线行为。

**D1 已确认：首期由管理员统一设置初始密码和重置后的新密码。** 员工拿到密码即可登录，不设额外激活步骤。管理员不能用管理权限直接访问员工会话，但知道员工密码的人可以用该账号登录，因此首期需要信任负责设密的管理员。详见 §4。

## 2. 现状与责任边界

| 现有实现 | 需要改变的责任 |
|---|---|
| [app.py](../../../backend/src/api/admin/app.py) 两次挂载业务路由，[routers](../../../backend/src/api/admin/routers/__init__.py) 统一依赖 `require_token` | 只定义一份权限策略，根路径和 `/api` 共用。按匿名、登录、管理员分组，遗漏策略的路由拒绝注册。 |
| [deps.py](../../../backend/src/api/admin/deps.py) 使用应用级 Agent 单例，初始化模型可能返回 503 | 认证与归属判断不依赖模型。不可把当前用户放在 `app.state`、共享 Agent 或全局变量中。 |
| [chat.py](../../../backend/src/api/admin/routers/chat.py) 将生成器直接包装成 SSE | 路由在构造 `StreamingResponse` **之前**完成授权与占用；不能在生成器第一次迭代时才拒绝。 |
| [runtime.py](../../../backend/src/rag_agent/agent/runtime.py) 默认用户及失败轨迹写 `admin`，[initialize.py](../../../backend/src/rag_agent/agent/nodes/initialize.py) 还有兜底 | 移除三处默认身份，显式传递可信执行上下文。问答、历史、删除都用内部线程键。 |
| [traces.py](../../../backend/src/rag_agent/observability/traces.py) 按轨迹推导会话，成功轨迹在 `done` 后才尝试保存 | 会话表是归属与列表的唯一依据。轨迹只负责诊断及用量，丢失不能更改所有权。 |
| [finish.py](../../../backend/src/rag_agent/agent/nodes/finish.py) 同时构造引用、检索原文及诊断数据；[评测 worker](../../../backend/src/worker/evaluation/main.py) 直接调用运行时 | 评测保留内部响应；HTTP 对事件、历史和嵌套字段做白名单投影，不从图中删掉评测需要的内容。 |

```mermaid
flowchart TD
  Web[React 同源请求] --> API[FastAPI 根路径与 /api]
  API --> Auth[登录会话校验与角色判断]
  Auth -->|管理员| Admin[账号管理 / 文档 / 检索调试 / 汇总]
  Auth -->|两种角色| Chat[问答服务：验证所有者]
  Chat -->|已授权对话| Runtime[共享 AgentRuntime]
  Eval[评测 worker · 系统身份] -->|独立命名空间| Runtime
  Runtime --> KB[同一知识库]
  Runtime --> Saver[PostgresSaver]
  Runtime --> Trace[TraceStore]
  Chat --> Views[历史 / 用量 / SSE 输出投影]
  Views --> Web
```

**代码落点（拟新增或调整）：** `api/admin` 负责 HTTP、Cookie、权限依赖及公开响应；`rag_agent/identity` 负责账号、密码与登录会话；`rag_agent/agent` 内的对话服务负责归属和运行生命周期；`observability/traces.py` 提供限定范围的查询。领域层不导入 FastAPI。现有入库、检索、重排、模型网关和文档权限范围不变。

## 3. 数据模型与不变量

采用[现有迁移机制](../../../backend/src/rag_agent/infrastructure/db/migrate.py)，在 v3 之后追加一个增量版本（当前可用 v4，实施时复核）。新表使用现有业务 schema；时间字段为 `timestamptz`。以下是逻辑契约，不是可执行迁移。

| 表 | 关键字段 | 约束与用途 |
|---|---|---|
| `users` | `id UUID`、`username`、`username_key`、`password_hash`、`role`、`enabled`、`created_at`、`updated_at` | 主键不可变；统一规范化登录名后非空唯一，不以用户名关联历史。角色仅 `employee / admin`。`password_hash` 非空，开户时写入。首期不物理删账号。 |
| `auth_sessions` | `token_digest`、`user_id`、`csrf_token`、`created_at`、`last_seen_at`、`expires_at`、`revoked_at` | 摘要主键，外键指向用户。索引 `(user_id, revoked_at)`、`expires_at`。一条记录对应一次设备登录，不缓存角色。 |
| `chat_sessions` | `session_id TEXT`、`owner_id UUID`、`title`、`state`、`active_request_id`、`lease_expires_at TIMESTAMPTZ NULL`、`created_at`、`updated_at` | 服务端生成 32 位十六进制主键；所有者非空、外键指向用户、不可转让。索引 `(owner_id, updated_at DESC, session_id DESC)` 及运行中租约部分索引。仅 `running` 有占用标识。 |
| `agent_traces`（已有） | `trace_id`、`request_id`、`session_id`、`user_id TEXT` 等 | 保留原结构与旧值；个人记录使用规范 UUID 文本。联合匹配会话和所有者，不将旧 `admin` 转换为 UUID。按查询计划决定是否补索引。 |
| `checkpoints*`（已有） | LangGraph 内部存储 | 不修改表结构，不从表中反推所有者，不批量改写旧线程。 |

**三个标识不能混用：** 登录 Cookie 证明本次登录；对外 `session_id` 只定位一段对话；内部 `thread_id` 只定位图状态。前端永远不传 `owner_id`、`user_id`、`role` 或 `thread_id` 来指定问答身份。

| 执行类型 | 轨迹主体与会话 | 内部 `thread_id` | 个人 API 是否可见 |
|---|---|---|---|
| 个人 | `user_id = str(users.id)`，会话必须已有归属行 | `chat:v1:<session_id>` | 仅本人；原始轨迹还要求管理员角色 |
| 评测 | 固定内部主体 `system:evaluation`，独立生成 `eval:<随机值>`，不创建个人会话 | `eval:v1:<随机值>` | 否，包括保留评测会话时 |
| 存量 | 原值不变，不补归属行 | 原线程键不变 | 否，包括首位管理员 |

前缀含旧 HTTP 标识规则不接受的 `:`。切换前还要只读排查其他内部写入者是否用过这些前缀，冲突则停止切换。新 ID 不复用已有个人行或旧轨迹标识；对外保留现有合法 ID 格式校验，旧的合法 ID 无归属时返回 `404`。登录名恰好叫 `admin` 也不会继承任何旧数据。

## 4. 登录、账号管理与凭据生命周期

### 4.1 首位管理员、开户与重置

1. **首次初始化**：仅部署侧交互式 CLI，隐藏输入首位管理员密码，不通过环境变量、命令行参数、日志或公开 HTTP 传递。持有同一 schema 的账号管理事务锁后检查 `users` 为空才允许创建。第二次执行即拒绝；不因账号被禁用自动重开初始化入口。
2. **开户**：管理员输入用户名、角色和初始密码。服务端只存密码哈希；管理员私下将密码告知本人。账号启用后可直接登录，不要求首次改密，不提供员工自助注册、改密或找回入口。
3. **重置**：管理员直接输入新密码。服务端在同一事务内更新密码哈希并撤销目标账号全部登录，失败则整体回滚。不改变角色、启停状态或历史会话归属。员工使用新密码重新登录；若管理员重置自己的密码，也须重新登录。停用同样撤销所有登录，重新启用不恢复旧登录。
4. **最后一个可用管理员**：初始化、角色调整、启停和重置共用按 schema 区分的 `pg_advisory_xact_lock`。获得锁后在短事务中重读操作者资格及目标状态；若变更后启用的管理员为零，拒绝并返回 `409`。试点前准备备用管理员，忘密时由另一名管理员重置，不重新开放初始化入口。

管理员可设置新密码，不能查回已保存的密码。管理操作只记录操作者、目标用户标识、动作、结果、时间与请求标识；响应、校验错误和日志均不得包含密码、哈希或登录凭据。记录重置操作不能防止知道密码的人代登录。

### 4.2 登录会话与浏览器安全

- 使用成熟密码库执行 Argon2id，独立随机盐及参数由库管理。建议从 `19 MiB / t=2 / p=1` 起，在部署环境压测后调整。不自行实现密码算法；账号不存在、停用与密码错误统一返回 `401`。登录按来源和规范化账号限速，超限 `429`；入口限速必须覆盖两套路由，反向代理外不可直连绕过。
- 登录成功生成新的 32 字节安全随机值，数据库只存身份令牌摘要。生产 Cookie 建议 `__Host-nexa_session; Secure; HttpOnly; SameSite=Lax; Path=/`，不设 `Domain`。不返回给 JavaScript，不保存在 `localStorage`。开发仅显式允许回环地址用不同名称的 HTTP Cookie；其他部署要求 HTTPS。登录及受保护响应使用 `Cache-Control: no-store`。
- 每次受保护请求按摘要联查用户，检查未撤销、账号启用、空闲和绝对期限，再构造只读 `Principal(user_id, role)`。空闲满 30 分钟或自登录起满 8 小时即失效，以先到者为准；仅明确的用户主动操作刷新空闲期，后台轮询和身份复核不续期。过期即拒绝，不依赖后台清理。认证存储故障返回 `503`，不降级为匿名或管理员。登录签发与重置/禁用需串行校验当前密码版本或哈希，不能在重置提交后用旧校验结果签发。
- 退出只撤销当前登录并过期 Cookie；停用或重置撤销所有设备。降权不踢出登录，下一次管理请求 `403`。提权时建议撤销旧登录并要求重新登录，避免既有凭据直接获得更高权限。服务端不依赖浏览器保存的角色。
- 同源部署。所有写请求（含登录、开户、重置密码、上传、问答、退出）校验配置中的外部 `Origin`，缺失、`null` 或不匹配拒绝；登录只接收 JSON 和约定的自定义请求头。已登录业务请求（含读请求，`GET /auth/me` 除外）还要校验 `X-CSRF-Token` 与登录记录匹配，避免旧标签页借新 Cookie 读写另一账号的数据。登录或 `GET /auth/me` 返回此随机值，前端只存内存。禁止任意跨源携带凭据；不得从未受信任的代理头推算允许来源。

**取舍：** 不采用携带角色的长期自包含 JWT。当前要求退出、禁用和降权最迟下一次请求生效，直接查询现有 PostgreSQL 更易验证，代价是每次鉴权多一次数据库访问。登录态和长对话互不绑定：退出不删除本人的问答记录。

## 5. API 授权与错误契约

下表省略 `/api` 前缀。两套路径引用同一组路由与依赖。`/health` 只返回存活状态；生产环境关闭公开交互文档和 OpenAPI，避免默认入口落在策略之外。

| 方法与路径 | 调用条件 | 成功结果或限制 |
|---|---|---|
| `GET /health` | 匿名 | `200`，不暴露配置 |
| `POST /auth/login` | 登录入口 | 只接受用户名和密码，`200` 返回本人基本信息及 CSRF 值，设置 Cookie |
| `GET /auth/me`、`POST /auth/logout` | 有效登录 | `200` 返回 `id, username, role, csrf_token`；退出 `204` |
| `GET /users`、`POST /users` | 管理员 | 分页查看；开户提交 `username, role, password`，成功 `201`。仅返回账号标识、登录名、角色和启用状态。重名 `409` |
| `PATCH /users/{id}`、`POST /users/{id}/reset-password` | 管理员 | `PATCH` 仅更新 `enabled / role`；重置接口提交 `new_password`，成功 `204`。不接受自定义用户主键、密码哈希或所有权变更 |
| `POST /chat` | 有效登录；新建或本人续问 | 请求仅 `question, category?, session_id?`；通过预检才开始 SSE |
| `GET /chat/sessions` | 有效登录 | 本人可见会话，按最新活动倒序，先筛选再限制条数 |
| `GET /chat/sessions/{id}/messages`、`GET /chat/sessions/{id}/usage`、`DELETE /chat/sessions/{id}` | 本人 | 历史、用量、删除成功 `204`；管理员无例外 |
| `GET /chat/traces/{trace_id}` | 管理员且轨迹属于本人 | 仅本人诊断详情；员工统一 `403`，不探测轨迹是否存在 |
| `GET /chat/usage/stats` | 管理员 | 全局计数、Token 合计及按日统计，不返回用户、问题、会话或轨迹明细 |
| `/documents` 及所有子路径、`POST /search`、`GET /settings` | 管理员 | 覆盖上传、预览、处理、修改、删除、分块与检索调试，不改变现有处理规则 |

**判定顺序**：受保护请求先验证身份（`401`），再校验功能权限和写请求防护（`403`），再按归属查询资源（合法标识未知、非本人、已删除均 `404`），最后判断本人资源是否忙（`409`）。结构非法 `422` 不回显敏感输入；问答请求禁止额外身份字段。预检错误统一为 JSON，不发 `meta`、不调用模型、不向目标会话写轨迹。原 `Authorization: Bearer …` 不参与任何认证，只有旧令牌的业务请求为 `401`。

## 6. 问答、历史与删除

### 6.1 先确定所有者，再开始流

```mermaid
sequenceDiagram
  participant B as 浏览器
  participant A as 问答路由
  participant S as 对话服务与 PostgreSQL
  participant G as AgentRuntime
  B->>A: POST /chat + 登录 Cookie + CSRF
  A->>S: 用可信用户和可选 session_id 预检
  alt 已提供标识但无本人可见记录
    S-->>A: 不可见
    A-->>B: 404 JSON，未开始流
  else 本人会话正在执行
    S-->>A: 忙
    A-->>B: 409 JSON
  else 新建或本人可续问
    S->>S: 短事务绑定所有者并占用，提交
    S-->>A: 已授权的对话上下文
    A->>G: 延迟取得 Agent，传入上下文
    G-->>A: 内部事件与结果
    A-->>B: 白名单 SSE，先 meta 再正文
    G->>S: 尝试记录本轮轨迹，结束占用
    A-->>B: done 或安全 error
  end
```

1. **新建**：只有省略 `session_id` 才创建。拒绝显式空串或 `null`，前端新建时省略该字段。服务端生成 `session_id` 和 `request_id`，以首问截断生成标题，写入 `owner_id` 和运行状态并提交。客户端给出任何合法标识只走续问路径，绝不使用“查不到则插入”。
2. **续问**：短事务按 `session_id + owner_id` 定位并锁定归属行，确认可见且空闲后写 `running + active_request_id`。提交后才获取 Agent；将现有路由参数中的提前求值 `AgentDep` 改为预检后的显式获取。模型未配置时，本人请求可得 `503`，他人的仍是 `404`；此时释放占用，未开始的新建会话不显示。
3. **执行**：只有对话服务可构造 `AuthorizedChat(user_id, session_id, thread_id, request_id)`；运行时不再接受任意用户提供的线程键。固定本轮主体，写入图状态、成功及失败轨迹，不能从旧检查点恢复授权信息。图、模型和 SSE 期间不持有数据库事务。发出 `meta` 之前会话行必须已经提交。
4. **结束**：将当前 `done` 后保存轨迹的动作移到终态事件之前。成功、失败、断流与生成器未启动的异常都要由响应生命周期的清理逻辑覆盖；等图与检查点写入真正结束，再按 `session_id + owner_id + active_request_id` 条件释放。旧请求不能释放新请求的占用。轨迹写入失败记录告警，已有回答仍可呈现，用量显示未记录，不因缺轨迹失去归属。若无法确认执行已结束，保持占用，按 §6.2 恢复。
5. **登录变化**：退出、过期、禁用不改变已经开始的对话归属；后续请求立即重验。客户端退出时取消流，服务端感知断连后停止向该连接输出，已送达模型的计算不承诺可撤回。首期不在每个 token 查询登录表，无法保证其他设备上的在途连接被瞬时强制切断，详见 §9。

### 6.2 并发与删除状态机

| 当前状态 | 允许的变化 | 对外行为 |
|---|---|---|
| 无记录 | 仅无标识新建 → `running` | 携带未知标识的所有操作均拒绝 |
| `running` | 本轮结束 → `ready`；从未开始的新建失败 → `deleted` | 本人可见列表及已记录用量；同会话再次发送、删除或读取可能未完成的历史返回 `409`，不同会话互不阻塞 |
| `ready` | 续问 → `running`；删除 → `deleting` | 本人正常访问。读取历史前先取授权上下文，读取后再次核验可见性与状态，若已删除则丢弃结果 |
| `deleting` | 清理成功 → `deleted`；失败留在原状态重试 | 从列表、用量、轨迹和历史立即隐藏；仅内部恢复操作可以重试清理 |
| `deleted` | 终态，不复用标识 | 所有个人接口均视为不存在，保留不含标题和正文的最小归属记录 |

- **删除顺序**：锁定本人空闲行，标记 `deleting` 并清空标题后提交。用内部线程键执行 `delete_thread`，再按双键删除该个人会话的轨迹并标记 `deleted`。全部成功才 `204`；部分失败 `503`，不将会话重新公开。跨连接操作不伪装成一次原子事务。仅针对用户主动删除的新个人会话，不触碰存量。
- **异常恢复**：进程级 `LeaseKeeper` 续租活动请求，`_resume`、`authorize_read`、`begin_delete` 按过期租约进行 CAS 懒回收，应用启动时执行一次 `recover_stale` 清扫。与 [rollout.md](rollout.md) 一致，不承诺新旧版本滚动混跑期间保护旧实例在途长请求。

### 6.3 每条读取路径的约束

- **列表**从 `chat_sessions` 按本人和可见状态排序、限制条数，再左联聚合轨迹；不能先查全局最近 100 条再过滤。标题来自会话表，轮数和用量只统计已记录轨迹；未记录不冒充实际零消耗。
- **历史**从授权上下文取得 `thread_id`，只序列化用户和助手消息。不得以公开 ID 直接读图，不回退到旧键。将检查点访问与模型初始化拆开：从现有运行时提取共用的 Saver 生命周期，历史适配器从最新检查点读取 `messages`，删除通过同一 Saver 进行。实施时用当前图的 `get_state` 结果对照正常、失败和中断场景，验证适配器语义；模型不可用时仍可读历史和删除。
- **轨迹与用量**对所有个人查询强制 `t.session_id = s.session_id AND t.user_id = s.owner_id::text AND s.owner_id = 当前用户`，并过滤不可见状态。轨迹详情再加 `t.trace_id`。重试写入遇到同一 `trace_id` 时不得覆盖不同主体、会话或请求的行。全局汇总去掉“当前用户”条件但保留前两项和可见状态，总计与每日序列均只计入 `running / ready` 个人会话中已记录的用量；不包含评测、旧数据、删除中或已删除会话。删除会话后对应历史汇总也会减少。保留现有按上海时区切日逻辑，非财务计费台账。
- **评测**由 worker 在进程内创建独立上下文，继续消费内部 `contexts` 和评测指标；清理只接受本次评测命名空间。`keep_sessions` 只影响评测保留，不得进入个人列表。HTTP 不提供切换系统身份的参数。

## 7. 输出隔离与前端适配

### 7.1 公开协议

首期两类角色共用精简问答流。管理员需要诊断时，单独请求本人轨迹接口并重新鉴权，避免长连接持续暴露管理数据。只对已知字段逐层构造响应，禁止透传内部字典后再删几个字段。

| 事件或响应 | 对外字段 | 不能透出的内容 |
|---|---|---|
| `meta`、`token`、`reset` | `request_id, session_id`；`text`；空对象 | 内部线程、用户身份、节点输入 |
| `node`、未知事件 | 不转发；生成中使用普通等待状态 | `steps`、中间查询、原文上下文、模型参数 |
| `done` | `session_id, trace_id, latency_ms` 与 `response.{answer,citations,partial}` | `contexts`、改写、打分、校验细节和内部错误 |
| 引用（实时与历史） | 仅最终实际引用的 `index, title, category, article_no, page, text` | 未引用片段、向量分数、存储路径、管理端预览链接 |
| 历史与用量 | 消息角色、正文、引用、轮次关联 `trace_id`；用量返回本人各轮计数、状态、时间及是否估算 | 完整图状态、调试步骤、他人问题和原始异常 |
| `error` | 稳定错误码、面向用户的固定提示和请求标识 | 异常字符串、栈、供应商响应、凭据 |

复用 `trace_id` 仅作本人消息与用量的关联键，**不是访问凭据**。不因拿到该字段就展示诊断按钮。原始轨迹仅管理员本人可查，返回前仍需脱敏。默认关闭外部追踪；启用前另行确认问题、原文和标识的外发范围，不把 Cookie、密码或哈希传入图、模型或追踪系统。

### 7.2 页面与请求生命周期

| 位置 | 设计变化 |
|---|---|
| [auth.tsx](../../../frontend/src/lib/auth.tsx)、[api.ts](../../../frontend/src/lib/api.ts) | 用 `AuthProvider` 替换 `TokenGate`。启动移除旧 `rag_admin_token`，由 `/auth/me` 决定加载中、未登录或已登录；`503` 显示重试，不误判退出。普通请求和 `fetch` SSE 共用 Cookie、CSRF、错误处理与取消机制。 |
| [App.tsx](../../../frontend/src/App.tsx)、[routes.tsx](../../../frontend/src/routes.tsx) | 身份未知时不挂载业务页；员工默认 `/chat`，直达 `/overview`、`/sessions`、`/documents`、`/search`、新增 `/users` 均不挂载后台。管理员 `/sessions` 明示“我的会话”。 |
| [ChatLayout](../../../frontend/src/layouts/ChatLayout.tsx)、[AdminLayout](../../../frontend/src/layouts/AdminLayout.tsx) | 两处均能查看当前账号和退出；员工不展示管理入口。管理员开户时填写初始密码，重置时输入新密码并确认目标账号。密码框不回填，提交成功或关闭弹窗后清空。保留角色与启停操作。 |
| [ChatPage](../../../frontend/src/pages/ChatPage.tsx) | 引用按消息内的 `index` 渲染，不依赖 `chunk_id` 或调用 `score.toFixed()`；更新精简响应类型，移除对 `response.validation` 等内部字段的依赖。员工不加载 `TraceLoader`。`done` 后刷新本人用量，不再从 `node` 推导。发送遇到 `409` 提示稍后重试；读取历史遇到 `409` 时每隔 1 秒串行轮询，最多 60 次，自动请求携带 `X-Nexa-Poll: 1`。会话就绪后自动加载历史和用量，超时后可手动重新加载。`404` 清空当前内容并返回新对话，不自动重发问题。 |

**同浏览器换人**：为每次登录维护前端代次。登出开始、认证失效或切换主体时先递增代次、遮蔽并卸载旧页面，取消流、普通请求与轮询，清空输入、标题、历史、引用、用量、弹窗和路由状态。旧代次的成功、错误、`401` 和导航回调一律丢弃。退出请求保留原 CSRF 到完成；撤销失败保持锁屏并提示重试，不能宣称已安全退出。登录与退出串行执行，防止迟到的清 Cookie 响应覆盖新登录。

多标签页只广播身份失效通知，不传用户名、凭据或正文。已登录且页面可见时，窗口回焦或从浏览器历史缓存恢复会静默复核 `/auth/me`。同一用户且角色未变时更新用户信息与 CSRF，业务页面保持挂载，代次与在途 SSE 保持不变。用户或角色变化时立即遮蔽旧页面、中止在途请求，并按新代次重建。收到 `401` 时立即中止在途请求、清空认证状态并返回登录页。回焦复核遇到 `503` 或断网时保留当前页面和 SSE，并提示错误。首次加载遇到同类错误时展示全屏重试页。登录期间仍跳过回焦复核，退出失败仍锁屏，跨标签退出仍使旧身份失效。业务请求携带旧 CSRF 时拒绝，不自动以新身份重放。`403` 重新获取角色并收起无权入口，不将用户一律登出。

## 8. 部署约束

- [Vite](../../../frontend/vite.config.ts) 会去掉 `/api`，[Nginx](../../../frontend/nginx.conf) 保留 `/api`。使用同源请求和 `Path=/`，写请求校验浏览器对外来源而非容器名；保留 SSE 禁缓冲。现有 [Compose](../../../payload/docker/docker-compose.yml) Web 端口为 HTTP，正式试点需在受信入口终止 TLS，并限制直接访问后端。
- [配置加载](../../../backend/src/rag_agent/config/settings.py) 不再要求 `RAG_ADMIN_TOKEN`，即使部署残留也不得启用回退；同步更新后端、worker、测试夹具、示例环境变量及首次登录说明。不得混跑仍接受共享令牌的旧实例。数据库只追加，不清库；切换失败时保持维护模式，详见[切换计划](rollout.md)。

## 9. 已确认的架构决策

2026-12-24 确认，见[决定记录](../../requirements/identity-access/decisions.md)。

| 编号 | 首期方案 | 设计位置 |
|---|---|---|
| D1 密码设置 | 管理员直接设置初始密码和重置密码，员工直接登录，不引入激活流程。 | §4.1、§5 |
| D2-A 登录时效 | 空闲 30 分钟、最长 8 小时；下一请求重验，退出时取消本端流，不强制即时切断其他设备的在途流。 | §4.2、§6.1 |
| D3-A 对话并发 | 同一会话只运行一轮，重复发送返回 `409`，不排队；不同会话允许并发。异常占用由租约心跳、过期懒回收和启动清扫自动恢复。 | §6.2 |
| D4-A 调试与统计 | 两种角色共用精简流，管理员单独查本人轨迹。全局汇总只计保留的个人会话，不单独保留已删会话的用量。 | §6.3、§7.1 |

## 10. 设计依据

本项目的权限范围取自已确认需求。以下为安全与并发设计参考，不代表已经通过安全评估或完成部署验证。

- [OWASP：密码存储](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) — 密码库及 Argon2id 参数起点。
- [OWASP：会话管理](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) — Cookie、撤销与服务端超时。
- [OWASP：CSRF 防护](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html) — 同源、登录防护和同步令牌。
- [PostgreSQL 17：显式锁](https://www.postgresql.org/docs/17/explicit-locking.html) — 行锁与事务级 advisory lock，版本对应仓库 Compose 配置。
