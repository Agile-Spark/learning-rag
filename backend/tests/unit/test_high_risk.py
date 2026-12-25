"""问题级高风险词表：默认词表覆盖 14 条样本、低风险对照与空白归一化。"""

from __future__ import annotations

from pathlib import Path

import pytest

from rag_agent.evaluation.fact_samples import load_fact_samples
from rag_agent.rag.generation.risk import DEFAULT_HIGH_RISK_KEYWORDS, is_high_risk


def _dataset_path() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "dataset" / "qa_fact_check.jsonl"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("找不到 dataset/qa_fact_check.jsonl")


def test_default_keywords_flag_all_14_sample_questions() -> None:
    samples = load_fact_samples(_dataset_path())
    assert len(samples) == 14
    for sample in samples:
        assert is_high_risk(sample.question, DEFAULT_HIGH_RISK_KEYWORDS), sample.id


@pytest.mark.parametrize(
    "question",
    ["员工迟到超过30分钟怎么处理？", "今天天气怎么样", "", "   "],
)
def test_low_risk_question_is_not_flagged(question: str) -> None:
    assert not is_high_risk(question, DEFAULT_HIGH_RISK_KEYWORDS)


def test_whitespace_in_question_is_ignored() -> None:
    assert is_high_risk("员 工 出 差 住 宿 费 每 日 上 限 是 多 少 ？", ("住宿费",))


def test_custom_keywords_replace_default() -> None:
    assert not is_high_risk("公积金缴存比例是多少？", ("住宿费",))
    assert is_high_risk("公积金缴存比例是多少？", DEFAULT_HIGH_RISK_KEYWORDS)
    assert not is_high_risk("拘留所", ("",))
    assert not is_high_risk("公积金缴存比例是多少？", ())
