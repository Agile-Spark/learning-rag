"""密码哈希：Argon2id，参数由 argon2-cffi 管理。"""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

PASSWORD_MIN = 8
PASSWORD_MAX = 128

# OWASP 起点：19 MiB / t=2 / p=1。部署压测后再调。
_HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY_HASH = _HASHER.hash("nexa-dummy-password")


class PasswordError(ValueError):
    """密码不符合规则。"""


def validate_password(password: str) -> str:
    if not isinstance(password, str) or not password:
        raise PasswordError("密码不能为空。")
    if len(password) < PASSWORD_MIN:
        raise PasswordError(f"密码至少 {PASSWORD_MIN} 个字符。")
    if len(password) > PASSWORD_MAX:
        raise PasswordError(f"密码不能超过 {PASSWORD_MAX} 个字符。")
    return password


def hash_password(password: str) -> str:
    return _HASHER.hash(validate_password(password))


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_dummy(password: str) -> None:
    """账号不存在时仍做一次哈希校验，避免用耗时区分账号是否存在。"""
    verify_password(_DUMMY_HASH, password or "x")
