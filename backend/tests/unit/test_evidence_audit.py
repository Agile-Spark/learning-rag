"""证据审计：相关性、结论形态、关键条件覆盖、冲突状态与下一步动作。"""

from __future__ import annotations

from typing import Any

import pytest
from tests.support.fake_agent import make_hit

from rag_agent.agent.evidence_audit import (
    answer_kinds,
    audit_evidence,
    bears_conclusion,
    clarify_reply,
    gap_labels,
    key_conditions,
)

THRESHOLD = 0.6
TOPICAL_ONLY = "考勤管理制度：员工应按时到岗，迟到由考勤系统自动记录，记录仅用于考勤统计。"
LODGING_500 = "员工出差住宿费每日上限为 500 元，未经批准不得报销。"


def _hit(n: int = 1, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("vector", 0.9)
    return make_hit(n, **kwargs)


def _audit(hits: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    question = kwargs.pop("question", "迟到怎么处理？")
    kwargs.setdefault("threshold", THRESHOLD)
    return audit_evidence(question, hits, **kwargs)


# ---- AC-1：同主题但不含结论的片段不产生确定答案 ----


def test_answer_kinds_follows_what_the_question_asks() -> None:
    assert answer_kinds("住宿费每日上限是多少？") == ("quantity",)
    assert "permission" in answer_kinds("未经批准可以报销住宿费吗？")
    assert "procedure" in answer_kinds("迟到超过30分钟怎么处理？")
    assert answer_kinds("迟到怎么处理？") == ("procedure",)


def test_topical_chunk_without_conclusion_is_not_answer_evidence() -> None:
    audit = _audit([_hit(text=TOPICAL_ONLY)], question="迟到超过30分钟怎么处理？")

    # 相关性阈值是过得去的，缺的是「结论」这一层证据。
    assert audit["sufficient"] is True
    assert audit["verdict"] == "topical_only"
    assert audit["next_action"] == "refuse"
    assert audit["covered_evidence"] == []


def test_conclusive_chunk_counts_as_answer_evidence() -> None:
    audit = _audit([_hit()], question="迟到超过30分钟怎么处理？")

    assert audit["verdict"] == "sufficient"
    assert audit["next_action"] == "continue"
    assert [item["chunk_id"] for item in audit["covered_evidence"]] == ["doc1:0"]


def test_bears_conclusion_requires_the_asked_kind() -> None:
    kinds = answer_kinds("迟到超过30分钟怎么处理？")
    assert bears_conclusion({"text": TOPICAL_ONLY}, kinds) is False
    assert bears_conclusion({"text": "迟到超过30分钟按旷工半天处理。"}, kinds) is True
    # 问流程结论时，泛泛的规范性表述、别的条款与范围描述都不算结论。
    assert bears_conclusion({"text": "员工应当按时到岗。"}, kinds) is False
    assert bears_conclusion({"text": "迟到记录不得作为处罚依据。"}, kinds) is False
    assert bears_conclusion({"text": "本制度适用于全体员工。"}, kinds) is False
    # 问适用范围时，范围描述才是结论。
    assert bears_conclusion({"text": "本制度适用于全体员工。"}, ("scope",)) is True
    # 解析不出结论类型（含英文提问）时，只认数字、许可与流程类结论。
    assert bears_conclusion({"text": "本制度适用于全体员工。"}, ()) is False
    assert bears_conclusion({"text": "每日上限为 500 元。"}, ()) is True
    # 文档清单命中只在列举文档时才算答案。
    meta = {"chunk_id": "doc1:meta", "text": "文档标题：考勤制度"}
    assert bears_conclusion(meta, ()) is False
    assert bears_conclusion(meta, (), allow_meta=True) is True


# ---- 回归：review 阻塞 1（背景句被当成结论） ----


@pytest.mark.parametrize(
    "evidence",
    [
        "考勤管理制度：员工应当按时到岗，迟到由考勤系统自动记录，记录仅用于考勤统计。",
        "考勤管理制度：员工迟到记录不得作为处罚依据。",
    ],
)
def test_background_rules_are_not_answer_evidence(evidence: str) -> None:
    audit = _audit([_hit(vector=0.86, text=evidence)], question="迟到超过30分钟怎么处理？")

    assert audit["sufficient"] is True  # 相关性够，缺的是结论
    assert audit["verdict"] == "topical_only"
    assert audit["next_action"] == "refuse"
    assert audit["covered_evidence"] == []


# ---- 回归：review 阻塞 2（有命中但没有可作答证据仍可作答） ----


def test_hits_without_answer_evidence_are_insufficient() -> None:
    audit = _audit(
        [_hit(vector=0.86, text="本制度适用于全体员工。")],
        question="员工出差住宿费每天多少？",
        attempts=2,
        max_attempts=2,
    )

    assert audit["verdict"] == "insufficient"
    assert audit["next_action"] == "refuse"
    assert audit["covered_evidence"] == []


def test_unparsed_question_without_answer_evidence_is_insufficient() -> None:
    """英文提问解析不出结论类型时，范围描述同样不能作答。"""
    audit = _audit(
        [_hit(vector=0.86, text="本制度适用于全体员工。")],
        question="What is the daily lodging cap?",
        attempts=2,
        max_attempts=2,
    )

    assert audit["verdict"] == "insufficient"
    assert audit["next_action"] == "refuse"
    assert audit["covered_evidence"] == []


def test_insufficient_evidence_retries_within_budget_then_refuses() -> None:
    hits = [_hit(vector=0.86, text="本制度适用于全体员工。")]
    question = "员工出差住宿费每天多少？"

    first = _audit(hits, question=question, attempts=1, max_attempts=2)
    assert first["next_action"] == "retry" and first["budget_left"] is True

    last = _audit(hits, question=question, attempts=2, max_attempts=2)
    assert last["next_action"] == "refuse" and last["budget_left"] is False


# ---- 回归：review 阻塞 3（不同对象/口径被误判为冲突） ----


def test_different_objects_are_not_numeric_conflicts() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差伙食费每日上限为 300 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert audit["conflicts"] == []
    assert audit["verdict"] == "sufficient"


def test_different_periods_are_not_numeric_conflicts() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差住宿费每月上限为 3000 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert audit["conflicts"] == []
    assert audit["verdict"] == "sufficient"


def test_same_subject_and_period_with_different_numbers_is_a_conflict() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差住宿费每日上限为 800 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert [item["kind"] for item in audit["conflicts"]] == ["number"]
    assert audit["verdict"] == "conflicting"


def test_topical_only_retries_within_budget_then_refuses() -> None:
    first = _audit([_hit(text=TOPICAL_ONLY)], question="迟到怎么处理？", attempts=1, max_attempts=2)
    assert first["next_action"] == "retry" and first["budget_left"] is True

    last = _audit([_hit(text=TOPICAL_ONLY)], question="迟到怎么处理？", attempts=2, max_attempts=2)
    assert last["next_action"] == "refuse" and last["budget_left"] is False


# ---- AC-2：条件覆盖、冲突与取证预算 ----


def test_full_evidence_sample_is_answerable_with_all_conditions_covered() -> None:
    hits = [_hit(text=LODGING_500), _hit(2, text="市内交通补贴每日上限为 800 元，凭票据报销。")]
    audit = _audit(
        hits,
        question="员工出差住宿费每日上限是多少？未经批准可以报销吗？",
        conditions=["住宿费", "未经批准不得报销"],
    )

    assert audit["verdict"] == "sufficient"
    assert audit["covered"] == ["住宿费", "未经批准不得报销"]
    assert audit["missing"] == [] and audit["conflicts"] == [] and audit["gaps"] == []
    assert len(audit["covered_evidence"]) == 2


def test_missing_condition_retries_then_answers_partially() -> None:
    hits = [_hit(text=LODGING_500)]
    question = "员工去北京出差住宿费每天多少？"

    first = _audit(
        hits, question=question, conditions=["住宿费", "北京"], attempts=1, max_attempts=2
    )
    assert first["verdict"] == "partial" and first["next_action"] == "retry"

    last = _audit(
        hits, question=question, conditions=["住宿费", "北京"], attempts=2, max_attempts=2
    )
    assert last["verdict"] == "partial" and last["next_action"] == "continue"
    assert last["covered"] == ["住宿费"] and last["missing"] == ["北京"]
    assert gap_labels(last) == ["北京"]


def test_numeric_conflict_between_near_identical_claims() -> None:
    hits = [
        _hit(text=LODGING_500),
        _hit(2, text="员工出差住宿费每日上限为 800 元，未经批准不得报销。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？", attempts=2, max_attempts=2)

    assert audit["verdict"] == "conflicting"
    assert audit["next_action"] == "clarify"
    assert [item["kind"] for item in audit["conflicts"]] == ["number"]
    assert "500元" in audit["conflicts"][0]["summary"]
    assert "800元" in audit["conflicts"][0]["summary"]


def test_different_subjects_are_not_a_conflict() -> None:
    hits = [_hit(text=LODGING_500), _hit(2, text="市内交通补贴每日上限为 800 元，凭票据报销。")]
    audit = _audit(hits, question="住宿费和市内交通补贴每日上限是多少？")

    assert audit["conflicts"] == [] and audit["verdict"] == "sufficient"


def test_polarity_conflict_is_detected() -> None:
    hits = [
        _hit(text="员工出差未经批准不得报销住宿费。"),
        _hit(2, text="员工出差未经批准可以报销住宿费。"),
    ]
    audit = _audit(hits, question="员工出差未经批准可以报销住宿费吗？", attempts=2, max_attempts=2)

    assert audit["verdict"] == "conflicting"
    assert audit["conflicts"][0]["kind"] == "polarity"


def test_conflict_retries_within_budget_before_clarifying() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差住宿费每日上限为 800 元。"),
    ]
    question = "员工出差住宿费每日上限是多少？"

    first = _audit(hits, question=question, attempts=1, max_attempts=2)
    assert first["next_action"] == "retry"
    last = _audit(hits, question=question, attempts=2, max_attempts=2)
    assert last["next_action"] == "clarify"


def test_clarify_reply_points_out_the_gap_and_asks_back() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差住宿费每日上限为 800 元。"),
    ]
    audit = _audit(
        hits,
        question="员工出差住宿费每日上限是多少？",
        conditions=["住宿费", "北京"],
        attempts=2,
        max_attempts=2,
    )
    text = clarify_reply(audit)

    assert "500" in text and "800" in text
    assert "制度1" in text and "制度2" in text
    assert "北京" in text
    assert "请确认" in text and text.endswith("？")
    assert gap_labels(audit) == ["北京", "证据冲突（制度1、制度2）"]


def test_weak_relevance_refuses_without_budget() -> None:
    hits = [_hit(vector=0.2, bm25=None, text=LODGING_500)]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？", attempts=2, max_attempts=2)

    assert audit["verdict"] == "no_evidence"
    assert audit["next_action"] == "refuse"


def test_underspecified_question_asks_for_clarification_instead_of_refusing() -> None:
    hits = [_hit(vector=0.2, bm25=None, text=LODGING_500)]
    audit = _audit(
        hits,
        question="住宿费怎么算？",
        attempts=2,
        max_attempts=2,
        underspecified=True,
    )

    assert audit["next_action"] == "clarify"
    text = clarify_reply(audit)
    assert "冲突" not in text
    assert "请补充" in text and text.endswith("？")


def test_budget_is_reused_and_never_extended() -> None:
    hits = [_hit(text=TOPICAL_ONLY)]
    audit = _audit(hits, question="迟到怎么处理？", attempts=3, max_attempts=2)

    assert audit["budget_left"] is False
    assert audit["attempts"] == 3 and audit["max_attempts"] == 2
    assert audit["next_action"] == "refuse"


@pytest.mark.parametrize(
    ("need", "expected"),
    [
        ({"constraints": ["北京", "住宿费"], "targets": []}, ["北京", "住宿费"]),
        ({"constraints": [], "targets": ["考勤管理制度"]}, ["考勤管理制度"]),
        ({"constraints": ["北京", "北京"], "targets": ["北京"]}, ["北京"]),
        ({}, []),
    ],
)
def test_key_conditions_come_from_plan_need(need: dict[str, Any], expected: list[str]) -> None:
    assert key_conditions(need) == expected


# ---- review notes：条件等价写法、片段空白、冲突扫描细节 ----


def test_condition_matching_tolerates_expense_synonyms_and_particles() -> None:
    hits = [_hit(text="员工出差住宿费用每日上限为 500 元。")]
    audit = _audit(
        hits,
        question="员工出差住宿费每日上限是多少？",
        conditions=["住宿费", "住宿的费用"],
    )

    assert audit["covered"] == ["住宿费", "住宿的费用"]
    assert audit["missing"] == []


def test_same_subject_ignoring_generic_prefix_is_still_a_conflict() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="出差住宿费每日上限为 800 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert [item["kind"] for item in audit["conflicts"]] == ["number"]


def test_equivalent_period_spellings_still_conflict() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差住宿费每天上限为 800 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert [item["kind"] for item in audit["conflicts"]] == ["number"]


def test_different_object_polarity_is_not_a_conflict() -> None:
    hits = [
        _hit(text="员工出差住宿费可以报销。"),
        _hit(2, text="员工出差伙食费不得报销。"),
    ]
    audit = _audit(hits, question="员工出差住宿费可以报销吗？")

    assert audit["conflicts"] == []


def test_clarify_reply_keeps_original_spacing() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="员工出差住宿费每日上限为 800 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？", attempts=2, max_attempts=2)
    text = clarify_reply(audit)

    assert "500 元" in text and "800 元" in text


def test_same_subject_across_articles_is_still_a_conflict() -> None:
    hits = [
        _hit(text="第1条 员工出差住宿费每日上限为 500 元。"),
        _hit(2, text="第2条 员工出差住宿费每日上限为 800 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert [item["kind"] for item in audit["conflicts"]] == ["number"]


# ---- 回归：review 第 2 轮阻塞 1（通用名词/动词被当成结论） ----

VAGUE_CONCLUSIONS = (
    ("员工出差住宿费每天多少？", "员工出差住宿费标准由财务部另行制定。"),
    ("迟到超过30分钟怎么处理？", "考勤管理制度：员工迟到由考勤系统自动记录并提交人力资源部备案。"),
)


@pytest.mark.parametrize(("question", "evidence"), VAGUE_CONCLUSIONS)
def test_vague_evidence_is_not_a_conclusion(question: str, evidence: str) -> None:
    audit = _audit([_hit(vector=0.86, text=evidence)], question=question)

    assert audit["verdict"] == "topical_only"
    assert audit["next_action"] == "refuse"
    assert audit["covered_evidence"] == []


def test_quantity_requires_an_actual_value() -> None:
    assert bears_conclusion({"text": "住宿费标准由财务部另行制定。"}, ("quantity",)) is False
    assert bears_conclusion({"text": "住宿费上限以文件为准。"}, ("quantity",)) is False
    assert bears_conclusion({"text": "住宿费每日上限为 500 元。"}, ("quantity",)) is True
    assert bears_conclusion({"text": "住宿费每日上限为五百元。"}, ("quantity",)) is True


# ---- 回归：review 第 2 轮阻塞 2（support 缺主题关联、:meta 无条件算结论） ----


def test_off_topic_conclusive_hit_is_not_answer_evidence() -> None:
    hits = [
        _hit(text="员工迟到记录不得作为处罚依据。"),
        _hit(2, text="员工请假须提前提交请假申请。"),
    ]
    audit = _audit(hits, question="迟到超过30分钟怎么处理？")

    assert audit["verdict"] == "topical_only"
    assert audit["covered_evidence"] == []


def test_off_topic_conclusion_with_topic_present_is_excluded() -> None:
    """同主题背景片段存在时，support 只收同主题片段。"""
    hits = [
        _hit(text="员工迟到记录不得作为处罚依据。"),
        _hit(2, text="员工请假须经主管签字。"),
    ]
    audit = _audit(hits, question="迟到超过30分钟怎么处理？")

    assert audit["verdict"] == "topical_only"
    assert audit["covered_evidence"] == []


def _meta_hit() -> dict[str, Any]:
    return {
        "chunk_id": "d1:meta",
        "doc_id": "d1",
        "title": "差旅费管理办法",
        "category": "现行制度",
        "chunk_index": 0,
        "text": "文档标题：差旅费管理办法；类别：现行制度",
        "metadata": {},
        "score": 1.0,
        "vector_rank": 1,
        "vector_score": 1.0,
        "bm25_rank": None,
        "bm25_score": None,
    }


def test_document_meta_only_answers_document_tasks() -> None:
    lookup = _audit(
        [_meta_hit()],
        question="员工出差住宿费每日上限是多少？",
        attempts=2,
        max_attempts=2,
    )
    assert lookup["verdict"] == "insufficient"
    assert lookup["next_action"] == "refuse"
    assert lookup["covered_evidence"] == []

    listing = _audit([_meta_hit()], question="库里有哪些制度？", documents=True)
    assert listing["verdict"] == "sufficient"
    assert listing["covered_evidence"][0]["chunk_id"] == "d1:meta"


# ---- 回归：review 第 2 轮阻塞 3（等价写法 / 中文数字漏判冲突） ----

EQUIVALENT_CONFLICTS = (
    ("员工出差住宿费每日上限为 500 元。", "员工出差住宿费用每日上限为 800 元。"),
    ("员工出差住宿费每日上限为五百元。", "员工出差住宿费每日上限为八百元。"),
    ("员工出差住宿费每日上限为 500 元。", "员工出差住宿费每日最高限额为 800 元。"),
)


@pytest.mark.parametrize(("left", "right"), EQUIVALENT_CONFLICTS)
def test_equivalent_wording_still_conflicts(left: str, right: str) -> None:
    audit = _audit(
        [_hit(text=left), _hit(2, text=right)],
        question="员工出差住宿费每日上限是多少？",
    )

    assert [item["kind"] for item in audit["conflicts"]] == ["number"]
    assert audit["verdict"] == "conflicting"


def test_chinese_numbers_are_compared_numerically() -> None:
    hits = [
        _hit(text="员工出差住宿费每日上限为一百五十元。"),
        _hit(2, text="员工出差住宿费每日上限为 150 元。"),
    ]
    audit = _audit(hits, question="员工出差住宿费每日上限是多少？")

    assert audit["conflicts"] == []


# ---- 回归：review 第 2 轮阻塞 4（问句类型单一导致证据齐全仍拒答） ----

ANSWERABLE_SAMPLES = (
    ("迟到超过30分钟算旷工吗？", "迟到超过30分钟视为旷工半天。"),
    ("住宿费怎么算？", "员工出差住宿费每日上限为 500 元。"),
    ("病假工资怎么算？", "病假工资按基本工资的 80% 计发。"),
    ("员工请假怎么办理？", "员工请假需填写请假单并经主管签字。"),
)


@pytest.mark.parametrize(("question", "evidence"), ANSWERABLE_SAMPLES)
def test_evidence_complete_samples_are_answerable(question: str, evidence: str) -> None:
    audit = _audit([_hit(text=evidence)], question=question)

    assert audit["verdict"] == "sufficient"
    assert audit["next_action"] == "continue"
    assert audit["covered_evidence"] == [
        {"chunk_id": "doc1:0", "title": "制度1", "article_no": "第1条"}
    ]


def test_answer_kinds_combine_question_features() -> None:
    assert set(answer_kinds("迟到超过30分钟算旷工吗？")) == {
        "quantity",
        "permission",
        "procedure",
    }
    assert "quantity" in answer_kinds("住宿费怎么算？")
    assert "quantity" in answer_kinds("病假工资怎么算？")
