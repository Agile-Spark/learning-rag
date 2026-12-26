"""领域对象：入库用的页与块，以及模型网关的请求、响应结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class PageText:
    page: int
    text: str
    ocr_needed: bool = False

    def has_text(self) -> bool:
        """扫描页补录成功后也算有正文，清洗和切分应继续处理。"""
        return bool(self.text.strip())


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


# ---- 模型网关 ----


@dataclass(frozen=True)
class ChatMessage:
    role: str  # system | user | assistant
    content: str


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class ChatResult:
    text: str
    model: str
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None
    estimated: bool = False  # True 表示用量来自本地分词，不是供应商返回
    usage_status: str = "unknown"
    call_id: str | None = None


@dataclass(frozen=True)
class RerankHit:
    index: int  # 在传入 documents 里的下标
    score: float
