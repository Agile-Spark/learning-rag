"""管道各环节接口。"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from rag_ingest.domain import Chunk, ParsedDocument


class EmbedderUnavailableError(Exception):
    """embedder 无法使用（缺依赖、缺权重、加载失败）。属于运行前提问题，不按单份文档失败处理。"""


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        """返回与 texts 等长的向量列表。"""
        ...


class Loader(Protocol):
    def load(self, path: Path) -> ParsedDocument:
        """解析单个 PDF。"""
        ...


class Cleaner(Protocol):
    def clean(self, pages: list) -> list:
        """清洗页文本。"""
        ...


class Splitter(Protocol):
    def split(self, pages: list, *, title: str) -> list[Chunk]:
        """把清洗后的页文本切成块。"""
        ...
