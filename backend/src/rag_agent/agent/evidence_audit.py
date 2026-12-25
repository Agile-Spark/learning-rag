"""检索后的证据审计：相关性、关键条件覆盖、冲突状态与下一步动作。

三条取证路径（Standard / Adaptive / Agentic）在拿到候选片段之后、生成答案之前
都调用 `audit_evidence`，用同一套规则回答四个问题：

1. 相关性：沿用 `score_hits` 的阈值，不重复检索。
2. 结论形态：命中片段只和问题同主题、却不含任何结论（数字、规范表述、适用范围）
   时，不把它当作可作答证据——仅有同主题片段不产生确定答案。
3. 关键条件覆盖：对照计划里的 constraints / targets，记录哪些条件已有证据、
   哪些仍缺失（缺失时走部分回答，并把缺口写进生成提示词）。
4. 冲突状态：同一事实在不同片段里数值或肯否方向不一致时记为冲突。

根据审计结果给出下一步：预算内继续取证（retry）、部分回答（continue）、
冲突或条件始终缺失时澄清（clarify）或拒答（refuse）。取证预算复用既有的
`MAX_STANDARD_RETRIES` / `MAX_ADAPTIVE_RETRIES` / `MAX_AGENTIC_TOOLS`，不新增配置。
判定全部是规则与词表驱动的，不调用模型，离线测试可复现；冲突只在近重复的
句子之间比较数值与肯否方向，避免把不同对象的不同数字误判为冲突。

只和问题完全无关的片段仍交给既有的相关性阈值与答案校验处理：本模块只在
「同主题」这个前提下收紧判定，不对无关片段做额外拦截。
"""

from __future__ import annotations

import re
from typing import Any

from rag_agent.agent.evidence import score_hits

MAX_CONDITIONS = 8
MAX_CONFLICTS = 3
SNIPPET_CHARS = 48
# 数值冲突看整句相似度，肯否冲突先剥掉肯否词再看剩余文本。
FACT_SIMILARITY = 0.45
POLARITY_SIMILARITY = 0.35
POLARITY_AFTER_STRIP = 0.6

_QUANTITY_ASK = re.compile(
    r"多少|几(?:天|日|小时|分钟|个月|个工作日|次|年|周|成)|多久|多长时间|"
    r"比例|金额|额度|上限|下限|标准|期限|天数|百分比|单价|费用"
)
_SCOPE_ASK = re.compile(r"适用|哪些人|哪些情形|哪些情况|范围|对象|包括哪些")
_PERMISSION_ASK = re.compile(r"能不能|可不可以|可以吗|能否|是否可以|允许|行不行|需不需要|用不用")
_YES_NO_ASK = re.compile(r"(?:吗|么|呢)\s*[？?]?$")
_PROCEDURE_ASK = re.compile(r"怎么|如何|怎样|流程|步骤|怎么办|处理|办理|审批|提交|报销|申请")

_NUMBER_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:万元|元|%|个工作日|工作日|自然日|个月|小时|分钟|天|日|倍|次|周|年)"
)
_UNIT_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>万元|元|%|个工作日|工作日|自然日|个月|小时|分钟|天|日|倍|次|周|年)"
)
_UNIT_FAMILY = {
    "万元": ("amount", 10000.0),
    "元": ("amount", 1.0),
    "%": ("ratio", 1.0),
    "个工作日": ("workday", 1.0),
    "工作日": ("workday", 1.0),
    "自然日": ("calendarday", 1.0),
    "个月": ("month", 1.0),
    "小时": ("hour", 1.0),
    "分钟": ("minute", 1.0),
    "天": ("day", 1.0),
    "日": ("day", 1.0),
    "倍": ("multiple", 1.0),
    "次": ("times", 1.0),
    "周": ("week", 1.0),
    "年": ("year", 1.0),
}

_QUANTITY_WORDS = (
    "上限",
    "下限",
    "标准",
    "不超过",
    "不低于",
    "至少",
    "最多",
    "比例",
    "额度",
    "期限",
)
_PERMISSION_WORDS = (
    "可以",
    "允许",
    "能够",
    "不得",
    "禁止",
    "不能",
    "不予",
    "无需",
    "无须",
    "须经",
)
_SCOPE_WORDS = ("适用", "包括", "范围", "对象")
_PROCEDURE_WORDS = (
    "应当",
    "应该",
    "必须",
    "须",
    "流程",
    "步骤",
    "提交",
    "受理",
    "办理",
    "审批",
    "报销",
    "处理",
    "申请",
    "执行",
    "扣除",
    "罚款",
    "计算",
    "发放",
    "归还",
    "暂停",
    "解除",
    "终止",
)
# 「按……处理」这类句式是条文结论，单独用正则，避免把「按时」当成结论。
_PROCEDURE_PATTERN = re.compile(r"按.{0,12}(?:处理|规定|标准|执行|计算|发放|报销)")
_NEGATION_WORDS = ("不得", "禁止", "不允许", "不可以", "不能", "不予", "严禁")
_AFFIRM_WORDS = ("可以", "允许", "能够")

# 只出现在问题里、本身不携带主题的二字组合，不能当作「同主题」证据。
_GENERIC_GRAMS = frozenset(
    {
        "员工",
        "职工",
        "公司",
        "企业",
        "制度",
        "规定",
        "请问",
        "什么",
        "怎么",
        "如何",
        "怎样",
        "多少",
        "是否",
        "可以",
        "我们",
        "这个",
        "一下",
        "问题",
        "需要",
        "处理",
        "哪些",
        "时候",
        "如果",
        "以及",
        "相关",
        "具体",
        "标准",
    }
)
_SENTENCE_SPLIT = re.compile(r"[。！？；;\n，,]")


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(word in text for word in words)


def _has_procedure(text: str) -> bool:
    return _has(text, _PROCEDURE_WORDS) or bool(_PROCEDURE_PATTERN.search(text))


def answer_kinds(question: str) -> tuple[str, ...]:
    """问题要的是哪一种结论：数字、许可、适用范围还是流程。"""
    kinds: list[str] = []
    if _QUANTITY_ASK.search(question):
        kinds.append("quantity")
    if _SCOPE_ASK.search(question):
        kinds.append("scope")
    if _PERMISSION_ASK.search(question) or _YES_NO_ASK.search(question):
        kinds.append("permission")
    if _PROCEDURE_ASK.search(question):
        kinds.append("procedure")
    return tuple(kinds)


def bears_conclusion(hit: dict[str, Any], kinds: tuple[str, ...] = ()) -> bool:
    """片段是否给出了问题所问的那种结论，而不只是同主题的背景描述。"""
    if str(hit.get("chunk_id", "")).endswith(":meta"):
        return True  # 文档清单本身就是「有哪些文件」的结论
    text = str(hit.get("text") or "")
    if not text.strip():
        return False
    if kinds:
        if "quantity" in kinds and (_NUMBER_RE.search(text) or _has(text, _QUANTITY_WORDS)):
            return True
        if "permission" in kinds and _has(text, _PERMISSION_WORDS):
            return True
        if "scope" in kinds and _has(text, _SCOPE_WORDS):
            return True
        if "procedure" in kinds and _has_procedure(text):
            return True
    return (
        _NUMBER_RE.search(text) is not None
        or _has(text, _QUANTITY_WORDS)
        or _has(text, _PERMISSION_WORDS)
        or _has(text, _SCOPE_WORDS)
        or _has_procedure(text)
    )


def topic_terms(question: str) -> list[str]:
    """问题里能代表主题的二字组合；全是通用词时退回原组合，避免凭空放宽。"""
    grams = [question[i : i + 2] for i in range(max(len(question) - 1, 0))]
    specific = [gram for gram in grams if gram.strip() and gram not in _GENERIC_GRAMS]
    return specific or [gram for gram in grams if gram.strip()]


def shares_topic(question: str, hit: dict[str, Any]) -> bool:
    text = f"{hit.get('title', '')}{hit.get('text', '')}"
    return any(term in text for term in topic_terms(question))


def key_conditions(need: dict[str, Any] | None) -> list[str]:
    """从计划里取关键条件：constraints 与点名的文档标题。"""
    need = need or {}
    conditions: list[str] = []
    for item in [*(need.get("constraints") or []), *(need.get("targets") or [])]:
        label = str(item).strip()
        if label and label not in conditions:
            conditions.append(label)
    return conditions[:MAX_CONDITIONS]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _condition_terms(condition: str) -> list[str]:
    parts = re.split(r"[\s、,，/]+", condition)
    return [_normalize(part) for part in parts if part.strip()] or [_normalize(condition)]


def _covers(hits: list[dict[str, Any]], condition: str) -> bool:
    terms = _condition_terms(condition)
    if not terms or not all(terms):
        return False
    for hit in hits:
        haystack = _normalize(f"{hit.get('title', '')}{hit.get('text', '')}")
        if all(term in haystack for term in terms):
            return True
    return False


def condition_coverage(
    hits: list[dict[str, Any]], conditions: list[str]
) -> tuple[list[str], list[str]]:
    covered: list[str] = []
    missing: list[str] = []
    for condition in conditions:
        (covered if _covers(hits, condition) else missing).append(condition)
    return covered, missing


def _grams(text: str) -> set[str]:
    clean = _normalize(text)
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _similarity(left: str, right: str) -> float:
    a, b = _grams(left), _grams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _sentences(text: str) -> list[str]:
    return [part for part in _SENTENCE_SPLIT.split(text) if len(_normalize(part)) >= 4]


def _unit_values(text: str) -> list[tuple[str, float, str]]:
    values: list[tuple[str, float, str]] = []
    for match in _UNIT_RE.finditer(text):
        unit = match.group("unit")
        family, factor = _UNIT_FAMILY[unit]
        values.append((family, float(match.group("value")) * factor, match.group(0)))
    return values


def _numeric_conflict(left: str, right: str) -> str | None:
    for family, value, raw in _unit_values(left):
        for other_family, other_value, other_raw in _unit_values(right):
            if family == other_family and abs(value - other_value) > 1e-6:
                return f"{_normalize(raw)} 与 {_normalize(other_raw)} 不一致"
    return None


def _polarity(text: str) -> str:
    if _has(text, _NEGATION_WORDS):
        return "negation"
    if _has(text, _AFFIRM_WORDS):
        return "affirm"
    return ""


def _strip_polarity(text: str) -> str:
    for word in (*_NEGATION_WORDS, *_AFFIRM_WORDS):
        text = text.replace(word, "")
    return text


def _polarity_conflict(left: str, right: str) -> str | None:
    left_polarity, right_polarity = _polarity(left), _polarity(right)
    if left_polarity == right_polarity or not left_polarity or not right_polarity:
        return None
    if _similarity(_strip_polarity(left), _strip_polarity(right)) < POLARITY_AFTER_STRIP:
        return None
    return "肯否方向不一致"


def _snippet(text: str) -> str:
    clean = " ".join(_normalize(text).split())
    return clean if len(clean) <= SNIPPET_CHARS else f"{clean[:SNIPPET_CHARS]}…"


def _conflict_scan(left: dict[str, Any], right: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for first in _sentences(str(left.get("text") or "")):
        for second in _sentences(str(right.get("text") or "")):
            similarity = _similarity(first, second)
            summary = ""
            kind = ""
            if similarity >= FACT_SIMILARITY:
                summary = _numeric_conflict(first, second) or ""
                kind = "number" if summary else ""
            if not summary and similarity >= POLARITY_SIMILARITY:
                summary = _polarity_conflict(first, second) or ""
                kind = "polarity" if summary else ""
            if not summary:
                continue
            titles = f"《{left.get('title', '')}》/《{right.get('title', '')}》"
            found.append(
                {
                    "kind": kind,
                    "summary": f"{summary}（{titles}）",
                    "titles": [str(left.get("title", "")), str(right.get("title", ""))],
                    "chunk_ids": [str(left.get("chunk_id", "")), str(right.get("chunk_id", ""))],
                    "snippets": [_snippet(first), _snippet(second)],
                }
            )
            return found
    return found


def find_conflicts(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """跨片段找同一事实的数值或肯否冲突；同文反复命中不算冲突。"""
    conflicts: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for index, left in enumerate(hits):
        if str(left.get("chunk_id", "")).endswith(":meta"):
            continue
        for right in hits[index + 1 :]:
            if str(right.get("chunk_id", "")).endswith(":meta"):
                continue
            for conflict in _conflict_scan(left, right):
                key = (conflict["kind"], conflict["chunk_ids"][0], conflict["chunk_ids"][1])
                if key in seen:
                    continue
                seen.add(key)
                conflicts.append(conflict)
                if len(conflicts) >= MAX_CONFLICTS:
                    return conflicts
    return conflicts


def _evidence_ref(hit: dict[str, Any]) -> dict[str, str]:
    metadata = hit.get("metadata") or {}
    return {
        "chunk_id": str(hit.get("chunk_id", "")),
        "title": str(hit.get("title", "")),
        "article_no": str(metadata.get("article_no", "")),
    }


def gap_labels(audit: dict[str, Any]) -> list[str]:
    """缺口标签：缺失的条件 + 冲突，写进生成提示词与响应。"""
    labels = [str(item) for item in audit.get("missing") or []]
    for conflict in audit.get("conflicts") or []:
        titles = "、".join(dict.fromkeys(conflict.get("titles") or []))
        labels.append(f"证据冲突（{titles}）")
    return labels


def clarify_reply(audit: dict[str, Any]) -> str:
    """冲突或条件缺失且预算用尽时的澄清话术：明确指出缺口，不给确定结论。"""
    conflicts = audit.get("conflicts") or []
    missing = [str(item) for item in audit.get("missing") or []]
    if conflicts:
        lines = ["检索到的资料之间存在冲突，无法给出唯一确定的结论："]
        for conflict in conflicts[:MAX_CONFLICTS]:
            snippets = conflict.get("snippets") or []
            titles = conflict.get("titles") or ["", ""]
            if len(snippets) == 2:
                lines.append(f"- 《{titles[0]}》{snippets[0]}；《{titles[1]}》{snippets[1]}。")
            else:
                lines.append(f"- {conflict.get('summary', '')}。")
        if missing:
            lines.append(f"另外，资料中没有覆盖：{'、'.join(missing)}。")
        lines.append("请确认应以哪份文件为准，或补充具体场景后再问？")
    else:
        lines = ["现有资料不足以给出确定结论："]
        if missing:
            lines.append(f"- 资料中没有覆盖：{'、'.join(missing)}。")
        else:
            lines.append("- 问题里的关键条件还没有找到对应证据。")
        lines.append("请补充更具体的制度名称或适用场景后再问？")
    return "\n".join(lines)


def audit_evidence(
    question: str,
    hits: list[dict[str, Any]],
    *,
    threshold: float,
    query: str | None = None,
    conditions: list[str] | None = None,
    attempts: int = 1,
    max_attempts: int = 1,
    allow_retry: bool = True,
    underspecified: bool = False,
) -> dict[str, Any]:
    """审计一次取证的证据，给出判定与下一步动作。"""
    conditions = list(conditions or [])
    relevance, sufficient = score_hits(hits, query=query or question, threshold=threshold)
    kinds = answer_kinds(question)
    support = [hit for hit in hits if bears_conclusion(hit, kinds) and shares_topic(question, hit)]
    conflicts = find_conflicts(hits)
    covered, missing = condition_coverage(hits, conditions)
    topical_only = bool(hits) and not support and any(shares_topic(question, hit) for hit in hits)
    budget_left = allow_retry and attempts < max_attempts

    if not hits or not sufficient:
        verdict = "no_evidence"
    elif conflicts:
        verdict = "conflicting"
    elif topical_only:
        verdict = "topical_only"
    elif missing:
        verdict = "partial"
    else:
        verdict = "sufficient"

    # 证据缺失（含条件未覆盖）时优先在既有预算内继续取证，预算用尽再降级。
    needs_retry = verdict in ("no_evidence", "topical_only", "conflicting") or bool(missing)
    if needs_retry and budget_left:
        next_action = "retry"
    elif verdict == "conflicting":
        next_action = "clarify"
    elif verdict in ("no_evidence", "topical_only"):
        next_action = "clarify" if underspecified else "refuse"
    else:
        next_action = "continue"

    return {
        "verdict": verdict,
        "next_action": next_action,
        "relevance": relevance,
        "sufficient": sufficient,
        "kinds": list(kinds),
        "covered": covered,
        "missing": missing,
        "covered_evidence": [_evidence_ref(hit) for hit in support],
        "conflicts": conflicts,
        "gaps": gap_labels({"missing": missing, "conflicts": conflicts}),
        "attempts": attempts,
        "max_attempts": max_attempts,
        "budget_left": budget_left,
    }
