"""Agent 运行时：持有 Postgres checkpointer 与编译好的图，对外提供流式对话与会话历史。

stream_chat 产出的事件（api 层原样转成 SSE）：
  meta   {request_id, session_id}
  node   {node, status, duration_ms, input, summary[, reason][, usage]}  每个节点完成时
  token  {text}                                           答案的增量文本
  reset  {}                                               丢弃已输出的答案草稿（重新生成 / 兜底）
  done   {response, trace_id, session_id, latency_ms}
  error  {code, message}
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph.state import CompiledStateGraph
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.graphs.rag_qa import build_rag_graph
from rag_agent.agent.tracing import NODE_ATTR
from rag_agent.infrastructure.schema_bind import validate_schema_name
from rag_agent.model_gateway.exceptions import ModelGatewayError, ModelUnavailableError
from rag_agent.observability.langsmith import (
    TracedChat,
    TracedReranker,
    configure_langsmith,
    flush_langsmith,
)

logger = logging.getLogger(__name__)

POOL_MAX_SIZE = 10
# row_factory=dict_row 的连接池，也是 PostgresSaver 要求的类型
CheckpointPool = ConnectionPool[Connection[DictRow]]


def open_checkpointer(database_url: str, schema: str) -> tuple[CheckpointPool, PostgresSaver]:
    """checkpointer 的表建在业务 schema 里（连接的 search_path 指向它），随 schema 一起清理。"""
    validate_schema_name(schema)
    pool: CheckpointPool = ConnectionPool(
        conninfo=database_url,
        max_size=POOL_MAX_SIZE,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
        open=True,
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return pool, saver


class AgentRuntime:
    def __init__(
        self,
        deps: AgentDeps,
        checkpointer: BaseCheckpointSaver,
        *,
        pool: CheckpointPool | None = None,
    ) -> None:
        self._deps = deps
        self._pool = pool
        self._tracing = False
        self._checkpointer = checkpointer
        self._graph: CompiledStateGraph = build_rag_graph(deps, checkpointer)

    @classmethod
    def create(cls, deps: AgentDeps) -> AgentRuntime:
        tracing = configure_langsmith()
        if tracing:
            deps = _with_traced_models(deps)
        pool, saver = open_checkpointer(deps.settings.database_url, deps.settings.schema)
        runtime = cls(deps, saver, pool=pool)
        runtime._tracing = tracing
        return runtime

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
        if self._tracing:
            flush_langsmith()

    # ---- 对话 ----

    def stream_chat(
        self,
        question: str,
        *,
        session_id: str | None = None,
        user_id: str = "admin",
        category: str = "",
    ) -> Iterator[dict[str, Any]]:
        session_id = session_id or uuid.uuid4().hex
        request_id = uuid.uuid4().hex
        started = time.monotonic()
        yield {"event": "meta", "data": {"request_id": request_id, "session_id": session_id}}

        steps: list[dict[str, Any]] = []
        response: dict[str, Any] = {}
        trace_id = ""
        trace_record: dict[str, Any] | None = None
        try:
            for mode, chunk in self._graph.stream(
                {
                    "question": question,
                    "request_id": request_id,
                    "session_id": session_id,
                    "user_id": user_id,
                    "category": category,
                },
                {
                    "configurable": {"thread_id": session_id},
                    # LangSmith：run_name / tags / metadata 只在开启追踪时有用；
                    # session_id 会让同一会话的多次运行在 LangSmith 里归成一个 Thread
                    "run_name": "rag_qa",
                    "tags": ["rag-agent"],
                    "metadata": {
                        "session_id": session_id,
                        "request_id": request_id,
                        "user_id": user_id,
                        "category": category,
                    },
                },
                stream_mode=["updates", "custom"],
            ):
                # 多模式 stream 的类型标注太宽；两种模式的负载在运行时都是 dict
                payload = cast("dict[str, Any]", chunk)
                if mode == "custom":
                    yield {
                        "event": payload["type"],
                        "data": {k: v for k, v in payload.items() if k != "type"},
                    }
                    continue
                for node, update in payload.items():
                    if not update:
                        continue
                    if update.get("trace"):
                        record = update["trace"][-1]
                        steps.append(record)
                        yield {"event": "node", "data": record}
                    if node == "format_response":
                        response = update["response"]
                    elif node == "persist_trace":
                        trace_id = update["trace_id"]
                        trace_record = update.get("trace_record")
        except Exception as exc:
            code, message = _describe_error(exc)
            logger.exception("对话失败 request_id=%s", request_id)
            self._save_failed_trace(
                request_id, session_id, question, steps, exc, started, trace_id=trace_id
            )
            yield {"event": "error", "data": {"code": code, "message": message}}
            return
        yield {
            "event": "done",
            "data": {
                "response": response,
                "trace_id": trace_id,
                "session_id": session_id,
                "latency_ms": int((time.monotonic() - started) * 1000),
            },
        }
        self._save_ok_trace(trace_record)

    def _save_ok_trace(self, record: dict[str, Any] | None) -> None:
        if record is None or self._deps.traces is None:
            return
        try:
            self._deps.traces.save(record)
        except Exception:
            logger.exception("轨迹落库失败 trace_id=%s", record.get("trace_id"))

    def _save_failed_trace(
        self,
        request_id: str,
        session_id: str,
        question: str,
        steps: list[dict[str, Any]],
        exc: Exception,
        started: float,
        *,
        trace_id: str,
    ) -> None:
        if self._deps.traces is None:
            return
        failed = getattr(exc, NODE_ATTR, "")
        try:
            self._deps.traces.save(
                {
                    "trace_id": trace_id or uuid.uuid4().hex,
                    "request_id": request_id,
                    "session_id": session_id,
                    "user_id": "admin",
                    "question": question,
                    "status": "error",
                    "error": f"{failed}: {type(exc).__name__}: {exc}"[:1000],
                    "steps": steps,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                }
            )
        except Exception:
            logger.exception("失败轨迹落库失败 request_id=%s", request_id)

    # ---- 会话历史 ----

    def delete_session(self, session_id: str) -> None:
        """删除会话：checkpointer 里的对话状态与执行轨迹。先删对话，失败时会话仍在列表里可重试。"""
        self._checkpointer.delete_thread(session_id)
        if self._deps.traces is not None:
            self._deps.traces.delete_session(session_id)

    def history(self, session_id: str) -> list[dict[str, Any]]:
        """某个会话已完成的消息（用户与助手），按时间顺序。"""
        snapshot = self._graph.get_state({"configurable": {"thread_id": session_id}})
        messages = (snapshot.values or {}).get("messages", [])
        items: list[dict[str, Any]] = []
        for message in messages:
            if isinstance(message, HumanMessage):
                items.append({"role": "user", "content": str(message.content)})
            elif isinstance(message, AIMessage):
                extra = message.additional_kwargs
                items.append(
                    {
                        "role": "assistant",
                        "content": str(message.content),
                        "citations": extra.get("citations", []),
                        "trace_id": extra.get("trace_id", ""),
                    }
                )
        return items


def _with_traced_models(deps: AgentDeps) -> AgentDeps:
    """开启 LangSmith 时，把聊天与重排包成子运行；检索与图节点不需要包装。"""
    settings = deps.settings
    chat = (
        deps.chat
        if isinstance(deps.chat, TracedChat)
        else TracedChat(deps.chat, settings.chat_model)
    )
    rewrite_chat = deps.rewrite_chat
    if rewrite_chat is not None and not isinstance(rewrite_chat, TracedChat):
        rewrite_chat = TracedChat(rewrite_chat, settings.rewrite_model)
    reranker = deps.reranker
    if reranker is not None and not isinstance(reranker, TracedReranker):
        reranker = TracedReranker(reranker, settings.rerank_model)
    return replace(deps, chat=chat, rewrite_chat=rewrite_chat, reranker=reranker)


def _describe_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, ModelUnavailableError):
        return "model_unavailable", str(exc)
    if isinstance(exc, ModelGatewayError):
        return "model_error", str(exc)
    return "internal", "服务内部错误，请稍后重试。"
