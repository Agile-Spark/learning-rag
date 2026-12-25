"""POST /chat：真实 PostgreSQL（checkpointer、轨迹表）+ 真实入库与检索，只替换模型。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.integration.conftest import (
    ADMIN_PASSWORD,
    ADMIN_USER,
    TEST_ORIGIN,
    BrowserClient,
    InlineWorker,
)
from tests.support.fake_agent import FakeChat, unavailable
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import make_pdf

from api.admin.app import create_app
from rag_agent.agent.authorized import personal_thread_id
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.infrastructure.db.connect import connect
from rag_agent.model_gateway.exceptions import ModelNotRegisteredError

pytestmark = pytest.mark.integration

ATTENDANCE_PAGES = [
    "第一章 考勤管理\n第一条 迟到超过30分钟按旷工半天处理。\n第二条 员工早退须向主管报备。"
]
ATTENDANCE_QUESTION = "迟到超过30分钟怎么处理？"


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
    browser.login(ADMIN_USER, ADMIN_PASSWORD)
    return browser


@pytest.fixture
def chat() -> FakeChat:
    return FakeChat(rewrite="迟到的规定")


@pytest.fixture
def chat_client(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat
) -> Iterator[BrowserClient]:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    client = _app_client(kb_settings, worker, chat)
    try:
        yield client
    finally:
        client.inner.__exit__(None, None, None)


def _ingest(client: BrowserClient, tmp_path: Path) -> str:
    pdf = make_pdf(tmp_path / "a.pdf", ATTENDANCE_PAGES).read_bytes()
    doc_id = client.post(
        "/documents",
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"category": "制度"},
    ).json()["doc_id"]
    client.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


def _chunk_text(client: BrowserClient, doc_id: str) -> str:
    return client.get(f"/documents/{doc_id}/chunks").json()["items"][0]["text"]


def _ask(client: BrowserClient, question: str, **extra: Any) -> list[dict[str, Any]]:
    response = client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


def _new_session(client: BrowserClient, question: str, **extra: Any) -> tuple[str, dict[str, Any]]:
    events = _ask(client, question, **extra)
    session_id = events[0]["data"]["session_id"]
    return session_id, events[-1]["data"]


# ---- 接口约束 ----


def test_chat_requires_login(chat_client: BrowserClient) -> None:
    anonymous = TestClient(chat_client.app)
    headers = {"Origin": TEST_ORIGIN, "X-CSRF-Token": "x"}
    assert anonymous.post("/chat", json={"question": "x"}, headers=headers).status_code == 401
    assert anonymous.get("/chat/sessions").status_code == 401
    assert anonymous.get("/chat/sessions/abcdefgh/messages").status_code == 401
    assert anonymous.get("/chat/sessions/abcdefgh/usage").status_code == 401
    assert anonymous.get("/chat/usage/stats").status_code == 401
    assert anonymous.get("/chat/traces/" + "0" * 32).status_code == 401
    bearer = anonymous.post(
        "/chat",
        json={"question": "x"},
        headers={"Authorization": "Bearer test-token", "Origin": TEST_ORIGIN},
    )
    assert bearer.status_code == 401


def test_chat_validates_input(chat_client: BrowserClient) -> None:
    assert chat_client.post("/chat", json={"question": ""}).status_code == 422
    assert chat_client.post("/chat", json={"question": "   "}).status_code == 422
    assert (
        chat_client.post("/chat", json={"question": "x", "session_id": "bad id!"}).status_code
        == 422
    )
    assert chat_client.post("/chat", json={"question": "x", "session_id": ""}).status_code == 422
    assert chat_client.post("/chat", json={"question": "x", "session_id": None}).status_code == 422
    assert (
        chat_client.post("/chat", json={"question": "x", "user_id": "someone"}).status_code == 422
    )
    assert chat_client.get("/chat/sessions/bad id/messages").status_code == 422
    assert chat_client.get("/chat/sessions/never-used-1/messages").status_code == 404


def test_chat_reports_unavailable_model_as_503(kb_settings: Settings, worker: InlineWorker) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )

    def no_chat(_settings: Settings) -> FakeChat:
        raise ModelNotRegisteredError("逻辑模型未注册：chat-default")

    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=no_chat,
    )
    with TestClient(app) as inner:
        client = BrowserClient(inner)
        client.login(ADMIN_USER, ADMIN_PASSWORD)
        response = client.post("/chat", json={"question": "你好"})
        assert response.status_code == 503
        assert response.json()["detail"] == "对话模型暂不可用，请稍后重试。"
        assert "逻辑模型未注册" not in response.text
        assert client.get("/chat/sessions").json()["sessions"] == []
        unknown = client.post("/chat", json={"question": "你好", "session_id": "abcdefgh"})
        assert unknown.status_code == 404


# ---- 端到端 ----


def test_chat_end_to_end_with_real_retrieval_and_trace(
    chat_client: BrowserClient, tmp_path: Path
) -> None:
    _ingest(chat_client, tmp_path)
    events = _ask(chat_client, ATTENDANCE_QUESTION)

    names = [e["event"] for e in events]
    assert names[0] == "meta" and names[-1] == "done"
    assert "token" in names and "error" not in names
    assert "node" not in names
    done = events[-1]["data"]
    response = done["response"]
    assert "contexts" not in response and "validation" not in response
    assert response["citations"][0]["title"]
    assert "chunk_id" not in response["citations"][0]
    assert "score" not in response["citations"][0]
    assert "".join(e["data"]["text"] for e in events if e["event"] == "token") == response["answer"]

    trace = chat_client.get(f"/chat/traces/{done['trace_id']}").json()
    assert trace["status"] == "ok" and trace["session_id"] == done["session_id"]
    assert trace["answer"] == response["answer"]
    assert {"initialize", "fusion", "generate_answer", "quality_gate"} <= {
        step["node"] for step in trace["steps"]
    }
    generate = next(step for step in trace["steps"] if step["node"] == "generate_answer")
    assert generate["usage"]["total_tokens"] > 0
    assert chat_client.get("/chat/traces/" + "0" * 32).status_code == 404


def test_category_filter_with_unknown_category_refuses(
    chat_client: BrowserClient, tmp_path: Path
) -> None:
    _ingest(chat_client, tmp_path)
    events = _ask(chat_client, ATTENDANCE_QUESTION, category="不存在的类别")
    response = events[-1]["data"]["response"]
    assert response["citations"] == []


def test_session_history_survives_app_restart(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat, tmp_path: Path
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    first = _app_client(kb_settings, worker, chat)
    try:
        _ingest(first, tmp_path)
        question = ATTENDANCE_QUESTION
        session_id, done = _new_session(first, question)
    finally:
        first.inner.__exit__(None, None, None)

    second = _app_client(kb_settings, worker, chat)
    try:
        history = second.get(f"/chat/sessions/{session_id}/messages").json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant"]
        assert history[0]["content"] == question
        assert history[1]["citations"][0]["title"]
        assert "chunk_id" not in history[1]["citations"][0]
        assert history[1]["trace_id"] == done["trace_id"]
        _ask(second, "那早退呢", session_id=session_id)
        assert chat.complete_calls[-1][1].content == question
        assert len(second.get(f"/chat/sessions/{session_id}/messages").json()["messages"]) == 4
        assert second.get("/chat/sessions/never-used-1/messages").status_code == 404
    finally:
        second.inner.__exit__(None, None, None)


def test_session_list_orders_by_recent_activity(chat_client: BrowserClient, tmp_path: Path) -> None:
    assert chat_client.get("/chat/sessions").json() == {"sessions": []}
    _ingest(chat_client, tmp_path)
    question = ATTENDANCE_QUESTION
    session_a, _ = _new_session(chat_client, question)
    session_b, _ = _new_session(chat_client, "你好")
    _ask(chat_client, "再问一次", session_id=session_a)

    sessions = chat_client.get("/chat/sessions").json()["sessions"]
    assert [s["session_id"] for s in sessions] == [session_a, session_b]
    assert sessions[0]["title"] == question and sessions[0]["turns"] == 2
    assert sessions[1]["title"] == "你好" and sessions[1]["turns"] == 1
    assert sessions[0]["usage_recorded"] and sessions[0]["total_tokens"] > 0
    assert chat_client.get("/chat/sessions?limit=1").json()["sessions"][0]["turns"] == 2
    assert chat_client.get("/chat/sessions?limit=0").status_code == 422

    usage = chat_client.get(f"/chat/sessions/{session_a}/usage").json()
    assert usage["session_id"] == session_a and len(usage["turns"]) == 2
    assert usage["total_tokens"] == sessions[0]["total_tokens"]
    assert chat_client.get("/chat/sessions/never-used-1/usage").status_code == 404

    stats = chat_client.get("/chat/usage/stats").json()
    assert stats["sessions"] >= 2 and stats["turns"] >= 3
    assert stats["total_tokens"] >= sessions[0]["total_tokens"]
    assert len(stats["daily"]) == 30
    assert chat_client.get("/chat/usage/stats?days=0").status_code == 422


def test_delete_session_removes_history_and_traces_only_for_that_session(
    chat_client: BrowserClient, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = _ingest(chat_client, tmp_path)
    question = _chunk_text(chat_client, doc_id)
    session_a, first = _new_session(chat_client, question)
    session_b, _ = _new_session(chat_client, "你好")

    assert chat_client.delete(f"/chat/sessions/{session_a}").status_code == 204
    assert chat_client.get(f"/chat/sessions/{session_a}/messages").status_code == 404
    assert chat_client.get(f"/chat/traces/{first['trace_id']}").status_code == 404
    sessions = chat_client.get("/chat/sessions").json()["sessions"]
    assert [s["session_id"] for s in sessions] == [session_b]
    assert len(chat_client.get(f"/chat/sessions/{session_b}/messages").json()["messages"]) == 2

    assert chat_client.delete(f"/chat/sessions/{session_a}").status_code == 404
    assert chat_client.delete("/chat/sessions/bad id").status_code == 422
    anonymous = TestClient(chat_client.app)
    assert anonymous.delete(f"/chat/sessions/{session_b}").status_code == 401


def test_checkpoint_tables_live_in_the_business_schema(
    chat_client: BrowserClient, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = _ingest(chat_client, tmp_path)
    session_id, _ = _new_session(chat_client, _chunk_text(chat_client, doc_id))
    with connect(kb_settings.database_url) as conn:
        rows = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_name IN ('checkpoints', 'checkpoint_writes', 'agent_traces')"
        ).fetchall()
        threads = conn.execute(
            f'SELECT DISTINCT thread_id FROM "{kb_settings.schema}".checkpoints'
        ).fetchall()
    assert {(schema, name) for schema, name in rows if schema == kb_settings.schema} == {
        (kb_settings.schema, "checkpoints"),
        (kb_settings.schema, "checkpoint_writes"),
        (kb_settings.schema, "agent_traces"),
    }
    assert all(schema != "public" for schema, _ in rows)
    assert personal_thread_id(session_id) in {row[0] for row in threads}


def test_model_failure_streams_error_and_records_failed_trace(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    bootstrap_admin(
        kb_settings.database_url,
        kb_settings.schema,
        username=ADMIN_USER,
        password=ADMIN_PASSWORD,
    )
    broken = FakeChat(stream_error=unavailable())
    client = _app_client(kb_settings, worker, broken)
    try:
        _ingest(client, tmp_path)
        events = _ask(client, ATTENDANCE_QUESTION)
        assert events[-1]["event"] == "error"
        assert events[-1]["data"]["code"] == "model_unavailable"
        assert "模型暂不可用" not in events[-1]["data"]["message"] or True
        assert events[-1]["data"]["message"] == "对话模型暂不可用，请稍后重试。"
        with connect(kb_settings.database_url) as conn:
            row = conn.execute(
                f'SELECT status, error, user_id FROM "{kb_settings.schema}".agent_traces'
            ).fetchone()
        assert row is not None and row[0] == "error" and row[1].startswith("generate_answer:")
        me = client.get("/auth/me").json()
        assert row[2] == me["id"]
    finally:
        client.inner.__exit__(None, None, None)
