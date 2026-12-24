"""Cookie、Origin、CSRF、登录限速。"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Any

from fastapi import HTTPException, Request, Response

from rag_agent.config import Settings
from rag_agent.identity.clock import Clock, SystemClock
from rag_agent.identity.errors import AuthStoreError, UnauthorizedError
from rag_agent.identity.principal import Principal
from rag_agent.identity.sessions import AuthSessionService

LOGIN_HEADER = "x-nexa-request"
CSRF_HEADER = "x-csrf-token"
POLL_HEADER = "x-nexa-poll"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class LoginLimiter:
    def __init__(self, *, limit: int = 10, window_seconds: int = 60) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._hits[key]
        while bucket and now - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.limit:
            raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后再试。")
        bucket.append(now)


def cookie_kwargs(settings: Settings) -> dict[str, Any]:
    return {
        "key": settings.cookie_name,
        "httponly": True,
        "secure": settings.cookie_secure,
        "samesite": "lax",
        "path": "/",
    }


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(value=token, max_age=8 * 60 * 60, **cookie_kwargs(settings))


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(**cookie_kwargs(settings))


def require_trusted_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if not origin or origin == "null" or origin not in settings.trusted_origins:
        raise HTTPException(status_code=403, detail="请求来源不被接受。")


def require_login_headers(request: Request) -> None:
    content_type = request.headers.get("content-type", "")
    if "application/json" not in content_type:
        raise HTTPException(status_code=403, detail="登录只接受 JSON。")
    if request.headers.get(LOGIN_HEADER) != "1":
        raise HTTPException(status_code=403, detail="缺少约定的登录请求头。")


def session_token(request: Request, settings: Settings) -> str:
    return request.cookies.get(settings.cookie_name, "")


def auth_service(request: Request) -> AuthSessionService:
    settings: Settings = request.app.state.settings
    clock: Clock = getattr(request.app.state, "clock", None) or SystemClock()
    return AuthSessionService(settings.database_url, settings.schema, clock=clock)


def load_principal(request: Request, *, touch: bool, csrf: bool) -> Principal:
    settings: Settings = request.app.state.settings
    token = session_token(request, settings)
    try:
        principal = auth_service(request).resolve(token, touch=False)
    except UnauthorizedError as exc:
        raise HTTPException(status_code=401, detail="未登录或登录已失效。") from exc
    except AuthStoreError as exc:
        raise HTTPException(status_code=503, detail="认证服务暂不可用。") from exc
    if csrf:
        presented = request.headers.get(CSRF_HEADER)
        if not auth_service(request).csrf_matches(principal, presented):
            raise HTTPException(status_code=403, detail="CSRF 校验失败。")
    request.state.principal = principal
    if touch:
        try:
            auth_service(request).touch(principal.token_digest)
        except AuthStoreError as exc:
            raise HTTPException(status_code=503, detail="认证服务暂不可用。") from exc
    return principal


def should_touch(request: Request) -> bool:
    if request.url.path.rstrip("/").endswith("/auth/me"):
        return False
    if request.headers.get(POLL_HEADER) == "1":
        return False
    return True
