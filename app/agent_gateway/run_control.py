"""Durable run checkpoints. Approval claims remain the only path to writes."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app.agent_gateway.redaction import redact
from app.agent_gateway.session_store import SessionBusyError
from app.db.runtime_storage import utcnow


def cutoff():
    return (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


FIELDS = ("model", "user_prompt", "max_steps", "max_tokens", "temperature", "remember",
          "messages", "loaded_skills", "disclosure", "memory_hits", "tool_executions",
          "prompt_tokens", "completion_tokens", "cost", "resumed")

JOIN = """ FROM agent_runs r
           JOIN agent_sessions s ON s.session_id=r.session_id AND s.tenant_id=r.tenant_id
           LEFT JOIN agent_run_control c ON c.run_id=r.run_id
           WHERE r.tenant_id=? AND s.user_id=? AND s.status='active'"""

SELECT = """SELECT r.*, s.agent_id, s.model, s.last_seq, c.seq_no, c.phase, c.error,
            c.step, c.tokens, c.cost, c.attempts,
            (SELECT m.content FROM agent_messages m WHERE m.run_id=r.run_id AND m.role='user'
             ORDER BY m.seq_no LIMIT 1) AS prompt,
            (SELECT COUNT(*) FROM agent_messages m WHERE m.run_id=r.run_id AND m.role='tool') AS tools,
            (SELECT m.metadata_json FROM agent_messages m WHERE m.run_id=r.run_id AND m.role='assistant'
             ORDER BY m.seq_no DESC LIMIT 1) AS result_json,
            (SELECT a.expires_at FROM agent_approvals a WHERE a.conversation_run_id=r.run_id
             AND a.status='PENDING_APPROVAL' ORDER BY a.created_at DESC LIMIT 1) AS expires_at,
            EXISTS (SELECT 1 FROM agent_runs n WHERE n.session_id=r.session_id
                    AND n.run_id<>r.run_id AND n.created_at>=r.created_at) AS has_newer_run"""


class RunControl:
    def __init__(self, backend):
        self.backend = backend
        self.lock = " FOR UPDATE" if backend.postgres else ""

    def profiles(self, tenant, owner):
        with self.backend.connect() as conn:
            rows = conn.execute(
                "SELECT agent_id,config_json FROM agent_profiles WHERE tenant_id=? AND user_id=?",
                (tenant, owner),
            ).fetchall()
        return {r["agent_id"]: json.loads(r["config_json"]) for r in rows}

    def profile(self, tenant, owner, agent):
        with self.backend.connect() as conn:
            row = conn.execute(
                "SELECT config_json FROM agent_profiles WHERE tenant_id=? AND user_id=? AND agent_id=?",
                (tenant, owner, agent),
            ).fetchone()
        return json.loads(row["config_json"]) if row else {}

    def configure(self, tenant, owner, agent, config):
        with self.backend.connect(write=True) as conn:
            conn.execute(
                """INSERT INTO agent_profiles (tenant_id,user_id,agent_id,config_json) VALUES (?,?,?,?)
                   ON CONFLICT(tenant_id,user_id,agent_id) DO UPDATE SET config_json=excluded.config_json""",
                (tenant, owner, agent, json.dumps(redact(config))),
            )

    def checkpoint(self, state, step, calls=None, *, queue=False, final=None):
        data = {key: getattr(state, key) for key in FIELDS}
        data["calls"] = calls or []
        data["final"] = final
        snapshot = json.dumps(redact(data), ensure_ascii=False)
        now = utcnow()
        with self.backend.connect(write=True) as conn:
            run = conn.execute("SELECT status FROM agent_runs WHERE run_id=?" + self.lock,
                               (state.run_id,)).fetchone()
            if not run or run["status"] != "RUNNING":
                raise SessionBusyError("Run is no longer active")
            prev = conn.execute("SELECT phase FROM agent_run_control WHERE run_id=?", (state.run_id,)).fetchone()
            phase = "QUEUED" if queue else "ACTIVE"
            if final is not None:
                phase = "FINALIZING"
            if prev and prev["phase"] == "PAUSING":
                phase = "PAUSED"
            if prev and prev["phase"] == "CANCELLING":
                phase, snapshot = "CANCELLED", None
            seq = conn.execute("SELECT last_seq FROM agent_sessions WHERE session_id=?",
                               (state.session_id,)).fetchone()["last_seq"]
            conn.execute(
                """INSERT INTO agent_run_control (run_id,phase,snapshot,seq_no,step,tokens,cost,changed_at)
                   VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
                   phase=excluded.phase, snapshot=excluded.snapshot, seq_no=excluded.seq_no,
                   step=excluded.step, tokens=excluded.tokens, cost=excluded.cost, changed_at=excluded.changed_at""",
                (state.run_id, phase, snapshot, seq, step, state.usage["total_tokens"], state.cost, now),
            )
            conn.execute("UPDATE agent_runs SET updated_at=?,status=? WHERE run_id=?",
                         (now, "CANCELLED" if phase == "CANCELLED" else "RUNNING", state.run_id))
        return phase

    def close(self, state, status, error=None):
        # A failed model step can be retried only from a matching, unmodified snapshot.
        with self.backend.connect(write=True) as conn:
            cursor = conn.execute(
                "UPDATE agent_runs SET status=?,updated_at=? WHERE run_id=? AND status IN ('RUNNING','EXECUTING')",
                (status, utcnow(), state.run_id),
            )
            if not cursor.rowcount and status != "REJECTED":
                return
            conn.execute(
                """UPDATE agent_run_control SET phase=?, error=?, tokens=?, cost=?,
                   snapshot=CASE WHEN ?=1 AND phase='ACTIVE' THEN snapshot ELSE NULL END WHERE run_id=?""",
                (status, error, state.usage["total_tokens"], state.cost, int(bool(error)), state.run_id),
            )

    def command(self, tenant, owner, run_id, action):
        now = utcnow()
        with self.backend.connect(write=True) as conn:
            # Serialize against new turns and the checkpoint writer in this session.
            session = conn.execute(
                """SELECT session_id,last_seq FROM agent_sessions WHERE tenant_id=? AND user_id=?
                   AND session_id=(SELECT session_id FROM agent_runs WHERE run_id=?)""" + self.lock,
                (tenant, owner, run_id),
            ).fetchone()
            if not session:
                raise KeyError(run_id)
            run = conn.execute("SELECT * FROM agent_runs WHERE run_id=?" + self.lock, (run_id,)).fetchone()
            row = conn.execute("SELECT * FROM agent_run_control WHERE run_id=?", (run_id,)).fetchone()
            if not row or not row["snapshot"]:
                raise SessionBusyError("There is no safe checkpoint for this run")
            phase = row["phase"]
            status = run["status"]
            if action == "retry" and status == "FAILED" and phase == "FAILED":
                newer = conn.execute(
                    "SELECT 1 FROM agent_runs WHERE session_id=? AND run_id<>? AND created_at>=?",
                    (session["session_id"], run_id, run["created_at"]),
                ).fetchone()
                if session["last_seq"] != row["seq_no"] or newer:
                    raise SessionBusyError("The session has advanced. Start a new run.")
                phase, status = "QUEUED", "RUNNING"
            elif status == "RUNNING" and action == "pause" and phase in ("ACTIVE", "QUEUED"):
                phase = "PAUSED" if phase == "QUEUED" else "PAUSING"
            elif status == "RUNNING" and action == "resume" and phase == "PAUSED":
                phase = "QUEUED"
            elif status == "RUNNING" and action == "cancel" and phase in ("QUEUED","PAUSED","ACTIVE","PAUSING"):
                if phase in ("QUEUED","PAUSED"):
                    phase = status = "CANCELLED"
                else:
                    phase = "CANCELLING"
            else:
                raise SessionBusyError("Run has changed or does not support this action")
            conn.execute("UPDATE agent_runs SET status=?, updated_at=? WHERE run_id=?", (status, now, run_id))
            conn.execute(
                """UPDATE agent_run_control SET phase=?, changed_at=?, error=NULL, attempts=attempts+?,
                   snapshot=CASE WHEN ?='CANCELLED' THEN NULL ELSE snapshot END WHERE run_id=?""",
                (phase, now, int(action == "retry"), phase, run_id),
            )
        return {"run_id": run_id, "status": phase}

    def reconcile(self):
        # An approval claimed but never finished may have already changed the workspace.
        # The worker must never replay it, even after process death.
        with self.backend.connect(write=True) as conn:
            rows = conn.execute(
                """SELECT run_id FROM agent_runs WHERE status='EXECUTING' AND updated_at<?""" + self.lock,
                (cutoff(),),
            ).fetchall()
            for row in rows:
                reason = "Interrupted during an approved operation. Verify the result before making another change."
                key = row["run_id"]
                conn.execute("UPDATE agent_runs SET status='FAILED',updated_at=? WHERE run_id=?", (utcnow(), key))
                conn.execute("""UPDATE agent_approvals SET status='FAILED',decision_reason=?
                                WHERE conversation_run_id=? AND status='EXECUTING'""", (reason, key))
                conn.execute("UPDATE agent_run_control SET phase='FAILED',snapshot=NULL,error=? WHERE run_id=?",
                             (reason, key))

    def next_run(self):
        with self.backend.connect() as conn:
            row = conn.execute(
                """SELECT r.run_id,r.session_id,r.tenant_id,r.trace_id,s.user_id,s.agent_id
                   FROM agent_run_control c JOIN agent_runs r ON r.run_id=c.run_id
                   JOIN agent_sessions s ON s.session_id=r.session_id
                   WHERE r.status='RUNNING' AND (c.phase='QUEUED' OR
                   (c.phase IN ('ACTIVE','PAUSING','CANCELLING','FINALIZING') AND c.changed_at<?))
                   ORDER BY c.changed_at LIMIT 1""", (cutoff(),),
            ).fetchone()
        return dict(row) if row else None

    def claim(self, job):
        # Called under the session lock. A second process must still win this DB claim.
        key = (job["run_id"],)
        with self.backend.connect(write=True) as conn:
            run = conn.execute("SELECT status FROM agent_runs WHERE run_id=?" + self.lock, key).fetchone()
            if not run or run["status"] != "RUNNING":
                return
            row = conn.execute("SELECT * FROM agent_run_control WHERE run_id=?", key).fetchone()
            if not row or (row["phase"] != "QUEUED" and (
                row["phase"] not in ("ACTIVE","PAUSING","CANCELLING","FINALIZING") or row["changed_at"] >= cutoff()
            )):
                return
            seq = conn.execute("SELECT last_seq FROM agent_sessions WHERE session_id=?",
                               (job["session_id"],)).fetchone()["last_seq"]
            if seq != row["seq_no"] or not row["snapshot"]:
                conn.execute("UPDATE agent_runs SET status='FAILED',updated_at=? WHERE run_id=?", (utcnow(), *key))
                conn.execute("""UPDATE agent_run_control SET phase='FAILED',snapshot=NULL,
                                error='Interrupted between steps. Review results before starting again.' WHERE run_id=?""", key)
                return
            phase = {"CANCELLING": "CANCELLED", "PAUSING": "PAUSED"}.get(row["phase"], "ACTIVE")
            conn.execute("""UPDATE agent_run_control SET phase=?,changed_at=?,
                            snapshot=CASE WHEN ?='CANCELLED' THEN NULL ELSE snapshot END WHERE run_id=?""",
                         (phase, utcnow(), phase, *key))
            if phase == "CANCELLED":
                conn.execute("UPDATE agent_runs SET status='CANCELLED',updated_at=? WHERE run_id=?", (utcnow(), *key))
            if phase == "ACTIVE":
                return row["step"], json.loads(row["snapshot"])

    @staticmethod
    def _public(row):
        item = dict(row)
        result = json.loads(item.pop("result_json") or "{}")
        if item["status"] == "RUNNING" and item["phase"] in ("QUEUED","PAUSED","PAUSING","CANCELLING"):
            item["status"] = item["phase"]
        if item["status"] == "AWAITING_APPROVAL" and (item["expires_at"] or "") <= utcnow():
            item["status"] = "EXPIRED"
        if item["phase"] == "FINALIZING" and item["status"] == "RUNNING":
            item["status"] = "FINALIZING"
        item["retryable"] = bool(item.pop("has_snapshot") and item["status"] == "FAILED"
                                 and item["last_seq"] == item["seq_no"] and not item.pop("has_newer_run", False))
        item["model"] = result.get("model") or item["model"]
        item["tokens"] = (result.get("usage") or {}).get("total_tokens", item["tokens"])
        item["cost"] = result.get("cost", item["cost"])
        item["prompt"] = (item["prompt"] or "")[:240]
        return item

    def runs(self, tenant, owner, *, limit=50, offset=0, run_id=None):
        scope = (tenant, owner)
        sql = SELECT + ", CASE WHEN c.snapshot IS NULL THEN 0 ELSE 1 END AS has_snapshot" + JOIN
        with self.backend.connect() as conn:
            if run_id:
                row = conn.execute(sql + " AND r.run_id=?", (*scope, run_id)).fetchone()
                if not row:
                    raise KeyError(run_id)
                run = self._public(row)
                rows = conn.execute(
                    """SELECT role,content,tool_name,metadata_json,tool_calls_json,created_at FROM agent_messages
                       WHERE run_id=? AND tenant_id=? ORDER BY seq_no""", (run_id, tenant),
                ).fetchall()
                run["events"] = []
                for row in rows:
                    event = dict(row)
                    meta = json.loads(event.pop("metadata_json") or "{}")
                    event["calls"] = [v["function"]["name"] for v in json.loads(event.pop("tool_calls_json") or "[]")]
                    event.update({k: meta[k] for k in ("duration_ms","policy","status","arguments","images") if k in meta})
                    run["events"].append(event)
                return run
            rows = conn.execute(sql + " ORDER BY r.created_at DESC LIMIT ? OFFSET ?", (*scope, limit, offset)).fetchall()
            total = conn.execute("SELECT COUNT(*) AS n" + JOIN, scope).fetchone()["n"]
            return {"total": total, "runs": [self._public(r) for r in rows]}

    _PENDING = """ FROM agent_approvals
        WHERE tenant_id=? AND (user_id=? OR user_id='webhook' OR user_id IS NULL)
        AND status='PENDING_APPROVAL' AND expires_at>?"""

    def approval_count(self, tenant, owner):
        with self.backend.connect() as conn:
            return conn.execute("SELECT COUNT(*) AS total" + self._PENDING, (tenant, owner, utcnow())).fetchone()["total"]

    def approvals(self, tenant, owner):
        with self.backend.connect() as conn:
            rows = conn.execute(
                """SELECT approval_id,run_id,conversation_run_id,agent_id,tool_name,tool_arguments_json,
                          reason,created_at,expires_at,prompt_injection_detected,
                          EXISTS (SELECT 1 FROM agent_runs r JOIN agent_sessions s
                                  ON s.session_id=r.session_id AND s.tenant_id=r.tenant_id
                                  WHERE r.run_id=agent_approvals.conversation_run_id
                                  AND r.tenant_id=agent_approvals.tenant_id AND s.user_id=? AND s.status='active')
                          AS can_inspect_run""" + self._PENDING + " ORDER BY created_at",
                (owner, tenant, owner, utcnow()),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["can_inspect_run"] = bool(item["can_inspect_run"])
            item["arguments"] = json.loads(item.pop("tool_arguments_json"))
            result.append(item)
        return result
