ui: true

# 需求 63：补齐大段响应打字机缓释输出，并支持点击「执行过程」直接展示

- Issue：[Agile-Spark/nexa-agent#63](https://github.com/Agile-Spark/nexa-agent/issues/63)
- 基准分支：`main`
- 需求分级：`normal`
- 界面标记说明：`ui: true`（涉及聊天页流式输出渲染交互与「执行过程」折叠区加载态/内联错误重试态，沿用现有组件风格，无新增页面）。

## 背景与目标

当前聊天工作台（`frontend/src/pages/ChatPage.tsx`）存在两处体验短板：

1. **大段单帧响应缺乏打字机效果**：`backend/src/rag_agent/rag/generation/risk.py` 定义了 25 个高频企业制度高风险关键词；命中后 `answer.py` 抑制逐 token 发射，待 `validate_answer` 语义校验通过后在 `quality_gate` 一次性整段 `emit`；冲突澄清、拒答与兜底分支（`bypass.py`、`answer.py`）同样一次性整段输出 `token`。前端直接拼接整段文本并在收到 `done` 后直接覆盖 `content`，导致用户在长时间「思考中…」之后整段答案瞬间弹出，失去流式阅读体验。
2. **「执行过程」需二次点击才能看到内容**：多租户鉴权改造后，`backend/src/api/admin/public.py` 的 `project_event` 丢弃了 `node` 事件且前端已移除 `case "node"`，导致 `message.steps` 恒为空数组。`AssistantMessage` 中的 `TraceCollapsible` 展开后必然落入 `<TraceLoader />`，管理员必须再点一次「加载详情」按钮才能触发 `api.chatTrace(traceId)`。

**目标**：在不放宽后端高风险安全门禁、不改动 `/chat` 公开 SSE 白名单与权限边界的前提下，仅通过前端改造：
- 对单帧到达的大段 `token` 提供平滑打字机缓释渲染，同时保持普通逐 token 实时流与历史消息加载体验不回退，并确保「停止」按钮与生命周期清理行为准确；
- 将管理员可见的「执行过程」改为受控展开，首次展开自动拉取并缓存轨迹步骤，彻底移除正常态下的「加载详情」二次点击按钮，仅在失败时提供内联错误提示与「重试」按钮。

## 范围 / 不做什么

### 范围

仅限前端改动，允许改动的路径：
- `frontend/src/pages/ChatPage.tsx`：单帧大段 `token` 打字机缓释队列与生命周期管理、`done`/`reset`/`error`/`stop` 状态衔接、`AssistantMessage` 中 `TraceCollapsible` 受控展开自动加载、结果缓存与失败重试、移除 `<TraceLoader />`。
- `frontend/src/lib/api.ts`：为 `api.chatTrace` 增加可选 `{ signal?: AbortSignal }` 参数，支持卸载或切换会话时中止在途请求。
- `frontend/src/lib/`（可选）：若 `plan` 阶段决定将打字机缓释逻辑抽离为独立前端工具模块/Hook，可放在该目录下。

### 不做什么

- 不修改后端高风险语义校验门禁逻辑（不在校验通过前向客户端输出未校验草稿），不改动 `backend/` 下任何业务代码。
- 不修改 `/chat` 公开 SSE 白名单，不向普通用户（`employee`）暴露内部 `node` 执行事件或「执行过程」入口（与 `identity-access` R3 边界保持一致）。
- 不新增页面，不重构聊天页整体布局。
- 不新增前端测试框架依赖（`frontend/package.json` 的 `devDependencies` 不变），验证以既有 `npm run lint`、`npm run typecheck`、`npm run build` 及浏览器场景复核为准。

## 已确认事实与默认假设

以下为 Intake 阶段核对的代码事实与既定假设，后续设计与实现须严格遵守：

1. **后端现状核实**：`risk.py`、`answer.py`、`bypass.py`、`public.py` 与 `ChatPage.tsx` 现状与 Issue #63 描述一致；高风险校验通过放行、冲突澄清、拒答与兜底分支均为单帧整段 `token`；公开 SSE 仅放行 `meta`/`token`/`reset`/`done`/`error`，前端 `message.steps` 恒为空。
2. **权限边界一致**：`GET /chat/traces/{trace_id}` 仅管理员可访问且限于本人轨迹，前端 `showTrace={isAdmin}` 保持不变，与 `identity-access` R3 不向普通用户暴露内部执行过程的要求无冲突。
3. **仅前端改动**：本次不改动后端代码、不新增前端 `devDependencies`。
4. **缓释参数留待 plan 阶段确定**：判定「大段单帧 `token`」的具体字符阈值、每帧/每拍释放步长与节奏参数留待 `plan` 阶段结合实现方案确定，但须满足本 spec 中关于平滑视觉效果、不拖慢普通实时流与及时中断的行为约束。

## 功能与行为规格

### 1. 大段单帧响应打字机缓释输出

1. **触发与渲染策略**：
   - 当 SSE `token` 事件送达大段文本（如高风险校验放行、冲突澄清、拒答、兜底）时，不一次性整段渲染，而是进入前端打字机缓释队列，按字符/小块逐帧平滑追加到当前助手消息的 `content` 中。
   - 普通非高风险问答与寒暄的逐 token 实时流式到达时，保持实时流畅输出，不引入明显卡顿或额外延迟放大。
   - 历史会话通过 `api.chatHistory` 加载的消息直接以 `status: "done"` 全量静态渲染，不经过打字机队列、不重放打字机动画。
2. **与 `done` 事件的衔接**：
   - 当 `done` 事件到达时，若打字机缓释队列仍有未输出完的文本，**不得**直接用 `ev.data.response.answer` 覆盖 `content` 导致全文瞬间弹出。
   - 缓释队列继续自然输出直至清空；在队列排空期间，保持生成中交互态（`busy` 保持为 `true`，「停止」按钮持续可见可用，避免用户无法中断或并发发起新提问）。
   - 缓释自然收尾后，再将最终内容与 `done` 携带的完整元数据（`citations`、`traceId`、`response`、`latencyMs`）统一落定，将消息置为 `status: "done"` 并将 `busy` 置为 `false`，同时刷新会话列表与用量。
3. **「停止」按钮行为**：
   - 在打字机缓释期间（无论底层 SSE 是否仍在传输，还是 SSE 已收到 `done` 仅本地队列仍在缓释），点击「停止」必须立即生效：
     - 中止在途 SSE 请求（若有）；
     - 立即清空打字机待输出队列并取消定时器/动画帧；
     - 保留当前屏幕上已展示的部分内容不变（若已展示内容为空则回退显示 `（已停止生成）`），**不得**再用 `done` 中的全文覆盖；
     - 将消息置为 `status: "done"`、置 `busy` 为 `false`，并按既有逻辑刷新会话列表与用量。
4. **重置、错误与生命周期清理**：
   - 收到 `reset` 事件时：立即清空打字机待输出队列与定时器，并将当前助手消息 `content` 清空为 `""`。
   - 收到 `error` 事件、流意外中断或请求异常时：立即清空打字机待输出队列与定时器，按既有逻辑展示错误态并结束 `busy`。
   - 切换会话（`sessionId` 变化）、触发 `leaveMissingSession` 或组件卸载时：立即清空打字机待输出队列与定时器，确保无残留回调、无控制台报错、无旧会话内容串台写入新会话。

### 2. 「执行过程」受控展开自动加载与缓存

1. **可见性与组件控制**：
   - 保持 `showTrace && message.traceId` 仅对管理员（`user?.role === "admin"`）渲染；普通员工不展示「执行过程」入口，不触发轨迹请求。
   - `AssistantMessage` 中的 `TraceCollapsible` 改为受控模式（`open` + `onOpenChange`），默认折叠（`open = false`）。
   - 彻底移除 `<TraceLoader />` 及正常态下的「加载详情」二次点击按钮。
2. **首次展开自动加载与缓存**：
   - 当 `open` 由 `false` 变为 `true` 时：
     - 若 `message.steps.length > 0` 或当前消息已缓存该 `traceId` 的步骤数据，直接渲染 `<StepTimeline steps={steps} />`，不发起网络请求。
     - 否则（且当前无进行中的加载请求），自动调用 `api.chatTrace(message.traceId, { signal })`，并在展开区内展示加载态（spinner + 「加载中…」）。
     - 请求成功后，将返回的 `steps` 缓存在当前消息/组件状态中（包含空数组 `[]` 场景，避免空结果反复请求），并直接渲染 `<StepTimeline steps={steps} />`（若 `steps` 为空可展示简短无步骤提示）。
   - 加载成功后，用户反复折叠与展开「执行过程」均复用缓存数据，不再重复请求 `GET /chat/traces/{traceId}`。
   - 快速重复点击折叠/展开时，不得对同一 `traceId` 并发发出重复请求。
3. **失败提示与重试**：
   - 仅在 `api.chatTrace` 请求失败（非主动 abort 取消）时，在展开区内展示内联错误提示文案与「重试」按钮；点击「重试」重新调用 `api.chatTrace(message.traceId, { signal })`。
4. **请求中止与生命周期清理**：
   - `api.chatTrace(traceId, options?: { signal?: AbortSignal })` 支持透传 `AbortSignal`。
   - 组件卸载、切换会话或 `message.traceId` 变化时，通过 `AbortController` 立即中止未完成的 `chatTrace` 请求；被中止的请求不更新组件状态、不展示错误提示或 toast，无内存泄漏与状态串台。

## 验收标准

- **AC-1（大段单帧响应打字机缓释与「停止」中断）**：启动前后端服务并进入 `/chat`，分别触发至少一个命中高风险关键词的问题（如含 `请假` / `报销` / `比例` / `期限` 等）以及一个固定回复分支（如超范围拒答或冲突澄清/兜底）：前端以平滑打字机效果逐段呈现答案，不再整段瞬间弹出；`done` 到达时不会瞬间覆盖全文；在缓释进行中点击「停止」，缓释立即中止并保留当前已展示内容（不会在停止后继续输出或被全文覆盖），输入框恢复可发送状态。
- **AC-2（普通实时流与历史加载无回退）**：在 `/chat` 发起普通非高风险问答与寒暄，回答保持实时逐 token 流式渲染，无明显卡顿或额外延迟放大；刷新页面或从侧边栏切换回已有历史会话，所有历史消息直接静态渲染完整内容，不重放打字机动画。
- **AC-3（「执行过程」首次展开自动加载，无「加载详情」按钮）**：使用管理员账号登录 `/chat`，对刚生成的新回答与刷新/切换回来的历史回答，分别首次点击展开「执行过程」：展开后自动发起 `GET /chat/traces/{traceId}` 并在展开区内显示加载态（spinner + 「加载中…」），加载完成后直接渲染 `<StepTimeline />`；正常态下页面中不再出现「加载详情」二次点击按钮。
- **AC-4（「执行过程」缓存复用与失败重试）**：在 AC-3 加载成功后，多次折叠再展开同一条消息的「执行过程」，通过浏览器 DevTools Network 确认不再重复发起 `GET /chat/traces/{traceId}`；使用 DevTools 网络拦截使 `GET /chat/traces/{traceId}` 返回错误（如 `500`）后首次展开另一条消息的「执行过程」，展开区展示内联错误提示与「重试」按钮，撤除拦截并点击「重试」后成功加载并展示步骤时间线。
- **AC-5（权限边界不回退）**：使用普通员工（`employee`）账号登录 `/chat` 查看新回答与历史回答，页面不渲染「执行过程」入口，DevTools Network 无 `/chat/traces/*` 请求。
- **AC-6（异常与生命周期清理无串台）**：(1) 在大段文本打字机缓释期间切换至另一会话、点击「新对话」或触发错误/`reset`，缓释定时器立即清理，新视图中不出现旧会话残留文本，浏览器控制台无报错；(2) 使用 DevTools 限速或延迟 `GET /chat/traces/{traceId}`，在「执行过程」加载中切换会话或卸载页面，Network 中该 trace 请求被中止（canceled），切回或停留在新页面无控制台报错、无错误弹窗与状态串台。
- **AC-7（改动边界核对）**：检查 `git diff` 确认未修改 `backend/` 下任何文件（高风险语义校验门禁与 `/chat` 公开 SSE 白名单保持不变），未在 `frontend/package.json` 新增 `devDependencies`。
- **AC-8（前端代码检查与构建全绿）**：在 `frontend/` 目录下执行 `npm run lint && npm run typecheck && npm run build`，全部命令退出码为 `0`。

## 待确认问题

无。Intake 阶段已核实全部现状与边界约束；打字机缓释的具体字符阈值与速率参数按约定留待 `plan` 阶段确定。
