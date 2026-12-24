"""可信执行上下文。只有对话服务与评测 worker 能构造。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

PERSONAL_THREAD_PREFIX = "chat:v1:"
EVAL_THREAD_PREFIX = "eval:v1:"
EVAL_SESSION_PREFIX = "eval:"
EVAL_USER_ID = "system:evaluation"
TITLE_MAX = 80


@dataclass(frozen=True, slots=True)
class AuthorizedChat:
    user_id: str
    session_id: str
    thread_id: str
    request_id: str
    kind: str  # personal | evaluation
    created: bool = False

    @property
    def is_evaluation(self) -> bool:
        return self.kind == "evaluation"


def personal_thread_id(session_id: str) -> str:
    return f"{PERSONAL_THREAD_PREFIX}{session_id}"


def new_personal_session_id() -> str:
    return uuid.uuid4().hex


def new_request_id() -> str:
    return uuid.uuid4().hex


def evaluation_context() -> AuthorizedChat:
    token = uuid.uuid4().hex
    return AuthorizedChat(
        user_id=EVAL_USER_ID,
        session_id=f"{EVAL_SESSION_PREFIX}{token}",
        thread_id=f"{EVAL_THREAD_PREFIX}{token}",
        request_id=new_request_id(),
        kind="evaluation",
    )


def title_from_question(question: str) -> str:
    text = " ".join(question.split())
    return text[:TITLE_MAX]
