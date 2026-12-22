"""入库各环节的接口。"""

from __future__ import annotations

from typing import Protocol

from rag_agent.models.schemas import Chunk


class Splitter(Protocol):
    def split(self, pages: list, *, title: str) -> list[Chunk]:
        """把清洗后的页文本切成块。"""
        ...
