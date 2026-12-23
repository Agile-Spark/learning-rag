"""PyMuPDF 抽正文，pdfplumber 把表格转成 Markdown。"""

from __future__ import annotations

from pathlib import Path

import pdfplumber
import pymupdf

from rag_agent.models.schemas import PageText, ParsedDocument
from rag_agent.rag.ingestion.ocr_manual import file_sha256, manual_ocr_text


def _page_needs_ocr(page: pymupdf.Page, text: str) -> bool:
    stripped = "".join(text.split())
    if stripped:
        return False
    images = page.get_images()
    drawings = page.get_drawings()
    return bool(images or drawings)


def _table_to_markdown(table: list[list[str | None]]) -> str:
    rows: list[list[str]] = []
    for raw in table:
        rows.append([(cell or "").replace("\n", " ").strip() for cell in raw])
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    normalized = [row + [""] * (width - len(row)) for row in rows]
    header = normalized[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _extract_tables(path: Path) -> dict[int, list[str]]:
    tables_by_page: dict[int, list[str]] = {}
    with pdfplumber.open(path) as pdf:
        for index, page in enumerate(pdf.pages, start=1):
            extracted = page.extract_tables() or []
            markdowns = [_table_to_markdown(table) for table in extracted if table]
            markdowns = [item for item in markdowns if item]
            if markdowns:
                tables_by_page[index] = markdowns
    return tables_by_page


class PdfLoader:
    def load(self, path: Path) -> ParsedDocument:
        tables_by_page = _extract_tables(path)
        digest = file_sha256(path)
        pages: list[PageText] = []
        tables_markdown: list[tuple[int, str]] = []
        ocr_needed = False
        with pymupdf.open(path) as doc:
            for index, page in enumerate(doc, start=1):
                text = page.get_text("text") or ""
                needs_ocr = _page_needs_ocr(page, text)
                if needs_ocr:
                    ocr_needed = True
                    pages.append(
                        PageText(
                            page=index,
                            text=manual_ocr_text(digest, index),
                            ocr_needed=True,
                        )
                    )
                    continue
                page_tables = tables_by_page.get(index, [])
                if page_tables:
                    joined = "\n\n".join(page_tables)
                    text = f"{text.rstrip()}\n\n{joined}\n"
                    tables_markdown.append((index, joined))
                pages.append(PageText(page=index, text=text, ocr_needed=False))
        return ParsedDocument(
            source_path=str(path),
            pages=pages,
            ocr_needed=ocr_needed,
            tables_markdown=tables_markdown,
        )
