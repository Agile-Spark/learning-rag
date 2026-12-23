"""POST /chat：真实 PostgreSQL（checkpointer、轨迹表）+ 真实入库与检索，只替换模型。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.integration.conftest import AUTH, InlineWorker
from tests.support.fake_agent import FakeChat, unavailable
from tests.support.fake_embedder import FakeEmbedder
from tests.support.pdfs import ARTICLE_PAGES, make_pdf

from api.admin.app import create_app
from rag_agent.config import Settings
from rag_agent.infrastructure.db.connect import connect
from rag_agent.model_gateway.exceptions import ModelNotRegisteredError

pytestmark = pytest.mark.integration


def parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        name, _, data = block.partition("\ndata: ")
        events.append({"event": name.removeprefix("event: "), "data": json.loads(data)})
    return events


def _app_client(kb_settings: Settings, worker: InlineWorker, chat: FakeChat) -> TestClient:
    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=lambda _s: chat,
    )
    return TestClient(app, headers=AUTH)


@pytest.fixture
def chat() -> FakeChat:
    return FakeChat(rewrite="迟到的规定")


@pytest.fixture
def chat_client(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat
) -> Iterator[TestClient]:
    with _app_client(kb_settings, worker, chat) as client:
        yield client


def _ingest(client: TestClient, tmp_path: Path) -> str:
    pdf = make_pdf(tmp_path / "a.pdf", ARTICLE_PAGES).read_bytes()
    doc_id = client.post(
        "/documents",
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data={"category": "制度"},
    ).json()["doc_id"]
    client.post("/documents/process", json={"doc_ids": [doc_id]})
    return doc_id


def _chunk_text(client: TestClient, doc_id: str) -> str:
    return client.get(f"/documents/{doc_id}/chunks").json()["items"][0]["text"]


def _ask(client: TestClient, question: str, **extra: Any) -> list[dict[str, Any]]:
    response = client.post("/chat", json={"question": question, **extra})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


# ---- 接口约束 ----


def test_chat_requires_token(chat_client: TestClient) -> None:
    anonymous = TestClient(chat_client.app)  # 不带默认的 Authorization 头
    assert anonymous.post("/chat", json={"question": "x"}).status_code == 401
    assert anonymous.get("/chat/sessions").status_code == 401
    assert anonymous.get("/chat/sessions/abcdefgh/messages").status_code == 401
    assert anonymous.get("/chat/sessions/abcdefgh/usage").status_code == 401
    assert anonymous.get("/chat/usage/stats").status_code == 401
    assert anonymous.get("/chat/traces/" + "0" * 32).status_code == 401


def test_chat_validates_input(chat_client: TestClient) -> None:
    assert chat_client.post("/chat", json={"question": ""}).status_code == 422
    assert chat_client.post("/chat", json={"question": "   "}).status_code == 422
    assert (
        chat_client.post("/chat", json={"question": "x", "session_id": "bad id!"}).status_code
        == 422
    )
    assert chat_client.get("/chat/sessions/bad id/messages").status_code == 422


def test_chat_reports_unavailable_model_as_503(kb_settings: Settings, worker: InlineWorker) -> None:
    def no_chat(_settings: Settings) -> FakeChat:
        raise ModelNotRegisteredError("逻辑模型未注册：chat-default")

    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _s: FakeEmbedder(),
        chat_factory=no_chat,
    )
    with TestClient(app, headers=AUTH) as client:
        response = client.post("/chat", json={"question": "你好"})
    assert response.status_code == 503 and "对话模型不可用" in response.json()["detail"]


# ---- 端到端 ----


def test_chat_end_to_end_with_real_retrieval_and_trace(
    chat_client: TestClient, tmp_path: Path
) -> None:
    doc_id = _ingest(chat_client, tmp_path)
    events = _ask(chat_client, _chunk_text(chat_client, doc_id))

    names = [e["event"] for e in events]
    assert names[0] == "meta" and names[-1] == "done"
    assert "token" in names and "error" not in names
    done = events[-1]["data"]
    response = done["response"]
    assert response["intent"] == "knowledge_qa" and response["evidence_score"] > 0.99
    assert response["citations"][0]["doc_id"] == doc_id
    assert response["citations"][0]["category"] == "制度"
    assert "".join(e["data"]["text"] for e in events if e["event"] == "token") == response["answer"]

    trace = chat_client.get(f"/chat/traces/{done['trace_id']}").json()
    assert trace["status"] == "ok" and trace["session_id"] == done["session_id"]
    assert trace["intent"] == "knowledge_qa" and trace["answer"] == response["answer"]
    assert {"initialize", "fusion", "generate_answer", "quality_gate"} <= {
        step["node"] for step in trace["steps"]
    }
    generate = next(step for step in trace["steps"] if step["node"] == "generate_answer")
    assert generate["usage"]["total_tokens"] > 0
    assert chat_client.get("/chat/traces/" + "0" * 32).status_code == 404


def test_category_filter_with_unknown_category_refuses(
    chat_client: TestClient, tmp_path: Path
) -> None:
    doc_id = _ingest(chat_client, tmp_path)
    events = _ask(chat_client, _chunk_text(chat_client, doc_id), category="不存在的类别")
    response = events[-1]["data"]["response"]
    assert response["evidence_sufficient"] is False and response["citations"] == []


def test_session_history_survives_app_restart(
    kb_settings: Settings, worker: InlineWorker, chat: FakeChat, tmp_path: Path
) -> None:
    with _app_client(kb_settings, worker, chat) as first:
        doc_id = _ingest(first, tmp_path)
        question = _chunk_text(first, doc_id)
        done = _ask(first, question, session_id="session-restart-1")[-1]["data"]
        assert done["session_id"] == "session-restart-1"

    # 全新的应用实例（新的连接池与图），同一个 schema：历史来自 PostgreSQL checkpointer
    with _app_client(kb_settings, worker, chat) as second:
        history = second.get("/chat/sessions/session-restart-1/messages").json()["messages"]
        assert [m["role"] for m in history] == ["user", "assistant"]
        assert history[0]["content"] == question
        assert history[1]["citations"][0]["doc_id"] == doc_id
        assert history[1]["trace_id"] == done["trace_id"]
        # 第二轮能用上历史：改写模型被调用，且看到了第一轮
        _ask(second, "那早退呢", session_id="session-restart-1")
        assert chat.complete_calls[-1][1].content == question
        assert len(second.get("/chat/sessions/session-restart-1/messages").json()["messages"]) == 4
        assert second.get("/chat/sessions/never-used-1/messages").json()["messages"] == []


def test_session_list_orders_by_recent_activity(chat_client: TestClient, tmp_path: Path) -> None:
    assert chat_client.get("/chat/sessions").json() == {"sessions": []}
    doc_id = _ingest(chat_client, tmp_path)
    question = _chunk_text(chat_client, doc_id)
    _ask(chat_client, question, session_id="session-list-a1")
    _ask(chat_client, "你好", session_id="session-list-b1")
    _ask(chat_client, "再问一次", session_id="session-list-a1")

    sessions = chat_client.get("/chat/sessions").json()["sessions"]
    assert [s["session_id"] for s in sessions] == ["session-list-a1", "session-list-b1"]
    assert sessions[0]["title"] == question and sessions[0]["turns"] == 2
    assert sessions[1]["title"] == "你好" and sessions[1]["turns"] == 1
    assert sessions[0]["usage_recorded"] and sessions[0]["total_tokens"] > 0
    assert chat_client.get("/chat/sessions?limit=1").json()["sessions"][0]["turns"] == 2
    assert chat_client.get("/chat/sessions?limit=0").status_code == 422

    usage = chat_client.get("/chat/sessions/session-list-a1/usage").json()
    assert usage["session_id"] == "session-list-a1" and len(usage["turns"]) == 2
    assert usage["total_tokens"] == sessions[0]["total_tokens"]
    empty = chat_client.get("/chat/sessions/never-used-1/usage").json()
    assert empty["turns"] == [] and empty["total_tokens"] == 0

    stats = chat_client.get("/chat/usage/stats").json()
    assert stats["sessions"] >= 2 and stats["turns"] >= 3
    assert stats["total_tokens"] >= sessions[0]["total_tokens"]
    assert len(stats["daily"]) == 30
    assert chat_client.get("/chat/usage/stats?days=0").status_code == 422


def test_delete_session_removes_history_and_traces_only_for_that_session(
    chat_client: TestClient, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = _ingest(chat_client, tmp_path)
    question = _chunk_text(chat_client, doc_id)
    first = _ask(chat_client, question, session_id="session-del-a1")[-1]["data"]
    _ask(chat_client, "你好", session_id="session-del-b1")

    assert chat_client.delete("/chat/sessions/session-del-a1").status_code == 204
    assert chat_client.get("/chat/sessions/session-del-a1/messages").json()["messages"] == []
    assert chat_client.get(f"/chat/traces/{first['trace_id']}").status_code == 404
    sessions = chat_client.get("/chat/sessions").json()["sessions"]
    assert [s["session_id"] for s in sessions] == ["session-del-b1"]
    assert len(chat_client.get("/chat/sessions/session-del-b1/messages").json()["messages"]) == 2

    # 幂等：不存在的会话也返回 204；非法 id 为 422；需要 token
    assert chat_client.delete("/chat/sessions/session-del-a1").status_code == 204
    assert chat_client.delete("/chat/sessions/bad id").status_code == 422
    assert TestClient(chat_client.app).delete("/chat/sessions/session-del-b1").status_code == 401


def test_checkpoint_tables_live_in_the_business_schema(
    chat_client: TestClient, kb_settings: Settings, tmp_path: Path
) -> None:
    doc_id = _ingest(chat_client, tmp_path)
    _ask(chat_client, _chunk_text(chat_client, doc_id))
    with connect(kb_settings.database_url) as conn:
        rows = conn.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_name IN ('checkpoints', 'checkpoint_writes', 'agent_traces')"
        ).fetchall()
    assert {(schema, name) for schema, name in rows if schema == kb_settings.schema} == {
        (kb_settings.schema, "checkpoints"),
        (kb_settings.schema, "checkpoint_writes"),
        (kb_settings.schema, "agent_traces"),
    }
    assert all(schema != "public" for schema, _ in rows)  # 没有污染 public


def test_model_failure_streams_error_and_records_failed_trace(
    kb_settings: Settings, worker: InlineWorker, tmp_path: Path
) -> None:
    broken = FakeChat(stream_error=unavailable())
    with _app_client(kb_settings, worker, broken) as client:
        doc_id = _ingest(client, tmp_path)
        events = _ask(client, _chunk_text(client, doc_id))
        assert events[-1] == {
            "event": "error",
            "data": {"code": "model_unavailable", "message": "模型暂不可用"},
        }
        with connect(kb_settings.database_url) as conn:
            row = conn.execute(
                f'SELECT status, error FROM "{kb_settings.schema}".agent_traces'
            ).fetchone()
        assert row is not None and row[0] == "error" and row[1].startswith("generate_answer:")
