"""从模型返回文本中提取并解析 JSON。"""

from __future__ import annotations

import json
import re
from typing import Any

_MISSING = object()

_FENCE_RE = re.compile(
    r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*$",
    re.DOTALL,
)
_LEADING_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?", re.IGNORECASE)
_TRAILING_FENCE_RE = re.compile(r"\n?\s*```\s*$")


def strip_code_fence(text: str) -> str:
    """剥离 Markdown 代码块包裹（含 ```json）。

    参数:
        text: 模型返回的原始字符串

    返回:
        去除围栏后的文本；空输入返回空字符串
    """
    if not text:
        return ""

    raw = text.strip()
    matched = _FENCE_RE.match(raw)
    if matched:
        return matched.group(1).strip()

    # 容忍只有开头 fence、或结尾 fence 不完整的情况
    if raw.startswith("```"):
        raw = _LEADING_FENCE_RE.sub("", raw, count=1)
        raw = _TRAILING_FENCE_RE.sub("", raw)
    return raw.strip()


def _extract_json_snippet(text: str) -> str:
    """从混杂文本中截取最外层 JSON 对象或数组片段。"""
    start_obj = text.find("{")
    start_arr = text.find("[")
    candidates = [i for i in (start_obj, start_arr) if i >= 0]
    if not candidates:
        return text

    start = min(candidates)
    opener = text[start]
    closer = "}" if opener == "{" else "]"

    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return text[start:]


def parse_json_response(
    text: str | None,
    *,
    default: Any = _MISSING,
    use_repair: bool = True,
) -> Any:
    """解析模型返回内容中的 JSON（兼容 Markdown 代码块与前后杂质）。

    参数:
        text: 模型原始回复
        default: 解析失败时返回的默认值；未传入则抛出 ValueError（可显式传 None）
        use_repair: 是否在标准 json 失败后尝试 json_repair（项目已依赖）

    返回:
        解析后的 Python 对象（通常为 dict / list）；失败且提供 default 时返回 default

    抛出:
        ValueError: 无法解析且未提供 default
    """
    if text is None or not str(text).strip():
        if default is not _MISSING:
            return default
        raise ValueError("模型返回为空，无法解析 JSON")

    cleaned = strip_code_fence(str(text))
    candidates = [cleaned]
    snippet = _extract_json_snippet(cleaned)
    if snippet != cleaned:
        candidates.append(snippet)

    last_error: Exception | None = None
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_error = exc

    if use_repair:
        try:
            from json_repair import repair_json

            repaired = repair_json(candidates[-1], return_objects=True)
            if repaired is not None and repaired != "":
                return repaired
        except Exception as exc:  # noqa: BLE001 — 修复失败则落到 default/raise
            last_error = exc

    if default is not _MISSING:
        return default

    preview = cleaned[:200].replace("\n", " ")
    raise ValueError(
        f"无法从模型返回中解析 JSON；预览: {preview!r}"
        + (f"；原因: {last_error}" if last_error else "")
    )
