"""PDF Reader：每页一个 Document，页码与 OCR 标记放在 metadata 里。

解析本身沿用 PdfLoader（PyMuPDF 抽正文 + pdfplumber 转表格）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from llama_index.core.readers.base import BaseReader
from llama_index.core.schema import Document

from rag_agent.rag.ingestion.pdf_loader import PdfLoader


class PdfReader(BaseReader):
    def load_data(self, file: Path, extra_info: dict[str, Any] | None = None) -> list[Document]:
        """extra_info 必须带 doc_id：同一份 PDF 的各页靠它归并。"""
        info = dict(extra_info or {})
        doc_id = info.get("doc_id")
        if not doc_id:
            raise ValueError("PdfReader 需要 extra_info['doc_id']")
        parsed = PdfLoader().load(Path(file))
        return [
            Document(
                id_=f"{doc_id}:p{page.page}",
                text=page.text,
                metadata={**info, "page": page.page, "ocr_needed": page.ocr_needed},
            )
            for page in parsed.pages
        ]
