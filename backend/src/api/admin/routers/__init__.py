"""按业务领域拆分的路由。匿名、登录、管理员三组策略，根路径与 /api 共用。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute

from api.admin.deps import require_admin, require_login
from api.admin.routers import auth, chat, documents, knowledge_base, search, users

anon_router = APIRouter()
login_router = APIRouter(dependencies=[Depends(require_login)])
admin_router = APIRouter(dependencies=[Depends(require_admin)])

anon_router.include_router(auth.router)
login_router.include_router(chat.router)
admin_router.include_router(knowledge_base.router)
admin_router.include_router(documents.router)
admin_router.include_router(search.router)
admin_router.include_router(users.router)

# 方法 + 路径模板 -> 策略。未列出的业务路由拒绝注册。
ROUTE_POLICIES: dict[tuple[str, str], str] = {
    ("GET", "/health"): "anon",
    ("GET", "/api/health"): "anon",
    ("POST", "/auth/login"): "anon",
    ("POST", "/api/auth/login"): "anon",
    ("GET", "/auth/me"): "login",
    ("GET", "/api/auth/me"): "login",
    ("POST", "/auth/logout"): "login",
    ("POST", "/api/auth/logout"): "login",
    ("POST", "/chat"): "login",
    ("POST", "/api/chat"): "login",
    ("GET", "/chat/sessions"): "login",
    ("GET", "/api/chat/sessions"): "login",
    ("GET", "/chat/sessions/{session_id}/messages"): "login",
    ("GET", "/api/chat/sessions/{session_id}/messages"): "login",
    ("GET", "/chat/sessions/{session_id}/usage"): "login",
    ("GET", "/api/chat/sessions/{session_id}/usage"): "login",
    ("DELETE", "/chat/sessions/{session_id}"): "login",
    ("DELETE", "/api/chat/sessions/{session_id}"): "login",
    ("GET", "/chat/traces/{trace_id}"): "admin",
    ("GET", "/api/chat/traces/{trace_id}"): "admin",
    ("GET", "/chat/usage/stats"): "admin",
    ("GET", "/api/chat/usage/stats"): "admin",
    ("GET", "/settings"): "admin",
    ("GET", "/api/settings"): "admin",
    ("GET", "/documents"): "admin",
    ("GET", "/api/documents"): "admin",
    ("POST", "/documents"): "admin",
    ("POST", "/api/documents"): "admin",
    ("POST", "/documents/process"): "admin",
    ("POST", "/api/documents/process"): "admin",
    ("GET", "/documents/{doc_id}"): "admin",
    ("GET", "/api/documents/{doc_id}"): "admin",
    ("PATCH", "/documents/{doc_id}"): "admin",
    ("PATCH", "/api/documents/{doc_id}"): "admin",
    ("DELETE", "/documents/{doc_id}"): "admin",
    ("DELETE", "/api/documents/{doc_id}"): "admin",
    ("GET", "/documents/{doc_id}/chunks"): "admin",
    ("GET", "/api/documents/{doc_id}/chunks"): "admin",
    ("POST", "/search"): "admin",
    ("POST", "/api/search"): "admin",
    ("GET", "/users"): "admin",
    ("GET", "/api/users"): "admin",
    ("POST", "/users"): "admin",
    ("POST", "/api/users"): "admin",
    ("PATCH", "/users/{user_id}"): "admin",
    ("PATCH", "/api/users/{user_id}"): "admin",
    ("POST", "/users/{user_id}/reset-password"): "admin",
    ("POST", "/api/users/{user_id}/reset-password"): "admin",
}

_SKIP_PREFIXES = ("/docs", "/redoc", "/openapi.json")


def include_business_routers(app: FastAPI) -> None:
    for prefix in ("", "/api"):
        app.include_router(anon_router, prefix=prefix)
        app.include_router(login_router, prefix=prefix)
        app.include_router(admin_router, prefix=prefix)


def assert_routes_classified(app: FastAPI) -> None:
    missing: list[str] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        path = route.path
        if path.startswith(_SKIP_PREFIXES) or path in ("/docs/oauth2-redirect",):
            continue
        for method in route.methods or []:
            if method in ("HEAD", "OPTIONS"):
                continue
            if (method, path) not in ROUTE_POLICIES:
                missing.append(f"{method} {path}")
    if missing:
        raise RuntimeError("未分类路由，拒绝注册：" + ", ".join(sorted(missing)))
