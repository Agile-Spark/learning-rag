from __future__ import annotations

import os
from pathlib import Path

import pytest

from rag_agent.rag.ingestion.cleaner import TextCleaner
from rag_agent.rag.ingestion.pdf_loader import PdfLoader
from rag_agent.rag.ingestion.reader import PdfReader
from rag_agent.rag.ingestion.transforms import LegalNodeParser, PageCleaner


def _nodes(path: Path, doc_id: str, profile: str = "auto"):
    """Reader → 清洗 → NodeParser，不做向量化，不碰数据库。"""
    pages = PdfReader().load_data(path, extra_info={"doc_id": doc_id})
    return LegalNodeParser(profile=profile, company_id="T01")(PageCleaner()(pages))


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
    nodes = _nodes(path, "d1")
    assert nodes
    assert all(node.metadata["ocr_needed"] for node in nodes)
    assert all(node.metadata["page"] != 20 for node in nodes)
    cleaned = TextCleaner().clean(parsed.pages)
    assert any(page.ocr_needed and page.page == 20 for page in cleaned)


def test_parse_generated_pdfs(tmp_path: Path) -> None:
    from llama_index.core.schema import MetadataMode, NodeRelationship
    from tests.support.pdfs import ARTICLE_PAGES, GENERIC_PAGES, make_pdf

    article = _nodes(make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES), "a")
    assert {n.metadata["splitter"] for n in article} == {"articles"}
    assert {n.metadata["article_no"] for n in article} >= {"第一条", "第二条"}
    assert [n.node_id for n in article] == [f"a:{i}" for i in range(len(article))]
    assert [n.metadata["chunk_index"] for n in article] == list(range(len(article)))
    for node in article:
        assert node.metadata["company_id"] == "T01"
        assert node.ref_doc_id == "a"
        assert node.relationships[NodeRelationship.SOURCE].node_id == "a"
        # 向量化与 LLM 看到的都只是正文，不带任何元数据
        assert node.get_content(MetadataMode.EMBED) == node.text
        assert node.get_content(MetadataMode.LLM) == node.text

    generic = _nodes(make_pdf(tmp_path / "g.pdf", GENERIC_PAGES), "g")
    assert {n.metadata["splitter"] for n in generic} == {"generic"}
    assert generic


def test_node_parser_groups_pages_by_document(tmp_path: Path) -> None:
    from tests.support.pdfs import ARTICLE_PAGES, GENERIC_PAGES, make_pdf

    pages = PdfReader().load_data(
        make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES), extra_info={"doc_id": "a"}
    ) + PdfReader().load_data(
        make_pdf(tmp_path / "g.pdf", GENERIC_PAGES), extra_info={"doc_id": "g"}
    )
    nodes = LegalNodeParser()(PageCleaner()(pages))
    assert {n.ref_doc_id for n in nodes} == {"a", "g"}
    assert {n.metadata["splitter"] for n in nodes if n.ref_doc_id == "a"} == {"articles"}
    assert {n.metadata["splitter"] for n in nodes if n.ref_doc_id == "g"} == {"generic"}


def test_reader_requires_doc_id(tmp_path: Path) -> None:
    from tests.support.pdfs import ARTICLE_PAGES, make_pdf

    with pytest.raises(ValueError, match="doc_id"):
        PdfReader().load_data(make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES))
