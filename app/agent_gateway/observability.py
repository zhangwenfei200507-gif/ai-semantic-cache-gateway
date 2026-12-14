from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from prometheus_client import Counter, Histogram

from app.agent_gateway.redaction import redact

logger = logging.getLogger("agent_gateway.audit")


# ============================================================
# Prometheus Metrics (label-free contract matching repo style)
# ============================================================

AGENT_RUN_TOTAL = Counter(
    "agent_gateway_runs_total",
    "Total Agent Gateway run requests",
)
AGENT_LOCK_WAIT_SECONDS = Histogram(
    "agent_gateway_session_lock_wait_seconds",
    "Time spent waiting for per-session serial lock",
)
AGENT_SKILL_DISCLOSURES_TOTAL = Counter(
    "agent_gateway_skill_disclosures_total",
    "Total progressive skill disclosure loads",
)
AGENT_MEMORY_RECALLS_TOTAL = Counter(
    "agent_gateway_memory_recalls_total",
    "Total memory middleware hybrid recall operations",
)
AGENT_POLICY_ALLOW_TOTAL = Counter(
    "agent_gateway_policy_allow_total",
    "Total read-only tool calls auto-allowed by PolicyEngine",
)
AGENT_POLICY_PENDING_APPROVAL_TOTAL = Counter(
    "agent_gateway_policy_pending_approval_total",
    "Total tool calls suspended for human approval by PolicyEngine",
)
AGENT_POLICY_DENY_TOTAL = Counter(
    "agent_gateway_policy_deny_total",
    "Total tool calls denied by PolicyEngine",
)
AGENT_FINOPS_CIRCUIT_BREAKER_TOTAL = Counter(
    "agent_gateway_finops_circuit_breaker_total",
    "Total requests rejected by FinOps token budget hard circuit breaker",
)


def new_trace_id(incoming: str | None = None) -> str:
    """Create or normalize a unified trace_id for OTel-aligned auditing."""
    if incoming:
        cleaned = "".join(
            ch for ch in str(incoming).strip() if ch.isalnum() or ch in {"-", "_"}
        )[:64]
        if cleaned:
            return cleaned
    return f"trace_{uuid.uuid4().hex}"


def new_span_id() -> str:
    return f"span_{uuid.uuid4().hex[:16]}"


@dataclass(slots=True)
class TraceEvent:
    trace_id: str
    span_id: str
    event: str
    tenant_id: str
    agent_id: str
    session_id: str
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    parent_span_id: str | None = None
    duration_ms: float | None = None
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AuditTrail:
    """Structured OTel-style trace event recorder with bounded memory and JSONL sink."""

    def __init__(
        self,
        audit_log_path: str | Path | None = None,
        max_events: int = 5000,
    ) -> None:
        self._lock = threading.Lock()
        self._events: deque[TraceEvent] = deque(maxlen=max(100, int(max_events)))
        self._by_trace: dict[str, list[TraceEvent]] = {}
        self._audit_log_path = Path(audit_log_path) if audit_log_path else None
        if self._audit_log_path is not None:
            self._audit_log_path.parent.mkdir(parents=True, exist_ok=True)

    def emit(
        self,
        *,
        trace_id: str,
        event: str,
        tenant_id: str,
        agent_id: str,
        session_id: str,
        status: str = "ok",
        duration_ms: float | None = None,
        parent_span_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> TraceEvent:
        record = TraceEvent(
            trace_id=trace_id,
            span_id=new_span_id(),
            parent_span_id=parent_span_id,
            event=event,
            tenant_id=str(tenant_id),
            agent_id=str(agent_id),
            session_id=str(session_id),
            status=status,
            duration_ms=round(float(duration_ms), 3) if duration_ms is not None else None,
            attributes=redact(dict(attributes or {})),
        )
        payload = record.to_dict()
        with self._lock:
            self._events.append(record)
            bucket = self._by_trace.setdefault(trace_id, [])
            bucket.append(record)
            if len(self._by_trace) > 1000:
                oldest_key = next(iter(self._by_trace))
                if oldest_key != trace_id:
                    self._by_trace.pop(oldest_key, None)
            if self._audit_log_path is not None:
                try:
                    with self._audit_log_path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
                except OSError:
                    logger.warning("Failed to append agent audit log", exc_info=False)

        logger.info(json.dumps(payload, ensure_ascii=False))
        return record

    def get_trace(
        self,
        trace_id: str,
        *,
        tenant_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            records = list(self._by_trace.get(trace_id, []))
        if tenant_id is not None:
            records = [item for item in records if item.tenant_id == str(tenant_id)]
        return [item.to_dict() for item in records]

    def recent_events(
        self,
        *,
        tenant_id: str | None = None,
        session_id: str | None = None,
        event: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        result: list[dict[str, Any]] = []
        for item in reversed(items):
            if tenant_id is not None and item.tenant_id != str(tenant_id):
                continue
            if session_id is not None and item.session_id != str(session_id):
                continue
            if event is not None and item.event != event:
                continue
            result.append(item.to_dict())
            if len(result) >= limit:
                break
        result.reverse()
        return result


__all__ = [
    "AGENT_FINOPS_CIRCUIT_BREAKER_TOTAL",
    "AGENT_LOCK_WAIT_SECONDS",
    "AGENT_MEMORY_RECALLS_TOTAL",
    "AGENT_POLICY_ALLOW_TOTAL",
    "AGENT_POLICY_DENY_TOTAL",
    "AGENT_POLICY_PENDING_APPROVAL_TOTAL",
    "AGENT_RUN_TOTAL",
    "AGENT_SKILL_DISCLOSURES_TOTAL",
    "AuditTrail",
    "TraceEvent",
    "new_span_id",
    "new_trace_id",
]
