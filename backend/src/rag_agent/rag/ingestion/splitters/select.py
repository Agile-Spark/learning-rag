"""按 RAG_SPLITTER_PROFILE 选择切分器。auto 按文档内容在三者中择一。"""

from __future__ import annotations

import re

from rag_agent.config import SPLITTER_PROFILES, ConfigError
from rag_agent.models.schemas import PageText
from rag_agent.rag.ingestion.protocols import Splitter
from rag_agent.rag.ingestion.splitters.articles import ArticleSplitter
from rag_agent.rag.ingestion.splitters.generic import GenericSplitter
from rag_agent.rag.ingestion.splitters.sections import SectionSplitter

_ARTICLE_LINE = re.compile(r"^第[零〇一二三四五六七八九十百千0-9]+条")
_SECTION_LINE = re.compile(r"^[一二三四五六七八九十百]+、")
_MIN_HEADINGS = 3


def _count_lines(pages: list[PageText], pattern: re.Pattern[str]) -> int:
    total = 0
    for page in pages:
        if not page.has_text():
            continue
        total += sum(1 for line in page.text.splitlines() if pattern.match(line.strip()))
    return total


def resolve_profile(profile: str, pages: list[PageText]) -> str:
    """把 auto 解析成具体策略；显式策略原样返回。"""
    if profile not in SPLITTER_PROFILES:
        raise ConfigError(f"未知切分策略：{profile}")
    if profile != "auto":
        return profile
    if _count_lines(pages, _ARTICLE_LINE) >= _MIN_HEADINGS:
        return "articles"
    if _count_lines(pages, _SECTION_LINE) >= _MIN_HEADINGS:
        return "sections"
    return "generic"


def build_splitter(resolved_profile: str) -> Splitter:
    if resolved_profile == "articles":
        return ArticleSplitter()
    if resolved_profile == "sections":
        return SectionSplitter()
    if resolved_profile == "generic":
        return GenericSplitter()
    raise ConfigError(f"未知切分策略：{resolved_profile}")
