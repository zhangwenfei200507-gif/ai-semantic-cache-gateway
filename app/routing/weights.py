from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from app.config.settings import settings
from app.db.runtime_storage import AgentStorageBackend, utcnow


@lru_cache(maxsize=1)
def default_route_weights():
    return RouteWeightStore(AgentStorageBackend(Path(settings.agent_state_dir) / "agent_memory.db"))


class RouteWeightStore:
    def __init__(self, backend: AgentStorageBackend) -> None:
        self.backend = backend

    def list(self, tenant_id: str) -> dict[tuple[str, str], float]:
        if not tenant_id:
            raise ValueError("Workspace is required")
        with self.backend.connect() as conn:
            rows = conn.execute(
                "SELECT provider, model, weight FROM agent_route_weights WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchall()
            return {(row["provider"], row["model"]): float(row["weight"]) for row in rows}

    def update(self, tenant_id: str, provider: str, model: str, *, weight: float,
               reason: str, approver: str, trace_id: str) -> float:
        from app.agent_gateway.redaction import redact_text

        if not tenant_id or not approver or not 0.0 <= weight <= 2.0:
            raise ValueError("Workspace, approved operator and weight in [0, 2] are required")
        key = (tenant_id, provider, model)
        with self.backend.connect(write=True) as conn:
            conn.execute(
                """INSERT INTO agent_route_weights (tenant_id, provider, model, weight, updated_at)
                   VALUES (?, ?, ?, 1.0, ?) ON CONFLICT(tenant_id, provider, model) DO NOTHING""",
                (*key, utcnow()),
            )
            where = "WHERE tenant_id = ? AND provider = ? AND model = ?"
            lock = " FOR UPDATE" if self.backend.postgres else ""
            previous = conn.execute(
                f"SELECT weight FROM agent_route_weights {where}{lock}", key,
            ).fetchone()
            conn.execute(
                f"""UPDATE agent_route_weights SET weight = ?, updated_by = ?, trace_id = ?,
                    reason = ?, updated_at = ? {where}""",
                (weight, approver, trace_id, redact_text(reason), utcnow(), *key),
            )
            return float(previous["weight"])
