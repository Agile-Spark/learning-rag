"""兜底切分：既无「第X条」也无层级标题的 PDF，按行累积到目标长度成块。

不做重叠。单行超过上限时由 ensure_limit 按定长硬切。
"""

from __future__ import annotations

from rag_agent.models.schemas import Chunk, PageText
from rag_agent.rag.ingestion.splitters.common import MAX_CHARS, ensure_limit

TARGET_CHARS = 600


class GenericSplitter:
    def split(self, pages: list[PageText], *, title: str) -> list[Chunk]:
        rows: list[tuple[int, str]] = []
        for page in pages:
            if not page.has_text():
                continue
            for line in page.text.splitlines():
                if line.strip():
                    rows.append((page.page, line.strip()))

        chunks: list[Chunk] = []
        buf: list[str] = []
        buf_len = 0
        buf_page = rows[0][0] if rows else 1

        def flush() -> None:
            nonlocal buf, buf_len
            text = "\n".join(buf).strip()
            buf = []
            buf_len = 0
            if not text:
                return
            for piece in ensure_limit(text):
                if len(piece) > MAX_CHARS:
                    raise ValueError("chunk exceeds 1500 chars")
                chunks.append(
                    Chunk(
                        chunk_index=len(chunks),
                        text=piece,
                        metadata={
                            "title": title,
                            "chapter": "",
                            "article_no": "",
                            "page": buf_page,
                        },
                    )
                )

        for page, line in rows:
            if buf and buf_len + len(line) + 1 > TARGET_CHARS:
                flush()
            if not buf:
                buf_page = page
            buf.append(line)
            buf_len += len(line) + 1
        flush()
        return chunks
