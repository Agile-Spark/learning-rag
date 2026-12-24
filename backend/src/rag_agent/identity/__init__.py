"""个人账号、密码与登录会话。领域层不依赖 FastAPI。"""

from rag_agent.identity.accounts import AccountService
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.identity.errors import (
    AuthStoreError,
    ConflictError,
    ForbiddenError,
    IdentityError,
    LastAdminError,
    NotFoundError,
    UnauthorizedError,
)
from rag_agent.identity.principal import Principal
from rag_agent.identity.sessions import AuthSessionService, IssuedSession

__all__ = [
    "AccountService",
    "AuthSessionService",
    "AuthStoreError",
    "ConflictError",
    "ForbiddenError",
    "IdentityError",
    "IssuedSession",
    "LastAdminError",
    "NotFoundError",
    "Principal",
    "UnauthorizedError",
    "bootstrap_admin",
]
