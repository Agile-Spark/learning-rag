"""上传校验的纯函数：文件名清洗、PDF 判定。"""

from __future__ import annotations

import re

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_TITLE_CHARS = 200


def is_pdf_name(filename: str) -> bool:
    return filename.strip().lower().endswith(".pdf")


def looks_like_pdf(head: bytes) -> bool:
    return head.startswith(b"%PDF-")


def basename_of(filename: str) -> str:
    """去掉任何目录部分（含 Windows 风格分隔符），防止路径穿越类文件名。"""
    return re.split(r"[\\/]", filename.strip())[-1]


def title_from_filename(filename: str) -> str:
    name = _CONTROL.sub("", basename_of(filename))
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    name = name.strip().strip(".")
    return (name or "未命名")[:MAX_TITLE_CHARS]


def clean_text_field(value: str, *, limit: int = MAX_TITLE_CHARS) -> str:
    return _CONTROL.sub("", value).strip()[:limit]
