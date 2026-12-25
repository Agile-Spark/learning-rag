ui: false

# 需求 63：补齐大段响应打字机缓释输出，并支持点击「执行过程」直接展示

- Issue：[Agile-Spark/nexa-agent#63](https://github.com/Agile-Spark/nexa-agent/issues/63)
- 基准分支：`main`
- 需求分级：`normal`
- 界面标记说明：`ui: false`（本需求仅优化聊天页现有 `<Markdown>` 流式渲染缓释节奏与 `<TraceCollapsible>` 展开区的加载/错误重试状态，全部复用既有 `Spinner`、`Button`、`TraceCollapsible`、`StepTimeline` 组件样式，无新增页面、无布局重构、无新增设计规范，无需独立 UI 原型设计，可直接进入 plan 阶段）。

## 背景与目标

当前聊天工作台（`frontend/src/pages/ChatPage.tsx`）存在两处明显的交互体验问题：

1. **大段一次性响应缺少打字机缓释效果**：
   - `backend/src/rag_agent/rag/generation/risk.py` 定义了 25 个高风险制度关键词；命中后 `answer.py` 抑制逐 token 输出，待 `validate_answer` 语义校验通过后在 `quality_gate` 一次性 `emit` 全文；此外，生成兜底（`answer.py`）、寒暄兜底与固定回复/冲突澄清（`bypass.py`）也均为单帧一次性 `emit` 全文。
   - 前端当前直接将 `token` 事件文本拼接到消息内容中，导致用户长时间看到「思考中…」后整段回答瞬间弹出，失去流式阅读体验。
2. **管理员查看「执行过程」需要二次点击**：
   - `backend/src/api/admin/public.py` 的 `project_event` 公开白名单仅保留 `meta` / `token` / `reset` / `done` / `error`，跳过内部 `node` 事件；前端 `ChatPage.tsx` 也不再处理 `node` 事件，导致消息 `steps` 恒为 `[]`。
   - `TraceCollapsible` 展开后因 `message.steps.length === 0` 必然落入 `<TraceLoader />`，管理员点击「执行过程」后还需二次点击「加载详情」按钮才调用 `GET /chat/traces/{traceId}`。
   - 实际上 `TraceCollapsible` 已支持受控 `open` + `onOpenChange`，`backend/src/rag_agent/agent/runtime.py` 在产出 `done` 事件前已同步保存轨迹，`GET /chat/traces/{traceId}` 已就绪且历史消息通过 `project_history_message` 返回 `trace_id`。

**目标**：在不触碰后端安全与鉴权边界的前提下，在前端完成两项体验补齐：
- 对单帧到达的大段 `token` 文本提供平滑的打字机缓释输出，同时保证普通逐 token 问答无额外延迟、历史消息静态渲染、「停止」与异常/重置边界清晰；
- 将管理员「执行过程」折叠区改为受控展开自动加载，首次展开即自动请求并展示步骤时间线，同会话内折叠/展开复用缓存，彻底移除正常态下的「加载详情」二次点击按钮。

## 范围 / 不做什么

### 范围

允许改动的路径：
- `frontend/src/pages/ChatPage.tsx`：打字机缓释渲染逻辑（启发式触发、节奏控制、`done`/`reset`/`error`/「停止」/切会话与卸载清理）及「执行过程」受控展开自动加载、缓存与失败重试状态。
- `frontend/src/lib/api.ts`：为 `api.chatTrace(traceId, options?: { signal?: AbortSignal })` 补充 `signal` 透传支持，便于卸载或切换会话时中止在途轨迹请求。
- （可选）`frontend/src/lib/` 或 `frontend/src/components/` 下拆分纯前端辅助模块（如打字机缓释工具或 trace 展开组件），不引入第三方依赖。

### 不做什么

- 不修改后端高风险语义校验门禁逻辑（不在校验通过前提前向客户端输出未校验草稿）。
- 不修改 `/chat` 公开 SSE 白名单（`backend/src/api/admin/public.py`），不向客户端暴露内部 `node` 执行事件。
- 不修改 `GET /chat/traces/{traceId}` 鉴权与权限边界；员工账号界面保持现状，仍不展示「执行过程」入口（沿用 `showTrace={isAdmin}`）。
- 不新增前端测试框架或 `devDependencies`；验证以 `npm run lint`、`npm run typecheck`、`npm run build` 及浏览器场景复核为准。

## 已确认假设与设计约束

以下为 Intake 阶段核对的现状与默认假设，后续方案与实现须严格遵守：

1. **权限范围**：「执行过程」自动加载仅针对管理员（沿用 `showTrace={isAdmin}`），员工界面保持现状，不向员工展示入口也不请求轨迹接口。
2. **打字机启发式策略**：前端不依赖后端新增字段，仅基于单帧 `token` 文本长度触发缓释（详见下文参数定义），确保普通逐 token 问答与寒暄无明显额外延迟。
3. **缓释期间交互与元信息时机**：缓释期间维持 `busy = true`（「停止」按钮可用，禁止发起下一问）；缓释期间到达的 `done` 元信息（引用列表、部分作答/耗时/用量徽标、「执行过程」入口）暂存并在缓释结束后统一展示；点击「停止」立即中止缓释、保留已展示前缀并结束本轮。
4. **异常与重置处理**：收到 `reset` 立即取消并清空当前缓释；收到 `error` 立即停止缓释并保留已展示内容。
5. **轨迹缓存生命周期**：`trace` 步骤数据随当前消息组件实例生命周期缓存；同一会话内重复折叠/展开不重复请求；切换会话或刷新页面后首次展开重新请求；加载失败后展示错误提示与「重试」按钮，再次折叠/展开保持错误态而不自动重复请求。

## 功能与行为规格

### 1. 大段响应打字机缓释输出

1. **触发阈值（按 Unicode 码点计数）**：
   - 阈值常量 `TYPEWRITER_TRIGGER_CHARS = 16`（使用 `Array.from(text)` 按 Unicode 码点拆分，避免截断代理对/Emoji）。
   - 当收到 `token` 事件且当前未处于缓释队列中：
     - 若文本码点数 `< 16`（典型逐 token 流式增量）：直接拼接到当前助手消息的 `content`，不启动定时器，零额外延迟。
     - 若文本码点数 `>= 16`（覆盖高风险校验后整段放行、冲突澄清、以及所有内置固定/兜底回复，如 `EMPTY_FALLBACK` 23 字、`CHITCHAT_FALLBACK` 32 字、`OUT_OF_SCOPE_REPLY` 37 字）：将文本推入缓释队列并启动定时输出。
   - 若当前已处于缓释队列中，后续到达的任意 `token`（无论长短）均按到达顺序追加到同一队列尾部，保证文本顺序不乱。
2. **输出节奏与长文本总时长上限**：
   - 定时步进间隔：`25ms`（约 40 帧/秒）。
   - 单帧吐字步长：最小 `3` 个码点/帧（约 `120` 字/秒），并按当前待输出队列长度自适应放大：`step = Math.max(3, Math.ceil(remainingChars / 100))`（即长文本最多约 `100` 帧完成，总缓释时长上限控制在约 `2.5` 秒内，满足 `1.5–3` 秒内完成长文本缓释）。
   - 典型时长参考：23 字兜底约 `0.2s`、100 字约 `0.85s`、300 字至 1500+ 字均在 `2.5s` 左右平滑完成。
3. **`done` 事件与元信息展示时机**：
   - 若收到 `done` 时缓释队列为空（普通逐 token 输出）：维持现有逻辑，立即用 `done` 的最终 `response.answer`、`citations`、`trace_id`、`response`、`latency_ms` 完成消息并置 `status = "done"`、`busy = false`，刷新会话列表与用量。
   - 若收到 `done` 时缓释队列仍有未输出字符：
     - 将 `done` 负载暂存（`pendingDone`），**不**立即覆盖 `content`、**不**立即退出 `busy` 状态、**不**提前展示引用列表、状态徽标（部分作答/耗时/用量）及「执行过程」入口；
     - 缓释队列吐完最后一个字符后，再原子化落地 `pendingDone`：将 `content` 对齐为 `response.answer`，置 `status = "done"`，展示引用、徽标与「执行过程」入口，随后置 `busy = false` 并刷新会话列表与用量。
4. **「停止」按钮行为**：
   - 缓释期间（即使底层 SSE 连接已收到 `done` 并关闭）保持 `busy = true`，输入框底部仍显示「停止」按钮且不允许发起下一轮提问。
   - 用户点击「停止」时：中止仍在途的 SSE 请求（如有），立即停止并清除缓释定时器、清空剩余队列与 `pendingDone`；保留当前已展示的前缀文本（若尚未展示任何字符则显示 `（已停止生成）`）；置消息 `status = "done"`、`busy = false`，不再补写 `pendingDone` 中的全文或引用/元信息，并刷新会话列表与用量。
5. **`reset` 与 `error` 事件处理**：
   - 收到 `reset`：立即停止缓释定时器、清空待输出队列与 `pendingDone`，将当前助手消息 `content` 清空为 `""`（回到「思考中…」等待态）。
   - 收到 `error`（或流意外中断未收到 `done`）：立即停止缓释定时器、清空待输出队列与 `pendingDone`，保留当前已展示的 `content`，置 `status = "error"` 并显示错误信息，置 `busy = false`。
6. **历史消息与生命周期清理**：
   - 通过 `api.chatHistory` 加载的历史消息直接以 `status = "done"` 全量静态渲染，不经过缓释队列。
   - 切换会话（`sessionId` 变化）、触发 `leaveMissingSession` 或组件卸载时，必须立即清除缓释定时器、清空队列与 `pendingDone`，禁止向已卸载组件或新会话写入旧消息内容。

### 2. 点击「执行过程」直接自动加载与展示

1. **受控折叠与接口扩展**：
   - `frontend/src/lib/api.ts` 中 `api.chatTrace(traceId, options?: { signal?: AbortSignal })` 支持透传 `signal`。
   - `AssistantMessage` 中（仅在 `showTrace && message.traceId` 为真时渲染，其中 `showTrace={isAdmin}`）将 `<TraceCollapsible>` 改为受控模式（`open` + `onOpenChange`），彻底移除正常态下的「加载详情」按钮。
2. **展开状态机与视觉呈现**（复用现有组件，不新增样式体系）：
   - **初始折叠态（`idle`）**：默认 `open = false`，不主动请求 `GET /chat/traces/{traceId}`。
   - **首次展开（`idle → loading`）**：用户点击「执行过程」触发 `onOpenChange(true)` 时，自动发起 `api.chatTrace(message.traceId, { signal })`；展开区域内展示加载态（现有 `Spinner` + 文案 `加载中…`）。
   - **加载成功（`loading → loaded`）**：将返回的 `steps` 缓存在当前消息组件实例状态中，直接渲染 `<StepTimeline steps={steps} />`（若 `steps` 为空数组，展示轻量提示文案如 `暂无执行步骤记录。`）。此后在同一会话内重复折叠/展开均直接展示缓存结果，不再重复发起请求。
   - **加载中折叠再展开**：加载过程中折叠不取消/不报错（若组件仍在当前会话挂载），再次展开继续展示加载态或已到达的结果，不重复发起并发请求。
   - **加载失败（`loading → error`）**：接口返回非取消错误时，在展开区域展示可读错误提示文案与「重试」按钮（复用现有 `Button`，`variant="link"` / `size="xs"`）；用户折叠后再次展开时仍展示该错误提示与「重试」按钮，**不**自动重新发起请求；点击「重试」后重新进入 `loading` 并请求 `api.chatTrace`。（`401` 仍由 `api.ts` 统一派发 `AUTH_EVENT` 跳回登录页。）
3. **生命周期清理与防竞态**：
   - 组件卸载、切换会话或 `message.traceId` 变化时，通过 `AbortController.abort()` 中止在途 `chatTrace` 请求；回调中忽略 `AbortError` 与取消错误，确保无控制台报错、无内存泄漏、无跨会话状态串台。
   - 切换会话后切回或刷新页面，消息组件重新挂载，缓存随旧实例销毁，首次展开时按 `idle → loading` 重新请求。

## 验收标准

- **AC-1（大段响应打字机缓释与停止控制）**：本地启动前后端服务并以管理员或员工登录进入 `/chat`，分别触发命中高风险关键词（如含「请假」「报销」「金额」等）的问答以及固定/拒答/兜底类回复（单帧 `token` 长度 `>= 16` 字），在浏览器中观察确认：(1) 回答不再整段瞬间弹出，而是以平滑打字机节奏逐段展现，且长文本总缓释时长不超过约 `3` 秒；(2) 缓释进行期间底部保持「停止」按钮可用、无法发送下一问，且引用列表、耗时/用量徽标与「执行过程」入口待缓释完成后统一展示；(3) 在缓释中途点击「停止」，输出立即中止并保留当前已展示前缀，不补全剩余文本，随后恢复为可发送状态。
- **AC-2（普通逐 token 问答、历史加载及异常/重置边界）**：在浏览器中验证：(1) 非高风险普通问答与寒暄（单帧 `token` 长度 `< 16` 字）保持实时流式渲染，无明显额外延迟或卡顿；(2) 刷新页面或切换回历史会话时，历史消息直接全量静态渲染，不重放打字机动画；(3) 当流式过程中收到 `reset` 事件时清空当前已展示与待缓释内容并回到等待态，收到 `error` 事件时立即停止缓释、保留已展示前缀并展示错误提示。
- **AC-3（管理员点击「执行过程」直接自动加载）**：以管理员账号登录 `/chat`，分别对刚生成的新回答与刷新/切换回来的历史回答，首次点击展开「执行过程」：(1) 页面中不再出现「加载详情」二次点击按钮；(2) 展开后立即自动发起 `GET /chat/traces/{traceId}`，加载期间在展开区显示加载图标与「加载中…」，加载成功后直接渲染 `<StepTimeline>` 步骤时间线；(3) 使用员工账号登录 `/chat` 复核，页面仍不显示「执行过程」入口且不发出 `/chat/traces/` 请求。
- **AC-4（轨迹缓存复用与失败重试）**：在管理员 `/chat` 会话中打开 DevTools Network 面板验证：(1) 某条消息的「执行过程」加载成功后，在当前会话内多次折叠并重新展开，Network 中不再重复发出 `GET /chat/traces/{traceId}` 请求；切换至其他会话再切回（或刷新页面）后首次展开，重新发起一次请求；(2) 使用 DevTools 拦截 `GET /chat/traces/{traceId}` 返回 `500` 或断网，首次展开失败后展示错误提示与「重试」按钮；折叠后再次展开仍展示错误提示与「重试」按钮且不自动发起新请求；撤除拦截并点击「重试」后成功加载并展示步骤时间线。
- **AC-5（切会话与卸载清理无泄漏）**：在打字机缓释进行中以及「执行过程」请求处于加载中（可通过 DevTools 限速或延迟模拟）时，分别执行切换会话、点击「新对话」或离开 `/chat` 页面，观察 DevTools Network 与 Console：(1) 在途 `chatTrace` 请求与 SSE 连接被正确中止，打字机定时器被清除；(2) 控制台无未捕获异常或卸载后状态更新告警，目标会话内容无旧会话状态串台。
- **AC-6（安全边界与依赖约束核对）**：检查 `git diff` 确认：(1) 未修改后端高风险校验门禁与 `backend/src/api/admin/public.py` 的公开 SSE 白名单；(2) 未修改 `GET /chat/traces/{traceId}` 鉴权逻辑；(3) 未在 `frontend/package.json` 新增 `devDependencies` 或测试框架依赖。
- **AC-7（前端检查与构建全绿）**：在 `frontend/` 目录下执行 `npm run lint && npm run typecheck && npm run build`，全部命令退出码为 `0`。

## 待确认问题

无。Intake 核对结论与全部设计假设（触发阈值 `16` 码点、`25ms` 步进与约 `2.5s` 长文本上限、`done` 元信息在缓释完成后展示、停止保留已展示前缀、管理员专属自动加载与组件实例级缓存/失败手动重试策略）均已在本 spec 中明确落地。
