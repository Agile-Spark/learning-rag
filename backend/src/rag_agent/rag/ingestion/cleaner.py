"""去页码、目录去重、合并拆断标题。"""

from __future__ import annotations

import re

from rag_agent.models.schemas import PageText

_PAGE_NUMBER = re.compile(r"^\s*(?:-\s*)?\d+\s*(?:/\s*\d+)?\s*(?:-)?\s*$")
_CHAPTER = re.compile(r"^第[零〇一二三四五六七八九十百千0-9]+章")
_ARTICLE = re.compile(r"^第[零〇一二三四五六七八九十百千0-9]+条")
_ARTICLE_ONLY = re.compile(r"^第[零〇一二三四五六七八九十百千0-9]+条$")
_SPACED_CHARS = re.compile(r"^(?:[\u4e00-\u9fff]\s+)+[\u4e00-\u9fff]$")


def _collapse_spaced_heading(line: str) -> str:
    compact = line.strip()
    if _SPACED_CHARS.fullmatch(compact) and len(compact) <= 20:
        return compact.replace(" ", "")
    return compact


def _clean_page_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if _PAGE_NUMBER.fullmatch(line):
            continue
        lines.append(_collapse_spaced_heading(line))
    return lines


def _merge_broken_headings(lines: list[str]) -> list[str]:
    merged: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _ARTICLE_ONLY.fullmatch(line) and index + 1 < len(lines):
            merged.append(line + lines[index + 1])
            index += 2
            continue
        if _CHAPTER.fullmatch(line) and index + 1 < len(lines):
            nxt = lines[index + 1]
            if not _CHAPTER.match(nxt) and not _ARTICLE.match(nxt) and len(nxt) <= 20:
                merged.append(line + nxt)
                index += 2
                continue
        merged.append(line)
        index += 1
    return merged


def _drop_toc(lines: list[str]) -> list[str]:
    try:
        toc_at = next(i for i, line in enumerate(lines) if line.replace(" ", "") == "目录")
    except StopIteration:
        return lines
    body_at = None
    for index in range(toc_at + 1, len(lines)):
        if _ARTICLE.match(lines[index]):
            # 目录后第一条之前，保留紧邻正文的章标题
            body_at = index
            lookback = index - 1
            while lookback > toc_at and (
                _CHAPTER.match(lines[lookback]) or len(lines[lookback]) <= 12
            ):
                if _CHAPTER.match(lines[lookback]):
                    body_at = lookback
                    break
                lookback -= 1
            break
        if lines[index].startswith("一、"):
            body_at = index
            break
    if body_at is None:
        return lines[:toc_at] + lines[toc_at + 1 :]
    return lines[:toc_at] + lines[body_at:]


def _dedupe_consecutive_chapters(lines: list[str]) -> list[str]:
    result: list[str] = []
    for line in lines:
        if result and _CHAPTER.match(line) and result[-1] == line:
            continue
        result.append(line)
    return result


class TextCleaner:
    def clean(self, pages: list[PageText]) -> list[PageText]:
        cleaned_pages: list[PageText] = []
        pending_lines: list[tuple[int, str]] = []
        for page in pages:
            if page.ocr_needed and not page.has_text():
                cleaned_pages.append(page)
                continue
            pending_lines.extend((page.page, line) for line in _clean_page_lines(page.text))

        lines = [line for _, line in pending_lines]
        lines = _merge_broken_headings(lines)
        lines = _drop_toc(lines)
        lines = _dedupe_consecutive_chapters(lines)

        # 清洗后按原页码尽量回填；目录删除后页码取仍保留行的首次出现页。
        remaining = list(lines)
        rebuilt: dict[int, list[str]] = {
            page.page: [] for page in pages if page.has_text() or not page.ocr_needed
        }
        cursor = 0
        for page_no, original in pending_lines:
            if cursor >= len(remaining):
                break
            if original == remaining[cursor] or remaining[cursor].startswith(original):
                rebuilt.setdefault(page_no, []).append(remaining[cursor])
                cursor += 1
        while cursor < len(remaining):
            last_page = next(
                (page.page for page in reversed(pages) if page.has_text() or not page.ocr_needed),
                1,
            )
            rebuilt.setdefault(last_page, []).append(remaining[cursor])
            cursor += 1

        for page in pages:
            if page.ocr_needed and not page.has_text():
                continue
            cleaned_pages.append(
                PageText(
                    page=page.page,
                    text="\n".join(rebuilt.get(page.page, [])),
                    ocr_needed=page.ocr_needed,
                )
            )
        cleaned_pages.sort(key=lambda item: item.page)
        return cleaned_pages
