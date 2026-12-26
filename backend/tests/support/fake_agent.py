"""Agent 测试用的替身：检索服务、对话模型、重排模型、轨迹存储。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.planning.prompts import AGENTIC_SYSTEM, FAST_ROUTE_SYSTEM, PLAN_SYSTEM
from rag_agent.config import Settings
from rag_agent.model_gateway.exceptions import ModelUnavailableError
from rag_agent.models.schemas import ChatMessage, ChatResult, RerankHit, Usage
from rag_agent.rag.generation.prompts import CHITCHAT_SYSTEM, CLASSIFY_SYSTEM, REWRITE_SYSTEM
from rag_agent.rag.generation.semantic_judge import JUDGE_MARKER


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql://example.invalid/db",
        "data_dir": tmp_path,
        "model_cache": tmp_path,
        "schema": "ingest_test_agent",
        "kb_name": "测试知识库",
        "splitter_profile": "auto",
        "trusted_origins": ("http://testserver",),
    }
    values.update(overrides)
    return Settings(**values)


def make_hit(
    n: int, *, vector: float | None = 0.8, bm25: float | None = 5.0, text: str | None = None
) -> dict[str, Any]:
    return {
        "chunk_id": f"doc{n}:0",
        "doc_id": f"doc{n}",
        "title": f"制度{n}",
        "category": "人事",
        "chunk_index": 0,
        "text": text or f"第{n}条 迟到超过30分钟按旷工半天处理。",
        "metadata": {"article_no": f"第{n}条", "page": n},
        "score": vector or bm25 or 0.0,
        "vector_rank": 1 if vector is not None else None,
        "vector_score": vector,
        "bm25_rank": 1 if bm25 is not None else None,
        "bm25_score": bm25,
    }


class FakeSearch:
    def __init__(
        self, dense: list[dict[str, Any]] | None = None, sparse: list[dict[str, Any]] | None = None
    ) -> None:
        self._dense = (
            dense if dense is not None else [make_hit(1), make_hit(2, vector=0.7, bm25=None)]
        )
        self._sparse = sparse if sparse is not None else [make_hit(1), make_hit(3, vector=None)]
        self.queries: list[tuple[str, str, int]] = []

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        self.queries.append(("dense", query, top_k))
        return [dict(h) for h in self._dense if h["vector_score"] is not None]

    def sparse(self, query: str, top_k: int) -> list[dict[str, Any]]:
        self.queries.append(("sparse", query, top_k))
        return [dict(h) for h in self._sparse if h["bm25_score"] is not None]


class FakeChat:
    """按提示词类型分发：快路由 / 规划 / Agentic 走 complete，作答走 stream。"""

    def __init__(
        self,
        *,
        intent: str = "knowledge_qa",
        needs_plan: bool = False,
        rewrite: str | None = None,
        plan: dict[str, Any] | None = None,
        agentic: list[dict[str, Any]] | None = None,
        answers: list[str] | None = None,
        classify_error: Exception | None = None,
        stream_error: Exception | None = None,
        chitchat_answers: list[str] | None = None,
        judge_verdict: str = "supported",
        judge_text: str | None = None,
        judge_error: Exception | None = None,
    ) -> None:
        self.intent = intent
        self.needs_plan = needs_plan
        self.rewrite = rewrite
        self.plan = plan
        self.agentic = list(agentic or [])
        self._custom_answers = answers is not None
        self.answers = list(
            answers if answers is not None else ["迟到超过30分钟按旷工半天处理 [1]。"]
        )
        self.chitchat_answers = list(chitchat_answers) if chitchat_answers is not None else None
        self.classify_error = classify_error
        self.stream_error = stream_error
        self.judge_verdict = judge_verdict
        self.judge_text = judge_text
        self.judge_error = judge_error
        self.complete_calls: list[list[ChatMessage]] = []
        self.complete_max_tokens: list[int | None] = []
        self.complete_timeouts: list[float | None] = []
        self.judge_calls = 0
        self.stream_calls: list[list[ChatMessage]] = []

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        self.complete_calls.append(messages)
        self.complete_max_tokens.append(max_tokens)
        self.complete_timeouts.append(timeout)
        system = messages[0].content
        if system in (CLASSIFY_SYSTEM, FAST_ROUTE_SYSTEM):
            if self.classify_error is not None:
                raise self.classify_error
            text = json.dumps(
                {"intent": self.intent, "needs_plan": self.needs_plan}, ensure_ascii=False
            )
        elif system == REWRITE_SYSTEM:
            text = (
                self.rewrite
                if self.rewrite is not None
                else messages[-1].content.removeprefix("当前问题：")
            )
        elif system == PLAN_SYSTEM:
            question = messages[-1].content.removeprefix("当前问题：")
            rewritten = self.rewrite if self.rewrite is not None else question
            draft = self.plan or {
                "rewritten_query": rewritten,
                "task": "lookup",
                "evidence_kind": "passages",
                "mode": "standard",
                "actions": [{"type": "search_passages", "query": rewritten}],
                "signals": {"needs_iteration": False},
            }
            if "rewritten_query" not in draft:
                draft = {**draft, "rewritten_query": rewritten}
            text = json.dumps(draft, ensure_ascii=False)
        elif system == AGENTIC_SYSTEM:
            decision = self.agentic.pop(0) if self.agentic else {"action": "finish"}
            text = json.dumps(decision, ensure_ascii=False)
        elif any(JUDGE_MARKER in message.content for message in messages):
            self.judge_calls += 1
            if self.judge_error is not None:
                raise self.judge_error
            text = (
                self.judge_text
                if self.judge_text is not None
                else json.dumps(
                    {"verdict": self.judge_verdict, "reason": "fake"}, ensure_ascii=False
                )
            )
        else:
            raise AssertionError(f"未预期的 complete 调用：{system[:30]}")
        return ChatResult(text=text, model="fake", usage=Usage(12, 4, 16), finish_reason="stop")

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

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> FakeChatStream:
        self.stream_calls.append(messages)
        if self.stream_error is not None:
            raise self.stream_error
        system = messages[0].content
        if system == CHITCHAT_SYSTEM:
            pool = self.chitchat_answers if self.chitchat_answers is not None else ["你好。"]
            answer = pool.pop(0) if pool else ""
            return FakeChatStream(answer)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if not self._custom_answers and not _answer_overlaps_context(system, answer):
            answer = _grounded_answer(system, answer)
        return FakeChatStream(answer)

    def astream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> FakeAsyncChatStream:
        result = self.stream(messages, temperature=temperature, max_tokens=max_tokens)
        return FakeAsyncChatStream(result)


class FakeChatStream:
    """测试用的流：两段文本，读完后带上固定用量。"""

    def __init__(self, answer: str) -> None:
        self._answer = answer
        self.usage = Usage()
        self.model = "fake"
        self.estimated = False

    def __iter__(self) -> Iterator[str]:
        middle = len(self._answer) // 2
        yield self._answer[:middle]
        yield self._answer[middle:]
        self.usage = Usage(20, 8, 28)


class FakeAsyncChatStream:
    def __init__(self, stream: FakeChatStream) -> None:
        self._stream = stream
        self.model = stream.model
        self.estimated = stream.estimated

    @property
    def usage(self) -> Usage:
        return self._stream.usage

    async def __aiter__(self) -> AsyncIterator[str]:
        for delta in self._stream:
            yield delta


class FakeReranker:
    def __init__(self, order: list[int] | None = None, error: Exception | None = None) -> None:
        self.order = order
        self.error = error
        self.calls: list[tuple[str, list[str], int | None]] = []

    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[RerankHit]:
        self.calls.append((query, documents, top_n))
        if self.error is not None:
            raise self.error
        order = self.order or list(range(len(documents)))
        return [RerankHit(index=i, score=1.0 - 0.1 * rank) for rank, i in enumerate(order)][:top_n]

    async def arerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list[RerankHit]:
        return self.rerank(query, documents, top_n)


class FakeDocs:
    def __init__(
        self,
        by_category: dict[str, list[str]] | None = None,
        documents: list[dict[str, Any]] | None = None,
    ) -> None:
        self.by_category = by_category or {}
        self.documents = documents or []

    def doc_ids_in_category(self, category: str) -> list[str]:
        if self.documents:
            return [
                str(doc["doc_id"])
                for doc in self.documents
                if str(doc.get("category", "")) == category
            ]
        return self.by_category.get(category, [])

    def list_indexed_documents(self) -> list[dict[str, Any]]:
        if self.documents:
            return [dict(doc) for doc in self.documents]
        items = []
        for category, doc_ids in self.by_category.items():
            for doc_id in doc_ids:
                items.append(
                    {
                        "doc_id": doc_id,
                        "title": doc_id,
                        "category": category,
                        "status": "ok",
                        "chunk_count": 1,
                    }
                )
        return items


class FakeTraces:
    def __init__(self, fail: bool = False) -> None:
        self.saved: list[dict[str, Any]] = []
        self.fail = fail

    def save(self, trace: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("db down")
        self.saved.append(trace)


def make_deps(
    tmp_path: Path,
    *,
    search: FakeSearch | None = None,
    chat: FakeChat | None = None,
    rewrite_chat: FakeChat | None = None,
    judge_chat: FakeChat | None = None,
    reranker: FakeReranker | None = None,
    traces: FakeTraces | None = None,
    docs: FakeDocs | None = None,
    **settings: Any,
) -> AgentDeps:
    fake_docs = docs or FakeDocs()

    @contextmanager
    def open_docs() -> Iterator[FakeDocs]:
        yield fake_docs

    return AgentDeps(
        settings=make_settings(tmp_path, **settings),
        search=search or FakeSearch(),  # type: ignore[arg-type]
        chat=chat or FakeChat(),
        rewrite_chat=rewrite_chat,
        judge_chat=judge_chat,
        docs=open_docs,  # type: ignore[arg-type]
        reranker=reranker,
        traces=traces,  # type: ignore[arg-type]
    )


def _answer_overlaps_context(system: str, answer: str) -> bool:
    marker = "参考资料：\n"
    if marker not in system:
        return True
    context = system.split(marker, 1)[1]
    body = answer.replace("[1]", "").strip(" 。.")
    grams = [body[i : i + 4] for i in range(max(len(body) - 3, 0))]
    return bool(grams) and any(gram in context for gram in grams)


def _grounded_answer(system: str, fallback: str) -> str:
    marker = "参考资料：\n"
    if marker not in system:
        return fallback
    block = system.split(marker, 1)[1].split("\n\n", 1)[0]
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    body = lines[1] if len(lines) > 1 else (lines[0] if lines else "")
    snippet = body[:40] if body else fallback
    return f"{snippet} [1]。"


def unavailable() -> ModelUnavailableError:
    return ModelUnavailableError("模型暂不可用")
