"""CLI JSON 运行报告。"""

from __future__ import annotations

from typing import Any


def build_report(
    *,
    success: list[str],
    skipped: list[str],
    failed: list[dict[str, str]],
    deleted: list[str],
    documents: int,
    chunks: int,
) -> dict[str, Any]:
    return {
        "success": {"count": len(success), "items": success},
        "skipped": {"count": len(skipped), "items": skipped},
        "failed": {"count": len(failed), "items": failed},
        "deleted": {"count": len(deleted), "items": deleted},
        "documents": documents,
        "chunks": chunks,
    }
