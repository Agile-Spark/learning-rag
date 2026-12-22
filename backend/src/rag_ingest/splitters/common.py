"""切分共用的长度控制。"""

from __future__ import annotations

MAX_CHARS = 1500
LONG_ARTICLE = 800
TARGET_MIN = 400
TARGET_MAX = 600


def char_len(text: str) -> int:
    return len(text)


def split_fixed(text: str, prefix: str = "") -> list[str]:
    body = text
    chunks: list[str] = []
    budget = MAX_CHARS - len(prefix)
    if budget <= 0:
        budget = MAX_CHARS
        prefix = ""
    while body:
        piece = body[:budget]
        body = body[budget:]
        chunks.append(f"{prefix}{piece}" if prefix and not piece.startswith(prefix) else piece)
    return chunks


def ensure_limit(text: str, prefix: str = "") -> list[str]:
    if char_len(text) <= MAX_CHARS:
        return [text]
    return split_fixed(text, prefix=prefix)
