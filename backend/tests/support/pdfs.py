"""测试用 PDF 生成：用 PyMuPDF 现场造文件，不依赖真实资料目录。"""

from __future__ import annotations

from pathlib import Path

import pymupdf


def make_pdf(path: Path, pages: list[str]) -> Path:
    """每个元素是一页的文字（可含换行与中文）。"""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        y = 72.0
        for line in text.splitlines():
            page.insert_text((56, y), line, fontname="china-s", fontsize=11)
            y += 18
    doc.save(str(path))
    doc.close()
    return path


ARTICLE_PAGES = [
    "第一章 总则\n第一条 为规范管理，制定本办法。\n第二条 本办法适用于全体员工。"
    "\n第三条 员工应遵守本办法。",
]
GENERIC_PAGES = [
    "这是一份没有条款编号的说明文档。\n它只有普通段落，用来验证兜底切分。\n"
    "第二段继续描述一些内容。\n第三段仍然是普通文字。",
]
