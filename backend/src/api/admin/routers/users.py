"""账号与角色管理。"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from api.admin.deps import get_settings
from rag_agent.identity.accounts import AccountService
from rag_agent.identity.errors import (
    ConflictError,
    ForbiddenError,
    LastAdminError,
    NotFoundError,
)
from rag_agent.identity.principal import Principal

router = APIRouter(tags=["users"])
UserIdPath = Annotated[UUID, Path()]


class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    role: Literal["employee", "admin"]
    password: str = Field(min_length=8, max_length=128)


class PatchUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    role: Literal["employee", "admin"] | None = None


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str = Field(min_length=8, max_length=128)


def _accounts(request: Request) -> AccountService:
    settings = get_settings(request)
    clock = getattr(request.app.state, "clock", None)
    return AccountService(settings.database_url, settings.schema, clock=clock)


def _actor(request: Request) -> Principal:
    return request.state.principal


def _map_error(exc: Exception) -> HTTPException:
    if isinstance(exc, LastAdminError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ConflictError):
        status = 409 if "已存在" in str(exc) else 422
        return HTTPException(status_code=status, detail=str(exc))
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ForbiddenError):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=500, detail="账号管理失败。")


@router.get("/users")
def list_users(
    request: Request,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    return _accounts(request).list_users(page=page, page_size=page_size)


@router.post("/users", status_code=201)
def create_user(body: CreateUserRequest, request: Request) -> dict[str, Any]:
    try:
        return _accounts(request).create_user(
            _actor(request),
            username=body.username,
            role=body.role,
            password=body.password,
            request_id=request.headers.get("x-request-id"),
        )
    except (ConflictError, ForbiddenError, NotFoundError) as exc:
        raise _map_error(exc) from None


@router.patch("/users/{user_id}")
def patch_user(user_id: UserIdPath, body: PatchUserRequest, request: Request) -> dict[str, Any]:
    try:
        return _accounts(request).patch_user(
            _actor(request),
            user_id,
            enabled=body.enabled,
            role=body.role,
            request_id=request.headers.get("x-request-id"),
        )
    except (ConflictError, ForbiddenError, NotFoundError, LastAdminError) as exc:
        raise _map_error(exc) from None


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(user_id: UserIdPath, body: ResetPasswordRequest, request: Request) -> Response:
    try:
        _accounts(request).reset_password(
            _actor(request),
            user_id,
            new_password=body.new_password,
            request_id=request.headers.get("x-request-id"),
        )
    except (ConflictError, ForbiddenError, NotFoundError) as exc:
        raise _map_error(exc) from None
    return Response(status_code=204)
