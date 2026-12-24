"""公开响应白名单：内部字段与未知事件不得外泄。"""

from api.admin.public import project_event, project_history_message, project_trace

MARKER = "LEAK_MARKER_CONTEXTS"


def test_project_event_drops_node_and_unknown() -> None:
    assert project_event({"event": "node", "data": {"node": "fusion", "contexts": MARKER}}) is None
    assert project_event({"event": "debug", "data": {"text": MARKER}}) is None


def test_project_done_keeps_whitelist_only() -> None:
    projected = project_event(
        {
            "event": "done",
            "data": {
                "session_id": "sess12345",
                "trace_id": "a" * 32,
                "latency_ms": 12,
                "response": {
                    "answer": "ok",
                    "partial": False,
                    "contexts": [MARKER],
                    "validation": {"fallback": True},
                    "citations": [
                        {
                            "index": 1,
                            "title": "制度",
                            "category": "现行制度",
                            "article_no": "第1条",
                            "page": 2,
                            "text": "正文",
                            "chunk_id": "x",
                            "score": 0.9,
                            "path": MARKER,
                        }
                    ],
                },
            },
        }
    )
    assert projected is not None
    dumped = str(projected)
    assert MARKER not in dumped
    assert "contexts" not in dumped
    assert "chunk_id" not in dumped
    assert "score" not in dumped
    assert projected["data"]["response"]["citations"][0] == {
        "index": 1,
        "title": "制度",
        "category": "现行制度",
        "article_no": "第1条",
        "page": 2,
        "text": "正文",
    }


def test_history_and_trace_drop_internal_keys() -> None:
    message = project_history_message(
        {
            "role": "assistant",
            "content": "答案",
            "citations": [{"index": 1, "title": "t", "text": "x", "chunk_id": MARKER}],
            "trace_id": "b" * 32,
            "contexts": [MARKER],
        }
    )
    assert MARKER not in str(message)
    trace = project_trace(
        {
            "trace_id": "c" * 32,
            "session_id": "sess",
            "question": "q",
            "intent": "knowledge_qa",
            "status": "ok",
            "answer": "a",
            "error": f"RuntimeError: {MARKER}",
            "steps": [{"node": "fusion", "status": "ok", "duration_ms": 1, "summary": {}}],
            "latency_ms": 1,
            "created_at": "now",
            "thread_id": MARKER,
        }
    )
    assert "thread_id" not in trace
    assert MARKER not in str(trace)
    assert trace["error"] == "服务内部错误，请稍后重试。"
