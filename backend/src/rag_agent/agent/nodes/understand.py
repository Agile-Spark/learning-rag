"""理解问题：classify_intent（意图）、rewrite_query（改写）、plan_query（检索计划）。"""

from __future__ import annotations

import re
from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tracing import degraded, traced, with_usage
from rag_agent.model_gateway.exceptions import ModelGatewayError
from rag_agent.rag.generation.prompts import (
    build_classify_messages,
    build_rewrite_messages,
    parse_intent,
    parse_rewrite,
)

TOP_K = 5  # 最终进入上下文的块数
FUSION_K = 20  # 融合后保留多少块供重排
CANDIDATE_K = 30  # 向量、BM25 每一路各取多少候选
RETRY_EXTRA_TOP_K = 3
RETRY_EXTRA_CANDIDATES = 20
FILTER_OVERSAMPLE = 4  # 带文档过滤时多取几倍候选（过滤发生在取回之后）
MAX_CANDIDATES = 200
# 分类、改写这类短输出的调用也要留足额度：带思考过程的模型（如 deepseek-v4 系列）会先消耗
# max_tokens 写思考，额度太小时正文为空（finish_reason=length）。
AUX_MAX_TOKENS = 1024

# 明显的寒暄不值得调一次模型
_CHITCHAT = re.compile(
    r"^(你好|您好|hi|hello|嗨|在吗|早上好|下午好|晚上好|谢谢|多谢|感谢|辛苦了|再见|拜拜"
    r"|你是谁|你能做什么|你可以做什么|你有什么功能)[\s!！。.,，?？~]*$",
    re.IGNORECASE,
)


def _intent_update(intent: str) -> dict[str, Any]:
    return {"intent": intent, "need_retrieval": intent == "knowledge_qa"}


def make_classify_intent(deps: AgentDeps):
    @traced(
        "classify_intent",
        lambda u: {"intent": u["intent"], "need_retrieval": u["need_retrieval"]},
        inputs=lambda s: {
            "question": s.get("question", ""),
            "history_messages": len(history_of(s)),
        },
    )
    def classify_intent(state: AgentState) -> dict[str, Any]:
        question = state.get("question", "")
        if _CHITCHAT.match(question.strip()):
            return _intent_update("chitchat")
        try:
            result = deps.chat.complete(
                build_classify_messages(question, history_of(state)),
                temperature=0,
                max_tokens=AUX_MAX_TOKENS,
            )
        except ModelGatewayError as exc:
            return degraded(_intent_update("knowledge_qa"), f"意图分类失败，按知识问答处理：{exc}")
        intent = parse_intent(result.text)
        if intent is None:
            return with_usage(
                degraded(
                    _intent_update("knowledge_qa"),
                    f"无法解析分类结果，按知识问答处理：{result.text[:60]!r}"
                    f"（finish_reason={result.finish_reason}）",
                ),
                model=result.model,
                usage=result.usage,
                estimated=result.estimated,
            )
        return with_usage(
            _intent_update(intent),
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
        )

    return classify_intent


def make_rewrite_query(deps: AgentDeps):
    @traced(
        "rewrite_query",
        lambda u: {"rewritten_query": u["rewritten_query"]},
        inputs=lambda s: {
            "question": s.get("question", ""),
            "history_messages": len(history_of(s)),
        },
    )
    def rewrite_query(state: AgentState) -> dict[str, Any]:
        question = state.get("question", "")
        history = history_of(state)
        if not history:  # 没有上下文可补全，原问题就是最好的查询
            return {"rewritten_query": question}
        try:
            result = (deps.rewrite_chat or deps.chat).complete(
                build_rewrite_messages(question, history),
                temperature=0,
                max_tokens=AUX_MAX_TOKENS,
            )
        except ModelGatewayError as exc:
            return degraded({"rewritten_query": question}, f"问题改写失败，使用原问题：{exc}")
        if not result.text.strip():  # 模型什么都没返回，如实标出来，不要显示成 ok
            return with_usage(
                degraded(
                    {"rewritten_query": question},
                    f"改写结果为空，使用原问题（finish_reason={result.finish_reason}）",
                ),
                model=result.model,
                usage=result.usage,
                estimated=result.estimated,
            )
        return with_usage(
            {"rewritten_query": parse_rewrite(result.text, question)},
            model=result.model,
            usage=result.usage,
            estimated=result.estimated,
        )

    return rewrite_query


def make_plan_query(deps: AgentDeps):
    def summarize(update: dict[str, Any]) -> dict[str, Any]:
        config = update["retrieval_config"]
        return {
            "query": config["query"],
            "top_k": config["top_k"],
            "rerank": config["rerank"],
            "filtered": bool(update["filters"]),
            "retry": config["retry"],
        }

    @traced(
        "plan_query",
        summarize,
        inputs=lambda s: {
            "question": s.get("question", ""),
            "rewritten_query": s.get("rewritten_query", ""),
            "category": s.get("category", ""),
            "retry": s.get("retrieval_retry", 0),
        },
    )
    def plan_query(state: AgentState) -> dict[str, Any]:
        retry = state.get("retrieval_retry", 0)
        question, rewritten = state.get("question", ""), state.get("rewritten_query", "")
        # 第一次用改写后的查询；重试时换回原问题，防止改写跑偏，同时放宽数量。
        query = question if retry else rewritten
        filters: dict[str, Any] = {}
        category = state.get("category", "")
        if category:
            with deps.docs() as docs:
                filters = {"category": category, "doc_ids": docs.doc_ids_in_category(category)}
        return {
            "knowledge_ids": [deps.settings.kb_name],
            "retrieval_config": {
                "query": query,
                "mode": "hybrid",
                "top_k": TOP_K + RETRY_EXTRA_TOP_K * retry,
                "candidate_k": CANDIDATE_K + RETRY_EXTRA_CANDIDATES * retry,
                "fusion_k": FUSION_K,
                "rerank": bool(deps.settings.agent_rerank and deps.reranker is not None),
                "retry": retry,
            },
            "filters": filters,
        }

    return plan_query
