"""Agent 测试用的替身：检索服务、对话模型、重排模型、轨迹存储。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.config import Settings
from rag_agent.model_gateway.exceptions import ModelUnavailableError
from rag_agent.models.schemas import ChatMessage, ChatResult, RerankHit, Usage
from rag_agent.rag.generation.prompts import CLASSIFY_SYSTEM, REWRITE_SYSTEM


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql://example.invalid/db",
        "data_dir": tmp_path,
        "model_cache": tmp_path,
        "schema": "ingest_test_agent",
        "kb_name": "测试知识库",
        "splitter_profile": "auto",
        "admin_token": "t",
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
    """按提示词类型分发：分类 / 改写走 complete，作答走 stream（按 answers 依次返回）。"""

    def __init__(
        self,
        *,
        intent: str = "knowledge_qa",
        rewrite: str | None = None,
        answers: list[str] | None = None,
        classify_error: Exception | None = None,
        stream_error: Exception | None = None,
    ) -> None:
        self.intent = intent
        self.rewrite = rewrite
        self.answers = list(
            answers if answers is not None else ["迟到超过30分钟按旷工半天处理 [1]。"]
        )
        self.classify_error = classify_error
        self.stream_error = stream_error
        self.complete_calls: list[list[ChatMessage]] = []
        self.complete_max_tokens: list[int | None] = []
        self.stream_calls: list[list[ChatMessage]] = []

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult:
        self.complete_calls.append(messages)
        self.complete_max_tokens.append(max_tokens)
        system = messages[0].content
        if system == CLASSIFY_SYSTEM:
            if self.classify_error is not None:
                raise self.classify_error
            text = f'{{"intent": "{self.intent}"}}'
        elif system == REWRITE_SYSTEM:
            text = (
                self.rewrite
                if self.rewrite is not None
                else messages[-1].content.removeprefix("当前问题：")
            )
        else:
            raise AssertionError(f"未预期的 complete 调用：{system[:30]}")
        return ChatResult(text=text, model="fake", usage=Usage(12, 4, 16), finish_reason="stop")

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
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return FakeChatStream(answer)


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


class FakeDocs:
    def __init__(self, by_category: dict[str, list[str]] | None = None) -> None:
        self.by_category = by_category or {}

    def doc_ids_in_category(self, category: str) -> list[str]:
        return self.by_category.get(category, [])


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
        docs=open_docs,  # type: ignore[arg-type]
        reranker=reranker,
        traces=traces,  # type: ignore[arg-type]
    )


def unavailable() -> ModelUnavailableError:
    return ModelUnavailableError("模型暂不可用")
