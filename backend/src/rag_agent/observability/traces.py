"""Agent 执行轨迹的持久化：每次请求一行，steps 里是各节点的耗时与摘要。"""

from __future__ import annotations

import json
from typing import Any

from psycopg import sql

from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.schema_bind import validate_schema_name


class TraceStore:
    def __init__(self, database_url: str, schema: str) -> None:
        validate_schema_name(schema)
        self._database_url = database_url
        self._schema = sql.Identifier(schema)

    def save(self, trace: dict[str, Any]) -> None:
        """写入一条轨迹。trace_id 已存在时覆盖（同一请求重复写入是幂等的）。"""
        with connect(self._database_url) as conn:
            conn.execute(
                sql.SQL(
                    """
                    INSERT INTO {}.agent_traces
                        (trace_id, request_id, session_id, user_id, question, intent,
                         status, answer, error, steps, latency_ms)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    ON CONFLICT (trace_id) DO UPDATE SET
                        intent = EXCLUDED.intent, status = EXCLUDED.status,
                        answer = EXCLUDED.answer, error = EXCLUDED.error,
                        steps = EXCLUDED.steps, latency_ms = EXCLUDED.latency_ms
                    """
                ).format(self._schema),
                (
                    trace["trace_id"],
                    trace["request_id"],
                    trace["session_id"],
                    trace["user_id"],
                    trace["question"],
                    trace.get("intent"),
                    trace["status"],
                    trace.get("answer"),
                    trace.get("error"),
                    json.dumps(trace["steps"], ensure_ascii=False, default=str),
                    int(trace["latency_ms"]),
                ),
            )

    def get(self, trace_id: str) -> dict[str, Any] | None:
        with connect(self._database_url) as conn:
            row = conn.execute(
                sql.SQL(
                    "SELECT trace_id, request_id, session_id, user_id, question, intent, status, "
                    "answer, error, steps, latency_ms, created_at "
                    "FROM {}.agent_traces WHERE trace_id = %s"
                ).format(self._schema),
                (trace_id,),
            ).fetchone()
        if row is None:
            return None
        keys = (
            "trace_id request_id session_id user_id question intent status answer error "
            "steps latency_ms created_at"
        ).split()
        trace = dict(zip(keys, row, strict=True))
        trace["created_at"] = trace["created_at"].isoformat()
        return trace
