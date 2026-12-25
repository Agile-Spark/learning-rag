from __future__ import annotations

from typing import Any

import pytest

from rag_agent.agent.tools import actions


def test_execute_action_normal_and_zero_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        actions,
        "run_action",
        lambda *args, **kwargs: {"ok": False, "hits": [], "documents": []},
    )
    result = actions.execute_action(Any, {"type": "search_passages"}, category="")
    assert result == {
        "ok": False,
        "hits": [],
        "documents": [],
        "error_code": None,
        "retryable": False,
    }


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (ValueError("secret SQL"), "invalid_action_params", False),
        (TimeoutError("secret DSN"), "tool_timeout", True),
        (RuntimeError("secret stack"), "tool_execution_error", True),
    ],
)
def test_execute_action_classifies_without_leaking(
    monkeypatch: pytest.MonkeyPatch, error: Exception, code: str, retryable: bool
) -> None:
    def boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise error

    monkeypatch.setattr(actions, "run_action", boom)
    result = actions.execute_action(Any, {"type": "search_passages"}, category="")
    assert result["error_code"] == code
    assert result["retryable"] is retryable
    assert "secret" not in str(result)


def test_execute_action_rejects_unknown_action() -> None:
    result = actions.execute_action(Any, {"type": "drop_database"}, category="")
    assert result["error_code"] == "invalid_action_type"
    assert result["retryable"] is False
