"""LiteLLM 响应对象的取值辅助。"""

from __future__ import annotations

from typing import Any


def field(item: Any, name: str) -> Any:
    """LiteLLM 的响应条目有时是 dict、有时是对象；缺字段时抛 KeyError / AttributeError。"""
    return item[name] if isinstance(item, dict) else getattr(item, name)
