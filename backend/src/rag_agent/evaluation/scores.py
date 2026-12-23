"""评测分数。领域层只产出这个结构，LangSmith 字段由 worker 适配。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Score:
    key: str
    score: float | None = None
    comment: str = ""
