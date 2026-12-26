"""真实 PostgreSQL 持久化与 SSE 断连：checkpointer、写放大、会话锁与节点异常保护。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    AsyncBrowserClient,
    InlineWorker,
    authenticated_browser,
    call_chat_asgi,
)
from tests.support.fake_agent import FakeChat, FakeSearch, make_deps, unavailable
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import make_pdf

from api.admin.app import create_app
from rag_agent.agent.authorized import AuthorizedChat, personal_thread_id
from rag_agent.agent.chat_sessions import ChatSessionService
from rag_agent.agent.checkpoints import aopen_checkpointer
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


@asynccontextmanager
async def _app_client(kb_settings: Settings, worker: InlineWorker, chat: FakeChat):
    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=lambda _s: chat,
    )
    async with authenticated_browser(app) as browser:
        yield browser


@pytest.fixture
def bootstrapped(kb_settings: Settings) -> Settings:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    return kb_settings


async def _ask(client: AsyncBrowserClient, question: str, **extra: Any) -> list[dict[str, Any]]:
    response = await client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def _ingest(client: AsyncBrowserClient, tmp_path: Path, pages: list[str]) -> str:
    pdf = make_pdf(tmp_path / "rule.pdf", pages).read_bytes()
    doc_id = (
        await client.post(
            "/documents",
            files={"file": ("rule.pdf", pdf, "application/pdf")},
            data={"category": "制度"},
        )
    ).json()["doc_id"]
    await client.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


def _session_state(kb_settings: Settings, session_id: str) -> str:
    with connect(kb_settings.database_url) as conn:
        row = conn.execute(
            f'SELECT state FROM "{kb_settings.schema}".chat_sessions WHERE session_id = %s',
            (session_id,),
        ).fetchone()
    assert row is not None
    return str(row[0])


async def _close_after(client: AsyncBrowserClient, session_id: str, event_name: str) -> list[str]:
    disconnected = asyncio.Event()
    chunks: list[str] = []

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message.get("body"):
            if disconnected.is_set():
                await asyncio.Future()
            frame = message["body"].decode()
            chunks.append(frame)
            if frame.startswith(f"event: {event_name}\n"):
                disconnected.set()

    async with asyncio.timeout(8):
        await call_chat_asgi(
            client, {"question": "谢谢", "session_id": session_id}, disconnected, send
        )
    return chunks


class CountingPostgresSaver(AsyncPostgresSaver):
    def __init__(self, conn: Any) -> None:
        super().__init__(conn)
        self.put_count = 0
        self.write_count = 0

    async def aput(self, *args: Any, **kwargs: Any) -> Any:
        self.put_count += 1
        return await super().aput(*args, **kwargs)

    async def aput_writes(self, *args: Any, **kwargs: Any) -> Any:
        self.write_count += 1
        return await super().aput_writes(*args, **kwargs)


# ---- 正常持久化、多轮续聊与历史一致性 ----


async def test_postgres_persistence_multiturn_and_history_consistency(
    bootstrapped: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    chat = FakeChat(rewrite=RULE_QUESTION)
    async with _app_client(bootstrapped, worker, chat) as client:
        await _ingest(client, tmp_path, RULE_PAGES)
        events = await _ask(client, RULE_QUESTION)
        done = events[-1]["data"]
        session_id = done["session_id"]
        assert done["response"]["citations"]
        first_trace_id = done["trace_id"]

        history = (await client.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant"]
        assert history[1]["citations"][0]["title"]
        assert history[1]["trace_id"] == first_trace_id

        agent = client.app.state.agent
        thread_id = personal_thread_id(session_id)
        raw_history = await agent.ahistory(thread_id)
        assert await agent.ahistory_via_graph(thread_id) == raw_history
        assert raw_history[1]["trace_id"] == first_trace_id
        assert raw_history[1]["citations"][0]["title"]

        second = await _ask(client, "那早退呢", session_id=session_id)
        assert second[-1]["event"] == "done"
        history = (await client.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
        assert history[3]["citations"] and history[3]["trace_id"]
        assert await agent.ahistory_via_graph(thread_id) == await agent.ahistory(thread_id)


# ---- 旧格式 checkpoint 兼容 ----


class LegacyState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    lanes: list[dict[str, Any]]
    retry_lane_ids: list[str]
    adaptive_retry: int
    react_steps: list[dict[str, Any]]


async def test_legacy_postgres_checkpoint_reads_and_continues(
    bootstrapped: Settings, tmp_path: Path
) -> None:
    pool, saver = await aopen_checkpointer(bootstrapped.database_url, bootstrapped.schema)

    async def legacy_node(state: dict[str, Any]) -> dict[str, Any]:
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
    config = {"configurable": {"thread_id": thread_id}}
    legacy_saver = AsyncPostgresSaver(pool)
    await legacy.compile(checkpointer=legacy_saver).ainvoke({}, config)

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
        old = await legacy_saver.aget_tuple(config)
        assert old is not None
        for key, value in {
            "lanes": [{"id": "old"}],
            "retry_lane_ids": ["old"],
            "adaptive_retry": 1,
            "react_steps": [{"iteration": 1}],
        }.items():
            assert old.checkpoint["channel_values"][key] == value
            assert key in old.checkpoint["channel_versions"]

        chat = AuthorizedChat(
            user_id="u1",
            session_id="legacy-session",
            thread_id=thread_id,
            request_id="r1",
            kind="personal",
        )
        events = [event async for event in runtime.astream_chat(RULE_QUESTION, chat)]
        assert events[-1]["event"] == "done"

        history = await runtime.ahistory(thread_id)
        assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
        assert history[0]["content"] == "旧问题"
        assert history[1]["citations"] == [{"index": 1, "title": "制度1"}]
        assert history[1]["trace_id"] == "old-trace"
        assert await runtime.ahistory_via_graph(thread_id) == history
        latest = await legacy_saver.aget_tuple(config)
        assert latest is not None and latest.config != old.config
        transient = {"lanes", "retry_lane_ids", "adaptive_retry", "react_steps", "chitchat_attempt"}
        assert transient.isdisjoint(latest.checkpoint["channel_values"])
        assert transient.isdisjoint(latest.checkpoint["channel_versions"])
    finally:
        await runtime.aclose()


# ---- 写放大计数 ----


async def test_late_cancelled_trace_write_cannot_outlive_session_release(
    bootstrapped: Settings,
) -> None:
    with connect(bootstrapped.database_url) as conn:
        owner_id = conn.execute(
            f'SELECT id FROM "{bootstrapped.schema}".users WHERE username = %s',
            (ADMIN_USER,),
        ).fetchone()[0]
    sessions = ChatSessionService(bootstrapped.database_url, bootstrapped.schema)
    chat = sessions.begin(owner_id, "取消竞态", None)
    trace = {
        "trace_id": "late-cancelled-" + chat.request_id,
        "request_id": chat.request_id,
        "session_id": chat.session_id,
        "user_id": chat.user_id,
        "question": "取消竞态",
        "status": "cancelled",
        "error": None,
        "steps": [],
        "latency_ms": 1,
    }
    conn = connect(bootstrapped.database_url)
    try:
        conn.execute(
            f'SELECT session_id FROM "{bootstrapped.schema}".chat_sessions '
            "WHERE session_id = %s FOR UPDATE",
            (chat.session_id,),
        )
        conn.execute(
            f'UPDATE "{bootstrapped.schema}".chat_sessions '
            "SET state = 'ready', active_request_id = NULL WHERE session_id = %s",
            (chat.session_id,),
        )
        late_save = asyncio.create_task(
            TraceStore(bootstrapped.database_url, bootstrapped.schema).asave_cancelled(trace)
        )
        await asyncio.sleep(0.1)
        conn.commit()
        await late_save
    finally:
        conn.close()

    with connect(bootstrapped.database_url) as check:
        assert check.execute(
            f'SELECT count(*) FROM "{bootstrapped.schema}".agent_traces WHERE request_id = %s',
            (chat.request_id,),
        ).fetchone() == (0,)


async def test_postgres_put_count_with_exit_durability(
    bootstrapped: Settings, tmp_path: Path
) -> None:
    pool, _ = await aopen_checkpointer(bootstrapped.database_url, bootstrapped.schema)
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
        events = [event async for event in runtime.astream_chat(RULE_QUESTION, chat)]
        assert events[-1]["event"] == "done"
        assert counting.put_count <= 2
        assert counting.write_count == 0
        assert len(await runtime.ahistory(personal_thread_id("write-amp"))) == 2
    finally:
        await runtime.aclose()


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


async def test_postgres_standard_parallel_retrieval_trace_order_is_consistent(
    bootstrapped: Settings, tmp_path: Path
) -> None:
    search = DelayedStandardSearch(dense_delay=0.15)
    traces = TraceStore(bootstrapped.database_url, bootstrapped.schema)
    pool, saver = await aopen_checkpointer(bootstrapped.database_url, bootstrapped.schema)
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
        events = [event async for event in runtime.astream_chat(RULE_QUESTION, chat)]
        assert events[-1]["event"] == "done"
        steps = [event["data"] for event in events if event["event"] == "node"]
        trace = (
            await runtime._graph.aget_state({"configurable": {"thread_id": chat.thread_id}})
        ).values["trace"]
        with connect(bootstrapped.database_url) as conn:
            row = conn.execute(
                f'SELECT steps FROM "{bootstrapped.schema}".agent_traces WHERE trace_id = %s',
                (events[-1]["data"]["trace_id"],),
            ).fetchone()
        assert row is not None
        assert search.completed == ["sparse", "dense"]
        assert [step["node"] for step in steps][3:5] == ["dense_retrieval", "sparse_retrieval"]
        assert steps == row[0]
        assert not trace
    finally:
        await runtime.aclose()


# ---- SSE 中途断连 ----


@pytest.mark.parametrize("event_name", ["meta", "token"])
async def test_sse_disconnect_releases_session_lock_and_preserves_history(
    bootstrapped: Settings,
    worker: InlineWorker,
    caplog: pytest.LogCaptureFixture,
    event_name: str,
) -> None:
    chat = FakeChat(chitchat_answers=["你好，我是制度助手。", "不客气，很高兴帮你。", "再次你好。"])
    async with _app_client(bootstrapped, worker, chat) as client:
        first = await _ask(client, "你好")
        session_id = first[0]["data"]["session_id"]

        with caplog.at_level(logging.ERROR):
            chunks = await _close_after(client, session_id, event_name)
        assert chunks and chunks[0].startswith("event: meta")
        assert "对话失败" not in caplog.text
        assert _session_state(bootstrapped, session_id) == "ready"

        # 断连后同会话下一次请求不被 409 挡住，且能正常完成持久化。
        next_events = await _ask(client, "你好", session_id=session_id)
        assert next_events[-1]["event"] == "done"
        messages = (await client.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]
        assert [m["role"] for m in messages[:2]] == ["user", "assistant"]
        assert messages[1]["content"] == "你好，我是制度助手。"
        assert messages[-2]["role"] == "user" and messages[-1]["role"] == "assistant"
        agent = client.app.state.agent
        thread_id = personal_thread_id(session_id)
        assert await agent.ahistory_via_graph(thread_id) == await agent.ahistory(thread_id)


async def agent_history_matches(client: AsyncBrowserClient, session_id: str) -> bool:
    agent = client.app.state.agent
    thread_id = personal_thread_id(session_id)
    return await agent.ahistory_via_graph(thread_id) == await agent.ahistory(thread_id)


# ---- 中途节点异常保护 ----


async def test_node_exception_preserves_history_and_saves_failed_trace(
    bootstrapped: Settings, worker: InlineWorker
) -> None:
    chat = FakeChat(chitchat_answers=["你好，我是制度助手。", "再次你好。"])
    async with _app_client(bootstrapped, worker, chat) as client:
        first = await _ask(client, "你好")
        session_id = first[0]["data"]["session_id"]

        chat.stream_error = unavailable()
        failed = await _ask(client, "谢谢", session_id=session_id)
        assert failed[-1]["event"] == "error"
        assert failed[-1]["data"]["code"] == "model_unavailable"
        assert _session_state(bootstrapped, session_id) == "ready"

        history = (await client.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]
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
        me = (await client.get("/auth/me")).json()
        assert str(user_id) == me["id"]

        chat.stream_error = None
        third = await _ask(client, "你好", session_id=session_id)
        assert third[-1]["event"] == "done"
        history = (await client.get(f"/chat/sessions/{session_id}/messages")).json()["messages"]
        assert [m["role"] for m in history[:2]] == ["user", "assistant"]
        assert [m["role"] for m in history[-2:]] == ["user", "assistant"]
        assert history[-1]["content"] == "再次你好。"
        assert await agent_history_matches(client, session_id)
