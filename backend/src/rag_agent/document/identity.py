"""文档标识。"""

from __future__ import annotations

import uuid


def new_doc_id() -> str:
    """上传时生成的文档标识。"""
    return uuid.uuid4().hex
