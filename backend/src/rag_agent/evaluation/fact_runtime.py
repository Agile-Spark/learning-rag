"""离线事实核验：固定证据检索、空文档库、聊天替身与单条收集。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from rag_agent.agent.authorized import evaluation_context
from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import Settings
from rag_agent.evaluation.fact_samples import FactSample
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.models.schemas import ChatMessage, ChatResult, Usage
from rag_agent.rag.generation.risk import DEFAULT_HIGH_RISK_KEYWORDS
from rag_agent.rag.generation.semantic_judge import JUDGE_MARKER

_FAST_ROUTE_JSON = json.dumps({"intent": "knowledge_qa", "needs_plan": False}, ensure_ascii=False)

FIXED_JUDGE_VERDICTS = {
    "lodging-paraphrase": "supported",
    "lodging-synonym": "supported",
    "irrelevant-only": "insufficient",
}


@dataclass
class SampleRun:
    answer: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    validation: dict[str, Any] = field(default_factory=dict)
    intent: str = ""
    evidence_sufficient: bool = False
    error: str = ""
    mode: str = ""
    latency_ms: int = 0


def offline_settings() -> Settings:
    placeholder = Path(".")
    return Settings(
        database_url="postgresql://offline.invalid/eval",
        data_dir=placeholder,
        model_cache=placeholder,
        schema="ingest_offline_eval",
        kb_name="offline-eval",
        splitter_profile="auto",
        agent_rerank=False,
        agent_evidence_threshold=0.6,
        model_config_path=None,
        high_risk_keywords=DEFAULT_HIGH_RISK_KEYWORDS,
        judge_model="",
        judge_timeout_seconds=20,
    )


def evidence_hits(sample: FactSample) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for rank, item in enumerate(sorted(sample.evidence, key=lambda row: row.index), start=1):
        hits.append(
            {
                "chunk_id": f"{sample.id}:{item.index}",
                "doc_id": f"{sample.id}:{item.index}",
                "title": item.title or "合成制度",
                "category": "",
                "chunk_index": item.index - 1,
                "text": item.text,
                "metadata": {},
                "score": 0.91,
                "vector_rank": rank,
                "vector_score": 0.91,
                "bm25_rank": rank,
                "bm25_score": 5.0,
            }
        )
    return hits


class EvidenceSearch:
    """按样本证据返回固定命中；dense / sparse 签名与 SearchService 相同。"""

    def __init__(self, sample: FactSample) -> None:
        self._hits = evidence_hits(sample)

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        return [
            {**hit, "bm25_rank": None, "bm25_score": None}
            for hit in self._hits
            if hit["vector_score"] is not None
        ][:top_k]

    def sparse(self, query: str, top_k: int) -> list[dict[str, Any]]:
        return [
            {**hit, "vector_rank": None, "vector_score": None}
            for hit in self._hits
            if hit["bm25_score"] is not None
        ][:top_k]


class OfflineDocs:
    def list_indexed_documents(self) -> list[dict[str, Any]]:
        return []

    def doc_ids_in_category(self, category: str) -> list[str]:
        return []


class FixedCandidateChat:
    """固定候选聊天替身：快路由走 Standard 链，作答注入 candidate_answer。"""

    def __init__(
        self,
        candidate_answer: str,
        *,
        judge_verdict: str = "supported",
        sample_id: str = "",
    ) -> None:
        self.candidate_answer = candidate_answer
        self.judge_verdict = judge_verdict
        self.sample_id = sample_id
        self.judge_calls = 0
        self.judge_results: list[str] = []

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        if any(JUDGE_MARKER in message.content for message in messages):
            self.judge_calls += 1
            payload = json.dumps(
                {"verdict": self.judge_verdict, "reason": "fixed-candidate"},
                ensure_ascii=False,
            )
            self.judge_results.append(payload)
            return ChatResult(text=payload, model="fixed-candidate", usage=Usage(8, 4, 12))
        return ChatResult(text=_FAST_ROUTE_JSON, model="fixed-candidate", usage=Usage(8, 4, 12))

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> FixedCandidateStream:
        return FixedCandidateStream(self.candidate_answer)

    async def acomplete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        return self.complete(
            messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout
        )

    def astream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> FixedCandidateAsyncStream:
        return FixedCandidateAsyncStream(self.candidate_answer)


class FixedCandidateStream:
    def __init__(self, answer: str) -> None:
        self._answer = answer
        self.usage = Usage()
        self.model = "fixed-candidate"
        self.estimated = False

    def __iter__(self) -> Iterator[str]:
        middle = len(self._answer) // 2
        yield self._answer[:middle]
        yield self._answer[middle:]
        self.usage = Usage(12, 8, 20)


class FixedCandidateAsyncStream(FixedCandidateStream):
    async def __aiter__(self) -> AsyncIterator[str]:
        for part in self:
            yield part


def build_offline_runtime(
    sample: FactSample,
    *,
    mode: str,
    chat: ChatClient,
    judge_chat: ChatClient | None = None,
    settings: Settings | None = None,
) -> AgentRuntime:
    @contextmanager
    def open_docs() -> Iterator[OfflineDocs]:
        yield OfflineDocs()

    deps = AgentDeps(
        settings=settings or offline_settings(),
        search=EvidenceSearch(sample),  # type: ignore[arg-type]
        chat=chat,
        docs=open_docs,  # type: ignore[arg-type]
        rewrite_chat=None,
        judge_chat=judge_chat,
        reranker=None,
        traces=None,
    )
    return AgentRuntime(deps, InMemorySaver())


async def arun_sample(runtime: AgentRuntime, sample: FactSample) -> SampleRun:
    chat = evaluation_context()
    run = SampleRun(answer="")
    try:
        async for event in runtime.astream_chat(sample.question, chat):
            data = event["data"]
            if event["event"] == "done":
                response = data.get("response") or {}
                run.answer = str(response.get("answer", ""))
                run.citations = list(response.get("citations") or [])
                run.validation = dict(response.get("validation") or {})
                run.intent = str(response.get("intent", ""))
                run.evidence_sufficient = bool(response.get("evidence_sufficient"))
                run.mode = str(response.get("mode", ""))
                run.latency_ms = int(data.get("latency_ms") or 0)
            elif event["event"] == "error":
                run.error = str(data.get("code", "error"))
                run.answer = f"{data.get('code', '')}: {data.get('message', '')}".strip(": ")
    finally:
        try:
            await runtime.adelete_evaluation_session(chat)
        except Exception:
            pass
        await runtime.aclose()
    return run
