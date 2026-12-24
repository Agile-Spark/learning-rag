"""登录会话：签发、校验、空闲与绝对过期、撤销。"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from psycopg import Connection

from rag_agent.identity.clock import Clock, SystemClock
from rag_agent.identity.errors import AuthStoreError, UnauthorizedError
from rag_agent.identity.passwords import verify_dummy, verify_password
from rag_agent.identity.principal import Principal
from rag_agent.identity.store import IdentityStore
from rag_agent.infrastructure.db.connect import connect

IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_TIMEOUT = timedelta(hours=8)
TOKEN_BYTES = 32


@dataclass(frozen=True, slots=True)
class IssuedSession:
    token: str
    csrf_token: str
    principal: Principal


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthSessionService:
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

    def login(self, username_key: str, password: str) -> IssuedSession:
        try:
            with connect(self._database_url) as conn:
                return self._login(conn, username_key, password)
        except UnauthorizedError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AuthStoreError("认证存储不可用。") from exc

    def _login(self, conn: Connection, username_key: str, password: str) -> IssuedSession:
        store = IdentityStore(conn, self._schema)
        user = store.get_user_by_key_for_update(username_key)
        if user is None:
            verify_dummy(password)
            raise UnauthorizedError("用户名或密码不正确。")
        if not user["enabled"] or not verify_password(user["password_hash"], password):
            raise UnauthorizedError("用户名或密码不正确。")
        # 签发前再读一次，避免重置提交后仍用旧校验结果发新登录。
        fresh = store.get_user_for_update(user["id"])
        if (
            fresh is None
            or not fresh["enabled"]
            or fresh["password_hash"] != user["password_hash"]
            or not verify_password(fresh["password_hash"], password)
        ):
            raise UnauthorizedError("用户名或密码不正确。")
        now = self._clock.now()
        token = secrets.token_urlsafe(TOKEN_BYTES)
        csrf = secrets.token_urlsafe(TOKEN_BYTES)
        digest = token_digest(token)
        store.insert_auth_session(
            token_digest=digest,
            user_id=fresh["id"],
            csrf_token=csrf,
            created_at=now,
            expires_at=now + ABSOLUTE_TIMEOUT,
        )
        conn.commit()
        principal = Principal(
            user_id=fresh["id"],
            username=fresh["username"],
            role=fresh["role"],
            csrf_token=csrf,
            token_digest=digest,
        )
        return IssuedSession(token=token, csrf_token=csrf, principal=principal)

    def resolve(self, token: str, *, touch: bool) -> Principal:
        if not token:
            raise UnauthorizedError("未登录。")
        digest = token_digest(token)
        try:
            with connect(self._database_url) as conn:
                store = IdentityStore(conn, self._schema)
                row = store.get_auth_session(digest)
                principal = self._principal_from_row(row)
                if touch:
                    store.touch_auth_session(digest, self._clock.now())
                    conn.commit()
                return principal
        except UnauthorizedError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AuthStoreError("认证存储不可用。") from exc

    def touch(self, token_digest: str) -> None:
        try:
            with connect(self._database_url) as conn:
                IdentityStore(conn, self._schema).touch_auth_session(
                    token_digest, self._clock.now()
                )
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            raise AuthStoreError("认证存储不可用。") from exc

    def _principal_from_row(self, row: dict | None) -> Principal:
        if row is None:
            raise UnauthorizedError("未登录。")
        now = self._clock.now()
        if row["revoked_at"] is not None:
            raise UnauthorizedError("登录已失效。")
        if not row["enabled"]:
            raise UnauthorizedError("登录已失效。")
        if now >= row["expires_at"] or now >= row["created_at"] + ABSOLUTE_TIMEOUT:
            raise UnauthorizedError("登录已过期。")
        if now >= row["last_seen_at"] + IDLE_TIMEOUT:
            raise UnauthorizedError("登录已过期。")
        return Principal(
            user_id=(
                row["user_id"] if isinstance(row["user_id"], UUID) else UUID(str(row["user_id"]))
            ),
            username=row["username"],
            role=row["role"],
            csrf_token=row["csrf_token"],
            token_digest=row["token_digest"],
        )

    def csrf_matches(self, principal: Principal, presented: str | None) -> bool:
        if not presented:
            return False
        return hmac.compare_digest(principal.csrf_token, presented)

    def logout(self, token: str) -> None:
        if not token:
            return
        try:
            with connect(self._database_url) as conn:
                IdentityStore(conn, self._schema).revoke_auth_session(
                    token_digest(token), self._clock.now()
                )
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            raise AuthStoreError("认证存储不可用。") from exc

    def revoke_user(self, user_id: UUID) -> None:
        try:
            with connect(self._database_url) as conn:
                IdentityStore(conn, self._schema).revoke_user_sessions(user_id, self._clock.now())
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            raise AuthStoreError("认证存储不可用。") from exc
