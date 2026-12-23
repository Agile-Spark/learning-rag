"""RAGAS 指标：忠实度、相关性、上下文精度/召回、答案正确性。

模型调用走 model_gateway 的 ChatClient / Embedder，不让 RAGAS 自己连供应商。
"""

from __future__ import annotations

import json
import math
import os
from typing import Any

# 评测进程不向 RAGAS 上报用量。
os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

from pydantic import BaseModel
from ragas.embeddings.base import BaseRagasEmbedding
from ragas.llms.base import InstructorBaseRagasLLM
from ragas.metrics.collections import (
    AnswerCorrectness,
    AnswerRelevancy,
    ContextPrecision,
    ContextRecall,
    Faithfulness,
)

from rag_agent.evaluation.scores import Score
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.embedding import Embedder
from rag_agent.models.schemas import ChatMessage
from rag_agent.rag.generation.prompts import extract_json

CONTEXT_METRICS = frozenset({"faithfulness", "context_precision", "context_recall"})
REFERENCE_METRICS = frozenset({"context_precision", "context_recall", "answer_correctness"})


class GatewayRagasLLM(InstructorBaseRagasLLM):
    """把项目的 ChatClient 适配成 RAGAS 需要的结构化输出接口。"""

    def __init__(self, chat: ChatClient) -> None:
        self._chat = chat

    def generate(self, prompt: str, response_model: type[Any]) -> Any:
        schema = ""
        if isinstance(response_model, type) and issubclass(response_model, BaseModel):
            schema = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        instruction = "只输出一个 JSON，不要解释。"
        if schema:
            instruction += f"\nJSON Schema:\n{schema}"
        # 不传 max_tokens，沿用模型默认上限，避免思考型模型把额度耗在 reasoning 上导致正文被截断。
        result = self._chat.complete(
            [ChatMessage("system", instruction), ChatMessage("user", prompt)],
            temperature=0,
        )
        parsed = extract_json(result.text)
        if parsed is None:
            try:
                loaded = json.loads(result.text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"RAGAS 结构化输出无法解析：{result.text[:200]}") from exc
            parsed = loaded if isinstance(loaded, dict) else None
        if parsed is None:
            raise ValueError(f"RAGAS 结构化输出无法解析：{result.text[:200]}")
        if isinstance(response_model, type) and issubclass(response_model, BaseModel):
            return response_model.model_validate(parsed)
        return parsed

    async def agenerate(self, prompt: str, response_model: type[Any]) -> Any:
        return self.generate(prompt, response_model)


class GatewayRagasEmbeddings(BaseRagasEmbedding):
    """把项目的 Embedder 适配成 RAGAS embedding 接口。"""

    def __init__(self, embedder: Embedder) -> None:
        super().__init__()
        self._embedder = embedder

    def embed_text(self, text: str, **kwargs: Any) -> list[float]:
        return self._embedder.embed([text])[0]

    async def aembed_text(self, text: str, **kwargs: Any) -> list[float]:
        return self.embed_text(text, **kwargs)

    def embed_texts(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        return self._embedder.embed(texts)

    async def aembed_texts(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        return self.embed_texts(texts, **kwargs)


def build_ragas_metrics(chat: ChatClient, embedder: Embedder) -> dict[str, Any]:
    llm = GatewayRagasLLM(chat)
    embeddings = GatewayRagasEmbeddings(embedder)
    return {
        "faithfulness": Faithfulness(llm=llm),
        "answer_relevancy": AnswerRelevancy(llm=llm, embeddings=embeddings),
        "context_precision": ContextPrecision(llm=llm),
        "context_recall": ContextRecall(llm=llm),
        "answer_correctness": AnswerCorrectness(llm=llm, embeddings=embeddings),
    }


def score_ragas_metric(
    name: str,
    metric: Any,
    *,
    question: str,
    answer: str,
    contexts: list[str],
    reference: str,
) -> Score:
    text = answer.strip()
    if not text:
        return Score(name, 0.0, "没有回答")
    if name in CONTEXT_METRICS and not contexts:
        return Score(name, 0.0, "没有检索上下文")
    if name in REFERENCE_METRICS and not reference.strip():
        return Score(name, comment="没有参考答案")
    try:
        if name == "faithfulness":
            result = metric.score(user_input=question, response=text, retrieved_contexts=contexts)
        elif name == "answer_relevancy":
            result = metric.score(user_input=question, response=text)
        elif name in {"context_precision", "context_recall"}:
            result = metric.score(
                user_input=question, retrieved_contexts=contexts, reference=reference
            )
        elif name == "answer_correctness":
            result = metric.score(user_input=question, response=text, reference=reference)
        else:
            return Score(name, comment=f"未知 RAGAS 指标：{name}")
        value = float(result.value)
        if not math.isfinite(value):
            return Score(name, comment="RAGAS 未给出有效分数")
        value = max(0.0, min(1.0, value))
    except Exception as exc:
        return Score(name, comment=f"RAGAS 评分失败：{exc}")
    return Score(name, value, str(result.reason or ""))
