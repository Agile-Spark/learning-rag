"""内控报告按「一、」「（一）」切分。"""

from __future__ import annotations

import re

from rag_ingest.domain import Chunk, PageText
from rag_ingest.splitters.common import MAX_CHARS, ensure_limit

SECTION_RE = re.compile(r"^[一二三四五六七八九十百]+、")
ITEM_RE = re.compile(r"^（[一二三四五六七八九十百0-9]+）")
SHORT_CHARS = 40


class SectionSplitter:
    def split(self, pages: list[PageText], *, kind: str, title: str) -> list[Chunk]:
        del kind
        rows: list[tuple[int, str]] = []
        for page in pages:
            if page.ocr_needed:
                continue
            for line in page.text.splitlines():
                if line.strip():
                    rows.append((page.page, line.strip()))

        raw_sections: list[tuple[int, str, str]] = []
        current_title = ""
        current_page = rows[0][0] if rows else 1
        buf: list[str] = []

        def flush() -> None:
            nonlocal buf
            text = "\n".join(buf).strip()
            if text:
                raw_sections.append((current_page, current_title, text))
            buf = []

        for page, line in rows:
            if SECTION_RE.match(line) or ITEM_RE.match(line):
                flush()
                current_title = line[:20]
                current_page = page
                buf = [line]
            else:
                buf.append(line)
        flush()

        merged: list[tuple[int, str, str]] = []
        for page, heading, text in raw_sections:
            if merged and len(text) < SHORT_CHARS:
                prev_page, prev_heading, prev_text = merged[-1]
                merged[-1] = (prev_page, prev_heading, f"{prev_text}\n{text}")
            else:
                merged.append((page, heading, text))

        chunks: list[Chunk] = []
        for page, heading, text in merged:
            for piece in ensure_limit(text):
                if len(piece) > MAX_CHARS:
                    raise ValueError("chunk exceeds 1500 chars")
                chunks.append(
                    Chunk(
                        chunk_index=len(chunks),
                        text=piece,
                        metadata={
                            "title": title,
                            "chapter": heading,
                            "article_no": heading,
                            "page": page,
                        },
                    )
                )
        if not chunks:
            text = "\n".join(line for _, line in rows)
            for piece in ensure_limit(text):
                chunks.append(
                    Chunk(
                        chunk_index=len(chunks),
                        text=piece,
                        metadata={"title": title, "chapter": "", "article_no": "", "page": 1},
                    )
                )
        return chunks
