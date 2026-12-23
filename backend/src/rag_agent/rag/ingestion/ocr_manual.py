"""已知扫描页的人工补录。按文件内容哈希定位，上传改名后仍能命中。"""

from __future__ import annotations

import hashlib
from pathlib import Path

# 2026-04-30_公司2025年内部控制自我评价报告.pdf 第 20 页：整页扫描，印刷正文如下。
# 页码不收录；签名按版面上的印刷姓名补入。
_XINGHUA_2025_IC_PAGE_20 = """\
七、其他内部控制相关重大事项说明
公司无其他内部控制相关的重大事项说明。
董事长：石磊
陕西兴化化学股份有限公司
2026年4月28日
"""

# (sha256, page) -> 补录正文
MANUAL_OCR_PAGES: dict[tuple[str, int], str] = {
    ("0fe1da1045c8eac0741c98f6e89d893a1613fa759738affb490d36f9e4d7c76a", 20): (
        _XINGHUA_2025_IC_PAGE_20
    ),
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manual_ocr_text(digest: str, page: int) -> str:
    """有补录则返回正文，否则返回空串，调用方继续按无文本扫描页处理。"""
    return MANUAL_OCR_PAGES.get((digest, page), "").strip()
