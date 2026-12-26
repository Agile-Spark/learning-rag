"""生产路径语义裁判：问题 + 候选 + 所引有效编号原文，输出三态。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.exceptions import ModelGatewayError
from rag_agent.models.schemas import ChatMessage
from rag_agent.rag.generation.prompts import extract_json

JUDGE_MARKER = "你是企业制度问答的语义裁判"

SEMANTIC_JUDGE_SYSTEM = f"""{JUDGE_MARKER}。
根据「问题」「候选答案」和该答案有效引用对应的原文，同时判断：
1. 所引原文是否支持候选中的关键结论；
2. 所引证据是否足以回答该问题。
只输出一个 JSON 对象：{{"verdict": "supported|contradicted|insufficient", "reason": "..."}}
reason 可选。
三态含义：
- supported（支持）：所引原文支持候选关键结论，且足以回答该问题。
- contradicted（矛盾）：原文与候选关键结论冲突，例如否定反转、金额或条件被改写。
- insufficient（证据不足）：原文既不与候选关键结论直接矛盾，也不能回答该问题，
  或缺少作出该结论所需的依据。
也接受中文 verdict：支持 / 矛盾 / 证据不足。
不要输出评测用的 {{"score": ...}}。"""

_VERDICT_MAP = {
    "supported": "supported",
    "支持": "supported",
    "contradicted": "contradicted",
    "矛盾": "contradicted",
    "insufficient": "insufficient",
    "证据不足": "insufficient",
}


@dataclass(frozen=True)
class JudgeOutcome:
    status: str  # supported | contradicted | insufficient | unavailable
    reason: str = ""


def cited_passages(citations: list[dict[str, Any]], cited: list[Any]) -> list[tuple[int, str]]:
    by_index = {int(item["index"]): str(item.get("text", "")) for item in citations}
    passages: list[tuple[int, str]] = []
    for raw in cited:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            continue
        passages.append((index, by_index.get(index, "")))
    return passages


def build_judge_messages(
    question: str, answer: str, passages: list[tuple[int, str]]
) -> list[ChatMessage]:
    if passages:
        evidence = "\n".join(f"[{index}] {text}" for index, text in passages)
    else:
        evidence = "（没有有效引用原文）"
    user = f"问题：{question}\n候选答案：{answer}\n所引原文：\n{evidence}"
    return [
        ChatMessage("system", SEMANTIC_JUDGE_SYSTEM),
        ChatMessage("user", user),
    ]


def parse_judge_verdict(text: str) -> JudgeOutcome:
    parsed = extract_json(text)
    if not parsed:
        return JudgeOutcome("unavailable", "无法解析裁判输出")
    raw = parsed.get("verdict")
    if raw is None:
        return JudgeOutcome("unavailable", "裁判输出缺少 verdict")
    mapped = _VERDICT_MAP.get(str(raw).strip())
    if mapped is None:
        return JudgeOutcome("unavailable", f"裁判 verdict 不在三态之内：{raw}")
    reason = parsed.get("reason")
    return JudgeOutcome(mapped, "" if reason is None else str(reason))


def is_judge_prompt(messages: list[ChatMessage]) -> bool:
    return any(JUDGE_MARKER in message.content for message in messages)


def run_semantic_judge(
    client: ChatClient | None,
    *,
    question: str,
    answer: str,
    citations: list[dict[str, Any]],
    cited: list[Any],
    timeout: float,
) -> JudgeOutcome:
    if client is None:
        return JudgeOutcome("unavailable", "未配置裁判客户端")
    messages = build_judge_messages(question, answer, cited_passages(citations, cited))
    try:
        result = client.complete(messages, temperature=0, timeout=timeout)
    except TimeoutError as exc:
        return JudgeOutcome("unavailable", str(exc) or "裁判超时")
    except ModelGatewayError as exc:
        return JudgeOutcome("unavailable", str(exc) or "裁判不可用")
    return parse_judge_verdict(result.text)


async def arun_semantic_judge(
    client: ChatClient | None,
    *,
    question: str,
    answer: str,
    citations: list[dict[str, Any]],
    cited: list[Any],
    timeout: float,
) -> JudgeOutcome:
    if client is None:
        return JudgeOutcome("unavailable", "未配置裁判客户端")
    messages = build_judge_messages(question, answer, cited_passages(citations, cited))
    try:
        result = await client.acomplete(messages, temperature=0, timeout=timeout)
    except TimeoutError as exc:
        return JudgeOutcome("unavailable", str(exc) or "裁判超时")
    except ModelGatewayError as exc:
        return JudgeOutcome("unavailable", str(exc) or "裁判不可用")
    return parse_judge_verdict(result.text)
