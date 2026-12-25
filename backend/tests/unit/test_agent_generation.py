"""生成相关的纯函数：上下文组装、答案校验、提示词解析、RRF 融合。"""

from __future__ import annotations

from tests.support.fake_agent import make_hit

from rag_agent.rag.generation.context import assemble_context, extractive_fallback
from rag_agent.rag.generation.prompts import (
    NO_EVIDENCE_REPLY,
    extract_json,
    is_pure_refusal,
    is_refusal,
    parse_intent,
    parse_rewrite,
)
from rag_agent.rag.generation.validation import validate_answer
from rag_agent.rag.retrieval.retrievers import rrf_merge
from rag_agent.rag.retrieval.search import fuse_hits

# ---- 上下文 ----


def test_assemble_context_numbers_chunks_and_builds_citations() -> None:
    context, citations = assemble_context([make_hit(1), make_hit(2)])
    assert context.startswith("[1] 《制度1》 第1条（第 1 页）\n")
    assert "\n\n[2] 《制度2》 第2条" in context
    assert [c["index"] for c in citations] == [1, 2]
    assert citations[0]["chunk_id"] == "doc1:0" and citations[0]["article_no"] == "第1条"


def test_assemble_context_respects_budget_but_keeps_one() -> None:
    hits = [make_hit(i, text="字" * 300) for i in range(1, 6)]
    _, citations = assemble_context(hits, max_chars=700)
    assert len(citations) == 2
    _, only = assemble_context([make_hit(1, text="字" * 5000)], max_chars=500)
    assert len(only) == 1 and len(only[0]["text"]) < 500 and only[0]["text"].endswith("…")


def test_extractive_fallback_lists_citations_with_markers() -> None:
    _, citations = assemble_context([make_hit(i) for i in range(1, 6)])
    text = extractive_fallback(citations, "标题")
    assert text.splitlines()[0] == "标题"
    assert len(text.splitlines()) == 4  # 标题 + 最多 3 条
    assert "[1]" in text and "[3]" in text and "[4]" not in text


# ---- 校验 ----


def _ctx() -> tuple[str, list[dict]]:
    return assemble_context([make_hit(1), make_hit(2)])


def test_validate_passes_with_valid_citations() -> None:
    context, citations = _ctx()
    result = validate_answer(
        "迟到超过30分钟按旷工处理 [1][2]。", citations, context, require_citation=True
    )
    assert result["passed"] and result["cited"] == [1, 2] and not result["warnings"]


def test_validate_flags_missing_invalid_and_empty() -> None:
    context, citations = _ctx()
    assert validate_answer("按旷工处理。", citations, context, require_citation=True)["issues"] == [
        "missing_citation"
    ]
    assert validate_answer("按旷工处理 [5]。", citations, context, require_citation=True)[
        "issues"
    ] == ["invalid_citation", "missing_citation"]
    assert validate_answer("  ", citations, context, require_citation=False)["issues"] == [
        "empty_answer"
    ]


def test_validate_does_not_require_citation_for_refusal_or_chitchat() -> None:
    context, citations = _ctx()
    assert validate_answer("资料中没有找到相关规定。", citations, context, require_citation=True)[
        "passed"
    ]
    assert validate_answer("你好！", [], "", require_citation=False)["passed"]


def test_validate_rejects_ungrounded_amount_not_in_cited_source() -> None:
    context, citations = _ctx()
    result = validate_answer(
        "1. 迟到超过30分钟按旷工处理 [1]。\n2. 迟到超过30分钟按旷工处理，罚款 500 元 [1]。",
        citations,
        context,
        require_citation=True,
    )
    assert not result["passed"]
    assert result["issues"]
    assert "ungrounded_numbers" in result["issues"]
    assert result["ungrounded_numbers"] == ["500"]  # 30 在资料里，列表序号 1. 2. 与 [n] 不算


# ---- 提示词解析 ----


def test_extract_json_and_parse_intent() -> None:
    assert extract_json('```json\n{"intent": "chitchat"}\n```') == {"intent": "chitchat"}
    assert extract_json("没有 json") is None
    assert parse_intent('好的：{"intent": "out_of_scope"}') == "out_of_scope"
    assert parse_intent("knowledge_qa") == "knowledge_qa"
    assert parse_intent('{"intent": "dance"}') is None


def test_parse_rewrite_falls_back_when_output_is_unusable() -> None:
    assert parse_rewrite('"加班的规定"\n补充说明', "那加班呢") == "加班的规定"
    assert parse_rewrite("改写后的查询：加班的规定", "那加班呢") == "加班的规定"
    assert parse_rewrite("", "那加班呢") == "那加班呢"
    assert parse_rewrite("x" * 500, "那加班呢") == "那加班呢"
    assert is_refusal("知识库中没有相关内容") and not is_refusal("按旷工处理")


def test_is_pure_refusal_accepts_refusal_and_clarification_only() -> None:
    assert is_pure_refusal(NO_EVIDENCE_REPLY)
    assert is_pure_refusal("资料中没有找到相关规定。")
    assert is_pure_refusal("抱歉，知识库中没有相关内容，请补充具体制度名称。")
    assert is_pure_refusal("资料中没有找到报销相关规定。")
    assert not is_pure_refusal("按旷工处理")


def test_is_pure_refusal_rejects_refusal_with_substantive_claims() -> None:
    mixed = (
        "资料中没有找到相关规定，但经批准可以报销住宿费。[1]",
        "资料中没有找到相关规定，但住宿费每日上限为 500 元。[1]",
        "知识库中没有找到相关规定，但可以申诉。[1]",
        "资料中没有找到相关规定但经批准可以报销住宿费。[1]",
        "资料中没有找到相关规定，未经批准不得报销。",
    )
    for answer in mixed:
        assert not is_pure_refusal(answer), answer


def test_is_pure_refusal_rejects_assertion_after_guidance_prefix_and_contrast() -> None:
    mixed = (
        "没有找到相关规定。建议按照每天 500 元的标准报销[1]。",
        "没有找到相关规定。病假计入考勤。",
        "没有找到相关规定但按旷工处理。",
    )
    for answer in mixed:
        assert not is_pure_refusal(answer), answer


def test_is_pure_refusal_accepts_refusals_mentioning_topics_and_quantifiers() -> None:
    pure = (
        "资料中没有找到与请假审批有关的规定。",
        "资料中没有找到住宿费的每日上限。",
        "无法从资料判断是否可以请假。",
    )
    for answer in pure:
        assert is_pure_refusal(answer), answer


def test_is_pure_refusal_rejects_unrecognized_connector_or_advice() -> None:
    mixed = (
        "资料中没有找到相关规定因此员工可以直接报销住宿费。",
        "资料中没有找到相关规定，所以员工可以直接报销住宿费。",
        "资料中没有找到相关规定。因此员工可以直接报销住宿费。",
        "没有找到相关规定但按违纪处理。",
        "没有找到相关规定，但是按违纪处理。",
        "没有找到相关规定。请确认结果为免赔。",
        "没有找到相关规定，请确认是否可以免赔。",
        "没有找到相关规定，请按照每天500元报销。",
        "没有找到相关规定，无法报销住宿费。",
    )
    for answer in mixed:
        assert not is_pure_refusal(answer), answer


def test_is_pure_refusal_accepts_uncertainty_and_meta_requests() -> None:
    pure = (
        "没有找到相关规定。但无法确定能否报销住宿费。",
        "没有找到相关规定。请提供有关请假审批的制度名称。",
        "资料中没有找到请假审批、3天期限相关的规定。",
        "资料中没有找到相关规定。无法确定员工出差住宿费每日上限。[1]",
        "没有找到相关规定。无法判断员工出差住宿费每日上限。",
        "没有找到相关规定。请补充具体制度名称、场景。",
        "没有找到相关规定，无法确定能否报销住宿费。",
    )
    for answer in pure:
        assert is_pure_refusal(answer), answer


def test_validate_refusal_and_uncertainty_cases_need_no_citation() -> None:
    context, citations = _ctx()
    pure_uncertain = validate_answer(
        "没有找到相关规定。但无法确定能否报销住宿费。",
        citations,
        context,
        require_citation=True,
    )
    mixed = validate_answer(
        "资料中没有找到相关规定因此员工可以直接报销住宿费。",
        citations,
        context,
        require_citation=True,
    )
    assert pure_uncertain["passed"], pure_uncertain
    assert not mixed["passed"] and "missing_citation" in mixed["issues"], mixed


# ---- 融合 ----


def test_rrf_merge_uses_one_based_rank_and_keeps_routes() -> None:
    merged = rrf_merge({0: [("a", 0.9), ("b", 0.5)], 1: [("b", 7.0), ("c", 1.0)]})
    ids = [item[0] for item in merged]
    assert ids == ["b", "a", "c"]  # b 在两路都有
    score_b, routes_b = merged[0][1], merged[0][2]
    assert abs(score_b - (1 / 62 + 1 / 61)) < 1e-9
    assert routes_b == {0: (2, 0.5), 1: (1, 7.0)}


def test_fuse_hits_merges_routes_and_limits_top_k() -> None:
    dense = [make_hit(1, vector=0.9, bm25=None), make_hit(2, vector=0.8, bm25=None)]
    sparse = [make_hit(2, vector=None, bm25=9.0), make_hit(3, vector=None, bm25=4.0)]
    fused = fuse_hits(dense, sparse, top_k=2)
    assert [h["chunk_id"] for h in fused] == ["doc2:0", "doc1:0"]
    both = fused[0]
    assert (both["vector_rank"], both["vector_score"]) == (2, 0.8)
    assert (both["bm25_rank"], both["bm25_score"]) == (1, 9.0)
    assert fused[1]["bm25_rank"] is None
