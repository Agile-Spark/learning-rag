"""事实附近的比较方向与周期标记识别。"""

from __future__ import annotations

import re

_PERIOD_RE = re.compile(
    r"每(?:个)?(工作日|自然日|日|天|周|星期|礼拜|月|年)"
    r"|(?:日|周|月|年)(?=上限|限额|标准|额度)"
)
_UPPER_MARKERS = (
    "不得高于",
    "不高于",
    "不超过",
    "不得超过",
    "不得超出",
    "不能超过",
    "上限",
    "最多",
    "至多",
    "最高",
    "低于",
    "小于",
    "以下",
)
_LOWER_MARKERS = (
    "不得低于",
    "不低于",
    "不得少于",
    "不少于",
    "下限",
    "最少",
    "至少",
    "最低",
    "高于",
    "大于",
    "以上",
)


def direction_near(text: str, start: int, end: int) -> str:
    best_label = ""
    best_dist = 10**9
    occupied = [False] * len(text)
    ordered = [(marker, "upper") for marker in _UPPER_MARKERS] + [
        (marker, "lower") for marker in _LOWER_MARKERS
    ]
    ordered.sort(key=lambda item: len(item[0]), reverse=True)
    for marker, label in ordered:
        pos = 0
        while True:
            idx = text.find(marker, pos)
            if idx < 0:
                break
            marker_end = idx + len(marker)
            if marker in {"最高", "最低"} and text[marker_end:].startswith("工资"):
                pos = idx + 1
                continue
            if not any(occupied[idx:marker_end]):
                for i in range(idx, marker_end):
                    occupied[i] = True
                if marker_end <= start:
                    dist = start - marker_end
                elif idx >= end:
                    dist = idx - end
                else:
                    dist = 0
                if dist < best_dist:
                    best_dist = dist
                    best_label = label
            pos = idx + 1
    return best_label


def direction_in(text: str) -> str:
    return direction_near(text, 0, len(text)) if text else ""


def _normalize_period(unit: str) -> str:
    if unit in {"天", "自然日"}:
        return "日"
    if unit in {"星期", "礼拜"}:
        return "周"
    return unit


def period_near(text: str, start: int, end: int) -> str:
    best_label = ""
    best_dist = 10**9
    for match in _PERIOD_RE.finditer(text):
        unit = match.group(1) or match.group(0)
        match_start, match_end = match.span()
        if match_end <= start:
            dist = start - match_end
        elif match_start >= end:
            dist = match_start - end
        else:
            dist = 0
        if dist < best_dist:
            best_dist = dist
            best_label = _normalize_period(unit)
    return best_label
