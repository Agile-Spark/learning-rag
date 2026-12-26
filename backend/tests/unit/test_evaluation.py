"""评测领域：规则分数、裁判解析，以及 worker 的分片选取。"""

from __future__ import annotations

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel
from tests.support.fake_agent import FakeChat, FakeTraces, make_deps
from tests.support.fake_embedder import FakeEmbedder

from rag_agent.agent.authorized import evaluation_context
from rag_agent.agent.nodes.answer import EMPTY_FALLBACK
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.evaluation import (
    answered,
    clarified,
    delivery_kind,
    has_citation,
    judge_correctness,
    refused,
    validation_passed,
)
from rag_agent.evaluation.ragas_eval import (
    GatewayRagasEmbeddings,
    GatewayRagasLLM,
    build_ragas_metrics,
    score_ragas_metric,
)
from rag_agent.models.schemas import ChatMessage, ChatResult
from rag_agent.rag.generation.prompts import FALLBACK_HEADER, NO_EVIDENCE_REPLY
from worker.evaluation.main import (
    INPUT_KEY,
    answered_eval,
    clarified_eval,
    make_target,
    refused_eval,
    select_examples,
)


class JudgeChat:
    def __init__(self, text: str) -> None:
        self.text = text
        self.prompts: list[str] = []
        self.max_tokens: list[int | None] = []

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        self.prompts.append(messages[0].content)
        self.max_tokens.append(max_tokens)
        return ChatResult(text=self.text, model="judge")


@pytest.mark.parametrize("keep_sessions", [False, True])
async def test_evaluation_target_streams_response_and_cleans_session(
    tmp_path, monkeypatch, keep_sessions
) -> None:
    chat = evaluation_context()
    monkeypatch.setattr("worker.evaluation.main.evaluation_context", lambda: chat)

    class Traces(FakeTraces):
        def delete_session(self, session_id: str) -> None:
            self.saved[:] = [item for item in self.saved if item["session_id"] != session_id]

    traces = Traces()
    deps = make_deps(tmp_path, chat=FakeChat(chitchat_answers=["你好。"]), traces=traces)
    runtime = await AgentRuntime.acreate(deps, checkpointer=InMemorySaver())
    try:
        result = await make_target(runtime, keep_sessions=keep_sessions)({INPUT_KEY: "你好"})
        assert result["answer"] == "你好。" and result["error"] == ""
        assert bool(await runtime.ahistory(chat.thread_id)) is keep_sessions
        assert bool(traces.saved) is keep_sessions
    finally:
        await runtime.aclose()


def test_answered_requires_text_and_no_error() -> None:
    assert answered("迟到按旷工处理。").score == 1
    assert answered("  ").score == 0
    failed = answered("有答案", "model_error: timeout")
    assert failed.score == 0 and failed.comment == "model_error: timeout"


def test_answered_excludes_standard_refusal_fallback_and_clarification() -> None:
    refused_score = answered(NO_EVIDENCE_REPLY)
    assert refused_score.score == 0 and refused_score.comment == "refusal"
    assert refused(NO_EVIDENCE_REPLY).score == 1

    assert answered(EMPTY_FALLBACK).score == 0
    assert delivery_kind(EMPTY_FALLBACK) == "refusal"

    fallback = f"{FALLBACK_HEADER}\n- 原文"
    assert answered(fallback).score == 0
    assert delivery_kind(fallback) == "fallback"
    assert refused(fallback).score == 0

    clarify = "请问您要查询哪一项制度？"
    assert answered(clarify).score == 0
    assert clarified(clarify).score == 1
    assert refused(clarify).score == 0


def test_rule_evaluators_report_refusal_as_refused_not_answered() -> None:
    outputs = {"answer": NO_EVIDENCE_REPLY, "error": ""}
    assert answered_eval(outputs) == {"key": "answered", "score": 0.0, "comment": "refusal"}
    assert refused_eval(outputs) == {"key": "refused", "score": 1.0}
    assert clarified_eval(outputs) == {"key": "clarified", "score": 0.0, "comment": "refusal"}


def test_has_citation_and_validation_passed() -> None:
    assert has_citation([{"index": 1}]).score == 1
    assert has_citation([]).score == 0
    assert validation_passed({"passed": True, "fallback": False}).score == 1
    failed = validation_passed({"passed": False, "fallback": True, "issues": ["missing_citation"]})
    assert failed.score == 0 and "missing_citation" in failed.comment


def test_judge_correctness_parses_score_and_clamps() -> None:
    judge = JudgeChat('{"score": 1.4, "reason": "事实一致"}')
    score = judge_correctness(judge, question="迟到？", reference="按旷工", answer="按旷工处理")
    assert score.score == 1.0 and score.comment == "事实一致"
    assert "迟到？" in judge.prompts[0] and "按旷工" in judge.prompts[0]


def test_judge_correctness_empty_answer_skips_model() -> None:
    judge = JudgeChat('{"score": 1, "reason": "不应调用"}')
    score = judge_correctness(judge, question="q", reference="r", answer="  ")
    assert score.score == 0 and score.comment == "没有回答"
    assert judge.prompts == []


def test_judge_correctness_unparseable_has_no_score() -> None:
    score = judge_correctness(JudgeChat("我觉得对"), question="q", reference="r", answer="模型答案")
    assert score.score is None and "无法解析" in score.comment


def test_select_examples_shards_then_limits() -> None:
    items = list(range(10))
    assert select_examples(items, shard=1, shards=3) == [1, 4, 7]
    assert select_examples(items, shard=1, shards=3, offset=1, limit=1) == [4]
    assert select_examples(items, offset=8, limit=5) == [8, 9]


class StatementList(BaseModel):
    statements: list[str]


class FakeMetric:
    def __init__(self, value: float, reason: str = "") -> None:
        self.value = value
        self.reason = reason
        self.calls: list[dict[str, object]] = []

    def score(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        return type("Result", (), {"value": self.value, "reason": self.reason})()


def test_gateway_ragas_llm_parses_structured_json() -> None:
    chat = JudgeChat('{"statements": ["迟到按旷工处理"]}')
    parsed = GatewayRagasLLM(chat).generate("拆出陈述", StatementList)
    assert parsed.statements == ["迟到按旷工处理"]
    assert chat.max_tokens == [None]


def test_score_ragas_metric_skips_empty_answer_and_context() -> None:
    metric = FakeMetric(0.9)
    empty = score_ragas_metric(
        "faithfulness", metric, question="q", answer="  ", contexts=["条文"], reference="r"
    )
    assert empty.score == 0 and empty.comment == "没有回答" and metric.calls == []
    missing = score_ragas_metric(
        "context_recall", metric, question="q", answer="答案", contexts=[], reference="r"
    )
    assert missing.score == 0 and missing.comment == "没有检索上下文" and metric.calls == []


def test_score_ragas_metric_clamps_and_records_reason() -> None:
    metric = FakeMetric(1.4, "上下文支持答案")
    score = score_ragas_metric(
        "faithfulness",
        metric,
        question="迟到怎么处理？",
        answer="按旷工处理",
        contexts=["迟到超过30分钟按旷工半天处理。"],
        reference="按旷工",
    )
    assert score.score == 1.0 and score.comment == "上下文支持答案"
    assert metric.calls[0]["retrieved_contexts"] == ["迟到超过30分钟按旷工半天处理。"]


class FaithfulnessChat:
    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        schema = messages[0].content
        if "verdict" in schema:
            payload = {
                "statements": [
                    {
                        "statement": "迟到超过30分钟按旷工半天处理。",
                        "reason": "上下文支持",
                        "verdict": 1,
                    }
                ]
            }
        else:
            payload = {"statements": ["迟到超过30分钟按旷工半天处理。"]}
        return ChatResult(text=json.dumps(payload, ensure_ascii=False), model="judge")


class RelevancyChat:
    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        return ChatResult(
            text='{"question": "迟到怎么处理？", "noncommittal": 0}',
            model="judge",
        )


def test_faithfulness_scores_through_gateway_llm() -> None:
    metric = build_ragas_metrics(FaithfulnessChat(), FakeEmbedder())["faithfulness"]
    score = score_ragas_metric(
        "faithfulness",
        metric,
        question="迟到怎么处理？",
        answer="迟到超过30分钟按旷工半天处理。",
        contexts=["迟到超过30分钟按旷工半天处理。"],
        reference="按旷工",
    )
    assert score.score == 1.0


def test_answer_relevancy_scores_through_gateway_adapters() -> None:
    metric = build_ragas_metrics(RelevancyChat(), FakeEmbedder())["answer_relevancy"]
    score = score_ragas_metric(
        "answer_relevancy",
        metric,
        question="迟到怎么处理？",
        answer="迟到超过30分钟按旷工半天处理。",
        contexts=[],
        reference="",
    )
    assert score.score is not None and 0.0 <= score.score <= 1.0


def test_gateway_ragas_embeddings_reuse_project_embedder() -> None:
    embedder = FakeEmbedder()
    wrapped = GatewayRagasEmbeddings(embedder)
    text = "迟到超过30分钟按旷工半天处理。"
    assert wrapped.embed_text(text) == embedder.embed([text])[0]
    assert wrapped.embed_texts([text, "另一段"]) == embedder.embed([text, "另一段"])


def test_select_examples_rejects_bad_shard() -> None:
    with pytest.raises(ValueError, match="一起用"):
        select_examples([1, 2], shard=0)
    with pytest.raises(ValueError, match="0 <= shard < shards"):
        select_examples([1, 2], shard=2, shards=2)
