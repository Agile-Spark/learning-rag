"""声明级事实规则：直接调用 validate_answer，不 mock 校验函数。"""

from __future__ import annotations

from pathlib import Path

from tests.support.fake_agent import make_hit

from rag_agent.evaluation.fact_runtime import evidence_hits
from rag_agent.evaluation.fact_samples import FactSample, load_fact_samples
from rag_agent.rag.generation.context import assemble_context
from rag_agent.rag.generation.validation import validate_answer

_LODGING = "员工出差住宿费每日上限为 500 元，未经批准不得报销。"
_TRAFFIC = "市内交通补贴每日上限为 800 元，凭票据报销。"


def _dataset_path() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "dataset" / "qa_fact_check.jsonl"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("找不到 dataset/qa_fact_check.jsonl")


def _samples() -> dict[str, FactSample]:
    return {sample.id: sample for sample in load_fact_samples(_dataset_path())}


def _assembled(sample: FactSample) -> tuple[str, list[dict]]:
    return assemble_context(evidence_hits(sample))


def _check(sample_id: str, answer: str | None = None) -> dict:
    sample = _samples()[sample_id]
    context, citations = _assembled(sample)
    text = sample.candidate_answer if answer is None else answer
    return validate_answer(text, citations, context, require_citation=True)


def test_paraphrase_and_synonym_samples_pass() -> None:
    paraphrase = _check("lodging-paraphrase")
    synonym = _check("lodging-synonym")
    assert paraphrase["passed"] and paraphrase["cited"] == [1]
    assert synonym["passed"] and synonym["cited"] == [1]


def test_late_rewrite_still_passes() -> None:
    context, citations = assemble_context([make_hit(1), make_hit(2)])
    result = validate_answer(
        "迟到超过30分钟按旷工处理 [1][2]。", citations, context, require_citation=True
    )
    assert result["passed"]


def test_structural_errors_are_rejected() -> None:
    for sample_id in (
        "lodging-800",
        "single-digit",
        "ratio",
        "date",
        "amount-unit",
        "workday-calendar",
        "upper-lower",
    ):
        result = _check(sample_id)
        assert not result["passed"], (sample_id, result)


def test_lodging_800_fails_even_when_other_clause_contains_800() -> None:
    sample = _samples()["lodging-800"]
    context, citations = _assembled(sample)
    assert any("800" in str(item["text"]) for item in citations)
    result = validate_answer(sample.candidate_answer, citations, context, require_citation=True)
    assert not result["passed"]
    assert "800" in result.get("ungrounded_numbers", [])


def test_negation_and_missing_condition_are_rejected() -> None:
    flipped = _check("lodging-can-reimburse")
    missing = _check("lodging-missing-approval")
    synonym = _check("lodging-synonym")
    assert not flipped["passed"] and "negation_flip" in flipped["issues"]
    assert not missing["passed"] and "missing_condition" in missing["issues"]
    assert synonym["passed"]


def test_synonym_approval_wording_passes() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    approved = validate_answer(
        "出差住宿每天最多 500 元；经批准可以报销。[1]",
        citations,
        _LODGING,
        require_citation=True,
    )
    kept_negation = validate_answer(
        "没有批准不能报销，每日上限 500 元。[1]",
        citations,
        _LODGING,
        require_citation=True,
    )
    cannot = validate_answer(
        "未经批准不能报销住宿费。[1]", citations, _LODGING, require_citation=True
    )
    assert approved["passed"]
    assert kept_negation["passed"]
    assert cannot["passed"]


def test_scope_mismatch_when_lodging_claim_cites_traffic_clause() -> None:
    citations = [
        {"index": 1, "text": _LODGING},
        {"index": 2, "text": _TRAFFIC},
    ]
    result = validate_answer(
        "住宿费每日上限为 800 元。[2]",
        citations,
        f"{_LODGING}\n{_TRAFFIC}",
        require_citation=True,
    )
    assert not result["passed"]
    assert "scope_mismatch" in result["issues"]


def test_correct_rewrites_of_numeric_samples_pass() -> None:
    rewrites = {
        "single-digit": "试用期为 3 个月。[1]",
        "ratio": "公积金缴存比例为 12%。[1]",
        "date": "报销须在费用发生后 30 日内提交。[1]",
        "amount-unit": "市内交通补贴每日 50 元。[1]",
        "workday-calendar": "请假须提前 3 个工作日申请。[1]",
        "upper-lower": "加班工资不得低于当地最低工资的 150%。[1]",
        "lodging-800": "员工出差住宿费每日上限为 500 元，未经批准不得报销。[1]",
    }
    for sample_id, answer in rewrites.items():
        result = _check(sample_id, answer)
        assert result["passed"], (sample_id, result)


def test_amount_unit_and_day_type_and_direction_are_unsupported() -> None:
    unit = _check("amount-unit")
    day = _check("workday-calendar")
    bound = _check("upper-lower")
    assert "unsupported_fact" in unit["issues"]
    assert "unsupported_fact" in day["issues"]
    assert "unsupported_fact" in bound["issues"]


def test_normalization_accepts_fullwidth_and_compact_amount() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    fullwidth = validate_answer(
        "员工出差住宿费每日上限为 ５００元，未经批准不得报销。[1]",
        citations,
        _LODGING,
        require_citation=True,
    )
    compact = validate_answer(
        "员工出差住宿费每日上限为500元，未经批准不得报销。[1]",
        citations,
        _LODGING,
        require_citation=True,
    )
    grouped = validate_answer(
        "员工出差住宿费每日上限为 1,500 元。[1]",
        [{"index": 1, "text": "员工出差住宿费每日上限为 1500 元。"}],
        "员工出差住宿费每日上限为 1500 元。",
        require_citation=True,
    )
    assert fullwidth["passed"]
    assert compact["passed"]
    assert grouped["passed"]


def test_irrelevant_only_is_supported_by_cited_annual_leave_text() -> None:
    result = _check("irrelevant-only")
    assert result["passed"]


def test_invalid_citation_does_not_run_claim_checks() -> None:
    result = _check("invalid-citation")
    assert not result["passed"]
    assert result["issues"] == ["invalid_citation", "missing_citation"]


def test_negation_and_approval_synonyms_pass() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    answers = (
        "员工出差住宿费每日上限 500 元，未经批准不允许报销。[1]",
        "没有批准不允许报销。[1]",
        "未经批准不准报销住宿费。[1]",
        "员工出差住宿费每日上限 500 元，经领导批准可以报销。[1]",
        "经部门批准后可以报销。[1]",
        "批准后可以报销。[1]",
        "经批准可以报销。[1]",
        "未经批准不得报销。[1]",
        "没有批准不能报销。[1]",
    )
    for answer in answers:
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (answer, result)
    flipped = validate_answer(
        "员工出差未经批准可以报销住宿费。[1]", citations, _LODGING, require_citation=True
    )
    assert not flipped["passed"] and "negation_flip" in flipped["issues"]


def test_polarity_is_bound_to_the_same_clause_and_behavior() -> None:
    lodging_and_traffic = [
        {"index": 1, "text": _LODGING},
        {"index": 2, "text": _TRAFFIC},
    ]
    combined = validate_answer(
        "员工出差住宿费每日上限为 500 元，未经批准不得报销；"
        "市内交通补贴每日上限为 800 元，可以凭票据报销。[1][2]",
        lodging_and_traffic,
        f"{_LODGING}\n{_TRAFFIC}",
        require_citation=True,
    )
    late = "迟到超过30分钟按旷工处理，迟到不得申诉。"
    consult = validate_answer(
        "迟到超过30分钟按旷工处理，可以向人事部咨询。[1]",
        [{"index": 1, "text": late}],
        late,
        require_citation=True,
    )
    assert combined["passed"], combined
    assert consult["passed"], consult


def test_multi_citation_facts_bind_to_matching_clause_object() -> None:
    citations = [
        {"index": 1, "text": _LODGING},
        {"index": 2, "text": _TRAFFIC},
    ]
    leaked = validate_answer(
        "员工出差住宿费每日上限为 800 元，未经批准不得报销。[1][2]",
        citations,
        f"{_LODGING}\n{_TRAFFIC}",
        require_citation=True,
    )
    legal = validate_answer(
        "员工出差住宿费每日上限为 500 元，未经批准不得报销；市内交通补贴每日上限为 800 元。[1][2]",
        citations,
        f"{_LODGING}\n{_TRAFFIC}",
        require_citation=True,
    )
    assert not leaked["passed"], leaked
    assert legal["passed"], legal


def test_comparison_direction_is_local_to_each_fact() -> None:
    overtime = "加班工资不得低于当地最低工资的 150%。"
    lodging_first = [
        {"index": 1, "text": _LODGING},
        {"index": 2, "text": overtime},
    ]
    overtime_first = [
        {"index": 1, "text": overtime},
        {"index": 2, "text": _LODGING},
    ]
    forward = "加班工资不得低于当地最低工资的 150%，住宿费每日上限为 500 元。[1][2]"
    reverse = "住宿费每日上限为 500 元，加班工资不得低于当地最低工资的 150%。[1][2]"
    for citations in (lodging_first, overtime_first):
        for answer in (forward, reverse):
            result = validate_answer(
                answer, citations, f"{_LODGING}\n{overtime}", require_citation=True
            )
            assert result["passed"], (citations, answer, result)


def test_unconditional_reimburse_synonyms_are_missing_condition() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    for answer in ("员工出差住宿费可报销。[1]", "员工出差住宿费无需批准即可报销。[1]"):
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (answer, result)
        assert "missing_condition" in result["issues"]
    for answer in (
        "经批准可以报销。[1]",
        "未经批准不得报销。[1]",
        "没有批准不能报销。[1]",
    ):
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (answer, result)


def test_unapproved_phrases_are_not_treated_as_granted() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "未经领导批准可以报销",
        "未经部门批准可以报销",
        "未经公司审批可以报销",
        "未得到批准可以报销",
        "没有经过批准可以报销",
        "没经批准可以报销",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


def test_granted_approval_synonyms_pass() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "获得批准可以报销",
        "已获批准可以报销",
        "需要批准才可报销",
        "须批准才可报销",
        "批准之后可以报销",
        "得到领导批准可以报销",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (answer, result)


def test_bare_ke_and_neng_permission_are_detected() -> None:
    late = "迟到超过30分钟按旷工处理，迟到不得申诉。"
    lodging = [{"index": 1, "text": _LODGING}]
    blocked = (
        ("迟到超过30分钟按旷工处理，迟到可申诉。[1]", [{"index": 1, "text": late}], late),
        ("迟到超过30分钟按旷工处理，迟到能申诉。[1]", [{"index": 1, "text": late}], late),
        ("员工出差住宿费能报销。[1]", lodging, _LODGING),
        ("员工出差未经批准能报销住宿费。[1]", lodging, _LODGING),
    )
    for answer, citations, context in blocked:
        result = validate_answer(answer, citations, context, require_citation=True)
        assert not result["passed"], (answer, result)
    safe_answers = (
        "员工出差住宿费每日上限为 500 元，可能需要说明。[1]",
        "住宿费能力说明每日上限为 500 元，未经批准不得报销。[1]",
        "员工出差住宿费可靠票据每日上限为 500 元，未经批准不得报销。[1]",
    )
    for answer in safe_answers:
        safe = validate_answer(answer, lodging, _LODGING, require_citation=True)
        assert safe["passed"], (answer, safe)


def test_comma_separated_multi_object_answer_passes() -> None:
    citations = [
        {"index": 1, "text": _LODGING},
        {"index": 2, "text": _TRAFFIC},
    ]
    result = validate_answer(
        "员工出差住宿费每日上限为 500 元，未经批准不得报销，"
        "市内交通补贴每日上限为 800 元，允许凭票据报销。[1][2]",
        citations,
        f"{_LODGING}\n{_TRAFFIC}",
        require_citation=True,
    )
    assert result["passed"], result


def test_dunhao_and_qie_cross_clause_amounts_are_rejected() -> None:
    citations = [
        {"index": 1, "text": _LODGING},
        {"index": 2, "text": _TRAFFIC},
    ]
    blocked = (
        "住宿费每日上限为 800 元且市内交通补贴每日上限为 800 元。[1][2]",
        "住宿费每日上限为 800 元、市内交通补贴每日上限为 800 元。[1][2]",
        "住宿费每日上限为 800 元且市内交通补贴凭票据报销。[1][2]",
    )
    for answer in blocked:
        result = validate_answer(
            answer, citations, f"{_LODGING}\n{_TRAFFIC}", require_citation=True
        )
        assert not result["passed"], (answer, result)
    legal = validate_answer(
        "住宿费每日上限为 500 元且市内交通补贴每日上限为 800 元。[1][2]",
        citations,
        f"{_LODGING}\n{_TRAFFIC}",
        require_citation=True,
    )
    assert legal["passed"], legal


def test_day_and_tian_duration_units_are_equivalent() -> None:
    source = "报销须在费用发生后 30 日内提交。"
    result = validate_answer(
        "报销须在费用发生后 30 天内提交。[1]",
        [{"index": 1, "text": source}],
        source,
        require_citation=True,
    )
    workday = validate_answer(
        "请假须提前 3 天申请。[1]",
        [{"index": 1, "text": "请假须提前 3 个工作日申请。"}],
        "请假须提前 3 个工作日申请。",
        require_citation=True,
    )
    assert result["passed"], result
    assert not workday["passed"]


def test_spaced_article_and_page_numbers_are_not_facts() -> None:
    source = "第1条 员工出差住宿费每日上限为 500 元，未经批准不得报销。"
    citations = [{"index": 1, "text": source}]
    article = validate_answer(
        "根据第 1 条，员工出差住宿费每日上限为 500 元，未经批准不得报销。[1]",
        citations,
        source,
        require_citation=True,
    )
    page = validate_answer(
        "员工出差住宿费每日上限为 500 元，未经批准不得报销，详见第 2 页。[1]",
        citations,
        source,
        require_citation=True,
    )
    compact = validate_answer(
        "根据第1 条，员工出差住宿费每日上限为 500 元，未经批准不得报销。[1]",
        citations,
        source,
        require_citation=True,
    )
    assert article["passed"], article
    assert page["passed"], page
    assert compact["passed"], compact


def test_require_citation_false_skips_fact_rules() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    fallback = (
        "未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文：\n"
        f"- 《合成制度》：{_LODGING} [1]"
    )
    assert validate_answer(fallback, citations, _LODGING, require_citation=False)["passed"]
    assert validate_answer("你好！", [], "", require_citation=False)["passed"]
    ungrounded = validate_answer("罚款 500 元。", citations, _LODGING, require_citation=False)
    assert ungrounded["passed"]


def test_chinese_numerals_and_units_accept_semantically_equal_formats() -> None:
    cases = (
        ("员工出差住宿费每日上限为五百元，未经批准不得报销。[1]", _LODGING),
        (
            "员工出差住宿费每日上限为 0.5 万元。[1]",
            "员工出差住宿费每日上限为 5000 元。",
        ),
        (
            "员工出差住宿费每日上限为五千元。[1]",
            "员工出差住宿费每日上限为 0.5 万元。",
        ),
        ("公积金缴存比例为百分之十二。[1]", "公积金缴存比例为 12%。"),
        ("公积金缴存比例为 12%。[1]", "公积金缴存比例为百分之十二。"),
        ("公积金缴存比例为百分之百。[1]", "公积金缴存比例为 100%。"),
        ("公积金缴存比例为百分百。[1]", "公积金缴存比例为 100%。"),
        ("公积金缴存比例为百分之三点五。[1]", "公积金缴存比例为 3.5%。"),
        ("请假须提前三个工作日申请。[1]", "请假须提前 3 个工作日申请。"),
        ("报销须在费用发生后三十天内提交。[1]", "报销须在费用发生后 30 日内提交。"),
        ("请假须提前 3 天申请。[1]", "请假须提前 3 个自然日申请。"),
        ("请假须提前 3 个自然日申请。[1]", "请假须提前 3 天申请。"),
    )
    for answer, source in cases:
        result = validate_answer(
            answer, [{"index": 1, "text": source}], source, require_citation=True
        )
        assert result["passed"], (answer, source, result)


def test_chinese_numerals_still_reject_wrong_values_units_and_day_types() -> None:
    cases = (
        (
            "员工出差住宿费每日上限为八百元，未经批准不得报销。[1]",
            _LODGING,
        ),
        ("公积金缴存比例为百分之八。[1]", "公积金缴存比例为 12%。"),
        (
            "员工出差住宿费每日上限为 50 万元。[1]",
            "员工出差住宿费每日上限为 50 元。",
        ),
        ("请假须提前三个自然日申请。[1]", "请假须提前 3 个工作日申请。"),
        ("请假须提前三天申请。[1]", "请假须提前 3 个工作日申请。"),
    )
    for answer, source in cases:
        result = validate_answer(
            answer, [{"index": 1, "text": source}], source, require_citation=True
        )
        assert not result["passed"], (answer, source, result)


def test_ordinal_and_demonstrative_chinese_numerals_are_not_facts() -> None:
    source = "员工出差住宿费每日上限为 500 元，未经批准不得报销。"
    for prefix in ("第一个月", "某一天", "那一天"):
        answer = f"{prefix}住宿费每日上限为 500 元，未经批准不得报销。[1]"
        result = validate_answer(
            answer, [{"index": 1, "text": source}], source, require_citation=True
        )
        assert result["passed"], (answer, result)
