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
        "不经批准可以报销",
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


def test_six_approval_synonym_rewrites_pass() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "审批通过后可以报销",
        "已通过审批可以报销",
        "已完成审批可以报销",
        "审批同意后可以报销",
        "需领导批准可以报销",
        "有领导批准可以报销",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (phrase, result)


def test_reversed_and_omitted_approval_conditions_still_blocked() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "未经批准可以报销",
        "未经领导批准可以报销",
        "未经公司审批可以报销",
        "审批未通过可以报销",
        "可以报销",
        "无需批准即可报销",
        "无需领导批准即可报销",
        "不需领导批准即可报销",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (phrase, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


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


def _check_source(answer: str, source: str) -> dict:
    return validate_answer(answer, [{"index": 1, "text": source}], source, require_citation=True)


def test_single_citation_does_not_lend_numbers_across_clauses() -> None:
    source = "住宿费每日上限为 500 元。市内交通补贴每日上限为 800 元。"
    comma_source = "住宿费每日上限为 500 元，市内交通补贴每日上限为 800 元。"
    leaked = _check_source("住宿费每日上限为 800 元。[1]", source)
    comma_leaked = _check_source("住宿费每日上限为 800 元。[1]", comma_source)
    wrong_wan = _check_source("住宿费每日上限为 0.08 万元。[1]", source)
    legal = _check_source("住宿费每日上限为 500 元；市内交通补贴每日上限为 800 元。[1]", source)
    assert not leaked["passed"], leaked
    assert not comma_leaked["passed"], comma_leaked
    assert not wrong_wan["passed"], wrong_wan
    assert legal["passed"], legal


def test_period_bounds_are_bound_to_the_same_object() -> None:
    source = "住宿费每日上限为 500 元，每周上限为 3500 元。"
    daily = _check_source("住宿费每日上限为 500 元。[1]", source)
    weekly = _check_source("住宿费每周上限为 3500 元。[1]", source)
    daily_swapped = _check_source("住宿费每日上限为 3500 元。[1]", source)
    weekly_swapped = _check_source("住宿费每周上限为 500 元。[1]", source)
    assert daily["passed"], daily
    assert weekly["passed"], weekly
    assert not daily_swapped["passed"], daily_swapped
    assert not weekly_swapped["passed"], weekly_swapped


def test_actual_dates_are_compared_as_whole_dates() -> None:
    source = "本制度自6月30日起生效，至12月15日终止。"
    swapped = _check_source("本制度自6月15日起生效，至12月30日终止。[1]", source)
    same = _check_source("本制度自6月30日起生效，至12月15日终止。[1]", source)
    year_changed = _check_source(
        "本制度自2025年6月30日起生效。[1]", "本制度自2025年6月15日起生效。"
    )
    year_same = _check_source("本制度自2025年6月30日起生效。[1]", "本制度自2025年6月30日起生效。")
    assert not swapped["passed"], swapped
    assert same["passed"], same
    assert not year_changed["passed"], year_changed
    assert year_same["passed"], year_same


def test_chinese_year_dates_are_compared() -> None:
    source = "本制度自二〇二五年起生效。"
    changed = _check_source("本制度自二〇二六年起生效。[1]", source)
    same = _check_source("本制度自二〇二五年起生效。[1]", source)
    assert not changed["passed"], changed
    assert same["passed"], same


def test_direction_markers_and_range_endpoints_are_checked() -> None:
    below = _check_source(
        "加班工资为最低工资的150%以下。[1]",
        "加班工资不得低于当地最低工资的150%。",
    )
    reversed_bound = _check_source(
        "住宿费每日不高于 500 元。[1]",
        "住宿费每日高于 500 元。",
    )
    same_bound = _check_source(
        "住宿费每日不高于 500 元。[1]",
        "住宿费每日不超过 500 元。",
    )
    range_changed = _check_source(
        "住宿费标准为五百至八百元。[1]",
        "住宿费标准为六百至八百元。",
    )
    range_upper_changed = _check_source(
        "住宿费标准为六百至七百元。[1]",
        "住宿费标准为六百至八百元。",
    )
    range_same = _check_source(
        "住宿费标准为六百至八百元。[1]",
        "住宿费标准为 600 至 800 元。",
    )
    assert not below["passed"], below
    assert not reversed_bound["passed"], reversed_bound
    assert same_bound["passed"], same_bound
    assert not range_changed["passed"], range_changed
    assert not range_upper_changed["passed"], range_upper_changed
    assert range_same["passed"], range_same


def test_chinese_decimal_amounts_and_mixed_percentages() -> None:
    wrong_decimal = _check_source("住宿费每日上限为零点零八万元。[1]", "住宿费每日上限为 500 元。")
    source_decimal = _check_source("住宿费每日上限为 5000 元。[1]", "住宿费每日上限为零点五万元。")
    truncated = _check_source("比例为百分之1点五。[1]", "比例为 1%。")
    mixed_same = _check_source("比例为百分之1点五。[1]", "比例为 1.5%。")
    shorthand = _check_source("住宿费标准为 550 元。[1]", "住宿费标准为五百五元。")
    shorthand_wrong = _check_source("住宿费标准为 505 元。[1]", "住宿费标准为五百五元。")
    assert not wrong_decimal["passed"], wrong_decimal
    assert source_decimal["passed"], source_decimal
    assert not truncated["passed"], truncated
    assert mixed_same["passed"], mixed_same
    assert shorthand["passed"], shorthand
    assert not shorthand_wrong["passed"], shorthand_wrong


def test_every_and_shared_chinese_durations_are_checked() -> None:
    every_changed = _check_source(
        "请假员工每三天提交一次申请。[1]",
        "请假员工每两天提交一次申请。",
    )
    every_same = _check_source(
        "请假员工每两天提交一次申请。[1]",
        "请假员工每两天提交一次申请。",
    )
    workday_changed = _check_source(
        "请假员工每四个工作日提交一次申请。[1]",
        "请假员工每三个工作日提交一次申请。",
    )
    shared_changed = _check_source("共有四天。[1]", "共有三天。")
    shared_same = _check_source("共有三天。[1]", "共有三天。")
    assert not every_changed["passed"], every_changed
    assert every_same["passed"], every_same
    assert not workday_changed["passed"], workday_changed
    assert not shared_changed["passed"], shared_changed
    assert shared_same["passed"], shared_same


def test_common_words_are_not_mistaken_for_quantities() -> None:
    unified = _check_source(
        "请假材料须按统一日期提交。[1]",
        "请假材料须按统一指定的日期提交。",
    )
    unit_word = _check_source(
        "住宿费以万元为单位，每日上限为 500 元。[1]",
        "住宿费每日上限为 500 元。",
    )
    unit_word_source = _check_source(
        "住宿费每日上限为 500 元。[1]",
        "住宿费以万元为单位，每日上限为 500 元。",
    )
    assert unified["passed"], unified
    assert unit_word["passed"], unit_word
    assert unit_word_source["passed"], unit_word_source


def test_non_integer_wan_conversion_is_exact() -> None:
    same = _check_source("住宿费标准为 350 元。[1]", "住宿费标准为 0.035 万元。")
    chinese_same = _check_source("住宿费标准为 350 元。[1]", "住宿费标准为零点零三五万元。")
    wrong = _check_source("住宿费标准为 350.1 元。[1]", "住宿费标准为 0.035 万元。")
    assert same["passed"], same
    assert chinese_same["passed"], chinese_same
    assert not wrong["passed"], wrong


def test_approval_temporal_and_alternative_qualifiers_are_blocked() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "审批通过前可以报销",
        "审批通过之前可以报销",
        "审批通过与否都可以报销",
        "无需等审批通过可以报销",
        "批准前可以报销",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (phrase, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


def test_non_granting_approval_phrases_are_blocked() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "只需提交审批即可报销",
        "有审批记录即可报销",
        "有权审批的领导可以报销",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (phrase, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


def test_approval_condition_is_bound_to_action_and_clause() -> None:
    cases = (
        (
            "出差申请须审批。住宿费一律不得报销。",
            "审批通过后可以报销住宿费。[1]",
        ),
        (
            "未经批准不得报销。迟到不得申诉。",
            "审批通过后可以申诉迟到记录。[1]",
        ),
    )
    for source, answer in cases:
        result = _check_source(answer, source)
        assert not result["passed"], (source, answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


def test_approval_condition_with_chinese_comma_passes() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    answers = (
        "员工出差住宿费审批通过后，可以报销。[1]",
        "员工出差住宿费每日上限为 500 元，需领导批准，方可报销。[1]",
    )
    for answer in answers:
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (answer, result)


def test_bare_ke_with_complement_is_blocked_as_missing_condition() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    answers = (
        "员工出差住宿费可凭发票报销。[1]",
        "员工出差住宿费可按标准报销。[1]",
    )
    for answer in answers:
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


def test_mixed_refusal_without_citation_is_blocked_by_rules() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    mixed = validate_answer(
        "资料中没有找到相关规定，未经批准可以报销住宿费。",
        citations,
        _LODGING,
        require_citation=True,
    )
    pure = validate_answer("资料中没有找到相关规定。", citations, _LODGING, require_citation=True)
    assert not mixed["passed"] and "missing_citation" in mixed["issues"]
    assert pure["passed"]


def test_reversed_or_alternative_approval_does_not_satisfy_condition() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    blocked = (
        "员工出差住宿费可以先报销再经领导批准。[1]",
        "员工出差住宿费报销后经领导批准。[1]",
        "员工出差住宿费先报销后审批。[1]",
        "员工出差住宿费无论审批通过还是驳回均可报销。[1]",
        "员工出差住宿费不论审批是否通过都可以报销。[1]",
    )
    for answer in blocked:
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]
    approved_first = validate_answer(
        "员工出差住宿费先经领导批准再报销。[1]", citations, _LODGING, require_citation=True
    )
    assert approved_first["passed"], approved_first


def test_submission_and_process_wording_are_not_granted_approval() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    blocked = (
        "员工出差住宿费经提交审批即可报销。[1]",
        "员工出差住宿费经申请审批即可报销。[1]",
        "员工出差住宿费有领导批准的流程即可报销。[1]",
        "员工出差住宿费有领导批准的流程可以报销。[1]",
    )
    for answer in blocked:
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]


def test_approval_condition_does_not_leak_across_clauses_or_objects() -> None:
    cases = (
        ("出差须审批，住宿费一律不得报销。", "审批通过后可以报销住宿费。[1]"),
        ("出差须审批，不得报销住宿费。", "审批通过后可以报销住宿费。[1]"),
        (
            "住宿费未经批准不得报销，市内交通费一律不得报销。",
            "经批准可以报销市内交通费。[1]",
        ),
        ("须经领导批准。迟到不得申诉。", "经领导批准可以申诉迟到记录。[1]"),
    )
    for source, answer in cases:
        result = _check_source(answer, source)
        assert not result["passed"], (source, answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]
    split_source = "住宿费未经批准不得报销，市内交通费可凭发票报销。"
    for answer in (
        "经批准可以报销住宿费，市内交通费凭发票报销。[1]",
        "经批准可以报销住宿费，市内交通费可凭发票报销。[1]",
    ):
        result = _check_source(answer, split_source)
        assert result["passed"], (answer, result)


def test_answer_approval_condition_merges_only_with_compatible_subject() -> None:
    wrong_subject = _check_source(
        "市内交通费经审批通过后，住宿费可以报销。[1]",
        "员工出差住宿费须经领导批准后方可报销。",
    )
    assert not wrong_subject["passed"], wrong_subject
    assert (
        "missing_condition" in wrong_subject["issues"] or "negation_flip" in wrong_subject["issues"]
    )
    citations = [{"index": 1, "text": _LODGING}]
    for answer in (
        "员工出差住宿费审批通过后，凭发票，可以报销。[1]",
        "员工出差住宿费审批通过后凭发票可以报销。[1]",
        "员工出差住宿费经审批通过后，凭正规发票，可以报销。[1]",
        "报销申请审批通过后，可以报销住宿费。[1]",
        "报销申请经审批通过后，可以报销住宿费。[1]",
    ):
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (answer, result)


def test_long_or_modal_free_reimburse_grants_still_need_condition() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    blocked = (
        "员工出差住宿费可凭正规增值税发票报销。[1]",
        "员工出差住宿费凭发票报销。[1]",
        "员工出差住宿费凭正规增值税发票报销。[1]",
        "员工出差住宿费按标准报销。[1]",
        "员工出差住宿费凭发票予以报销。[1]",
        "员工出差住宿费予以报销。[1]",
    )
    for answer in blocked:
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert not result["passed"], (answer, result)
        assert "negation_flip" in result["issues"] or "missing_condition" in result["issues"]
    approved = validate_answer(
        "员工出差住宿费经领导批准后，凭正规增值税发票报销。[1]",
        citations,
        _LODGING,
        require_citation=True,
    )
    assert approved["passed"], approved


def test_positive_approval_evidence_rejects_unapproved_claim() -> None:
    source = "员工出差住宿费经领导批准后方可报销。"
    for answer in (
        "员工出差住宿费未经批准可以报销。[1]",
        "员工出差住宿费未经批准也可以报销。[1]",
        "员工出差住宿费审批未通过可以报销。[1]",
        "员工出差住宿费未获批准可以报销。[1]",
    ):
        result = _check_source(answer, source)
        assert not result["passed"], (answer, result)
        assert "missing_condition" in result["issues"] or "negation_flip" in result["issues"]
    consistent = _check_source("员工出差住宿费未经批准不得报销。[1]", source)
    assert consistent["passed"], consistent


def test_postpositioned_necessary_condition_is_extracted() -> None:
    for source in (
        "员工可以报销住宿费，但必须获得领导批准。",
        "员工可以报销住宿费，必须获得领导批准。",
        "员工可以报销住宿费，须经领导批准。",
        "员工可以报销住宿费，并须获得领导批准。",
    ):
        omitted = _check_source("员工可以报销住宿费。[1]", source)
        assert not omitted["passed"], (source, omitted)
        assert "missing_condition" in omitted["issues"], (source, omitted)
    kept = _check_source(
        "员工可以报销住宿费，但必须获得领导批准。[1]",
        "员工可以报销住宿费，但必须获得领导批准。",
    )
    assert kept["passed"], kept


def test_six_approval_synonym_rewrites_pass_with_chinese_comma() -> None:
    citations = [{"index": 1, "text": _LODGING}]
    phrases = (
        "审批通过后",
        "已通过审批",
        "已完成审批",
        "审批同意后",
        "需领导批准",
        "有领导批准",
    )
    for phrase in phrases:
        answer = f"员工出差住宿费每日上限为 500 元，{phrase}，可以报销。[1]"
        result = validate_answer(answer, citations, _LODGING, require_citation=True)
        assert result["passed"], (phrase, result)
