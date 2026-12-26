"""生产语义裁判协议：提示词、三态解析、超时透传与不可用归类。"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from rag_agent.model_gateway.exceptions import ModelUnavailableError
from rag_agent.models.schemas import ChatMessage, ChatResult
from rag_agent.rag.generation.semantic_judge import (
    JUDGE_MARKER,
    JudgeOutcome,
    arun_semantic_judge,
    build_judge_messages,
    cited_passages,
    is_judge_prompt,
    parse_judge_verdict,
    run_semantic_judge,
)


def test_judge_prompt_includes_question_answer_and_only_cited_passages() -> None:
    citations = [
        {"index": 1, "text": "员工休年假须提前一周申请。"},
        {"index": 2, "text": "员工出差住宿费每日上限为 500 元。"},
    ]
    passages = cited_passages(citations, [1])
    assert passages == [(1, "员工休年假须提前一周申请。")]

    messages = build_judge_messages(
        "员工出差住宿费每日上限是多少？", "员工休年假须提前一周申请。[1]", passages
    )
    joined = "\n".join(message.content for message in messages)
    assert is_judge_prompt(messages)
    assert JUDGE_MARKER in joined
    assert "员工出差住宿费每日上限是多少？" in joined
    assert "员工休年假须提前一周申请。[1]" in joined
    assert "员工休年假须提前一周申请。" in joined
    assert "500 元" not in joined
    assert "support" in joined and "contradict" in joined and "insufficient" in joined


def test_cited_passages_skips_invalid_and_keeps_cited_order() -> None:
    citations = [{"index": 2, "text": "二"}, {"index": 1, "text": "一"}]
    assert cited_passages(citations, [2, "bad", 1, 9]) == [(2, "二"), (1, "一"), (9, "")]


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ('{"verdict": "supported"}', "supported"),
        ('{"verdict": "支持", "reason": "一致"}', "supported"),
        ('{"verdict": "contradicted"}', "contradicted"),
        ('{"verdict": "矛盾"}', "contradicted"),
        ('```json\n{"verdict": "insufficient"}\n```', "insufficient"),
        ('{"verdict": " 证据不足 "}', "insufficient"),
    ],
)
def test_parse_judge_verdict_accepts_three_states_and_chinese(text: str, status: str) -> None:
    outcome = parse_judge_verdict(text)
    assert isinstance(outcome, JudgeOutcome)
    assert outcome.status == status


def test_parse_judge_verdict_reason_is_kept() -> None:
    assert parse_judge_verdict('{"verdict": "contradicted", "reason": "金额被改写"}') == (
        JudgeOutcome("contradicted", "金额被改写")
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "我觉得可以",
        '{"reason": "缺少 verdict"}',
        '{"verdict": "maybe"}',
        '{"score": 0.9, "reason": "评测打分不是裁判协议"}',
    ],
)
def test_parse_judge_verdict_rejects_invalid_and_score_json(text: str) -> None:
    assert parse_judge_verdict(text).status == "unavailable"


class RecordingJudge:
    def __init__(self, *, text: str = "", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[dict[str, object]] = []

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        self.calls.append(
            {
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "timeout": timeout,
            }
        )
        if self.error is not None:
            raise self.error
        return ChatResult(text=self.text, model="judge")


def _run_judge(judge: RecordingJudge | None, *, timeout: float = 1.5) -> JudgeOutcome:
    return run_semantic_judge(
        judge,
        question="员工出差住宿费每日上限是多少？",
        answer="员工休年假须提前一周申请。[1]",
        citations=[{"index": 1, "text": "员工休年假须提前一周申请。"}],
        cited=[1],
        timeout=timeout,
    )


def test_run_semantic_judge_passes_timeout_and_parses() -> None:
    judge = RecordingJudge(text='{"verdict": "insufficient", "reason": "答非所问"}')
    outcome = _run_judge(judge, timeout=2.5)
    assert outcome == JudgeOutcome("insufficient", "答非所问")
    call = judge.calls[0]
    assert call["temperature"] == 0
    assert call["timeout"] == 2.5
    assert call["max_tokens"] is None
    messages = call["messages"]
    assert is_judge_prompt(messages)  # type: ignore[arg-type]


def test_run_semantic_judge_maps_unavailable_cases() -> None:
    assert _run_judge(None).status == "unavailable"
    assert _run_judge(RecordingJudge(error=TimeoutError("slow"))).status == "unavailable"
    assert _run_judge(RecordingJudge(error=ModelUnavailableError("down"))).status == "unavailable"
    assert _run_judge(RecordingJudge(text="not json")).status == "unavailable"
    assert _run_judge(RecordingJudge(text=json.dumps({"score": 1}))).status == "unavailable"


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (ChatResult('{"verdict":"supported","reason":"一致"}', "judge"), "supported"),
        (ChatResult('{"verdict":"contradicted"}', "judge"), "contradicted"),
        (ChatResult('{"verdict":"insufficient"}', "judge"), "insufficient"),
        (ChatResult("not json", "judge"), "unavailable"),
        (TimeoutError("slow"), "unavailable"),
        (ModelUnavailableError("down"), "unavailable"),
        (None, "unavailable"),
    ],
)
async def test_arun_semantic_judge(output, expected) -> None:
    from types import SimpleNamespace

    acomplete = (
        AsyncMock(side_effect=output)
        if isinstance(output, Exception)
        else AsyncMock(return_value=output)
    )
    client = None if output is None else SimpleNamespace(acomplete=acomplete)
    outcome = await arun_semantic_judge(
        client,
        question="何时申请？",
        answer="提前一周。[1]",
        citations=[{"index": 1, "text": "提前一周申请。"}, {"index": 2, "text": "无关原文"}],
        cited=[1],
        timeout=2.5,
    )
    assert outcome.status == expected
    if client is None:
        acomplete.assert_not_awaited()
        return
    assert acomplete.await_count == 1
    args, kwargs = acomplete.await_args
    assert kwargs == {"temperature": 0, "timeout": 2.5}
    messages = args[0]
    assert is_judge_prompt(messages)
    assert "[1] 提前一周申请。" in messages[-1].content
    assert "无关原文" not in messages[-1].content
    if expected == "supported":
        assert outcome.reason == "一致"


async def test_arun_semantic_judge_propagates_cancellation() -> None:
    from types import SimpleNamespace

    client = SimpleNamespace(acomplete=AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await arun_semantic_judge(
            client, question="q", answer="a", citations=[], cited=[], timeout=1
        )
