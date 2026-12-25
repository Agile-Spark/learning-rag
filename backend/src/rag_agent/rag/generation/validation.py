"""答案校验：规则检查，不再额外调用模型。

failing（issues）会触发重新生成。关键数量、单位、比较方向、否定、必要条件
与适用范围均按所引原文核对；warnings 只记录到轨迹里，不影响放行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from rag_agent.rag.generation.fact_numbers import parse_number_token, parse_year_token
from rag_agent.rag.generation.fact_spans import direction_in, direction_near, period_near
from rag_agent.rag.generation.prompts import is_pure_refusal

_CITATION = re.compile(r"\[(\d{1,3})\]")
_LIST_NUMBER = re.compile(r"(?m)^\s*\d+[.、)）]\s*")
_ARTICLE_NO = re.compile(r"第\d+条")
_PAGE_NO = re.compile(r"第\d+页")
_CLAUSE = re.compile(r"[^。！？\n]+")
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？\n])")
_SEGMENT_SPLIT = re.compile(r"[；;]")
_CLAIM_SPLIT = re.compile(r"[，、]|且")
_SOURCE_SENTENCE_SPLIT = re.compile(r"[。！？\n；;]")
_SOURCE_PART_SPLIT = re.compile(r"[，、]|(?<!\d),(?!\d)|且")
_FULLWIDTH = str.maketrans("０１２３４５６７８９％．，", "0123456789%.,")
_NUMBER = r"\d+(?:\.\d+)?"
_CN_RATIO_NUM = (
    r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万]+)(?:点[零〇一二三四五六七八九\d]+)?"
)
_CN_AMOUNT_NUM = r"[零〇一二两三四五六七八九十百千][零〇一二两三四五六七八九十百千万点]*?"
_CN_DURATION_NUMERAL = r"[零〇一二两三四五六七八九十百千点]+"
_RANGE_SEP = r"(?:至|到|~|～|—|-|－)"
_RANGE_ENDPOINT = (
    r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万]+(?:点[零〇一二三四五六七八九\d]+)?)"
)
_CN_NUMERAL_GUARDS = frozenset("第某这那统")
_YEAR_TOKEN = r"(?:\d{4}|[零〇一二三四五六七八九]{4})"
_MONTH_TOKEN = r"(?:1[0-2]|0?[1-9]|[一二三四五六七八九十]{1,2})"
_DAY_TOKEN = r"(?:3[01]|[12]\d|0?[1-9]|[一二三四五六七八九十]{1,3})"

_AMOUNT_RE = re.compile(rf"({_NUMBER})(万元|元)")
_CN_AMOUNT_RE = re.compile(rf"({_CN_AMOUNT_NUM})(万元|元)")
_AMOUNT_RANGE_RE = re.compile(rf"({_RANGE_ENDPOINT}){_RANGE_SEP}({_RANGE_ENDPOINT})(万元|元)")
_RATIO_RE = re.compile(rf"({_NUMBER})%|百分之({_CN_RATIO_NUM})")
_PERCENT_HUNDRED_RE = re.compile(r"百分百")
_DAY_TYPE_RE = re.compile(rf"({_NUMBER})个?(工作日|自然日)")
_CN_DAY_TYPE_RE = re.compile(rf"({_CN_DURATION_NUMERAL})个?(工作日|自然日)")
_DURATION_RE = re.compile(rf"({_NUMBER})(个月|分钟|小时|日|天|月|周)")
_CN_DURATION_RE = re.compile(rf"({_CN_DURATION_NUMERAL})(个月|分钟|小时|日|天|月|周)")
_DATE_YMD_RE = re.compile(rf"({_YEAR_TOKEN})年({_MONTH_TOKEN})月({_DAY_TOKEN})日")
_DATE_MD_RE = re.compile(rf"({_MONTH_TOKEN})月({_DAY_TOKEN})日")
_DATE_YM_RE = re.compile(rf"({_YEAR_TOKEN})年({_MONTH_TOKEN})月")
_DATE_Y_RE = re.compile(rf"({_YEAR_TOKEN})年")
_BARE_NUMBER_RE = re.compile(_NUMBER)
_UNAPPROVED_RE = re.compile(
    r"(?:未经|没经|没有经过|未经过|没有得到|未得到|没有获|未获)"
    r".{0,8}(?:批准|审批)"
    r"|(?:没有|未|没)(?:批准|审批)"
)
_APPROVER = (
    r"(?:领导|部门|公司|主管|经理|上级|人事|财务|相关|有关|直接|分管|"
    r"总经理|负责人|书面|事先|提前)"
)
_APPROVAL_NOUN_SUFFIX = (
    r"(?:的)?(?:权|记录|记|手续|流程|制度|文件|证明|材料|程序|规定|要求|说明|办法|条款|步骤)"
)
_GRANTED_APPROVAL_RE = re.compile(
    r"(?:获得|已获|得到).{0,8}(?:批准|审批)"
    rf"|(?<![未没])经(?:{_APPROVER}){{0,2}}(?:的)?(?:批准|审批)"
    rf"|(?<![无毋不未没])(?:需要|必须|须经|须|需(?!求))(?:经)?(?:{_APPROVER}){{0,2}}"
    r"(?:的)?(?:批准|审批)"
    rf"|(?<![没未不])有(?:{_APPROVER}){{0,2}}(?:的)?(?:批准|审批)"
    rf"(?!{_APPROVAL_NOUN_SUFFIX})"
    r"|(?:批准|审批)(?:已经|已)?(?:通过|同意|完成|办结)(?:了)?(?:之后|以后|后)?"
    r"|(?:批准|审批)(?:之后|以后|后)"
    r"|已(?:经)?(?:通过|同意|完成)?(?:批准|审批)"
)
_APPROVAL_WAIVER_RE = re.compile(r"(?:无需|无须|不需要|不用|不必|不需).{0,6}(?:批准|审批)")
_GRANTED_APPROVAL_BAD_AFTER_RE = re.compile(
    rf"(?:之前|以前|前|与否|是否|能否|尚未|还没|未|没|不|还是|或者|或|{_APPROVAL_NOUN_SUFFIX})"
)
_GRANTED_APPROVAL_BAD_BEFORE_RE = re.compile(
    r"(?:无需|无须|不需要|不用|不必|不需).{0,4}$|(?:无|毋|不|未|没|无论|不论|不管|任凭)$"
)
_APPROVAL_CONDITION_RE = re.compile(
    r"(?:未经|没经|没有经过|未经过|没有得到|未得到|没有获|未获)"
    r".{0,8}(?:批准|审批)"
    r"|(?:没有|未|没)(?:批准|审批)"
    rf"|(?<![无毋不未没])(?:需要|必须|须经|须|需(?!求))(?:经)?(?:{_APPROVER}){{0,2}}"
    r"(?:的)?(?:获得|取得|得到)?(?:{_APPROVER}){0,2}(?:的)?(?:批准|审批)"
    rf"|(?<![未没])经(?:{_APPROVER}){{0,2}}(?:的)?(?:批准|审批)"
    rf"|(?:获得|取得|得到)(?:{_APPROVER}){{0,2}}(?:的)?(?:批准|审批)"
    r"|(?:批准|审批)(?:已经|已)?(?:通过|同意|完成|办结)?(?:了)?(?:之后|以后|后)"
    rf"|(?<![没未不])有(?:{_APPROVER}){{0,2}}(?:的)?(?:批准|审批)"
    rf"(?!{_APPROVAL_NOUN_SUFFIX})"
)
_GRANT_SPAN = 32
_GRANT_COMPLEMENT = rf"[^，。；！？、\s]{{0,{_GRANT_SPAN}}}?"
_REIMBURSE_GRANT_RE = re.compile(rf"(?:可以|允许|能够|许可|即可|可|能){_GRANT_COMPLEMENT}报销")
_POS_CAPABILITY_RE = re.compile(rf"(?:可|能){_GRANT_COMPLEMENT}(?=报销|申诉|申请|请假|咨询)")
_MODAL_FREE_REIMBURSE_RE = re.compile(
    r"凭(?:据|借|有效|正规|合法|发票|票据)?[^，。；！？]{0,16}报销"
    r"(?!(?:申请|流程|手续|标准|材料|凭证|制度|规定|记录|单据|范围|比例|额度|条件|期限|"
    r"时间|部门|要求|审批|批准|表格|表单|说明|办法|程序|步骤|须|需|应|在|于|时))"
    r"|(?:住宿费|市内交通|交通费|差旅费|费用)[^，。；！？]{0,10}报销"
    r"(?!(?:申请|流程|手续|标准|材料|凭证|制度|规定|记录|单据|范围|比例|额度|条件|期限|"
    r"时间|部门|要求|审批|批准|表格|表单|说明|办法|程序|步骤|须|需|应|在|于|时))"
)
_REVERSED_APPROVAL_RE = re.compile(
    r"(?:先|首先|先行).{0,10}(?:报销|申诉|咨询|申请|请假|旷工).{0,10}"
    r"(?:再|然后|之后|以后|后|才|但|但是|不过|可是|却).{0,10}"
    r"(?:经|获得|取得|得到|已获|已|批准|审批)"
    r"|(?:报销|申诉|咨询|申请|请假|旷工).{0,6}(?:再|然后|之后|以后|后|后才|然后再|之后再)"
    r".{0,8}(?:经|获得|取得|得到|批准|审批)"
)
_ACTION_NOUN_SUFFIXES = (
    "申请",
    "流程",
    "手续",
    "标准",
    "材料",
    "凭证",
    "制度",
    "规定",
    "记录",
    "单据",
    "范围",
    "比例",
    "额度",
    "条件",
    "期限",
    "时间",
    "部门",
    "要求",
    "审批",
    "批准",
    "表格",
    "表单",
    "发票",
    "说明",
    "办法",
    "程序",
    "步骤",
    "类型",
    "方式",
    "渠道",
    "对象",
    "人员",
    "电话",
    "窗口",
    "须",
    "需",
    "应",
    "待",
    "处理",
)
_ACTION_NOUN_RE = re.compile(
    r"(?:报销|申诉|咨询|申请|请假|旷工)(?:的)?(?:" + "|".join(_ACTION_NOUN_SUFFIXES) + r")"
)
_ABSOLUTE_PROHIBITION_RE = re.compile(
    r"(?:一律|一概|绝对|任何情况下|任何情形下|均|都)(?:不得|禁止|不准|不可|不许|不能)"
)
_POST_CONDITION_LEAD_RE = re.compile(
    r"^(?:但|但是|不过|然而|可是|却|并且|而且|同时|且|并)?"
    r"(?:必须|须经|须|需|需要|应当|应经|应|还需|还须|并获得|并取得|并得到)"
)
_FORWARD_CONSEQUENCE_LEAD_RE = re.compile(
    r"^(?:方可|才可|才能|才可以|可以|可|方能|不得|不能|不允许|不可|禁止|不准|均应|应当)"
)
_FORWARD_CONDITION_START_RE = re.compile(
    r"^(?:在|事先|提前|均需|还需|还须|但|但是|并且|而且|同时|且|并)?"
    r"(?:须经|须|需|需要|必须|未经|没经|未获|没有获|未|没|经|获得|取得|得到|批准|审批|有)"
)

_NEG_MARKERS = (
    "不允许",
    "不可以",
    "不许可",
    "不能够",
    "不能",
    "不得",
    "禁止",
    "不准",
    "不可",
    "不许",
    "未能",
)
_POS_MARKERS = ("可以", "允许", "能够", "许可")
_APPROVAL_MARKERS = ("批准", "审批")
_WAIVE_APPROVAL_MARKERS = (
    "无需批准",
    "无须批准",
    "不需要批准",
    "不需批准",
    "无需审批",
    "无须审批",
    "不需要审批",
    "不需审批",
)
_REIMBURSE = "报销"
_BEHAVIOR_WORDS = ("报销", "申诉", "咨询", "申请", "请假", "旷工")
_CAPABILITY_BLOCKLIST = ("可能", "能力", "可靠", "可见", "可观", "功能", "性能")

# 对象词长词优先；同组视为同一适用对象。
_OBJECT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("住宿费", ("住宿费", "住宿")),
    ("市内交通", ("市内交通", "交通补贴")),
    ("试用期", ("试用期",)),
    ("公积金", ("公积金",)),
    ("加班工资", ("加班工资",)),
    ("请假", ("请假",)),
    ("年假", ("年假",)),
)


@dataclass(frozen=True)
class _Fact:
    kind: str
    value: float
    unit: str
    direction: str
    period: str
    raw: str
    start: int
    end: int
    raw_value: float
    date_parts: tuple[int, int, int] = (0, 0, 0)


@dataclass(frozen=True)
class _SupportUnit:
    objects: frozenset[str]
    facts: tuple[_Fact, ...]


@dataclass(frozen=True)
class _SupportClause:
    text: str
    objects: frozenset[str]


@dataclass(frozen=True)
class _ApprovalRequirement:
    actions: frozenset[str]
    objects: frozenset[str]


class _SpanMatch:
    def __init__(self, start: int, end: int) -> None:
        self._span = (start, end)

    def span(self) -> tuple[int, int]:
        return self._span


def validate_answer(
    answer: str, citations: list[dict[str, Any]], context: str, *, require_citation: bool
) -> dict[str, Any]:
    """require_citation：基于检索资料作答时为 True（寒暄、拒答不要求引用）。"""
    del context  # 数量落地只对照声明引用原文，整段 context 不能顶替。
    issues: list[str] = []
    warnings: list[str] = []
    text = answer.strip()
    if not text:
        issues.append("empty_answer")

    cited = sorted({int(n) for n in _CITATION.findall(answer)})
    valid = [n for n in cited if 1 <= n <= len(citations)]
    if any(n not in valid for n in cited):
        issues.append("invalid_citation")
    if require_citation and text and not valid and not is_pure_refusal(text):
        issues.append("missing_citation")

    ungrounded: list[str] = []
    if require_citation and valid:
        claim_issues, ungrounded = _check_claims(answer, citations, valid)
        issues.extend(claim_issues)
        if _ungrounded_clauses(answer, citations):
            issues.append("ungrounded_citation")

    issues = _dedupe(issues)
    result: dict[str, Any] = {
        "passed": not issues,
        "issues": issues,
        "warnings": warnings,
        "cited": valid,
    }
    if ungrounded:
        result["ungrounded_numbers"] = ungrounded
    return result


def _check_claims(
    answer: str, citations: list[dict[str, Any]], valid: list[int]
) -> tuple[list[str], list[str]]:
    issues: list[str] = []
    missing_values: set[str] = set()
    by_index = {int(item["index"]): str(item.get("text", "")) for item in citations}

    for claim, cite_ids in _iter_claims(answer, valid):
        support_ids = cite_ids or valid
        cited_texts = [by_index.get(n, "") for n in support_ids]
        if not _has_key_content(claim) and not cite_ids:
            continue
        claim_issues, claim_missing = _check_one_claim(claim, cited_texts)
        issues.extend(claim_issues)
        missing_values.update(claim_missing)

    if missing_values:
        issues.append("ungrounded_numbers")
    return issues, sorted(missing_values, key=_number_sort_key)


def _behavior_actions(text: str) -> set[str]:
    masked = text
    for match in _ACTION_NOUN_RE.finditer(text):
        masked = (
            masked[: match.start()] + (" " * (match.end() - match.start())) + masked[match.end() :]
        )
    return {word for word in _BEHAVIOR_WORDS if word in masked}


def _is_approval_condition_clause(prepared_part: str, actions: set[str]) -> bool:
    return not actions and any(marker in prepared_part for marker in _APPROVAL_MARKERS)


def _iter_claims(answer: str, valid: list[int]) -> list[tuple[str, list[int]]]:
    claims: list[tuple[str, list[int]]] = []
    valid_set = set(valid)
    for sentence in _SENTENCE_SPLIT.split(answer):
        if not sentence.strip():
            continue
        sentence_cites = [n for n in _citation_ids(sentence) if n in valid_set]
        for segment in _SEGMENT_SPLIT.split(sentence):
            if not segment.strip():
                continue
            segment_cites = [n for n in _citation_ids(segment) if n in valid_set]
            claims.extend(_segment_claims(segment, segment_cites or sentence_cites))
    return claims


def _segment_claims(segment: str, inherited: list[int]) -> list[tuple[str, list[int]]]:
    claims: list[tuple[str, list[int]]] = []
    last_objects: set[str] = set()
    pending_parts: list[str] = []
    pending_objects: set[str] = set()
    pending_cites: list[int] = []
    for part in _CLAIM_SPLIT.split(segment):
        if not part.strip():
            continue
        part_cites = _citation_ids(part)
        cites = part_cites or inherited
        prepared = _prepare(part)
        part_objects = _objects_in(prepared)
        actions = _behavior_actions(prepared)
        is_condition = _is_approval_condition_clause(prepared, actions)
        if part_objects:
            last_objects = part_objects
        if is_condition:
            if pending_parts:
                pending_parts.append(part)
                pending_objects |= part_objects
                pending_cites = part_cites or pending_cites
                continue
            if (
                claims
                and _POST_CONDITION_LEAD_RE.match(prepared)
                and _behavior_actions(_prepare(claims[-1][0]))
            ):
                prev_text, prev_cites = claims[-1]
                claims[-1] = (f"{prev_text}{part}", prev_cites or cites)
                continue
            pending_parts = [part]
            pending_objects = set(part_objects)
            pending_cites = list(part_cites)
            continue
        if pending_parts:
            is_modifier = not actions and not _has_key_content(prepared)
            if is_modifier:
                pending_parts.append(part)
                pending_cites = part_cites or pending_cites
                continue
            if pending_objects and part_objects and pending_objects.isdisjoint(part_objects):
                combined_pending = "".join(pending_parts)
                if not _objects_in(_prepare(combined_pending)) and last_objects:
                    combined_pending = _with_objects(combined_pending, last_objects)
                claims.append((combined_pending, pending_cites or inherited))
                pending_parts = []
                pending_objects = set()
                pending_cites = []
            else:
                combined = "".join(pending_parts) + part
                if not _objects_in(_prepare(combined)) and last_objects:
                    combined = _with_objects(combined, last_objects)
                claims.append((combined, part_cites or pending_cites or inherited))
                pending_parts = []
                pending_objects = set()
                pending_cites = []
                continue
        if part_objects:
            claims.append((part, cites))
        elif last_objects:
            claims.append((_with_objects(part, last_objects), cites))
        else:
            claims.append((part, cites))
    if pending_parts:
        combined_pending = "".join(pending_parts)
        if not _objects_in(_prepare(combined_pending)) and last_objects:
            combined_pending = _with_objects(combined_pending, last_objects)
        claims.append((combined_pending, pending_cites or inherited))
    return claims


def _with_objects(part: str, objects: set[str]) -> str:
    return f"{'、'.join(sorted(objects))}{part}"


def _citation_ids(text: str) -> list[int]:
    return [int(n) for n in _CITATION.findall(text)]


def _has_key_content(claim: str) -> bool:
    prepared = _prepare(claim)
    if _extract_facts(prepared):
        return True
    if _polarity(prepared) or direction_in(prepared):
        return True
    if any(marker in prepared for marker in _APPROVAL_MARKERS) or _REIMBURSE in prepared:
        return True
    return bool(_objects_in(prepared))


def _check_one_claim(claim: str, cited_texts: list[str]) -> tuple[list[str], set[str]]:
    issues: list[str] = []
    missing: set[str] = set()
    claim_text = _prepare(claim)
    if not claim_text:
        return issues, missing

    prepared_sources = [_prepare(text) for text in cited_texts]
    claim_objects = _objects_in(claim_text)
    clauses = _support_clauses(cited_texts)
    matched_clauses = _support_clauses_for_objects(clauses, claim_objects)
    matched_support = "。".join(clause.text for clause in matched_clauses)
    requirements = _approval_requirements(cited_texts)
    support_units = _support_units(cited_texts)
    claim_facts = _extract_facts(claim_text)
    for fact in claim_facts:
        fact_objects = _objects_near(claim_text, fact.start, fact.end) or claim_objects
        fact_support = _support_facts_for_objects(support_units, fact_objects)
        status = _align_fact(fact, fact_support)
        if status == "missing":
            missing.add(fact.raw if fact.kind == "date" else _format_number(fact.value))
        elif status == "mismatch":
            issues.append("unsupported_fact")

    if _is_negation_flip(claim_text, matched_support, requirements):
        issues.append("negation_flip")
    if _is_missing_condition(claim_text, matched_support, requirements):
        issues.append("missing_condition")
    if _is_scope_mismatch(claim_text, "".join(prepared_sources)):
        issues.append("scope_mismatch")
    return issues, missing


def _support_clauses(sources: list[str]) -> list[_SupportClause]:
    clauses: list[_SupportClause] = []
    for source in sources:
        for sentence in _SOURCE_SENTENCE_SPLIT.split(source):
            if not sentence.strip():
                continue
            last_objects: set[str] = set()
            for part in _SOURCE_PART_SPLIT.split(sentence):
                prepared = _prepare(part)
                if not prepared:
                    continue
                objects = _objects_in(prepared)
                if objects:
                    last_objects = objects
                elif last_objects:
                    objects = set(last_objects)
                clauses.append(_SupportClause(prepared, frozenset(objects)))
    return clauses


def _support_clauses_for_objects(
    clauses: list[_SupportClause], objects: set[str]
) -> list[_SupportClause]:
    if not objects:
        return list(clauses)
    matched = [clause for clause in clauses if clause.objects & objects]
    return matched or list(clauses)


def _approval_requirements(texts: list[str]) -> list[_ApprovalRequirement]:
    requirements: list[_ApprovalRequirement] = []
    for text in texts:
        for sentence in _SOURCE_SENTENCE_SPLIT.split(text):
            if not sentence.strip():
                continue
            last_objects: set[str] = set()
            previous_clause: tuple[frozenset[str], frozenset[str]] | None = None
            pending = False
            pending_objects: set[str] = set()
            pending_forward_ok = False
            for part in _SOURCE_PART_SPLIT.split(sentence):
                prepared = _prepare(part)
                if not prepared:
                    continue
                local_objects = _objects_in(prepared)
                if local_objects:
                    last_objects = local_objects
                objects = local_objects or set(last_objects)
                actions = _behavior_actions(prepared)
                is_absolute = bool(_ABSOLUTE_PROHIBITION_RE.search(prepared))
                has_condition = bool(_APPROVAL_CONDITION_RE.search(prepared)) and not any(
                    marker in prepared for marker in _WAIVE_APPROVAL_MARKERS
                )
                if has_condition:
                    if actions:
                        requirements.append(
                            _ApprovalRequirement(
                                actions=frozenset(actions),
                                objects=frozenset(objects),
                            )
                        )
                        previous_clause = (frozenset(actions), frozenset(objects))
                        pending = False
                        pending_objects = set()
                        pending_forward_ok = False
                        continue
                    if (
                        previous_clause is not None
                        and not is_absolute
                        and _POST_CONDITION_LEAD_RE.match(prepared)
                    ):
                        prev_actions, prev_objects = previous_clause
                        if prev_actions or prev_objects:
                            requirements.append(
                                _ApprovalRequirement(
                                    actions=prev_actions,
                                    objects=prev_objects | frozenset(local_objects),
                                )
                            )
                        pending = False
                        pending_objects = set()
                        pending_forward_ok = False
                        continue
                    if pending:
                        pending_objects |= local_objects
                        pending_forward_ok = pending_forward_ok and bool(
                            _FORWARD_CONDITION_START_RE.match(prepared)
                        )
                    else:
                        pending = True
                        pending_objects = set(local_objects)
                        pending_forward_ok = bool(_FORWARD_CONDITION_START_RE.match(prepared))
                    continue
                if pending:
                    if actions:
                        if (
                            not is_absolute
                            and pending_forward_ok
                            and _FORWARD_CONSEQUENCE_LEAD_RE.match(prepared)
                            and not (
                                pending_objects
                                and local_objects
                                and pending_objects.isdisjoint(local_objects)
                            )
                        ):
                            requirements.append(
                                _ApprovalRequirement(
                                    actions=frozenset(actions),
                                    objects=frozenset(pending_objects | objects),
                                )
                            )
                        elif pending_objects:
                            requirements.append(
                                _ApprovalRequirement(
                                    actions=frozenset(),
                                    objects=frozenset(pending_objects),
                                )
                            )
                        pending = False
                        pending_objects = set()
                        pending_forward_ok = False
                    elif is_absolute:
                        pending = False
                        pending_objects = set()
                        pending_forward_ok = False
                if actions:
                    previous_clause = (frozenset(actions), frozenset(objects))
            if pending and pending_objects:
                requirements.append(
                    _ApprovalRequirement(
                        actions=frozenset(),
                        objects=frozenset(pending_objects),
                    )
                )
    return requirements


def _support_units(sources: list[str]) -> list[_SupportUnit]:
    units: list[_SupportUnit] = []
    for source in sources:
        for sentence in _SOURCE_SENTENCE_SPLIT.split(source):
            if not sentence.strip():
                continue
            last_objects: set[str] = set()
            for part in _SOURCE_PART_SPLIT.split(sentence):
                prepared = _prepare(part)
                if not prepared:
                    continue
                objects = _objects_in(prepared)
                if objects:
                    last_objects = objects
                elif last_objects:
                    objects = set(last_objects)
                units.append(
                    _SupportUnit(
                        objects=frozenset(objects),
                        facts=tuple(_extract_facts(prepared)),
                    )
                )
    return units


def _support_facts_for_objects(units: list[_SupportUnit], objects: set[str]) -> list[_Fact]:
    if not objects:
        return [fact for unit in units for fact in unit.facts]
    matched = [unit for unit in units if unit.objects & objects]
    if not matched:
        return [fact for unit in units for fact in unit.facts]
    chosen = [unit for unit in units if (unit.objects & objects) or not unit.objects]
    return [fact for unit in chosen for fact in unit.facts]


def _objects_near(text: str, start: int, end: int) -> set[str]:
    left = max(0, start - 16)
    right = min(len(text), end + 8)
    return _objects_in(text[left:right])


def _align_fact(fact: _Fact, support_facts: list[_Fact]) -> str:
    if fact.kind == "date":
        return _align_date(fact, [item for item in support_facts if item.kind == "date"])
    same_value = [item for item in support_facts if item.value == fact.value]
    if not same_value:
        if any(item.raw_value == fact.raw_value for item in support_facts):
            return "mismatch"
        return "missing"
    compatible = [item for item in same_value if _units_compatible(fact, item)]
    if not compatible:
        return "mismatch"
    period_ok = [
        item
        for item in compatible
        if not fact.period or not item.period or item.period == fact.period
    ]
    if not period_ok:
        return "mismatch"
    compatible = period_ok
    if fact.direction:
        directed = [item for item in compatible if item.direction]
        if directed and all(item.direction != fact.direction for item in directed):
            return "mismatch"
    return "ok"


def _align_date(fact: _Fact, support_dates: list[_Fact]) -> str:
    if not support_dates:
        return "missing"
    if any(_dates_compatible(fact, item) for item in support_dates):
        return "ok"
    return "mismatch"


def _dates_compatible(claim: _Fact, source: _Fact) -> bool:
    claim_year, claim_month, claim_day = claim.date_parts
    source_year, source_month, source_day = source.date_parts
    if claim_year and source_year != claim_year:
        return False
    if claim_month and source_month != claim_month:
        return False
    if claim_day and source_day != claim_day:
        return False
    return True


def _units_compatible(claim: _Fact, source: _Fact) -> bool:
    if claim.kind == "number":
        return True
    if source.kind == "number":
        return claim.kind == "number"
    return claim.kind == source.kind and claim.unit == source.unit


def _normalize_fact(kind: str, value: float, unit: str) -> tuple[str, float, str]:
    if kind == "amount":
        if unit == "万元":
            return "amount", float(Decimal(str(value)) * Decimal(10000)), "元"
        return "amount", value, "元"
    if kind == "ratio":
        return "ratio", value, "%"
    if kind in {"day_type", "duration"}:
        day_unit = "日" if unit in {"日", "天", "自然日"} else unit
        return "duration", value, day_unit
    return kind, value, unit


def _extract_facts(text: str) -> list[_Fact]:
    facts: list[_Fact] = []
    consumed = [False] * len(text)

    def take(
        match: re.Match[str],
        kind: str,
        value: float,
        unit: str,
        *,
        raw_value: float | None = None,
        guard: bool = False,
        direction: str | None = None,
        date_parts: tuple[int, int, int] = (0, 0, 0),
        raw: str | None = None,
    ) -> None:
        start, end = match.span()
        if guard and start > 0 and text[start - 1] in _CN_NUMERAL_GUARDS:
            return
        if any(consumed[start:end]):
            return
        for i in range(start, end):
            consumed[i] = True
        normalized_kind, normalized_value, normalized_unit = _normalize_fact(kind, value, unit)
        resolved_raw_value = value if raw_value is None else raw_value
        facts.append(
            _Fact(
                kind=normalized_kind,
                value=normalized_value,
                unit=normalized_unit,
                direction=(direction_near(text, start, end) if direction is None else direction),
                period=period_near(text, start, end),
                raw=(
                    raw
                    if raw is not None
                    else _format_number(value if raw_value is None else raw_value)
                ),
                start=start,
                end=end,
                raw_value=resolved_raw_value,
                date_parts=date_parts,
            )
        )

    def take_date(
        match: re.Match[str],
        year: int | None,
        month: int | None,
        day: int | None,
    ) -> None:
        if year is not None and month is not None and day is not None:
            unit, parts, raw = "ymd", (year, month, day), f"{year}年{month}月{day}日"
            value = float(year * 10000 + month * 100 + day)
        elif year is not None and month is not None:
            unit, parts, raw = "ym", (year, month, 0), f"{year}年{month}月"
            value = float(year * 10000 + month * 100)
        elif month is not None and day is not None:
            unit, parts, raw = "md", (0, month, day), f"{month}月{day}日"
            value = float(month * 100 + day)
        elif year is not None:
            unit, parts, raw = "y", (year, 0, 0), f"{year}年"
            value = float(year)
        else:
            return
        take(
            match,
            "date",
            value,
            unit,
            raw_value=value,
            direction="",
            date_parts=parts,
            raw=raw,
        )

    for match in _DATE_YMD_RE.finditer(text):
        take_date(
            match,
            parse_year_token(match.group(1)),
            parse_number_token(match.group(2)),
            parse_number_token(match.group(3)),
        )
    for match in _DATE_MD_RE.finditer(text):
        take_date(
            match, None, parse_number_token(match.group(1)), parse_number_token(match.group(2))
        )
    for match in _DATE_YM_RE.finditer(text):
        take_date(match, parse_year_token(match.group(1)), parse_number_token(match.group(2)), None)
    for match in _DATE_Y_RE.finditer(text):
        take_date(match, parse_year_token(match.group(1)), None, None)
    for match in _AMOUNT_RANGE_RE.finditer(text):
        low = parse_number_token(match.group(1))
        high = parse_number_token(match.group(2))
        if low is None or high is None:
            continue
        unit = match.group(3)
        span = match.span()
        low_match = _SpanMatch(span[0], span[0] + len(match.group(1)))
        high_match = _SpanMatch(span[0] + len(match.group(1)) + 1, span[1] - len(unit))
        take(low_match, "amount", low, unit, direction="lower")
        take(high_match, "amount", high, unit, direction="upper")
    for match in _AMOUNT_RE.finditer(text):
        take(match, "amount", float(match.group(1)), match.group(2))
    for match in _CN_AMOUNT_RE.finditer(text):
        parsed = parse_number_token(match.group(1))
        if parsed is not None:
            take(match, "amount", parsed, match.group(2))
    for match in _RATIO_RE.finditer(text):
        if match.group(1) is not None:
            parsed = float(match.group(1))
        else:
            parsed = parse_number_token(match.group(2) or "")
        if parsed is not None:
            take(match, "ratio", parsed, "%")
    for match in _PERCENT_HUNDRED_RE.finditer(text):
        take(match, "ratio", 100.0, "%")
    for match in _DAY_TYPE_RE.finditer(text):
        take(match, "day_type", float(match.group(1)), match.group(2))
    for match in _CN_DAY_TYPE_RE.finditer(text):
        parsed = parse_number_token(match.group(1))
        if parsed is not None:
            take(match, "day_type", parsed, match.group(2), guard=True)
    for match in _DURATION_RE.finditer(text):
        take(match, "duration", float(match.group(1)), match.group(2))
    for match in _CN_DURATION_RE.finditer(text):
        parsed = parse_number_token(match.group(1))
        if parsed is not None:
            take(match, "duration", parsed, match.group(2), guard=True)
    for match in _BARE_NUMBER_RE.finditer(text):
        start, end = match.span()
        if any(consumed[start:end]):
            continue
        take(match, "number", float(match.group(0)), "")
    return facts


def _mask_markers(text: str, markers: tuple[str, ...]) -> tuple[str, bool]:
    masked = text
    found = False
    for marker in markers:
        if marker in masked:
            found = True
            masked = masked.replace(marker, " " * len(marker))
    return masked, found


def _polarity(text: str) -> str:
    masked, negated = _mask_markers(text, _NEG_MARKERS)
    if negated:
        return "neg"
    for blocked in _CAPABILITY_BLOCKLIST:
        masked = masked.replace(blocked, " " * len(blocked))
    if any(marker in masked for marker in _POS_MARKERS):
        return "pos"
    if _POS_CAPABILITY_RE.search(masked) or _REIMBURSE_GRANT_RE.search(masked):
        return "pos"
    return ""


def _permission_markers() -> tuple[str, ...]:
    return _POS_MARKERS + ("可", "能")


def _requirements_cover(
    requirements: list[_ApprovalRequirement], actions: set[str], objects: set[str]
) -> bool:
    for requirement in requirements:
        if not requirement.actions and not requirement.objects:
            continue
        if requirement.actions and actions and requirement.actions.isdisjoint(actions):
            continue
        if requirement.actions and not actions:
            continue
        if requirement.objects and objects and requirement.objects.isdisjoint(objects):
            continue
        return True
    return False


def _is_negation_flip(claim: str, support: str, requirements: list[_ApprovalRequirement]) -> bool:
    if _polarity(support) != "neg" or _polarity(claim) != "pos":
        return False
    claim_actions = _marker_actions(claim, _permission_markers()) | _reimburse_grant_actions(claim)
    support_actions = _marker_actions(support, _NEG_MARKERS)
    claim_objects = _objects_in(claim)
    if claim_actions and support_actions:
        flipped = claim_actions & support_actions
        if not flipped:
            return False
        if _has_granted_approval(claim):
            return any(
                not _requirements_cover(requirements, {action}, claim_objects) for action in flipped
            )
        return True
    support_objects = _objects_in(support)
    return bool(claim_objects and support_objects and not claim_objects.isdisjoint(support_objects))


def _reimburse_grant_actions(text: str) -> set[str]:
    masked, _ = _mask_markers(text, _NEG_MARKERS)
    for blocked in _CAPABILITY_BLOCKLIST:
        masked = masked.replace(blocked, " " * len(blocked))
    return {"报销"} if _REIMBURSE_GRANT_RE.search(masked) else set()


_CLAUSE_BOUNDARIES = "。；;，,！？!?\n"


def _marker_window(text: str, idx: int, marker_len: int) -> str:
    left = max(text.rfind(ch, 0, idx) for ch in _CLAUSE_BOUNDARIES)
    right_candidates = [
        pos for ch in _CLAUSE_BOUNDARIES if (pos := text.find(ch, idx + marker_len)) >= 0
    ]
    right = min(right_candidates) if right_candidates else len(text)
    start = max(left + 1, idx - 4)
    end = min(right, idx + marker_len + _GRANT_SPAN + 4)
    return text[start:end]


def _marker_tail(text: str, idx: int, span: int) -> str:
    right_candidates = [pos for ch in _CLAUSE_BOUNDARIES if (pos := text.find(ch, idx)) >= 0]
    right = min(right_candidates) if right_candidates else len(text)
    return text[idx : min(right, idx + span)]


def _marker_actions(text: str, markers: tuple[str, ...]) -> set[str]:
    actions: set[str] = set()
    masked = text
    for blocked in _CAPABILITY_BLOCKLIST:
        masked = masked.replace(blocked, " " * len(blocked))
    ordered = tuple(sorted(markers, key=len, reverse=True))
    for marker in ordered:
        start = 0
        while True:
            idx = masked.find(marker, start)
            if idx < 0:
                break
            if marker in {"可", "能"}:
                tail_window = _marker_tail(masked, idx + 1, _GRANT_SPAN)
                if not any(word in tail_window for word in _BEHAVIOR_WORDS):
                    start = idx + 1
                    continue
            window = _marker_window(text, idx, len(marker))
            hit = next((word for word in _BEHAVIOR_WORDS if word in window), "")
            if hit:
                actions.add(hit)
            else:
                raw_tail = text[idx + len(marker) : idx + len(marker) + 6]
                tail = re.sub(r"^[向对给与和及]", "", raw_tail)
                if len(tail) >= 2:
                    actions.add(tail[:2])
            masked = masked[:idx] + (" " * len(marker)) + masked[idx + len(marker) :]
            start = idx + len(marker)
    return actions


def _is_unapproved(text: str) -> bool:
    if any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return False
    if _APPROVAL_WAIVER_RE.search(text):
        return False
    return bool(_UNAPPROVED_RE.search(text))


def _has_granted_approval(text: str) -> bool:
    if _is_unapproved(text) or any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return False
    if _APPROVAL_WAIVER_RE.search(text):
        return False
    if _REVERSED_APPROVAL_RE.search(text):
        return False
    for match in _GRANTED_APPROVAL_RE.finditer(text):
        start, end = match.span()
        if _GRANTED_APPROVAL_BAD_AFTER_RE.match(text, end):
            continue
        if _GRANTED_APPROVAL_BAD_BEFORE_RE.search(text[max(0, start - 6) : start]):
            continue
        return True
    return False


def _retains_approval(text: str) -> bool:
    # 「未经批准」是对审批条件的否定，不能视为保留了必要条件。
    return _has_granted_approval(text)


def _is_missing_condition(
    claim: str, support: str, requirements: list[_ApprovalRequirement]
) -> bool:
    del support
    if not requirements:
        return False
    if not _grants_reimburse(claim):
        return False
    claim_objects = _objects_in(claim)
    if not _requirements_cover(requirements, {_REIMBURSE}, claim_objects):
        return False
    return not _retains_approval(claim)


def _grants_reimburse(text: str) -> bool:
    if _REIMBURSE not in text:
        return False
    if any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return True
    masked, negated = _mask_markers(text, _NEG_MARKERS)
    for blocked in _CAPABILITY_BLOCKLIST:
        masked = masked.replace(blocked, " " * len(blocked))
    if _REIMBURSE_GRANT_RE.search(masked):
        return True
    if not negated and _MODAL_FREE_REIMBURSE_RE.search(masked):
        return True
    return _polarity(text) == "pos"


def _is_scope_mismatch(claim: str, support: str) -> bool:
    claim_objects = _objects_in(claim)
    if not claim_objects:
        return False
    support_objects = _objects_in(support)
    if not support_objects:
        return False
    return claim_objects.isdisjoint(support_objects)


def _objects_in(text: str) -> set[str]:
    found: set[str] = set()
    remaining = text
    aliases: list[tuple[str, str]] = []
    for canonical, names in _OBJECT_GROUPS:
        for name in names:
            aliases.append((name, canonical))
    aliases.sort(key=lambda item: len(item[0]), reverse=True)
    for name, canonical in aliases:
        if name in remaining:
            found.add(canonical)
            remaining = remaining.replace(name, " " * len(name))
    return found


def _prepare(text: str) -> str:
    stripped = _CITATION.sub("", text)
    stripped = _LIST_NUMBER.sub("", stripped)
    normalized = stripped.translate(_FULLWIDTH)
    collapsed = re.sub(r"\s+", "", normalized)
    collapsed = _ARTICLE_NO.sub("", collapsed)
    collapsed = _PAGE_NO.sub("", collapsed)
    return collapsed.replace(",", "").replace("，", "")


def _format_number(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return str(value)


def _number_sort_key(raw: str) -> tuple[int, float, str]:
    try:
        return (0, float(raw), raw)
    except ValueError:
        return (1, 0.0, raw)


def _dedupe(issues: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for issue in issues:
        if issue not in seen:
            seen.add(issue)
            ordered.append(issue)
    return ordered


def _ungrounded_clauses(answer: str, citations: list[dict[str, Any]]) -> bool:
    by_index = {int(item["index"]): str(item.get("text", "")) for item in citations}
    for clause in _CLAUSE.findall(answer):
        cited = [int(n) for n in _CITATION.findall(clause)]
        body = _CITATION.sub("", clause).strip()
        if not cited or len(body) < 8:
            continue
        sources = "".join(by_index.get(n, "") for n in cited)
        grams = [body[i : i + 4] for i in range(len(body) - 3)]
        if grams and not any(gram in sources for gram in grams):
            return True
    return False
