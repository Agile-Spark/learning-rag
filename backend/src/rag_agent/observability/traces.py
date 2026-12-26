"""Agent 执行轨迹的持久化：每次请求一行，steps 里是各节点的耗时、摘要与用量。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, sql
from psycopg_pool import ConnectionPool

from rag_agent.infrastructure.db.connect import borrow_connection
from rag_agent.infrastructure.schema_bind import validate_schema_name

# 看板按中国时区切日，和后台界面的「今天」一致
_TZ = ZoneInfo("Asia/Shanghai")

_USAGE_SELECT = """
    COALESCE(SUM(CASE WHEN step->'usage'->>'usage_status' IS DISTINCT FROM 'unknown'
                    THEN (step->'usage'->>'prompt_tokens')::int ELSE 0 END), 0),
    COALESCE(SUM(CASE WHEN step->'usage'->>'usage_status' IS DISTINCT FROM 'unknown'
                    THEN (step->'usage'->>'completion_tokens')::int ELSE 0 END), 0),
    COALESCE(SUM(CASE WHEN step->'usage'->>'usage_status' IS DISTINCT FROM 'unknown'
                    THEN (step->'usage'->>'total_tokens')::int ELSE 0 END), 0),
    BOOL_OR(step ? 'usage' AND COALESCE(step->'usage'->>'usage_status', '') <> 'unknown'),
    BOOL_OR(step ? 'usage' AND COALESCE((step->'usage'->>'estimated')::boolean, false))
"""

_STEPS_LATERAL = """
    LEFT JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(t.steps) = 'array' THEN t.steps ELSE '[]'::jsonb END
    ) AS step ON true
"""

_OWNED_JOIN = """
    JOIN {}.chat_sessions s
      ON t.session_id = s.session_id
     AND t.user_id = s.owner_id::text
     AND s.state IN ('running', 'ready')
"""


def _usage_fields(
    prompt: int, completion: int, total: int, recorded: bool | None, estimated: bool | None
) -> dict[str, Any]:
    return {
        "prompt_tokens": int(prompt or 0),
        "completion_tokens": int(completion or 0),
        "total_tokens": int(total or 0),
        "usage_recorded": bool(recorded),
        "estimated": bool(estimated),
    }


class TraceStore:
    def __init__(
        self, database_url: str, schema: str, *, pool: ConnectionPool | None = None
    ) -> None:
        validate_schema_name(schema)
        self._database_url = database_url
        self._schema_name = schema
        self._schema = sql.Identifier(schema)
        self._pool = pool

    def save(self, trace: dict[str, Any]) -> None:
        """写入一条轨迹。同一主体/会话/请求的重复写入是幂等的，不能覆盖他人记录。"""
        query, params = self._insert(trace)
        with borrow_connection(self._database_url, self._pool) as conn:
            conn.execute(query, params)

    async def asave_cancelled(self, trace: dict[str, Any]) -> None:
        """有界写入取消轨迹，并与会话释放/删除串行化。"""
        async with await AsyncConnection.connect(self._database_url, autocommit=True) as conn:
            await conn.execute("SET statement_timeout = '1500ms'")
            await conn.execute("SET lock_timeout = '1000ms'")
            query, params = self._insert(trace, guard_running_session=True)
            await conn.execute(query, params)

    async def asave_in_transaction(self, conn: AsyncConnection, trace: dict[str, Any]) -> None:
        query, params = self._insert(trace)
        result = await conn.execute(query, params)
        if result.rowcount != 1:
            raise ValueError("轨迹 ID 已被其他请求使用。")

    def _insert(
        self, trace: dict[str, Any], *, guard_running_session: bool = False
    ) -> tuple[sql.Composed, tuple[Any, ...]]:
        params = (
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
        )
        if guard_running_session:
            params += (trace["session_id"], trace["user_id"], trace["request_id"])
        values_sql = (
            "SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s "
            "WHERE EXISTS (SELECT 1 FROM {}.chat_sessions "
            "WHERE session_id = %s AND owner_id::text = %s "
            "AND state = 'running' AND active_request_id = %s FOR UPDATE)"
            if guard_running_session
            else "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)"
        )
        return (
            sql.SQL(
                """
            INSERT INTO {}.agent_traces
                (trace_id, request_id, session_id, user_id, question, intent,
                 status, answer, error, steps, latency_ms)
            """
            ).format(self._schema)
            + sql.SQL(values_sql).format(self._schema)
            + sql.SQL(
                """
            ON CONFLICT (trace_id) DO UPDATE SET
                intent = EXCLUDED.intent, status = EXCLUDED.status,
                answer = EXCLUDED.answer, error = EXCLUDED.error,
                steps = EXCLUDED.steps, latency_ms = EXCLUDED.latency_ms
            WHERE {}.agent_traces.session_id = EXCLUDED.session_id
              AND {}.agent_traces.user_id = EXCLUDED.user_id
              AND {}.agent_traces.request_id = EXCLUDED.request_id
              AND {}.agent_traces.status <> 'ok'
            """
            ).format(self._schema, self._schema, self._schema, self._schema),
            params,
        )

    def owned_totals(self, session_id: str, user_id: str) -> dict[str, Any]:
        with borrow_connection(self._database_url, self._pool) as conn:
            row = conn.execute(
                sql.SQL(
                    """
                    SELECT COUNT(DISTINCT t.trace_id),
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + _STEPS_LATERAL
                    + """
                    WHERE t.session_id = %s AND t.user_id = %s
                    """
                ).format(self._schema),
                (session_id, user_id),
            ).fetchone()
        turns, prompt, completion, total, recorded, estimated = row or (0, 0, 0, 0, False, False)
        return {
            "turns": int(turns or 0),
            **_usage_fields(prompt, completion, total, recorded, estimated),
        }

    def session_usage(self, session_id: str, user_id: str) -> dict[str, Any]:
        """一个本人会话的用量：合计，以及按时间顺序的每一轮。"""
        with borrow_connection(self._database_url, self._pool) as conn:
            rows = conn.execute(
                sql.SQL(
                    """
                    SELECT t.trace_id, t.question, t.created_at, t.latency_ms, t.status,
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + _STEPS_LATERAL
                    + """
                    WHERE t.session_id = %s AND t.user_id = %s
                    GROUP BY t.trace_id
                    ORDER BY MIN(t.created_at) ASC
                    """
                ).format(self._schema),
                (session_id, user_id),
            ).fetchall()
        turns = [
            {
                "trace_id": trace_id,
                "question": question,
                "created_at": created.isoformat(),
                "latency_ms": latency_ms,
                "status": status,
                **_usage_fields(prompt, completion, total, recorded, estimated),
            }
            for (
                trace_id,
                question,
                created,
                latency_ms,
                status,
                prompt,
                completion,
                total,
                recorded,
                estimated,
            ) in rows
        ]
        return {
            "session_id": session_id,
            "turns": turns,
            "prompt_tokens": sum(t["prompt_tokens"] for t in turns),
            "completion_tokens": sum(t["completion_tokens"] for t in turns),
            "total_tokens": sum(t["total_tokens"] for t in turns),
            "usage_recorded": any(t["usage_recorded"] for t in turns),
            "estimated": any(t["estimated"] for t in turns),
        }

    def usage_stats(self, days: int = 30) -> dict[str, Any]:
        """全局用量：只汇总仍保留的个人会话，不含明细。"""
        today = datetime.now(_TZ).date()
        start = today - timedelta(days=days - 1)
        join = _OWNED_JOIN
        with borrow_connection(self._database_url, self._pool) as conn:
            totals = conn.execute(
                sql.SQL(
                    """
                    SELECT COUNT(DISTINCT t.session_id), COUNT(DISTINCT t.trace_id),
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + join
                    + _STEPS_LATERAL
                ).format(self._schema, self._schema)
            ).fetchone()
            daily_rows = conn.execute(
                sql.SQL(
                    """
                    SELECT (t.created_at AT TIME ZONE 'Asia/Shanghai')::date,
                           COUNT(DISTINCT t.trace_id),
                    """
                    + _USAGE_SELECT
                    + """
                    FROM {}.agent_traces t
                    """
                    + join
                    + _STEPS_LATERAL
                    + """
                    WHERE (t.created_at AT TIME ZONE 'Asia/Shanghai')::date >= %s
                    GROUP BY 1
                    ORDER BY 1
                    """
                ).format(self._schema, self._schema),
                (start,),
            ).fetchall()
        sessions, turns, prompt, completion, total, recorded, estimated = totals or (
            0,
            0,
            0,
            0,
            0,
            False,
            False,
        )
        by_day = {
            day: {
                "date": day.isoformat(),
                "turns": day_turns,
                **_usage_fields(p, c, tot, rec, est),
            }
            for day, day_turns, p, c, tot, rec, est in daily_rows
        }
        daily = []
        cursor = start
        while cursor <= today:
            daily.append(
                by_day.get(
                    cursor,
                    {
                        "date": cursor.isoformat(),
                        "turns": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "usage_recorded": False,
                        "estimated": False,
                    },
                )
            )
            cursor += timedelta(days=1)

        def _window(since: date) -> dict[str, Any]:
            items = [d for d in daily if date.fromisoformat(d["date"]) >= since]
            return {
                "turns": sum(d["turns"] for d in items),
                "prompt_tokens": sum(d["prompt_tokens"] for d in items),
                "completion_tokens": sum(d["completion_tokens"] for d in items),
                "total_tokens": sum(d["total_tokens"] for d in items),
            }

        return {
            "sessions": int(sessions or 0),
            "turns": int(turns or 0),
            **_usage_fields(prompt, completion, total, recorded, estimated),
            "today": _window(today),
            "last_7_days": _window(today - timedelta(days=6)),
            "daily": daily,
        }

    def delete_owned_session(self, session_id: str, user_id: str) -> int:
        with borrow_connection(self._database_url, self._pool) as conn:
            cur = conn.execute(
                sql.SQL(
                    "DELETE FROM {}.agent_traces WHERE session_id = %s AND user_id = %s"
                ).format(self._schema),
                (session_id, user_id),
            )
            return cur.rowcount

    def delete_session(self, session_id: str) -> int:
        """仅评测清理使用：按评测会话标识删除轨迹。"""
        with borrow_connection(self._database_url, self._pool) as conn:
            cur = conn.execute(
                sql.SQL("DELETE FROM {}.agent_traces WHERE session_id = %s").format(self._schema),
                (session_id,),
            )
            return cur.rowcount

    def get(self, trace_id: str) -> dict[str, Any] | None:
        with borrow_connection(self._database_url, self._pool) as conn:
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

    def get_owned(self, trace_id: str, user_id: str) -> dict[str, Any] | None:
        trace = self.get(trace_id)
        if trace is None or trace["user_id"] != user_id:
            return None
        with borrow_connection(self._database_url, self._pool) as conn:
            row = conn.execute(
                sql.SQL(
                    """
                    SELECT 1 FROM {}.chat_sessions
                    WHERE session_id = %s AND owner_id = %s::uuid
                      AND state IN ('running', 'ready')
                    """
                ).format(self._schema),
                (trace["session_id"], user_id),
            ).fetchone()
        if row is None:
            return None
        return trace
