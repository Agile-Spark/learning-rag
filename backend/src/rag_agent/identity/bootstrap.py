"""首位管理员：仅用户表为空时可创建。"""

from __future__ import annotations

from uuid import uuid4

from rag_agent.identity.clock import Clock, SystemClock
from rag_agent.identity.errors import ConflictError
from rag_agent.identity.locks import lock_accounts
from rag_agent.identity.names import UsernameError, normalize_username
from rag_agent.identity.passwords import PasswordError, hash_password
from rag_agent.identity.store import IdentityStore
from rag_agent.infrastructure.db.connect import connect


def bootstrap_admin(
    database_url: str,
    schema: str,
    *,
    username: str,
    password: str,
    clock: Clock | None = None,
) -> str:
    """创建首位管理员，返回用户 id。用户表非空时拒绝，即使现有账号已全部禁用。"""
    try:
        display, key = normalize_username(username)
        password_hash = hash_password(password)
    except (UsernameError, PasswordError) as exc:
        raise ConflictError(str(exc)) from exc
    now = (clock or SystemClock()).now()
    user_id = uuid4()
    with connect(database_url) as conn:
        store = IdentityStore(conn, schema)
        lock_accounts(conn, schema)
        if store.user_count() > 0:
            raise ConflictError("系统已初始化，不能重复创建首位管理员。")
        store.insert_user(
            user_id=user_id,
            username=display,
            username_key=key,
            password_hash=password_hash,
            role="admin",
            now=now,
        )
        store.audit(
            actor_id=user_id,
            target_id=user_id,
            action="bootstrap_admin",
            result="ok",
            request_id=None,
            now=now,
        )
        conn.commit()
    return str(user_id)
