from __future__ import annotations

import os
from pathlib import Path

import pytest

from rag_ingest.cleaners.text import TextCleaner
from rag_ingest.loaders.pdf import PdfLoader
from rag_ingest.parse import parse_pdf


def _data_root() -> Path | None:
    raw = os.environ.get("RAG_DATA_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_dir() else None


@pytest.mark.skipif(_data_root() is None, reason="未设置可读的 RAG_DATA_DIR")
def test_pymupdf_extracts_attendance_policy() -> None:
    root = _data_root()
    assert root is not None
    path = root / "rag-materials" / "xinghua-002109" / "现行制度" / "考勤管理制度.pdf"
    parsed = PdfLoader().load(path)
    text = "\n".join(page.text for page in parsed.pages)
    assert "第一条" in text
    assert parsed.pages


@pytest.mark.skipif(_data_root() is None, reason="未设置可读的 RAG_DATA_DIR")
def test_table_pdf_uses_pdfplumber_markdown() -> None:
    root = _data_root()
    assert root is not None
    path = root / "rag-materials" / "xinghua-002109" / "现行制度" / "业务接待管理办法.pdf"
    parsed = PdfLoader().load(path)
    assert parsed.tables_markdown
    assert any("|" in markdown for _, markdown in parsed.tables_markdown)


@pytest.mark.skipif(_data_root() is None, reason="未设置可读的 RAG_DATA_DIR")
def test_ocr_page_marked_and_skipped() -> None:
    root = _data_root()
    assert root is not None
    path = (
        root
        / "rag-materials"
        / "xinghua-002109"
        / "内控与评价报告"
        / "2026-04-30_公司2025年内部控制自我评价报告.pdf"
    )
    parsed = PdfLoader().load(path)
    assert parsed.ocr_needed
    ocr_pages = [page for page in parsed.pages if page.ocr_needed]
    assert len(ocr_pages) == 1
    assert ocr_pages[0].page == 20
    chunks, ocr_needed, _digest = parse_pdf(
        path,
        kind="内控与评价报告",
        title="2025年内部控制自我评价报告",
        version_date="2026-04-30",
        doc_key="2025年内部控制自我评价报告",
    )
    assert ocr_needed
    assert all(chunk.metadata["page"] != 20 for chunk in chunks)
    cleaned = TextCleaner().clean(parsed.pages)
    assert any(page.ocr_needed and page.page == 20 for page in cleaned)
