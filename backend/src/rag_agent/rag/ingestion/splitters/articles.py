"""现行制度按「第X条」切分。"""

from __future__ import annotations

import re

from rag_agent.models.schemas import Chunk, PageText
from rag_agent.rag.ingestion.splitters.common import (
    LONG_ARTICLE,
    MAX_CHARS,
    TARGET_MAX,
    ensure_limit,
)

ARTICLE_RE = re.compile(r"第[零〇一二三四五六七八九十百千零0-9]+条")
CHAPTER_RE = re.compile(r"第[零〇一二三四五六七八九十百千零0-9]+章[^\n]*")
ITEM_RE = re.compile(r"（[零〇一二三四五六七八九十百千0-9]+）")


def _iter_lines(pages: list[PageText]) -> list[tuple[int, str]]:
    rows: list[tuple[int, str]] = []
    for page in pages:
        if not page.has_text():
            continue
        for line in page.text.splitlines():
            if line.strip():
                rows.append((page.page, line.strip()))
    return rows


def _article_no(text: str) -> str | None:
    match = ARTICLE_RE.search(text)
    return match.group(0) if match else None


def _secondary_split(article_no: str, text: str) -> list[str]:
    if len(text) <= LONG_ARTICLE:
        return ensure_limit(text, prefix=article_no)
    parts = ITEM_RE.split(text)
    markers = ITEM_RE.findall(text)
    segments: list[str] = []
    head = parts[0].strip()
    if head:
        segments.append(head)
    for marker, part in zip(markers, parts[1:], strict=False):
        segments.append(f"{marker}{part}".strip())
    if len(segments) <= 1:
        return _pack_by_length(article_no, text)
    packed: list[str] = []
    current = ""
    for segment in segments:
        candidate = f"{current}\n{segment}".strip() if current else segment
        if current and len(candidate) > TARGET_MAX:
            packed.append(current)
            current = segment
        else:
            current = candidate
    if current:
        packed.append(current)
    result: list[str] = []
    for piece in packed:
        if not piece.startswith(article_no):
            piece = f"{article_no} {piece}"
        result.extend(ensure_limit(piece, prefix=article_no))
    return result


def _pack_by_length(article_no: str, text: str) -> list[str]:
    chunks: list[str] = []
    remaining = text
    first = True
    while remaining:
        budget = TARGET_MAX if first or remaining.startswith(article_no) else TARGET_MAX
        if not first:
            budget = TARGET_MAX - len(article_no) - 1
        piece = remaining[: max(budget, 1)]
        remaining = remaining[len(piece) :]
        if first:
            chunks.append(piece)
        else:
            chunks.append(f"{article_no} {piece}")
        first = False
    limited: list[str] = []
    for chunk in chunks:
        limited.extend(ensure_limit(chunk, prefix=article_no))
    return limited


class ArticleSplitter:
    def split(self, pages: list[PageText], *, title: str) -> list[Chunk]:
        rows = _iter_lines(pages)
        chunks: list[Chunk] = []
        chapter = ""
        current_no = ""
        current_page = rows[0][0] if rows else 1
        buf: list[str] = []

        def flush() -> None:
            nonlocal buf, current_no, current_page
            if not buf:
                return
            text = "\n".join(buf).strip()
            if not text:
                buf = []
                return
            article_no = current_no or (_article_no(text) or "")
            pieces = _secondary_split(article_no, text) if article_no else ensure_limit(text)
            for piece in pieces:
                if len(piece) > MAX_CHARS:
                    raise ValueError("chunk exceeds 1500 chars")
                chunks.append(
                    Chunk(
                        chunk_index=len(chunks),
                        text=piece,
                        metadata={
                            "title": title,
                            "chapter": chapter,
                            "article_no": article_no,
                            "page": current_page,
                        },
                    )
                )
            buf = []

        found_article = False
        for page, line in rows:
            chapter_match = CHAPTER_RE.match(line)
            if chapter_match and not ARTICLE_RE.search(line):
                chapter = chapter_match.group(0)
                continue
            article_match = ARTICLE_RE.match(line)
            if article_match:
                found_article = True
                flush()
                current_no = article_match.group(0)
                current_page = page
                buf = [line]
                continue
            if not found_article:
                continue
            buf.append(line)
        flush()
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
