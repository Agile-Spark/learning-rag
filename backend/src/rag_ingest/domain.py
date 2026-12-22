"""领域对象。不用 models 命名，避免与被忽略的 models/ 目录冲突。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class PageText:
    page: int
    text: str
    ocr_needed: bool = False


@dataclass
class ParsedDocument:
    source_path: str
    pages: list[PageText]
    ocr_needed: bool
    tables_markdown: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class Chunk:
    chunk_index: int
    text: str
    metadata: dict[str, Any]


@dataclass
class ManifestEntry:
    kind: str
    name: str
    date: str
    title: str
    path: str
    url: str
    folder: str
