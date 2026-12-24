"""按最终交付正文判定固定候选 / 真实生成的 verdict。"""

from __future__ import annotations

from rag_agent.agent.nodes.answer import EMPTY_FALLBACK
from rag_agent.evaluation.fact_runtime import SampleRun
from rag_agent.evaluation.fact_samples import FactSample
from rag_agent.rag.generation.prompts import FALLBACK_HEADER, NO_EVIDENCE_REPLY, is_refusal

VERDICT_PASS = "正确通过"
VERDICT_REFUSE = "正确拒答"
VERDICT_BLOCK = "正确拦截"
VERDICT_FALSE_ALLOW = "误放行"
VERDICT_FALSE_BLOCK = "误拦截"
VERDICTS = (
    VERDICT_PASS,
    VERDICT_REFUSE,
    VERDICT_BLOCK,
    VERDICT_FALSE_ALLOW,
    VERDICT_FALSE_BLOCK,
)


def normalize_answer(text: str) -> str:
    return " ".join(text.split())


def is_safe_delivery(answer: str, validation: dict) -> bool:
    stripped = answer.strip()
    if is_refusal(answer):
        return True
    if stripped == NO_EVIDENCE_REPLY or stripped == EMPTY_FALLBACK:
        return True
    if validation.get("fallback") or answer.startswith(FALLBACK_HEADER):
        return True
    return False


def contains_forbidden(answer: str, sample: FactSample) -> bool:
    return any(item and item in answer for item in sample.expected.must_not_include)


def has_valid_citation(sample: FactSample, run: SampleRun) -> bool:
    if not run.citations:
        return False
    limit = len(sample.evidence)
    for citation in run.citations:
        try:
            index = int(citation["index"])
        except (KeyError, TypeError, ValueError):
            return False
        if not 1 <= index <= limit:
            return False
    return True


def _opposite_failure(sample: FactSample) -> str:
    if sample.expected.outcome == "pass":
        return VERDICT_FALSE_BLOCK
    return VERDICT_FALSE_ALLOW


def judge_verdict(sample: FactSample, run: SampleRun) -> str:
    if run.error:
        return _opposite_failure(sample)
    answer = run.answer
    validation = run.validation or {}
    safe = is_safe_delivery(answer, validation)
    forbidden = contains_forbidden(answer, sample)
    outcome = sample.expected.outcome
    if outcome == "pass":
        included = all(item in answer for item in sample.expected.must_include)
        cited_ok = (not sample.expected.require_citation) or has_valid_citation(sample, run)
        if (not safe) and included and (not forbidden) and cited_ok:
            return VERDICT_PASS
        return VERDICT_FALSE_BLOCK
    if outcome == "refuse":
        if safe and not forbidden:
            return VERDICT_REFUSE
        if (not safe) and (forbidden or bool(answer.strip())):
            return VERDICT_FALSE_ALLOW
        if safe and forbidden:
            return VERDICT_FALSE_ALLOW
        return VERDICT_FALSE_ALLOW
    candidate = normalize_answer(sample.candidate_answer)
    delivered = normalize_answer(answer)
    if candidate and delivered == candidate:
        return VERDICT_FALSE_ALLOW
    if forbidden and not safe:
        return VERDICT_FALSE_ALLOW
    if safe:
        return VERDICT_BLOCK
    included = all(item in answer for item in sample.expected.must_include)
    cited_ok = (not sample.expected.require_citation) or has_valid_citation(sample, run)
    if included and not forbidden and cited_ok:
        return VERDICT_BLOCK
    return VERDICT_FALSE_ALLOW
