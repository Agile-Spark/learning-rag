"""Agent 运行时：持有 Postgres checkpointer 与编译好的图，对外提供流式对话与会话历史。

astream_chat 产出的内部事件（HTTP 层再投影为公开 SSE）：
  meta   {request_id, session_id}
  node   {node, status, duration_ms, input, summary[, reason][, usage]}  每个节点完成时
  token  {text}                                           答案的增量文本
  reset  {}                                               丢弃已输出的答案草稿（重新生成 / 兜底）
  done   {response, trace_id, session_id, latency_ms}
  error  {code, message}
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import replace
from typing import Any, cast

from anyio import CancelScope
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.constants import CONFIG_KEY_CHECKPOINTER
from langgraph.graph.state import CompiledStateGraph

from rag_agent.agent.authorized import AuthorizedChat, evaluation_context
from rag_agent.agent.checkpoints import (
    AsyncCheckpointPool,
    CompletedTurnSaver,
    acheckpoint_transaction,
    adelete_thread,
    ahistory_from_checkpointer,
    aopen_checkpointer,
)
from rag_agent.agent.deps import AgentDeps, run_in_search_executor
from rag_agent.agent.graphs.rag_qa import build_rag_graph
from rag_agent.agent.tracing import NODE_ATTR
from rag_agent.model_gateway.exceptions import ModelGatewayError, ModelUnavailableError
from rag_agent.model_gateway.ledger import RunLedger, bind_run_ledger
from rag_agent.observability.langsmith import (
    TracedChat,
    TracedReranker,
    configure_langsmith,
    flush_langsmith,
)
from rag_agent.observability.traces import TraceStore

logger = logging.getLogger(__name__)

GRAPH_RECURSION_LIMIT = 64
GRAPH_MAX_CONCURRENCY = 4
CANCELLED_TRACE_TIMEOUT_SECONDS = 2.0
_SUBGRAPH_NODES = frozenset({"execute_agentic", "execute_adaptive"})
# 并行执行的同批步骤（Adaptive Send 动作、Standard 双路检索）在 trace.input 中携带顺序下标。
_PARALLEL_ORDER_KEY = "order"


class AgentRuntime:
    def __init__(
        self,
        deps: AgentDeps,
        checkpointer: BaseCheckpointSaver,
        *,
        pool: AsyncCheckpointPool | None = None,
    ) -> None:
        self._deps = deps
        self._pool = pool
        self._tracing = False
        self._checkpointer = checkpointer
        self._graph: CompiledStateGraph = build_rag_graph(checkpointer)

    @classmethod
    async def acreate(
        cls,
        deps: AgentDeps,
        *,
        checkpointer: BaseCheckpointSaver | None = None,
        pool: AsyncCheckpointPool | None = None,
    ) -> AgentRuntime:
        tracing = configure_langsmith()
        if tracing:
            deps = _with_traced_models(deps)
        if checkpointer is None:
            settings = deps.settings
            pool, checkpointer = await aopen_checkpointer(
                settings.database_url,
                settings.schema,
                max_size=settings.checkpoint_pool_max_size,
                timeout=settings.checkpoint_pool_timeout_seconds,
            )
        runtime = cls(deps, checkpointer, pool=pool)
        runtime._tracing = tracing
        return runtime

    async def aclose(self) -> None:
        if self._pool is not None:
            await self._pool.close()
        if self._tracing:
            await run_in_search_executor(self._deps, flush_langsmith)

    @property
    def checkpointer(self) -> BaseCheckpointSaver:
        return self._checkpointer

    # ---- 对话 ----

    async def astream_chat(
        self,
        question: str,
        chat: AuthorizedChat,
        *,
        category: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        request_id = chat.request_id
        session_id = chat.session_id
        user_id = chat.user_id
        started = time.monotonic()
        yield {"event": "meta", "data": {"request_id": request_id, "session_id": session_id}}

        steps: list[dict[str, Any]] = []
        response: dict[str, Any] = {}
        trace_id = ""
        trace_record: dict[str, Any] | None = None
        # 并行步骤的更新按完成顺序到达 stream，父图 reducer 按任务顺序合并；
        # 按 trace.input 里的 order 缓冲同批步骤，保证 node 事件与 steps 和父状态一致。
        pending: dict[tuple[str, ...], list[tuple[int, str, dict[str, Any]]]] = {}
        ledger = RunLedger()
        closing = False

        async def close_graph() -> None:
            nonlocal closing
            closing = True
            with bind_run_ledger(ledger):
                await graph_stream.aclose()

        committed = False

        def emit_update(node: str, update: dict[str, Any]) -> list[dict[str, Any]]:
            nonlocal response, trace_id, trace_record
            record = update["trace"][-1]
            steps.append(record)
            events: list[dict[str, Any]] = [{"event": "node", "data": record}]
            if node == "format_response":
                response = update["response"]
            elif node == "persist_trace":
                trace_id = update["trace_id"]
                trace_record = update.get("trace_record")
            return events

        def flush_pending(namespace: tuple[str, ...]) -> list[dict[str, Any]]:
            queued = pending.pop(namespace, None)
            if not queued:
                return []
            queued.sort(key=lambda item: item[0])
            events: list[dict[str, Any]] = []
            for _, node, update in queued:
                events.extend(emit_update(node, update))
            return events

        def flush_all_pending() -> list[dict[str, Any]]:
            events: list[dict[str, Any]] = []
            for namespace in list(pending):
                events.extend(flush_pending(namespace))
            return events

        saver = CompletedTurnSaver(self._checkpointer)
        graph_stream = self._graph.astream(
            {
                "question": question,
                "request_id": request_id,
                "session_id": session_id,
                "user_id": user_id,
                "category": category,
            },
            {
                "configurable": {
                    "thread_id": chat.thread_id,
                    CONFIG_KEY_CHECKPOINTER: saver,
                },
                "run_name": "rag_qa",
                "tags": ["rag-agent"],
                "metadata": {
                    "session_id": session_id,
                    "request_id": request_id,
                    "user_id": user_id,
                    "category": category,
                },
                "recursion_limit": GRAPH_RECURSION_LIMIT,
                "max_concurrency": GRAPH_MAX_CONCURRENCY,
            },
            context=self._deps,
            stream_mode=["updates", "custom"],
            subgraphs=True,
            durability="exit",
        )
        try:
            while True:
                try:
                    # 每次驱动结束后恢复消费者上下文，迭代器可以由不同 Task 驱动。
                    with bind_run_ledger(ledger):
                        namespace, mode, chunk = await anext(graph_stream)
                except StopAsyncIteration:
                    break
                if mode == "custom":
                    payload = cast("dict[str, Any]", chunk)
                    yield {
                        "event": payload["type"],
                        "data": {k: v for k, v in payload.items() if k != "type"},
                    }
                    continue
                payload = cast("dict[str, Any]", chunk)
                for node, update in payload.items():
                    if not update:
                        continue
                    # 子图边界汇总更新带着累计 trace；叶子节点已逐条上报，跳过避免重复。
                    if namespace == () and node in _SUBGRAPH_NODES:
                        continue
                    record = update["trace"][-1] if update.get("trace") else None
                    order = _input_order(record)
                    if order is not None:
                        pending.setdefault(namespace, []).append((order, node, update))
                        continue
                    for event in flush_pending(namespace):
                        yield event
                    if record is not None:
                        for event in emit_update(node, update):
                            yield event
                        continue
                    if node == "format_response":
                        response = update["response"]
                    elif node == "persist_trace":
                        trace_id = update["trace_id"]
                        trace_record = update.get("trace_record")
            for event in flush_all_pending():
                yield event

            # 进入提交后，断连不能在 checkpoint 与成功轨迹之间截断本轮。
            commit = asyncio.create_task(self._commit_turn(saver, trace_record))
            with CancelScope(shield=True):
                try:
                    await asyncio.shield(commit)
                except asyncio.CancelledError:
                    try:
                        await asyncio.shield(commit)
                    except asyncio.CancelledError:
                        commit.cancel()
                        raise
                    committed = True
                    raise
            committed = True
        except (asyncio.CancelledError, GeneratorExit):

            async def cleanup_cancelled() -> None:
                await close_graph()
                flush_all_pending()
                merged_steps = _merge_cancelled_steps(steps, ledger)
                if not committed and merged_steps and self._deps.traces is not None:
                    trace = {
                        "trace_id": trace_id or uuid.uuid4().hex,
                        "request_id": request_id,
                        "session_id": session_id,
                        "user_id": user_id,
                        "question": question,
                        "status": "cancelled",
                        "answer": None,
                        "error": None,
                        "steps": merged_steps,
                        "latency_ms": int((time.monotonic() - started) * 1000),
                    }
                    if isinstance(self._deps.traces, TraceStore):
                        await self._deps.traces.asave_cancelled(trace)
                    else:
                        await run_in_search_executor(self._deps, self._deps.traces.save, trace)

            cleanup = asyncio.create_task(cleanup_cancelled())
            try:
                done, _ = await asyncio.wait({cleanup}, timeout=CANCELLED_TRACE_TIMEOUT_SECONDS)
                if not done:
                    logger.warning("取消轨迹补记超时 request_id=%s", request_id)
                else:
                    cleanup.result()
            except asyncio.CancelledError:
                logger.warning("取消轨迹补记被取消 request_id=%s", request_id)
            except Exception:
                logger.warning("取消轨迹补记失败 request_id=%s", request_id, exc_info=True)
            finally:
                if not cleanup.done():
                    cleanup.cancel()
            raise
        except Exception as exc:
            for event in flush_all_pending():
                yield event
            code, message = _describe_error(exc)
            logger.exception("对话失败 request_id=%s", request_id)
            await run_in_search_executor(
                self._deps,
                self._save_failed_trace,
                chat,
                question,
                steps,
                exc,
                started,
                trace_id=trace_id,
            )
            yield {"event": "error", "data": {"code": code, "message": message}}
            return
        finally:
            if not closing:
                await close_graph()
        yield {
            "event": "done",
            "data": {
                "response": response,
                "trace_id": trace_id,
                "session_id": session_id,
                "latency_ms": int((time.monotonic() - started) * 1000),
            },
        }

    async def astream_evaluation(
        self, question: str, *, category: str = ""
    ) -> AsyncIterator[dict[str, Any]]:
        async with aclosing(
            self.astream_chat(question, evaluation_context(), category=category)
        ) as stream:
            async for event in stream:
                yield event

    async def _commit_turn(
        self, saver: CompletedTurnSaver, trace_record: dict[str, Any] | None
    ) -> None:
        traces = self._deps.traces
        if trace_record is not None and traces is not None:
            if isinstance(self._checkpointer, AsyncPostgresSaver) and isinstance(
                traces, TraceStore
            ):
                async with acheckpoint_transaction(self._checkpointer) as (conn, target):
                    await saver.commit(target)
                    await traces.asave_in_transaction(conn, trace_record)
                return
            await run_in_search_executor(self._deps, traces.save, trace_record)
        await saver.commit()

    def _save_failed_trace(
        self,
        chat: AuthorizedChat,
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
                    "request_id": chat.request_id,
                    "session_id": chat.session_id,
                    "user_id": chat.user_id,
                    "question": question,
                    "status": "error",
                    "error": f"{failed}: {type(exc).__name__}: {exc}"[:1000],
                    "steps": steps,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                }
            )
        except Exception:
            logger.exception("失败轨迹落库失败 request_id=%s", chat.request_id)

    # ---- 会话历史 ----

    async def adelete_thread(self, thread_id: str) -> None:
        await adelete_thread(self._checkpointer, thread_id)

    async def adelete_evaluation_session(self, chat: AuthorizedChat) -> None:
        if not chat.is_evaluation or not chat.thread_id.startswith("eval:v1:"):
            raise ValueError("只能清理评测命名空间。")
        await self.adelete_thread(chat.thread_id)
        if self._deps.traces is not None:
            await run_in_search_executor(
                self._deps, self._deps.traces.delete_session, chat.session_id
            )

    async def ahistory(self, thread_id: str) -> list[dict[str, Any]]:
        """某个内部线程已完成的消息（用户与助手），按时间顺序。"""
        return await ahistory_from_checkpointer(self._checkpointer, thread_id)

    async def ahistory_via_graph(self, thread_id: str) -> list[dict[str, Any]]:
        """对照用：走编译图 get_state，语义应与 history 一致。"""
        snapshot = await self._graph.aget_state({"configurable": {"thread_id": thread_id}})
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
    judge_chat = deps.judge_chat
    if judge_chat is not None and not isinstance(judge_chat, TracedChat):
        judge_chat = TracedChat(judge_chat, settings.judge_model or settings.chat_model)
    reranker = deps.reranker
    if reranker is not None and not isinstance(reranker, TracedReranker):
        reranker = TracedReranker(reranker, settings.rerank_model)
    return replace(
        deps, chat=chat, rewrite_chat=rewrite_chat, judge_chat=judge_chat, reranker=reranker
    )


def _input_order(record: dict[str, Any] | None) -> int | None:
    if record is None:
        return None
    node_input = record.get("input")
    if not isinstance(node_input, dict):
        return None
    order = node_input.get(_PARALLEL_ORDER_KEY)
    if isinstance(order, int) and not isinstance(order, bool):
        return order
    return None


def _merge_cancelled_steps(steps: list[dict[str, Any]], ledger: RunLedger) -> list[dict[str, Any]]:
    merged = list(steps)
    known = {
        record.get("usage", {}).get("call_id")
        for record in merged
        if isinstance(record.get("usage"), dict)
    }
    for entry in ledger.entries():
        if entry.call_id in known:
            continue
        usage = {
            "model": entry.model,
            "prompt_tokens": entry.usage.prompt_tokens if entry.usage_status != "unknown" else 0,
            "completion_tokens": entry.usage.completion_tokens
            if entry.usage_status != "unknown"
            else 0,
            "total_tokens": entry.usage.total_tokens if entry.usage_status != "unknown" else 0,
            "estimated": entry.estimated if entry.usage_status != "unknown" else False,
            "usage_status": entry.usage_status,
            "call_id": entry.call_id,
        }
        merged.append(
            {
                "node": "llm_cancelled",
                "status": "degraded",
                "reason": "client_disconnected",
                "summary": {"interrupted": entry.interrupted, "usage_status": entry.usage_status},
                "usage": usage,
            }
        )
    return merged


def _describe_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, ModelUnavailableError):
        return "model_unavailable", str(exc)
    if isinstance(exc, ModelGatewayError):
        return "model_error", str(exc)
    return "internal", "服务内部错误，请稍后重试。"
