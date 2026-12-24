"""身份与账号管理的领域错误。"""

from __future__ import annotations


class IdentityError(Exception):
    """身份领域错误。"""


class UnauthorizedError(IdentityError):
    """未登录或登录已失效。"""


class ForbiddenError(IdentityError):
    """已登录但没有权限。"""


class NotFoundError(IdentityError):
    """资源不存在或不属于当前用户。"""


class ConflictError(IdentityError):
    """冲突，例如重名或会话忙碌。"""


class LastAdminError(ConflictError):
    """操作会使系统失去最后一个可用管理员。"""


class AuthStoreError(IdentityError):
    """认证存储不可用。"""
