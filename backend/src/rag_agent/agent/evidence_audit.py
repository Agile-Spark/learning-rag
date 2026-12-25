"""检索后的证据审计：相关性、关键条件覆盖、冲突状态与下一步动作。

三条取证路径（Standard / Adaptive / Agentic）在拿到候选片段之后、生成答案之前
都调用 `audit_evidence`，用同一套规则回答四个问题：

1. 相关性：沿用 `score_hits` 的阈值，不重复检索。
2. 可作答证据：命中片段必须给出问题所问的那类结论才算 covered evidence；类型命中是
   硬条件，只认「数字值 / 许可与否 / 适用范围 / 处理结果谓语」，不带数值的量词名词
   和背景描述（「标准由财务部另行制定」「提交备案」）都不算结论。命中的片段还必须与
   问题主题相关：只要本次有同主题命中，support 就只收同主题片段；全部命中都与问题
   没有词面重合时（改写 / 英文提问）才退回按结论类型判断，避免把可用证据全判死。
   文档清单（`:meta`）只在 enumerate / documents 任务里才有结论资格。有命中却没有任何
   可作答证据时一律判不足，不产生确定答案。
3. 关键条件覆盖：对照计划里的 constraints / targets，记录哪些条件已有证据、
   哪些仍缺失（缺失时走部分回答，并把缺口写进生成提示词）。
4. 冲突状态：只有主体、口径（每日 / 每月、上限 / 最高限额）都一致时，才比较数值或
   肯否方向；不同对象（住宿费 / 伙食费）、不同期间（每日 / 每月）的不同数字不算冲突。

根据审计结果给出下一步：预算内继续取证（retry）、部分回答（continue）、
冲突或条件始终缺失时澄清（clarify）或拒答（refuse）。取证预算复用既有的
`MAX_STANDARD_RETRIES` / `MAX_ADAPTIVE_RETRIES` / `MAX_AGENTIC_TOOLS`，不新增配置。
判定全部是规则与词表驱动的，不调用模型，离线测试可复现。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from rag_agent.agent.evidence import score_hits

MAX_CONDITIONS = 8
MAX_CONFLICTS = 3
MAX_CONFLICT_HITS = 12
SNIPPET_CHARS = 48
# 肯否冲突：剥掉肯否词后仍要近似。
POLARITY_SIMILARITY = 0.75

_QUANTITY_ASK = re.compile(
    r"多少|几(?:天|日|小时|分钟|个月|个工作日|次|年|周|成)|多久|多长时间|"
    r"比例|金额|额度|上限|下限|标准|期限|天数|百分比|单价|费用|"
    r"怎么算|如何算|怎样算|怎么计算|如何计算|计算|核算|\d"
)
_SCOPE_ASK = re.compile(r"适用|哪些人|哪些情形|哪些情况|范围|对象|包括哪些")
_PERMISSION_ASK = re.compile(r"能不能|可不可以|可以吗|能否|是否可以|允许|行不行|需不需要|用不用")
_YES_NO_ASK = re.compile(r"吗\s*[？?]?$")
_PROCEDURE_ASK = re.compile(
    r"怎么|如何|怎样|流程|步骤|怎么办|处理|办理|审批|提交|报销|申请|"
    r"算|视为|填写|签字|计发|扣发|发放"
)

# 中文数字也是数量结论（如「提前一周申请」），只用于判断片段有没有数量型结论。
_QUANTITY_VALUE_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:万元|元|%|个工作日|工作日|自然日|个月|小时|分钟|天|日|倍|次|周|年)"
    r"|[一二三四五六七八九十百两]+(?:个)?(?:工作日|自然日|小时|分钟|天|日|个月|周|年|次|元|倍)"
)
_CN_NUMBER_CHARS = "零一二两三四五六七八九十百千万亿"
_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_SECTIONS = {"万": 10000, "亿": 100000000}
_UNIT_RE = re.compile(
    rf"(?P<value>\d+(?:\.\d+)?|[{_CN_NUMBER_CHARS}]+)\s*"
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
# 只留「答完一个问题」的谓语：泛泛的规范性表述（应当 / 必须 / 须 / 提交 / 办理）与
# 背景描述都不算结论。
_PROCEDURE_WORDS = (
    "视为",
    "予以",
    "给予",
    "扣除",
    "扣发",
    "扣分",
    "罚款",
    "处以",
    "记为",
    "旷工",
    "警告",
    "记过",
    "解除",
    "终止",
    "暂停",
    "报销",
    "审批",
    "发放",
    "归还",
    "计算",
    "结算",
    "计发",
    "签字",
    "填写",
    "补发",
    "退还",
    "免于",
    "降级",
    "辞退",
)
# 「按……处理」这类句式是条文结论，单独用正则，避免把「按时到岗」当成结论。
_PROCEDURE_PATTERN = re.compile(
    r"(?:按|依照|按照).{0,12}"
    r"(?:处理|规定|标准|执行|计算|发放|报销|结算|扣除|处罚|计发|签字|填写)"
)
_NEGATION_WORDS = ("不得", "禁止", "不允许", "不可以", "不能", "不予", "严禁")
_AFFIRM_WORDS = ("可以", "允许", "能够")

# 冲突比较前从数字前的定语里剥掉的措辞（从右往左反复剥直到稳定）。
_CLAIM_VERB = re.compile(
    r"(?:为不超过|不超过|不高于|不低于|不得超过|不得低于|调整为|为|是|达到|按|约|"
    r"最多|最少|最高|最低)$"
)
_CLAIM_LIMIT = re.compile(r"(?:上限|下限|标准|额度|限额|比例|金额|单价|数量)$")
_CLAIM_PARTICLE = re.compile(r"的$")
_PERIOD_RE = re.compile(r"每(?:个工作日|工作日|日|天|月|年|周|次|人|小时)|(?:日|月|年|周|人均)均")
# 同一口径的不同写法（每天 / 每日）不能算不同期间。
_PERIOD_ALIASES = {
    "每天": "每日",
    "每个月": "每月",
    "每个工作日": "每工作日",
    "每个人": "每人",
}
_TRAILING_PERIOD = re.compile(rf"(?:{_PERIOD_RE.pattern})$")
_CLAIM_TAIL = (_CLAIM_VERB, _CLAIM_LIMIT, _CLAIM_PARTICLE, _TRAILING_PERIOD)
# 主体前的泛称不影响「是不是同一个对象」。
_GENERIC_SUBJECT = re.compile(r"^(?:全体员工|员工|职工|公司|企业|本制度|本规定|单位)")
# 条号 / 序号同样不属于主体：不同条文写同一对象的不同数字仍然算冲突。
_LEADING_ARTICLE = re.compile(r"^(?:第\d+条|第\d+款|第\d+页|\d+[.、)）]|[（(]\d+[)）])")
SUBJECT_WINDOW = 24
# 同一类限额的不同写法（上限 / 最高限额 / 不超过）算同一口径；上限与下限、标准、
# 超过阈值不是同一口径，不互相比较数值。
_LIMIT_CLASSES = (
    (
        "upper",
        (
            "最高限额",
            "最高限额标准",
            "上限标准",
            "上限",
            "最高",
            "最多",
            "不超过",
            "不得超过",
            "不高于",
            "至多",
            "封顶",
        ),
    ),
    ("lower", ("最低限额", "下限", "最低", "至少", "不低于", "不得低于", "不少于", "最少")),
    ("standard", ("标准", "基准", "额度", "单价")),
    ("exceed", ("超过", "高于", "大于", "超出")),
)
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
# 条件匹配的等价写法：金额单位与「的」不改变条件本身。
_CONDITION_EQUIV = re.compile(r"费用|的")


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


def conclusion_checks(text: str) -> dict[str, bool]:
    """片段给出了哪几类结论（数字 / 许可 / 适用范围 / 流程）。"""
    return {
        # 数量结论必须落到具体数值：只有「标准 / 期限 / 上限」这类名词不算。
        "quantity": _QUANTITY_VALUE_RE.search(text) is not None,
        "permission": _has(text, _PERMISSION_WORDS),
        "scope": _has(text, _SCOPE_WORDS),
        "procedure": _has_procedure(text),
    }


def documents_mode(need: dict[str, Any] | None) -> bool:
    """计划是在列举文档（enumerate / documents）时才让文档清单命中充当结论。"""
    need = need or {}
    return need.get("task") == "enumerate" or need.get("evidence_kind") == "documents"


def bears_conclusion(
    hit: dict[str, Any], kinds: tuple[str, ...] = (), *, allow_meta: bool = False
) -> bool:
    """片段是否给出了问题所问的那一类结论，而不只是同主题的背景描述。"""
    if str(hit.get("chunk_id", "")).endswith(":meta"):
        # 文档清单只回答「有哪些文件」，条文问题不能拿标题当结论。
        return allow_meta
    text = str(hit.get("text") or "")
    if not text.strip():
        return False
    checks = conclusion_checks(text)
    if not kinds:
        # 问句解析不出结论类型（含英文提问）时，只认数字、许可与流程类结论；
        # 单纯的范围描述不足以作答。
        return checks["quantity"] or checks["permission"] or checks["procedure"]
    return any(checks.get(kind, False) for kind in kinds)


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


def _normalize_condition(text: str) -> str:
    return _CONDITION_EQUIV.sub(lambda match: "费" if match.group(0) == "费用" else "", text)


def _condition_terms(condition: str) -> list[str]:
    parts = re.split(r"[\s、,，/]+", condition)
    terms = [_normalize_condition(_normalize(part)) for part in parts if part.strip()]
    return [term for term in terms if term] or [_normalize_condition(_normalize(condition))]


def _covers(hits: list[dict[str, Any]], condition: str) -> bool:
    terms = _condition_terms(condition)
    if not terms or not all(terms):
        return False
    for hit in hits:
        haystack = _normalize_condition(_normalize(f"{hit.get('title', '')}{hit.get('text', '')}"))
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


@dataclass(frozen=True)
class _Claim:
    family: str
    value: float
    raw: str
    subject: str
    period: str
    limit: str


def _strip_claim_tail(text: str) -> str:
    """剥掉数字前的谓词、量词与计费期间，留下「说的是哪个对象」。"""
    for _ in range(8):
        for pattern in _CLAIM_TAIL:
            match = pattern.search(text)
            if match and match.start() < len(text) and match.end() == len(text):
                text = text[: match.start()]
                break
        else:
            break
    for _ in range(3):
        cleaned = _GENERIC_SUBJECT.sub("", _LEADING_ARTICLE.sub("", text))
        if cleaned == text:
            break
        text = cleaned
    return text


def _period_of(text: str) -> str:
    matches = list(_PERIOD_RE.finditer(text))
    if not matches:
        return ""
    period = matches[-1].group(0)
    return _PERIOD_ALIASES.get(period, period)


def _polarity_subject(text: str) -> str:
    """肯否词之前的定语：用来判断两句话说的是不是同一个对象。"""
    positions = [text.find(word) for word in (*_NEGATION_WORDS, *_AFFIRM_WORDS) if word in text]
    cut = min(positions) if positions else len(text)
    return _normalize_condition(_strip_claim_tail(_normalize(text[:cut])))


def _chinese_number(token: str) -> float | None:
    """把「五百 / 三千 / 一百五十」这类中文数字换算成数值。"""
    total = 0
    section = 0
    number = 0
    for char in token:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            section += (number or 1) * unit
            number = 0
        elif char in _CN_SECTIONS:
            section += number
            total += (section or 1) * _CN_SECTIONS[char]
            section = 0
            number = 0
        else:
            return None
    return float(total + section + number)


def _parse_value(token: str) -> float | None:
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        return float(token)
    return _chinese_number(token)


def _limit_class(window: str) -> str:
    for name, markers in _LIMIT_CLASSES:
        if any(marker in window for marker in markers):
            return name
    return ""


def _claims(sentence: str) -> list[_Claim]:
    claims: list[_Claim] = []
    for match in _UNIT_RE.finditer(sentence):
        unit = match.group("unit")
        family, factor = _UNIT_FAMILY[unit]
        before = sentence[: match.start()]
        window = _normalize(before)[-SUBJECT_WINDOW:]
        value = _parse_value(match.group("value"))
        if value is None:
            continue
        claims.append(
            _Claim(
                family=family,
                value=value * factor,
                raw=_normalize(match.group(0)),
                subject=_normalize_condition(_strip_claim_tail(window)),
                period=_period_of(before),
                limit=_limit_class(window),
            )
        )
    return claims


def _numeric_conflict(left: str, right: str) -> str | None:
    for claim in _claims(left):
        for other in _claims(right):
            if claim.family != other.family:
                continue
            if abs(claim.value - other.value) < 1e-6:
                continue
            # 只有主体与口径（期间、限额类别）都一致时，数值不同才算冲突。
            if claim.period != other.period or claim.limit != other.limit:
                continue
            if claim.subject != other.subject:
                continue
            return f"{claim.raw} 与 {other.raw} 不一致"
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
    # 计费期间或主体不同，肯否方向不同不算冲突（例如每日可以报销 / 每月不得报销）。
    if _period_of(left) != _period_of(right):
        return None
    left_text = _normalize_condition(_normalize(_strip_polarity(left))).rstrip("。")
    right_text = _normalize_condition(_normalize(_strip_polarity(right))).rstrip("。")
    if left_text != right_text:
        if _similarity(left_text, right_text) < POLARITY_SIMILARITY:
            return None
        if _polarity_subject(left) != _polarity_subject(right):
            return None
    return "肯否方向不一致"


def _snippet(text: str) -> str:
    clean = " ".join(str(text).split())
    return clean if len(clean) <= SNIPPET_CHARS else f"{clean[:SNIPPET_CHARS]}…"


def _conflict_scan(left: dict[str, Any], right: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for first in _sentences(str(left.get("text") or "")):
        for second in _sentences(str(right.get("text") or "")):
            summary = _numeric_conflict(first, second)
            kind = "number" if summary else ""
            if not summary:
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
    candidates = [hit for hit in hits if not str(hit.get("chunk_id", "")).endswith(":meta")]
    for index, left in enumerate(candidates[:MAX_CONFLICT_HITS]):
        for right in candidates[index + 1 : MAX_CONFLICT_HITS]:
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
    documents: bool = False,
) -> dict[str, Any]:
    """审计一次取证的证据，给出判定与下一步动作。"""
    conditions = list(conditions or [])
    relevance, sufficient = score_hits(hits, query=query or question, threshold=threshold)
    kinds = answer_kinds(question)
    # 主题关联：只要本次命中里有同主题片段，就只收同主题片段作证据；全部命中都与
    # 问题没有词面重合时（改写 / 英文提问）才退回按结论类型判断，避免整段误拒。
    topic_source = question if not query or query == question else f"{question} {query}"
    topical = any(shares_topic(topic_source, hit) for hit in hits)

    def answerable(hit: dict[str, Any]) -> bool:
        if not bears_conclusion(hit, kinds, allow_meta=documents):
            return False
        if str(hit.get("chunk_id", "")).endswith(":meta"):
            return documents  # 只有列举文档的任务才把标题清单当结论
        return True if not topical else shares_topic(topic_source, hit)

    support = [hit for hit in hits if answerable(hit)]
    conflicts = find_conflicts(hits)
    covered, missing = condition_coverage(hits, conditions)
    budget_left = allow_retry and attempts < max_attempts

    if not hits or not sufficient:
        verdict = "no_evidence"
    elif not support:
        # 有命中却找不到任何可作答证据：同主题的判「只有同主题片段」，否则判证据不足。
        verdict = "topical_only" if topical else "insufficient"
    elif conflicts:
        verdict = "conflicting"
    elif missing:
        verdict = "partial"
    else:
        verdict = "sufficient"

    # 证据缺失（含条件未覆盖）时优先在既有预算内继续取证，预算用尽再降级。
    no_answer = ("no_evidence", "topical_only", "insufficient")
    needs_retry = verdict in ("conflicting", *no_answer) or bool(missing)
    if needs_retry and budget_left:
        next_action = "retry"
    elif verdict == "conflicting":
        next_action = "clarify"
    elif verdict in no_answer:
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
