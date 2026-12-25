"""真实 PostgreSQL 持久化与 SSE 断连：checkpointer、写放大、会话锁与节点异常保护。"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, TypedDict
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from starlette.requests import Request
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    BrowserClient,
    InlineWorker,
)
from tests.support.fake_agent import FakeChat, FakeSearch, make_deps, unavailable
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import make_pdf

from api.admin.app import create_app
from api.admin.routers.chat import ChatRequest
from api.admin.routers.chat import chat as chat_route
from rag_agent.agent.authorized import AuthorizedChat, personal_thread_id
from rag_agent.agent.checkpoints import open_checkpointer
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.infrastructure.db.connect import connect
from rag_agent.observability.traces import TraceStore

pytestmark = pytest.mark.integration

RULE_PAGES = ["第一条 迟到超过30分钟按旷工半天处理。"]
RULE_QUESTION = "迟到怎么处理？"


def parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        name, _, data = block.partition("\ndata: ")
        events.append({"event": name.removeprefix("event: "), "data": json.loads(data)})
    return events


def _app_client(kb_settings: Settings, worker: InlineWorker, chat: FakeChat) -> BrowserClient:
    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=lambda _s: chat,
    )
    inner = TestClient(app)
    inner.__enter__()
    browser = BrowserClient(inner)
    assert browser.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
    return browser


@pytest.fixture
def bootstrapped(kb_settings: Settings) -> Settings:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    return kb_settings


def _ask(client: BrowserClient, question: str, **extra: Any) -> list[dict[str, Any]]:
    response = client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


def _ingest(client: BrowserClient, tmp_path: Path, pages: list[str]) -> str:
    pdf = make_pdf(tmp_path / "rule.pdf", pages).read_bytes()
    doc_id = client.post(
        "/documents",
        files={"file": ("rule.pdf", pdf, "application/pdf")},
        data={"category": "制度"},
    ).json()["doc_id"]
    client.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


def _session_state(kb_settings: Settings, session_id: str) -> str:
    with connect(kb_settings.database_url) as conn:
        row = conn.execute(
            f'SELECT state FROM "{kb_settings.schema}".chat_sessions WHERE session_id = %s',
            (session_id,),
        ).fetchone()
    assert row is not None
    return str(row[0])


def _direct_stream(app: Any, user_id: str, question: str, session_id: str) -> Any:
    request = Request(
        {
            "type": "http",
            "app": app,
            "method": "POST",
            "path": "/chat",
            "headers": [],
            "query_string": b"",
        }
    )
    request.state.principal = SimpleNamespace(user_id=UUID(user_id))
    response = chat_route(ChatRequest(question=question, session_id=session_id), request)
    return response.body_iterator


async def _close_after(body_iterator: Any, event_name: str) -> list[str]:
    chunks: list[str] = []
    async for chunk in body_iterator:
        chunks.append(chunk)
        if chunk.startswith(f"event: {event_name}"):
            break
    await body_iterator.aclose()
    return chunks


class CountingPostgresSaver(PostgresSaver):
    def __init__(self, conn: Any) -> None:
        super().__init__(conn)
        self.put_count = 0
        self.write_count = 0

    def put(self, *args: Any, **kwargs: Any) -> Any:
        self.put_count += 1
        return super().put(*args, **kwargs)

    def put_writes(self, *args: Any, **kwargs: Any) -> Any:
        self.write_count += 1
        return super().put_writes(*args, **kwargs)


# ---- 正常持久化、多轮续聊与历史一致性 ----


def test_postgres_persistence_multiturn_and_history_consistency(
    bootstrapped: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    chat = FakeChat(rewrite=RULE_QUESTION)
    client = _app_client(bootstrapped, worker, chat)
    try:
        _ingest(client, tmp_path, RULE_PAGES)
        events = _ask(client, RULE_QUESTION)
        done = events[-1]["data"]
        session_id = done["session_id"]
        assert done["response"]["citations"]
        first_trace_id = done["trace_id"]

        history = client.get(f"/chat/sessions/{session_id}/messages").json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant"]
        assert history[1]["citations"][0]["title"]
        assert history[1]["trace_id"] == first_trace_id

        agent = client.app.state.agent
        thread_id = personal_thread_id(session_id)
        raw_history = agent.history(thread_id)
        assert agent.history_via_graph(thread_id) == raw_history
        assert raw_history[1]["trace_id"] == first_trace_id
        assert raw_history[1]["citations"][0]["title"]

        second = _ask(client, "那早退呢", session_id=session_id)
        assert second[-1]["event"] == "done"
        history = client.get(f"/chat/sessions/{session_id}/messages").json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
        assert history[3]["citations"] and history[3]["trace_id"]
        assert agent.history_via_graph(thread_id) == agent.history(thread_id)
    finally:
        client.inner.__exit__(None, None, None)


# ---- 旧格式 checkpoint 兼容 ----


class LegacyState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    lanes: list[dict[str, Any]]
    retry_lane_ids: list[str]
    adaptive_retry: int
    react_steps: list[dict[str, Any]]


def test_legacy_postgres_checkpoint_reads_and_continues(
    bootstrapped: Settings, tmp_path: Path
) -> None:
    pool, saver = open_checkpointer(bootstrapped.database_url, bootstrapped.schema)

    def legacy_node(state: dict[str, Any]) -> dict[str, Any]:
        return {
            "messages": [
                HumanMessage("旧问题"),
                AIMessage(
                    "旧回答",
                    additional_kwargs={
                        "citations": [{"index": 1, "title": "制度1"}],
                        "trace_id": "old-trace",
                    },
                ),
            ],
            "lanes": [{"id": "old"}],
            "retry_lane_ids": ["old"],
            "adaptive_retry": 1,
            "react_steps": [{"iteration": 1}],
        }

    legacy = StateGraph(LegacyState)
    legacy.add_node("legacy", legacy_node)
    legacy.add_edge(START, "legacy")
    legacy.add_edge("legacy", END)
    thread_id = personal_thread_id("legacy-session")
    legacy.compile(checkpointer=saver).invoke({}, {"configurable": {"thread_id": thread_id}})

    runtime = AgentRuntime(
        make_deps(
            tmp_path,
            database_url=bootstrapped.database_url,
            schema=bootstrapped.schema,
        ),
        saver,
        pool=pool,
    )
    try:
        chat = AuthorizedChat(
            user_id="u1",
            session_id="legacy-session",
            thread_id=thread_id,
            request_id="r1",
            kind="personal",
        )
        events = list(runtime.stream_chat(RULE_QUESTION, chat))
        assert events[-1]["event"] == "done"

        history = runtime.history(thread_id)
        assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
        assert history[0]["content"] == "旧问题"
        assert history[1]["citations"] == [{"index": 1, "title": "制度1"}]
        assert history[1]["trace_id"] == "old-trace"
        assert runtime.history_via_graph(thread_id) == history
        state = runtime._graph.get_state({"configurable": {"thread_id": thread_id}}).values
        assert not ({"lanes", "retry_lane_ids", "adaptive_retry", "react_steps"} & set(state))
        assert state["chitchat_attempt"] == 0
    finally:
        runtime.close()


# ---- 写放大计数 ----


def test_postgres_put_count_with_exit_durability(bootstrapped: Settings, tmp_path: Path) -> None:
    pool, saver = open_checkpointer(bootstrapped.database_url, bootstrapped.schema)
    counting = CountingPostgresSaver(pool)
    runtime = AgentRuntime(
        make_deps(
            tmp_path,
            database_url=bootstrapped.database_url,
            schema=bootstrapped.schema,
        ),
        counting,
        pool=pool,
    )
    try:
        chat = AuthorizedChat(
            user_id="u1",
            session_id="write-amp",
            thread_id=personal_thread_id("write-amp"),
            request_id="r1",
            kind="personal",
        )
        events = list(runtime.stream_chat(RULE_QUESTION, chat))
        assert events[-1]["event"] == "done"
        assert counting.put_count <= 2
        assert counting.write_count == 0
        assert len(runtime.history(personal_thread_id("write-amp"))) == 2
    finally:
        runtime.close()


# ---- Standard 并行检索反序完成 ----


class DelayedStandardSearch(FakeSearch):
    """让 dense 晚于 sparse 完成，验证 Standard 并行检索的轨迹顺序一致。"""

    def __init__(self, *, dense_delay: float) -> None:
        super().__init__()
        self._dense_delay = dense_delay
        self.completed: list[str] = []

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        time.sleep(self._dense_delay)
        hits = super().dense(query, top_k)
        self.completed.append("dense")
        return hits

    def sparse(self, query: str, top_k: int) -> list[dict[str, Any]]:
        hits = super().sparse(query, top_k)
        self.completed.append("sparse")
        return hits


def test_postgres_standard_parallel_retrieval_trace_order_is_consistent(
    bootstrapped: Settings, tmp_path: Path
) -> None:
    search = DelayedStandardSearch(dense_delay=0.15)
    traces = TraceStore(bootstrapped.database_url, bootstrapped.schema)
    pool, saver = open_checkpointer(bootstrapped.database_url, bootstrapped.schema)
    runtime = AgentRuntime(
        make_deps(
            tmp_path,
            chat=FakeChat(),
            search=search,
            traces=traces,
            database_url=bootstrapped.database_url,
            schema=bootstrapped.schema,
        ),
        saver,
        pool=pool,
    )
    try:
        chat = AuthorizedChat(
            user_id="u1",
            session_id="standard-parallel",
            thread_id=personal_thread_id("standard-parallel"),
            request_id="r-standard-parallel",
            kind="personal",
        )
        events = list(runtime.stream_chat(RULE_QUESTION, chat))
        assert events[-1]["event"] == "done"
        steps = [event["data"] for event in events if event["event"] == "node"]
        trace = runtime._graph.get_state({"configurable": {"thread_id": chat.thread_id}}).values[
            "trace"
        ]
        with connect(bootstrapped.database_url) as conn:
            row = conn.execute(
                f'SELECT steps FROM "{bootstrapped.schema}".agent_traces WHERE trace_id = %s',
                (events[-1]["data"]["trace_id"],),
            ).fetchone()
        assert row is not None
        assert search.completed == ["sparse", "dense"]
        assert [step["node"] for step in steps][3:5] == ["dense_retrieval", "sparse_retrieval"]
        assert steps == trace == row[0]
    finally:
        runtime.close()


# ---- SSE 中途断连 ----


@pytest.mark.parametrize("event_name", ["meta", "token"])
def test_sse_disconnect_releases_session_lock_and_preserves_history(
    bootstrapped: Settings,
    worker: InlineWorker,
    caplog: pytest.LogCaptureFixture,
    event_name: str,
) -> None:
    chat = FakeChat(chitchat_answers=["你好，我是制度助手。", "不客气，很高兴帮你。", "再次你好。"])
    client = _app_client(bootstrapped, worker, chat)
    try:
        first = _ask(client, "你好")
        session_id = first[0]["data"]["session_id"]
        user_id = client.get("/auth/me").json()["id"]

        with caplog.at_level(logging.ERROR):
            body = _direct_stream(client.app, user_id, "谢谢", session_id)
            chunks = asyncio.run(_close_after(body, event_name))
            gc.collect()
        assert chunks and chunks[0].startswith("event: meta")
        assert "对话失败" not in caplog.text
        assert _session_state(bootstrapped, session_id) == "ready"

        # 断连后同会话下一次请求不被 409 挡住，且能正常完成持久化。
        next_events = _ask(client, "你好", session_id=session_id)
        assert next_events[-1]["event"] == "done"
        messages = client.get(f"/chat/sessions/{session_id}/messages").json()["messages"]
        assert [m["role"] for m in messages[:2]] == ["user", "assistant"]
        assert messages[1]["content"] == "你好，我是制度助手。"
        assert messages[-2]["role"] == "user" and messages[-1]["role"] == "assistant"
        agent = client.app.state.agent
        thread_id = personal_thread_id(session_id)
        assert agent.history_via_graph(thread_id) == agent.history(thread_id)
    finally:
        client.inner.__exit__(None, None, None)


def agent_history_matches(client: BrowserClient, session_id: str) -> bool:
    agent = client.app.state.agent
    thread_id = personal_thread_id(session_id)
    return agent.history_via_graph(thread_id) == agent.history(thread_id)


# ---- 中途节点异常保护 ----


def test_node_exception_preserves_history_and_saves_failed_trace(
    bootstrapped: Settings, worker: InlineWorker
) -> None:
    chat = FakeChat(chitchat_answers=["你好，我是制度助手。", "再次你好。"])
    client = _app_client(bootstrapped, worker, chat)
    try:
        first = _ask(client, "你好")
        session_id = first[0]["data"]["session_id"]

        chat.stream_error = unavailable()
        failed = _ask(client, "谢谢", session_id=session_id)
        assert failed[-1]["event"] == "error"
        assert failed[-1]["data"]["code"] == "model_unavailable"
        assert _session_state(bootstrapped, session_id) == "ready"

        history = client.get(f"/chat/sessions/{session_id}/messages").json()["messages"]
        assert [m["role"] for m in history[:2]] == ["user", "assistant"]
        assert history[1]["content"] == "你好，我是制度助手。"

        with connect(bootstrapped.database_url) as conn:
            rows = conn.execute(
                f'SELECT status, error, steps, user_id FROM "{bootstrapped.schema}".agent_traces '
                "WHERE status = %s",
                ("error",),
            ).fetchall()
        assert len(rows) == 1
        status, error, steps, user_id = rows[0]
        assert status == "error" and error.startswith("reply_chitchat:")
        step_nodes = [step["node"] for step in (steps or [])]
        assert step_nodes == ["initialize", "fast_route"]
        me = client.get("/auth/me").json()
        assert str(user_id) == me["id"]

        chat.stream_error = None
        third = _ask(client, "你好", session_id=session_id)
        assert third[-1]["event"] == "done"
        history = client.get(f"/chat/sessions/{session_id}/messages").json()["messages"]
        assert [m["role"] for m in history[:2]] == ["user", "assistant"]
        assert [m["role"] for m in history[-2:]] == ["user", "assistant"]
        assert history[-1]["content"] == "再次你好。"
        assert agent_history_matches(client, session_id)
    finally:
        client.inner.__exit__(None, None, None)
