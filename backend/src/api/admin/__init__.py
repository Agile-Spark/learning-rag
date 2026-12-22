"""知识库管理后台 API（给 frontend 前端用）：uvicorn api.admin.app:app。

结构：app.py 装配应用；deps.py 放依赖注入；routers/ 按业务领域拆分路由；
workers.py 负责拉起 worker 进程。
"""
