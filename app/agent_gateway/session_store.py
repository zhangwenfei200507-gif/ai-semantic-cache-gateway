from __future__ import annotations

import json
import random
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from prometheus_client import Counter

from app.agent_gateway.redaction import redact, redact_text, redact_tool_call
from app.db.runtime_storage import AgentStorageBackend, utcnow
from app.routing.weights import RouteWeightStore as RouteWeightStore
from app.token_counter import count_tokens


OCC_RETRIES = Counter("agent_gateway_occ_retries_total", "Agent session write conflicts")


class OptimisticLockConflictError(RuntimeError):
    def __init__(self, session_id: str, *, agent_id: str):
        super().__init__(session_id)
        self.agent_id = agent_id


class SessionBusyError(RuntimeError):
    pass


def _retry(operation: Callable, *, audit: Callable | None = None):
    for attempt in range(4):
        try:
            return operation()
        except OptimisticLockConflictError as conflict:
            if attempt == 3:
                raise
            OCC_RETRIES.inc()
            if audit:
                audit(attempt + 1, conflict.agent_id)
            time.sleep((25 * 2**attempt + random.uniform(0, 15)) / 1000)


def _session(row) -> dict:
    result = dict(row)
    result["metadata"] = json.loads(result.pop("metadata_json"))
    if "has_pending_approval" in result:
        result["has_pending_approval"] = bool(result["has_pending_approval"])
    return result


def _message(row) -> dict:
    result = dict(row)
    for field, default in (("metadata", "{}"), ("tool_calls", "[]"), ("page_context", "null")):
        result[field] = json.loads(result.pop(f"{field}_json") or default)
    result["is_archived"] = bool(result["is_archived"])
    return result


class SessionStore:
    def __init__(self, backend: AgentStorageBackend, *, audit_trail=None) -> None:
        self.backend = backend
        self.audit_trail = audit_trail

    def create(
        self, tenant_id: str, user_id: str, *, agent_id: str = "console-assistant",
        title: str = "New conversation", model: str = "auto", session_id: str | None = None,
    ) -> dict:
        session_id = session_id or str(uuid.uuid4())
        now = utcnow()
        with self.backend.connect(write=True) as conn:
            conn.execute(
                """INSERT INTO agent_sessions
                   (session_id, tenant_id, user_id, agent_id, title, model, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO NOTHING""",
                (session_id, tenant_id, user_id, agent_id, redact_text(title)[:120], model, now, now),
            )
            row = self._get(conn, session_id, tenant_id, user_id)
            if row["agent_id"] != agent_id:
                raise KeyError(session_id)
            return _session(row)

    def _get(self, conn, session_id: str, tenant_id: str, user_id: str, *, for_update=False):
        sql = """SELECT * FROM agent_sessions
                 WHERE session_id = ? AND tenant_id = ? AND user_id = ? AND status = 'active'"""
        if for_update and self.backend.postgres:
            sql += " FOR UPDATE"
        row = conn.execute(sql, (session_id, tenant_id, user_id)).fetchone()
        if row is None:
            raise KeyError(session_id)
        return row

    def get(self, session_id: str, tenant_id: str, user_id: str) -> dict:
        with self.backend.connect() as conn:
            return _session(self._get(conn, session_id, tenant_id, user_id))

    def list(self, tenant_id: str, user_id: str, agent_id: str, *, limit: int, offset: int) -> dict:
        filters = "tenant_id = ? AND user_id = ? AND agent_id = ? AND status = 'active'"
        scope = (tenant_id, user_id, agent_id)
        with self.backend.connect() as conn:
            rows = conn.execute(
                f"""SELECT s.*, EXISTS (
                        SELECT 1 FROM agent_approvals a
                        WHERE a.session_id = s.session_id AND a.tenant_id = s.tenant_id
                        AND a.user_id = s.user_id AND a.status = 'PENDING_APPROVAL'
                        AND a.expires_at > ?
                    ) AS has_pending_approval
                    FROM agent_sessions s WHERE {filters}
                    ORDER BY updated_at DESC, session_id LIMIT ? OFFSET ?""",
                (utcnow(), *scope, limit, offset),
            ).fetchall()
            count = conn.execute(
                f"SELECT COUNT(*) AS total FROM agent_sessions WHERE {filters}", scope,
            ).fetchone()
            return {"sessions": [_session(row) for row in rows], "total": count["total"]}

    def messages(
        self, session_id: str, tenant_id: str, user_id: str, *,
        include_archived: bool = True, limit: int = 100, before_seq: int | None = None,
        oldest_first: bool = False,
    ) -> list[dict]:
        with self.backend.connect() as conn:
            self._get(conn, session_id, tenant_id, user_id)
            clauses = ["session_id = ?", "tenant_id = ?"]
            params: list = [session_id, tenant_id]
            if not include_archived:
                clauses.append("is_archived = 0")
            if before_seq is not None:
                clauses.append("seq_no < ?")
                params.append(before_seq)
            order = "ASC" if oldest_first else "DESC"
            window = conn.execute(
                f"""SELECT m.*, (SELECT CASE WHEN r.status='RUNNING'
                        AND c.phase IN ('PAUSED','PAUSING','QUEUED','CANCELLING') THEN c.phase ELSE r.status END
                        FROM agent_runs r LEFT JOIN agent_run_control c ON c.run_id=r.run_id
                        WHERE r.run_id=m.run_id) AS run_status
                    FROM agent_messages m WHERE {' AND '.join(clauses)}
                    ORDER BY seq_no {order} LIMIT ?""",
                (*params, limit),
            ).fetchall()
            return [_message(row) for row in (window if oldest_first else reversed(window))]

    def start_run(self, session: dict, run_id: str, trace_id: str) -> None:
        scope = (session["session_id"], session["tenant_id"], session["user_id"])
        with self.backend.connect(write=True) as conn:
            self._get(conn, *scope, for_update=True)
            now = utcnow()
            self._recover_interrupted_runs(conn, *scope[:2], now)
            conn.execute(
                """UPDATE agent_approvals SET status = 'EXPIRED'
                   WHERE session_id = ? AND tenant_id = ? AND user_id = ?
                   AND status = 'PENDING_APPROVAL' AND expires_at <= ?""",
                (*scope, now),
            )
            conn.execute(
                """UPDATE agent_runs SET status = 'EXPIRED', updated_at = ?
                   WHERE session_id = ? AND tenant_id = ? AND status = 'AWAITING_APPROVAL'
                   AND NOT EXISTS (
                       SELECT 1 FROM agent_approvals a
                       WHERE a.conversation_run_id = agent_runs.run_id
                       AND a.tenant_id = agent_runs.tenant_id AND a.status = 'PENDING_APPROVAL'
                   )""",
                (now, *scope[:2]),
            )
            cursor = conn.execute(
                """INSERT INTO agent_runs
                   (run_id, session_id, tenant_id, trace_id, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'RUNNING', ?, ?) ON CONFLICT DO NOTHING""",
                (run_id, *scope[:2], trace_id, now, now),
            )
            if cursor.rowcount != 1:
                raise SessionBusyError("An agent run or approval is already active for this session")

    @staticmethod
    def _recover_interrupted_runs(conn, session_id: str, tenant_id: str, now: str) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        conn.execute(
            """UPDATE agent_approvals SET status = 'FAILED', decision_reason = ?
               WHERE session_id = ? AND tenant_id = ? AND status = 'EXECUTING'
               AND conversation_run_id IN (
                   SELECT run_id FROM agent_runs WHERE session_id = ? AND tenant_id = ?
                   AND status = 'EXECUTING' AND updated_at < ?
               )""",
            ("Execution interrupted; operation outcome is unknown",
             session_id, tenant_id, session_id, tenant_id, cutoff),
        )
        conn.execute(
            """UPDATE agent_runs SET status = 'FAILED', updated_at = ?
               WHERE session_id = ? AND tenant_id = ? AND status IN ('RUNNING', 'EXECUTING')
               AND NOT EXISTS (SELECT 1 FROM agent_run_control c WHERE c.run_id = agent_runs.run_id
                               AND c.phase IN ('PAUSED','QUEUED','ACTIVE','PAUSING','CANCELLING','FINALIZING'))
               AND updated_at < ?""",
            (now, session_id, tenant_id, cutoff),
        )

    def set_run_status(self, session: dict, run_id: str, status: str) -> None:
        with self.backend.connect(write=True) as conn:
            conn.execute(
                """UPDATE agent_runs SET status = ?, updated_at = ?
                   WHERE run_id = ? AND session_id = ? AND tenant_id = ?""",
                (status, utcnow(), run_id, session["session_id"], session["tenant_id"]),
            )

    def append_messages(
        self, session_id: str, tenant_id: str, user_id: str, messages: list[dict],
        *, expected_version: int | None = None, model: str | None = None,
    ) -> list[dict]:
        prepared = []
        for message in messages:
            safe = redact({key: value for key, value in message.items() if key != "tool_calls"})
            calls = [redact_tool_call(call) for call in message.get("tool_calls") or []]
            content = str(safe.get("content") or "")
            tokens = count_tokens(content) + (count_tokens(json.dumps(calls)) if calls else 0)
            prepared.append((safe, calls, content, tokens))
        if not prepared:
            return []

        def append():
            with self.backend.connect(write=True) as conn:
                row = self._get(conn, session_id, tenant_id, user_id)
                version = row["version"]
                if expected_version is not None and version != expected_version:
                    raise OptimisticLockConflictError(session_id, agent_id=row["agent_id"])
                now = utcnow()
                first_seq = row["last_seq"] + 1
                token_delta = sum(item[3] for item in prepared)
                title = row["title"]
                if first_seq == 1 and title == "New conversation" and prepared[0][0]["role"] == "user":
                    title = " ".join(prepared[0][2].split())[:80] or title
                cursor = conn.execute(
                    """UPDATE agent_sessions SET version = version + 1, message_count = message_count + ?,
                           last_seq = ?,
                           total_tokens = total_tokens + ?, active_tokens = active_tokens + ?,
                           updated_at = ?, title = ?, model = ?
                       WHERE session_id = ? AND tenant_id = ? AND version = ?""",
                    (len(prepared), first_seq + len(prepared) - 1, token_delta, token_delta, now, title,
                     model or row["model"], session_id, tenant_id, version),
                )
                if cursor.rowcount != 1:
                    raise OptimisticLockConflictError(session_id, agent_id=row["agent_id"])
                appended = []
                for seq, (safe, calls, content, tokens) in enumerate(prepared, first_seq):
                    message_id = f"msg_{uuid.uuid4().hex}"
                    conn.execute(
                        """INSERT INTO agent_messages
                           (message_id, session_id, tenant_id, seq_no, role, content, tool_calls_json,
                            tool_call_id, tool_name, page_context_json, trace_id, run_id, token_count,
                            metadata_json, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (message_id, session_id, tenant_id, seq, safe["role"], content,
                         json.dumps(calls, ensure_ascii=False) if calls else None,
                         safe.get("tool_call_id"), safe.get("tool_name"),
                         json.dumps(safe.get("page_context"), ensure_ascii=False),
                         safe.get("trace_id"), safe.get("run_id"), tokens,
                         json.dumps(safe.get("metadata", {}), ensure_ascii=False), now),
                    )
                    appended.append({**safe, "message_id": message_id, "seq_no": seq})
                return appended

        def audit(attempt, agent_id):
            if self.audit_trail:
                self.audit_trail.emit(
                    event="session_occ_retry", trace_id=messages[0].get("trace_id") or "",
                    tenant_id=tenant_id, session_id=session_id, agent_id=agent_id,
                    attributes={"attempt": attempt},
                )

        if expected_version is not None:
            return append()
        return _retry(append, audit=audit)

    def apply_summary(
        self, session_id: str, tenant_id: str, user_id: str, summary: str,
        summary_upto_seq: int, *, expected_watermark: int,
    ) -> bool:
        summary = redact_text(summary)
        tokens = count_tokens(summary)

        def apply():
            with self.backend.connect(write=True) as conn:
                row = self._get(conn, session_id, tenant_id, user_id)
                if (
                    row["summary_upto_seq"] != expected_watermark
                    or not expected_watermark < summary_upto_seq <= row["last_seq"]
                ):
                    return False
                removed = conn.execute(
                    """SELECT COALESCE(SUM(token_count), 0) AS tokens FROM agent_messages
                       WHERE session_id = ? AND tenant_id = ? AND is_archived = 0 AND seq_no <= ?""",
                    (session_id, tenant_id, summary_upto_seq),
                ).fetchone()["tokens"]
                cursor = conn.execute(
                    """UPDATE agent_sessions SET summary = ?, summary_token_count = ?,
                           summary_upto_seq = ?, active_tokens = ?, version = version + 1
                       WHERE session_id = ? AND tenant_id = ? AND version = ?""",
                    (summary, tokens, summary_upto_seq,
                     max(0, row["active_tokens"] - row["summary_token_count"] - removed + tokens),
                     session_id, tenant_id, row["version"]),
                )
                if cursor.rowcount != 1:
                    raise OptimisticLockConflictError(session_id, agent_id=row["agent_id"])
                conn.execute(
                    """UPDATE agent_messages SET is_archived = 1
                       WHERE session_id = ? AND tenant_id = ? AND seq_no <= ?""",
                    (session_id, tenant_id, summary_upto_seq),
                )
                return True

        return _retry(apply)

    def reset(self, session_id: str, tenant_id: str, user_id: str, *, delete: bool = False) -> int:
        with self.backend.connect(write=True) as conn:
            row = self._get(conn, session_id, tenant_id, user_id, for_update=True)
            scope = (session_id, tenant_id)
            self._recover_interrupted_runs(conn, *scope, utcnow())
            if conn.execute(
                """SELECT 1 FROM agent_runs WHERE session_id = ? AND tenant_id = ?
                   AND status IN ('RUNNING', 'EXECUTING')""", scope,
            ).fetchone():
                raise SessionBusyError("An agent run is still executing")
            conn.execute(
                "DELETE FROM agent_approvals WHERE session_id = ? AND tenant_id = ? AND user_id = ?",
                (*scope, user_id),
            )
            conn.execute("DELETE FROM agent_runs WHERE session_id = ? AND tenant_id = ?", scope)
            conn.execute("DELETE FROM agent_messages WHERE session_id = ? AND tenant_id = ?", scope)
            conn.execute(
                """UPDATE agent_sessions SET status = ?, summary = '', summary_token_count = 0,
                       summary_upto_seq = last_seq, message_count = 0, total_tokens = 0,
                       active_tokens = 0, version = version + 1,
                       updated_at = ? WHERE session_id = ? AND tenant_id = ? AND user_id = ?""",
                ("deleted" if delete else "active", utcnow(), *scope, user_id),
            )
            return row["version"] + 1
