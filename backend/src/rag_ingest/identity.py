"""文档标识与内容哈希。"""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path


def new_doc_id() -> str:
    """上传时生成的文档标识。"""
    return uuid.uuid4().hex


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
