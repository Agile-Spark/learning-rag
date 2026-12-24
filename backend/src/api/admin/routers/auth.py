"""登录、当前账号与退出。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from api.admin.deps import get_settings
from api.admin.security import (
    LoginLimiter,
    auth_service,
    clear_session_cookie,
    load_principal,
    require_login_headers,
    require_trusted_origin,
    session_token,
    set_session_cookie,
)
from rag_agent.identity.errors import AuthStoreError, UnauthorizedError
from rag_agent.identity.names import UsernameError, normalize_username

router = APIRouter(tags=["auth"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


def _me_payload(principal) -> dict[str, Any]:
    return {
        "id": str(principal.user_id),
        "username": principal.username,
        "role": principal.role,
        "csrf_token": principal.csrf_token,
    }


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    settings = get_settings(request)
    require_trusted_origin(request, settings)
    require_login_headers(request)
    limiter: LoginLimiter = request.app.state.login_limiter
    client = request.client.host if request.client else "unknown"
    try:
        _, key = normalize_username(body.username)
    except UsernameError:
        key = body.username.strip().casefold()
    limiter.check(f"{client}:{key}")
    try:
        issued = auth_service(request).login(key, body.password)
    except UnauthorizedError:
        raise HTTPException(status_code=401, detail="用户名或密码不正确。") from None
    except AuthStoreError:
        raise HTTPException(status_code=503, detail="认证服务暂不可用。") from None
    set_session_cookie(response, settings, issued.token)
    response.headers["Cache-Control"] = "no-store"
    return _me_payload(issued.principal)


@router.get("/auth/me")
def me(request: Request, response: Response) -> dict[str, Any]:
    principal = load_principal(request, touch=False, csrf=False)
    response.headers["Cache-Control"] = "no-store"
    return _me_payload(principal)


@router.post("/auth/logout", status_code=204)
def logout(request: Request) -> Response:
    settings = get_settings(request)
    require_trusted_origin(request, settings)
    principal = load_principal(request, touch=False, csrf=True)
    del principal
    try:
        auth_service(request).logout(session_token(request, settings))
    except AuthStoreError:
        raise HTTPException(status_code=503, detail="认证服务暂不可用。") from None
    response = Response(status_code=204)
    clear_session_cookie(response, settings)
    response.headers["Cache-Control"] = "no-store"
    return response
