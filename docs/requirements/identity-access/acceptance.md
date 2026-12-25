# 验收标准：个人身份、角色权限与会话隔离

**2026-12-24 · 本地需求验收通过，已结项。** 由需求方确认。员工试点和正式发布另行评审。

第四轮独立复验记录为 8 项通过、1 项部分修复。IA-02 已关闭。IA-01 的迟到退出响应问题保留在[第四轮复验报告](acceptance-fourth.md)中。

## 第三轮退回后的交付方自测

开发已按 T4-02、T4-05 修复登录期间身份复核失效，以及退出失败后的同源跨标签锁定。前端 `npm run lint`、`npm run typecheck`、`npm run build` 通过（lint 保留 1 条既有 Fast Refresh 警告）。隔离端口 Chromium 自测：登录进行中不再发起 `/auth/me`；登录前迟到的旧 `200/401/503` 不改变新登录身份，第一笔问答 `200`；退出 `503` 后原标签、兄弟标签、新开标签和原会话地址均遮蔽旧内容，重试退出成功后各标签回到登录页。独立复验结果见本页顶部。

## 交付方自测记录（独立验收前）

以下为原始自测结果，未测项与本次复验的差异以独立验收记录为准。 依据[已确认决定](decisions.md)与[需求说明](requirement.md)编写。

## 测试准备

非生产环境准备两名员工甲、乙，管理员丙和备用管理员丁；各有可区分的对话。另准备旧共享身份会话、仅有检查点而无轨迹的记录和评测会话。使用合成资料、可记录输入的测试模型和 `ingest_test_*` 临时 schema，不操作业务库。

本轮证据来自 `backend/` 的 `uv run pytest`（238 passed，6 deselected，集成测试使用临时 schema）以及前端 `npm run lint`、`npm run typecheck`、`npm run build`。未启动指向业务 schema `ingest_bge_m3_1024` 的新后端，未清空或迁移业务数据。本机当时仍有旧进程监听 `:8000`，`GET /auth/me` 返回 404，说明该进程不是本次身份改造后的服务。

## 验收场景

| 编号 | 场景 | 结果 | 证据 |
|---|---|---|---|
| A01 · R1 | 初始化与登录 | 接口通过 | `test_bootstrap_only_once`、`test_login_logout_and_legacy_token`、`test_admin_creates_employee_and_resets_password`。重复初始化冲突；员工直接登录；无 `/auth/register`；旧 Bearer 401。浏览器登录未测。 |
| A02 · R1 | 凭据失效 | 接口通过 | `test_idle_and_absolute_timeout`、`test_poll_does_not_refresh_idle`、`test_disabled_user_cannot_continue`、`test_admin_creates_employee_and_resets_password`、`test_demotion_takes_effect_on_next_admin_request`。 |
| A03 · R2 | 功能矩阵 | 接口通过 | `test_route_policies_cover_both_prefixes`、`test_auth_required_except_health`、`test_last_admin_protected`、原知识库接口回归。 |
| A04 · R3 | 本人会话正常使用 | 接口通过 | `test_chat_api.py` 新建/续问/历史/删除；占用中续问 `409` 见 `test_repeat_send_conflicts_and_roles_share_knowledge`。不同会话并发未做独立压测。 |
| A05 · R3 | 跨用户访问 | 接口通过 | `test_cross_user_session_is_404_and_public_stream`：乙与管理员读/续问/删除甲会话均为 404，续问无 SSE。 |
| A06 · R2/R3 | 轨迹与响应 | 接口通过 | `test_chat_end_to_end_with_real_retrieval_and_trace`、`test_public_projection.py`、隔离测试中员工轨迹 403、管理员读他人轨迹 404。公开 SSE 无 `node`/`contexts`。 |
| A07 · R3 | 归属不能由客户端指定 | 接口部分通过 | 额外 `user_id` 返回 422；失败轨迹 `user_id` 为发起人。未知 ID 404。图中断后他人接管未单独构造。 |
| A08 · R4 | 同浏览器切换 | 未测 | 浏览器仅确认未登录访问 `/chat` 与 `/overview` 只显示登录页、不挂载业务页。换人、后退与多标签页未测。 |
| A09 · R3/R4 | 切换旧数据 | 接口通过 | `test_legacy_rows_are_not_claimed`：旧 `admin` 轨迹仍在且不可列出/读取/删除。未在业务库上执行切换。 |
| A10 · 试点边界 | 知识可见范围 | 接口部分通过 | 甲乙丙可对同一合成库提问并得到公开引用，会话互不可见；员工管理接口 403。未用两类真实试点资料，知识库负责人全员可读确认未取得。 |

## 交付方自测结论（历史记录）

开发检查：后端 ruff/pytest 通过；前端 lint（`useAuth` 导出仅有 fast-refresh 警告）、typecheck、build 通过。

功能验收：**暂不开放**。阻塞项：

1. 浏览器同账号换人、多标签页与员工直达后台未测（A08）。
2. Vite 去前缀与 Nginx 保留前缀的登录、刷新、上传、SSE、退出未实测。
3. 本机仍运行旧后端（`/auth/me` 404），不能与新前端混用。
4. 生产 HTTPS、安全 Cookie 与后端直连限制未确认。
5. 知识库负责人尚未确认试点资料全员可读。

接口测试直接请求后端，不能仅凭前端隐藏菜单判定通过。真实切换需单独批准。

## 变更记录（Issue #61 回焦复核策略调整）

问答生成期间切回窗口时，先遮蔽页面会卸载聊天布局并中断 SSE。已登录页面改为静默复核 `/auth/me`，同一用户且角色未变时更新用户信息和 CSRF，保留业务页面与 SSE。用户或角色变化时中止在途请求并按新代次重建，`401` 时清空认证状态并返回登录页。已登录回焦遇到 `503` 或断网时保留业务页面与 SSE，并提示错误。首次加载遇到同类错误时继续展示全屏重试页。登录锁、退出失败锁屏和跨标签退出保护继续生效。

使用 Chrome 开发环境和模拟认证接口、流式响应复核：

| 验收项 | 复核结果 |
|---|---|
| Issue #61 AC-1 | 同一身份触发回焦复核后，聊天布局保持挂载，SSE 正常完成，回答、引用和用量正常展示。 |
| Issue #61 AC-5 | 换人或降权时重建布局，降权后管理入口消失，`401` 时中止流并显示登录页。登录期间跳过回焦复核，退出失败及跨标签退出遮蔽业务内容，未登录直达聊天页仅显示登录页。 |
| Issue #61 AC-6 | 已登录回焦遇 `503` 或断网时页面与 SSE 保持，恢复后可继续复核。首次加载遇 `503` 或断网时展示全屏重试页。 |

以上为浏览器模拟接口复核，真实后端与模型联调待验证。
