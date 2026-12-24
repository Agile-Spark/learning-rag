"""开户、分页、角色、启停与管理员直接重置密码。"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg

from rag_agent.identity.clock import Clock, SystemClock
from rag_agent.identity.errors import (
    ConflictError,
    ForbiddenError,
    LastAdminError,
    NotFoundError,
)
from rag_agent.identity.locks import lock_accounts
from rag_agent.identity.names import UsernameError, normalize_username
from rag_agent.identity.passwords import PasswordError, hash_password
from rag_agent.identity.principal import Principal
from rag_agent.identity.store import IdentityStore
from rag_agent.infrastructure.db.connect import connect

ROLES = ("employee", "admin")


def _public_user(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "username": row["username"],
        "role": row["role"],
        "enabled": bool(row["enabled"]),
    }


class AccountService:
    def __init__(
        self,
        database_url: str,
        schema: str,
        *,
        clock: Clock | None = None,
    ) -> None:
        self._database_url = database_url
        self._schema = schema
        self._clock = clock or SystemClock()

    def list_users(self, *, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        with connect(self._database_url) as conn:
            items, total = IdentityStore(conn, self._schema).list_users(
                limit=page_size, offset=(page - 1) * page_size
            )
        return {
            "items": [_public_user(item) for item in items],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def create_user(
        self,
        actor: Principal,
        *,
        username: str,
        role: str,
        password: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if role not in ROLES:
            raise ConflictError("角色只能是 employee 或 admin。")
        try:
            display, key = normalize_username(username)
            password_hash = hash_password(password)
        except (UsernameError, PasswordError) as exc:
            raise ConflictError(str(exc)) from exc
        now = self._clock.now()
        user_id = uuid4()
        with connect(self._database_url) as conn:
            store = IdentityStore(conn, self._schema)
            lock_accounts(conn, self._schema)
            self._require_admin(store, actor)
            try:
                store.insert_user(
                    user_id=user_id,
                    username=display,
                    username_key=key,
                    password_hash=password_hash,
                    role=role,
                    now=now,
                )
            except psycopg.errors.UniqueViolation as exc:
                conn.rollback()
                raise ConflictError("登录名已存在。") from exc
            store.audit(
                actor_id=actor.user_id,
                target_id=user_id,
                action="create_user",
                result="ok",
                request_id=request_id,
                now=now,
            )
            conn.commit()
            row = store.get_user(user_id)
        assert row is not None
        return _public_user(row)

    def patch_user(
        self,
        actor: Principal,
        user_id: UUID,
        *,
        enabled: bool | None = None,
        role: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if enabled is None and role is None:
            raise ConflictError("至少提供 enabled 或 role。")
        if role is not None and role not in ROLES:
            raise ConflictError("角色只能是 employee 或 admin。")
        now = self._clock.now()
        with connect(self._database_url) as conn:
            store = IdentityStore(conn, self._schema)
            lock_accounts(conn, self._schema)
            self._require_admin(store, actor)
            target = store.get_user_for_update(user_id)
            if target is None:
                raise NotFoundError("账号不存在。")
            next_enabled = target["enabled"] if enabled is None else enabled
            next_role = target["role"] if role is None else role
            was_admin = target["role"] == "admin" and target["enabled"]
            will_be_admin = next_role == "admin" and next_enabled
            if was_admin and not will_be_admin and store.enabled_admin_count() <= 1:
                store.audit(
                    actor_id=actor.user_id,
                    target_id=user_id,
                    action="patch_user",
                    result="last_admin",
                    request_id=request_id,
                    now=now,
                )
                conn.commit()
                raise LastAdminError("不能停用或降级最后一个可用管理员。")
            store.update_user(user_id, enabled=enabled, role=role, now=now)
            # 停用、或提权为管理员时撤销全部登录。降权不踢出，下一请求按新角色判断。
            if enabled is False or (role == "admin" and target["role"] != "admin"):
                store.revoke_user_sessions(user_id, now)
            store.audit(
                actor_id=actor.user_id,
                target_id=user_id,
                action="patch_user",
                result="ok",
                request_id=request_id,
                now=now,
            )
            conn.commit()
            row = store.get_user(user_id)
        assert row is not None
        return _public_user(row)

    def reset_password(
        self,
        actor: Principal,
        user_id: UUID,
        *,
        new_password: str,
        request_id: str | None = None,
    ) -> None:
        try:
            password_hash = hash_password(new_password)
        except PasswordError as exc:
            raise ConflictError(str(exc)) from exc
        now = self._clock.now()
        with connect(self._database_url) as conn:
            store = IdentityStore(conn, self._schema)
            lock_accounts(conn, self._schema)
            self._require_admin(store, actor)
            target = store.get_user_for_update(user_id)
            if target is None:
                raise NotFoundError("账号不存在。")
            store.update_user(user_id, password_hash=password_hash, now=now)
            store.revoke_user_sessions(user_id, now)
            store.audit(
                actor_id=actor.user_id,
                target_id=user_id,
                action="reset_password",
                result="ok",
                request_id=request_id,
                now=now,
            )
            conn.commit()

    def _require_admin(self, store: IdentityStore, actor: Principal) -> None:
        current = store.get_user(actor.user_id)
        if current is None or not current["enabled"] or current["role"] != "admin":
            raise ForbiddenError("需要系统管理员权限。")
