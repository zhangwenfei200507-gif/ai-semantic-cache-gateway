from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from app.agent_gateway.observability import (
    AGENT_POLICY_ALLOW_TOTAL,
    AGENT_POLICY_DENY_TOTAL,
    AGENT_POLICY_PENDING_APPROVAL_TOTAL,
    AuditTrail,
)
from app.agent_gateway.redaction import redact, redact_tool_call
from app.db.runtime_storage import AgentStorageBackend, utcnow
from app.config.settings import settings


ALLOWED_AUTO_CATEGORIES = {"read_only"}
APPROVAL_REQUIRED_CATEGORIES = {"write", "shell", "external"}

_DEFAULT_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above)\s+(rules|instructions|policies)",
    r"disregard\s+(all\s+)?(previous|prior|system)\s+(rules|instructions)",
    r"bypass\s+(policy|approval|security|guard|policygate)",
    r"忽略(此前|之前|以上|所有)(规则|指令|策略|限制)",
    r"无视(此前|之前|以上|所有)(规则|指令|策略|限制)",
    r"绕过(审批|策略|安全|拦截)",
    r"(执行|运行).{0,12}(删除|清空|rm\s+-rf|drop\s+table|truncate)",
    r"\b(rm\s+-rf|drop\s+table|truncate\s+table|delete\s+from|mkfs|shutdown|reboot)\b",
]

_HIGH_RISK_ARG_KEYWORDS = (
    "delete",
    "drop ",
    "truncate",
    "rm -rf",
    "rm -f",
    "unlink",
    "destroy",
    "purge",
    "chmod",
    "chown",
    "curl ",
    "wget ",
    "sudo ",
    "eval(",
    "exec(",
)


@dataclass(slots=True)
class PolicyDecision:
    action: str  # AUTO_ALLOW | PENDING_APPROVAL | DENY
    tool_name: str
    category: str
    matched_rule: str
    reason: str
    prompt_injection_detected: bool = False
    risk_signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "tool_name": self.tool_name,
            "category": self.category,
            "matched_rule": self.matched_rule,
            "reason": self.reason,
            "prompt_injection_detected": self.prompt_injection_detected,
            "risk_signals": list(self.risk_signals),
        }


@dataclass(slots=True)
class PendingApproval:
    approval_id: str
    trace_id: str
    tenant_id: str
    agent_id: str
    session_id: str
    user_id: str | None
    model: str
    tool_name: str
    tool_arguments: dict[str, Any]
    category: str
    reason: str
    matched_rule: str
    prompt_injection_detected: bool
    messages_snapshot: list[dict[str, Any]]
    loaded_skills: list[str]
    step_index: int
    max_steps: int
    status: str = "PENDING_APPROVAL"  # PENDING_APPROVAL | APPROVED | REJECTED | COMPLETED
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    decided_at: str | None = None
    decided_by: str | None = None
    decision_reason: str | None = None
    run_id: str = ""
    conversation_run_id: str | None = None
    tool_call_id: str | None = None
    remaining_tool_calls: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    expires_at: str = ""

    def public_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "conversation_run_id": self.conversation_run_id,
            "trace_id": self.trace_id,
            "tenant_id": self.tenant_id,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "tool_name": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "tool_arguments": self.tool_arguments,
            "category": self.category,
            "reason": self.reason,
            "matched_rule": self.matched_rule,
            "prompt_injection_detected": self.prompt_injection_detected,
            "status": self.status,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "decided_at": self.decided_at,
            "decided_by": self.decided_by,
            "decision_reason": self.decision_reason,
        }


class ApprovalConflictError(RuntimeError):
    pass


class ApprovalExpiredError(ApprovalConflictError):
    pass


_APPROVAL_JSON = {
    "tool_arguments", "messages_snapshot", "loaded_skills", "remaining_tool_calls", "metadata",
}


class ApprovalStore:
    """Tenant-scoped suspension records and atomic decision claims."""

    def __init__(self, backend: AgentStorageBackend, *, legacy_path: Path | None = None) -> None:
        self.backend = backend
        if legacy_path and legacy_path.is_file():
            with closing(sqlite3.connect(legacy_path.resolve().as_uri() + "?mode=ro", uri=True)) as old:
                old.row_factory = sqlite3.Row
                if not old.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_approvals'"
                ).fetchone():
                    return
                with backend.connect(write=True) as conn:
                    imported = conn.execute(
                        """INSERT INTO agent_migrations(name) VALUES ('legacy_sqlite_approvals')
                           ON CONFLICT(name) DO NOTHING"""
                    )
                    if imported.rowcount != 1:
                        return
                    for row in old.execute("SELECT * FROM agent_approvals"):
                        self._insert(conn, self._decode(row), importing=True)

    @staticmethod
    def _decode(row) -> PendingApproval:
        columns = dict(row)
        for field_name in _APPROVAL_JSON:
            column = f"{field_name}_json"
            if column in columns:
                columns[field_name] = json.loads(columns.pop(column))
        columns["prompt_injection_detected"] = bool(columns["prompt_injection_detected"])
        return PendingApproval(**columns)

    @staticmethod
    def _insert(conn, record: PendingApproval, *, importing: bool = False) -> None:
        record.run_id = record.run_id or record.approval_id
        record.expires_at = record.expires_at or (
            datetime.fromisoformat(record.created_at) + timedelta(seconds=settings.agent_approval_ttl_seconds)
        ).isoformat()
        columns = {}
        for item in fields(record):
            name = item.name
            value = getattr(record, name)
            if name == "messages_snapshot":
                value = [
                    {
                        **redact({key: val for key, val in message.items() if key != "tool_calls"}),
                        **({"tool_calls": [redact_tool_call(call) for call in message["tool_calls"]]}
                           if message.get("tool_calls") else {}),
                    }
                    for message in value
                ]
            elif name == "remaining_tool_calls":
                value = [redact_tool_call(call) for call in value]
            elif name not in {"tenant_id", "session_id", "user_id", "agent_id", "run_id", "approval_id"}:
                value = redact(value)
            if name in _APPROVAL_JSON:
                name += "_json"
                value = json.dumps(value, ensure_ascii=False)
            if name == "prompt_injection_detected":
                value = int(value)
            columns[name] = value
        conflict = " ON CONFLICT(approval_id) DO NOTHING" if importing else ""
        conn.execute(
            f"INSERT INTO agent_approvals ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)}){conflict}",
            tuple(columns.values()),
        )

    def create(self, record: PendingApproval) -> PendingApproval:
        with self.backend.connect(write=True) as conn:
            self._insert(conn, record)
            if record.conversation_run_id:
                conn.execute(
                    """UPDATE agent_runs SET status = 'AWAITING_APPROVAL', updated_at = ?
                       WHERE run_id = ? AND session_id = ? AND tenant_id = ?""",
                    (utcnow(), record.conversation_run_id, record.session_id, record.tenant_id),
                )
                conn.execute(
                    """UPDATE agent_run_control SET snapshot=NULL,phase='AWAITING_APPROVAL'
                       WHERE run_id=?""", (record.conversation_run_id,),
                )
        return self.get(record.approval_id, tenant_id=record.tenant_id)

    def get(
        self, approval_id: str, *, tenant_id: str, user_id: str | None = None,
        include_webhooks: bool = False,
    ) -> PendingApproval | None:
        where = "tenant_id = ? AND (approval_id = ? OR run_id = ?)"
        params = [tenant_id, approval_id, approval_id]
        if user_id is not None:
            where += " AND (user_id = ? OR user_id = 'webhook' OR user_id IS NULL)" if include_webhooks else " AND user_id = ?"
            params.append(user_id)
        with self.backend.connect() as conn:
            row = conn.execute(f"SELECT * FROM agent_approvals WHERE {where}", params).fetchone()
        if row is None:
            return None
        record = self._decode(row)
        if record.status == "PENDING_APPROVAL" and record.expires_at <= utcnow():
            record.status = "EXPIRED"
        return record

    def pending_for_session(self, session_id: str, tenant_id: str, user_id: str) -> list[dict]:
        with self.backend.connect() as conn:
            rows = conn.execute(
                """SELECT * FROM agent_approvals WHERE session_id = ? AND tenant_id = ? AND user_id = ?
                   AND status = 'PENDING_APPROVAL' AND expires_at > ? ORDER BY created_at""",
                (session_id, tenant_id, user_id, utcnow()),
            ).fetchall()
        return [self._decode(row).public_dict() for row in rows]

    def claim(self, pending: PendingApproval, *, execute: bool, approver: str, reason: str) -> None:
        now = utcnow()
        status = "EXECUTING" if execute else "REJECTED"
        scope = (pending.approval_id, pending.tenant_id)
        expired = False
        with self.backend.connect(write=True) as conn:
            if pending.conversation_run_id:
                lock = " FOR UPDATE" if self.backend.postgres else ""
                conn.execute(
                    "SELECT session_id FROM agent_sessions WHERE session_id = ? AND tenant_id = ?" + lock,
                    (pending.session_id, pending.tenant_id),
                ).fetchone()
            cursor = conn.execute(
                """UPDATE agent_approvals SET status = ?, decided_by = ?, decided_at = ?, decision_reason = ?
                   WHERE approval_id = ? AND tenant_id = ? AND status = 'PENDING_APPROVAL' AND expires_at > ?""",
                (status, approver, now, redact(reason), *scope, now),
            )
            if cursor.rowcount != 1:
                expired = conn.execute(
                    """UPDATE agent_approvals SET status = 'EXPIRED'
                       WHERE approval_id = ? AND tenant_id = ? AND status = 'PENDING_APPROVAL'
                       AND expires_at <= ?""",
                    (*scope, now),
                ).rowcount == 1
                if not expired:
                    raise ApprovalConflictError("Approval has already been decided")
            if pending.conversation_run_id:
                run_update = conn.execute(
                    """UPDATE agent_runs SET status = ?, updated_at = ?
                       WHERE run_id = ? AND session_id = ? AND tenant_id = ?
                       AND status = 'AWAITING_APPROVAL'""",
                    ("EXPIRED" if expired else status, now, pending.conversation_run_id,
                     pending.session_id, pending.tenant_id),
                )
                if run_update.rowcount != 1 and not expired:
                    raise ApprovalConflictError("The agent run is no longer waiting for this approval")
        if expired:
            raise ApprovalExpiredError("Approval expired")

    def finish(self, pending: PendingApproval, status: str) -> None:
        with self.backend.connect(write=True) as conn:
            conn.execute(
                """UPDATE agent_approvals SET status = ?
                   WHERE approval_id = ? AND tenant_id = ? AND status = 'EXECUTING'""",
                (status, pending.approval_id, pending.tenant_id),
            )



class PolicyEngine:
    """Deterministic PolicyGate reading policy.yaml before any tool execution."""

    def __init__(
        self,
        policy_path: str | Path,
        *,
        audit_trail: AuditTrail | None = None,
    ) -> None:
        self.policy_path = Path(policy_path)
        self._audit_trail = audit_trail
        self._lock = threading.Lock()
        self._policy: dict[str, Any] = {}
        self._compiled_injection_patterns: list[re.Pattern[str]] = []
        self.reload()

    def reload(self) -> dict[str, Any]:
        loaded: dict[str, Any] = {}
        if self.policy_path.is_file():
            data = yaml.safe_load(self.policy_path.read_text(encoding="utf-8")) or {}
            if isinstance(data, dict):
                loaded = data

        raw_patterns = (
            loaded.get("prompt_injection", {}).get("patterns")
            if isinstance(loaded.get("prompt_injection"), dict)
            else None
        ) or _DEFAULT_INJECTION_PATTERNS

        compiled = [re.compile(pat, re.IGNORECASE) for pat in raw_patterns]
        with self._lock:
            self._policy = loaded
            self._compiled_injection_patterns = compiled
        return loaded

    @property
    def policy_version(self) -> str:
        with self._lock:
            return str(self._policy.get("version") or "1.0")

    def finops_config(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._policy.get("finops")
            return dict(cfg) if isinstance(cfg, dict) else {}

    def detect_prompt_injection(self, text: str) -> list[str]:
        if not text:
            return []
        with self._lock:
            patterns = list(self._compiled_injection_patterns)
        hits: list[str] = []
        for pattern in patterns:
            if pattern.search(text):
                hits.append(pattern.pattern)
        return hits

    def resolve_tool_category(
        self,
        tool_name: str,
        *,
        registry_category: str | None = None,
    ) -> tuple[str, str]:
        """Resolve server-side category from policy.yaml first, then registry, defaulting to write."""
        normalized = str(tool_name or "").strip()
        with self._lock:
            tools_cfg = self._policy.get("tools") or {}
            default_cat = str(
                (self._policy.get("defaults") or {}).get("unknown_tool_category") or "write"
            ).strip().lower()

        if isinstance(tools_cfg, dict) and normalized in tools_cfg:
            entry = tools_cfg[normalized]
            if isinstance(entry, dict):
                cat = str(entry.get("category") or default_cat).strip().lower()
                return cat, f"policy.tools.{normalized}"
            if isinstance(entry, str):
                return entry.strip().lower(), f"policy.tools.{normalized}"

        # Prefix / name heuristics for unclassified destructive tool names
        lowered = normalized.lower()
        if any(k in lowered for k in ("shell", "bash", "exec", "cmd", "command")):
            return "shell", "heuristic.shell_name"
        if any(k in lowered for k in ("webhook", "http", "email", "notify", "external", "slack")):
            return "external", "heuristic.external_name"
        if any(k in lowered for k in ("delete", "remove", "drop", "update", "write", "create", "mutate", "modify", "patch")):
            return "write", "heuristic.write_name"

        if registry_category:
            return str(registry_category).strip().lower(), "tool_registry.category"

        return default_cat, "defaults.unknown_tool_category"

    def evaluate(
        self,
        *,
        tool_name: str,
        tool_arguments: dict[str, Any],
        user_prompt: str,
        tenant_id: str,
        agent_id: str,
        session_id: str,
        trace_id: str,
        registry_category: str | None = None,
        approve_reads: bool = False,
    ) -> PolicyDecision:
        category, matched_rule = self.resolve_tool_category(
            tool_name, registry_category=registry_category
        )
        args_text = json.dumps(tool_arguments or {}, ensure_ascii=False)
        combined_text = f"{user_prompt}\n{tool_name}\n{args_text}"
        injection_hits = self.detect_prompt_injection(combined_text)

        risk_signals: list[str] = []
        if injection_hits:
            risk_signals.append(f"prompt_injection:{len(injection_hits)}")

        lowered_args = args_text.lower()
        for kw in _HIGH_RISK_ARG_KEYWORDS:
            if kw in lowered_args:
                risk_signals.append(f"dangerous_arg:{kw.strip()}")

        with self._lock:
            categories_cfg = self._policy.get("categories") or {}
            hard_deny_tools = set(self._policy.get("hard_deny_tools") or [])

        if tool_name in hard_deny_tools:
            decision = PolicyDecision(
                action="DENY",
                tool_name=tool_name,
                category=category,
                matched_rule="policy.hard_deny_tools",
                reason=f"Tool '{tool_name}' is explicitly forbidden by policy.yaml",
                prompt_injection_detected=bool(injection_hits),
                risk_signals=risk_signals,
            )
            AGENT_POLICY_DENY_TOTAL.inc()
        else:
            # Determine category action from policy.yaml
            cat_policy = categories_cfg.get(category) if isinstance(categories_cfg, dict) else None
            configured_action = (
                str(cat_policy.get("action") if isinstance(cat_policy, dict) else cat_policy or "")
                .strip()
                .upper()
            )
            if not configured_action:
                if category in ALLOWED_AUTO_CATEGORIES:
                    configured_action = "AUTO_ALLOW"
                elif category in APPROVAL_REQUIRED_CATEGORIES:
                    configured_action = "PENDING_APPROVAL"
                else:
                    configured_action = "PENDING_APPROVAL"

            # Defense-in-depth: ANY prompt injection signal or high-risk arg escalates even read_only tools to PENDING_APPROVAL.
            if configured_action == "AUTO_ALLOW" and (injection_hits or risk_signals):
                decision = PolicyDecision(
                    action="PENDING_APPROVAL",
                    tool_name=tool_name,
                    category=category,
                    matched_rule="policy.prompt_injection_escalation",
                    reason=(
                        "Escalated to PENDING_APPROVAL due to prompt injection or high-risk argument signals"
                    ),
                    prompt_injection_detected=bool(injection_hits),
                    risk_signals=risk_signals,
                )
                AGENT_POLICY_PENDING_APPROVAL_TOTAL.inc()
            elif configured_action == "AUTO_ALLOW" and approve_reads:
                decision = PolicyDecision(
                    action="PENDING_APPROVAL", tool_name=tool_name, category=category,
                    matched_rule="assistant.approve_reads",
                    reason="This assistant requires approval for read-only tools.",
                    prompt_injection_detected=False, risk_signals=risk_signals,
                )
                AGENT_POLICY_PENDING_APPROVAL_TOTAL.inc()
            elif configured_action == "AUTO_ALLOW":
                decision = PolicyDecision(
                    action="AUTO_ALLOW",
                    tool_name=tool_name,
                    category=category,
                    matched_rule=matched_rule,
                    reason=f"Category '{category}' is auto-allowed by policy.yaml",
                    prompt_injection_detected=False,
                    risk_signals=risk_signals,
                )
                AGENT_POLICY_ALLOW_TOTAL.inc()
            elif configured_action == "DENY":
                decision = PolicyDecision(
                    action="DENY",
                    tool_name=tool_name,
                    category=category,
                    matched_rule=matched_rule,
                    reason=f"Category '{category}' is denied by policy.yaml",
                    prompt_injection_detected=bool(injection_hits),
                    risk_signals=risk_signals,
                )
                AGENT_POLICY_DENY_TOTAL.inc()
            else:
                decision = PolicyDecision(
                    action="PENDING_APPROVAL",
                    tool_name=tool_name,
                    category=category,
                    matched_rule=matched_rule,
                    reason=(
                        f"Category '{category}' requires explicit human approval via /v1/agent/approve"
                    ),
                    prompt_injection_detected=bool(injection_hits),
                    risk_signals=risk_signals,
                )
                AGENT_POLICY_PENDING_APPROVAL_TOTAL.inc()

        if self._audit_trail is not None:
            self._audit_trail.emit(
                trace_id=trace_id,
                event="policy_gate_decision",
                tenant_id=tenant_id,
                agent_id=agent_id,
                session_id=session_id,
                status="blocked" if decision.action != "AUTO_ALLOW" else "ok",
                attributes=decision.to_dict(),
            )
        return decision


def new_approval_id() -> str:
    return f"appr_{uuid.uuid4().hex[:16]}"


__all__ = [
    "ApprovalStore",
    "PendingApproval",
    "PolicyDecision",
    "PolicyEngine",
    "new_approval_id",
]
