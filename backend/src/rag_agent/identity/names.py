"""登录名规范化。"""

from __future__ import annotations

import unicodedata

USERNAME_MAX = 64


class UsernameError(ValueError):
    """登录名不合法。"""


def normalize_username(username: str) -> tuple[str, str]:
    """返回展示名与规范化键。规范化后必须非空且长度受限。"""
    display = unicodedata.normalize("NFKC", username or "").strip()
    key = display.casefold()
    if not key:
        raise UsernameError("登录名不能为空。")
    if len(display) > USERNAME_MAX or len(key) > USERNAME_MAX:
        raise UsernameError(f"登录名不能超过 {USERNAME_MAX} 个字符。")
    if any(ch.isspace() for ch in key):
        raise UsernameError("登录名不能包含空白。")
    return display, key
