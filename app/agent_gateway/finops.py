from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from redis.exceptions import RedisError

from app.agent_gateway.observability import (
    AGENT_FINOPS_CIRCUIT_BREAKER_TOTAL,
    AuditTrail,
)
from app.config.settings import settings


class TokenQuotaExceededError(RuntimeError):
    """Raised when a tenant daily quota or session quota hard-trips the FinOps breaker."""

    def __init__(
        self,
        *,
        scope: str,
        tenant_id: str,
        session_id: str,
        used_tokens: int,
        requested_tokens: int,
        quota_tokens: int,
        trace_id: str,
    ) -> None:
        self.scope = scope
        self.tenant_id = tenant_id
        self.session_id = session_id
        self.used_tokens = used_tokens
        self.requested_tokens = requested_tokens
        self.quota_tokens = quota_tokens
        self.trace_id = trace_id
        super().__init__(
            f"FinOps {scope} token quota exceeded for tenant '{tenant_id}': "
            f"used={used_tokens}, requested={requested_tokens}, quota={quota_tokens}"
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": "TOKEN_QUOTA_EXCEEDED",
            "scope": self.scope,
            "tenant_id": self.tenant_id,
            "session_id": self.session_id,
            "used_tokens": self.used_tokens,
            "requested_tokens": self.requested_tokens,
            "quota_tokens": self.quota_tokens,
            "trace_id": self.trace_id,
            "detail": str(self),
        }


@dataclass(slots=True)
class QuotaPolicy:
    daily_tokens: int
    session_tokens: int


_RESERVE = """
local used_day = tonumber(redis.call("GET", KEYS[1]) or "0")
local used_session = tonumber(redis.call("GET", KEYS[2]) or "0")
local amount, daily_limit, session_limit = tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
if daily_limit >= 0 and used_day + amount > daily_limit then
    return {1, used_day, used_session}
end
if session_limit >= 0 and used_session + amount > session_limit then
    return {2, used_day, used_session}
end
for _, key in ipairs(KEYS) do
    redis.call("INCRBY", key, amount)
    redis.call("EXPIRE", key, 86400)
end
return {0, used_day, used_session}
"""

_ADJUST = """
local delta = tonumber(ARGV[1])
for _, key in ipairs(KEYS) do
    local current = tonumber(redis.call("GET", key) or "0")
    redis.call("SET", key, math.max(0, current + delta), "EX", 86400)
end
return 1
"""


class FinOpsBudgetGuard:
    """Reserve prompt and completion budgets before paying for a model call."""

    def __init__(
        self, *, default_daily_quota: int | None = None, default_session_quota: int | None = None,
        tenant_quotas: dict[str, dict[str, int]] | None = None, audit_trail: AuditTrail | None = None,
        redis_client=None,
    ) -> None:
        self._lock = threading.Lock()
        self._default = QuotaPolicy(
            settings.agent_default_daily_token_quota if default_daily_quota is None else int(default_daily_quota),
            settings.agent_default_session_token_quota if default_session_quota is None else int(default_session_quota),
        )
        self._tenant_overrides = {
            str(tenant): QuotaPolicy(
                int(cfg.get("daily_tokens", self._default.daily_tokens)),
                int(cfg.get("session_tokens", self._default.session_tokens)),
            )
            for tenant, cfg in (tenant_quotas or {}).items() if isinstance(cfg, dict)
        }
        self._local: dict[str, tuple[int, float]] = {}
        self._audit_trail = audit_trail
        self._redis = redis_client

    @staticmethod
    def _keys(tenant_id: str, agent_id: str, session_id: str) -> tuple[str, str]:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return (
            f"ascg:agent:quota:{{{tenant_id}}}:day:{day}",
            f"ascg:agent:quota:{{{tenant_id}}}:session:{agent_id}:{session_id}",
        )

    def set_tenant_quota(
        self, tenant_id: str, *, daily_tokens: int | None = None, session_tokens: int | None = None,
    ) -> QuotaPolicy:
        with self._lock:
            current = self._tenant_overrides.get(str(tenant_id), self._default)
            quota = QuotaPolicy(
                current.daily_tokens if daily_tokens is None else int(daily_tokens),
                current.session_tokens if session_tokens is None else int(session_tokens),
            )
            self._tenant_overrides[str(tenant_id)] = quota
            return quota

    def get_quota(self, tenant_id: str) -> QuotaPolicy:
        with self._lock:
            return self._tenant_overrides.get(str(tenant_id), self._default)

    def _local_counts(self, keys: tuple[str, str]) -> tuple[int, int]:
        now = time.monotonic()
        daily, session = (self._local.get(key, (0, 0)) for key in keys)
        return (daily[0] if daily[1] > now else 0, session[0] if session[1] > now else 0)

    def _adjust_local(self, keys: tuple[str, str], delta: int) -> tuple[int, int]:
        values = tuple(max(0, used + delta) for used in self._local_counts(keys))
        now = time.monotonic()
        self._local.update({key: (used, now + 86400) for key, used in zip(keys, values)})
        if len(self._local) > 10000:
            self._local = {key: item for key, item in self._local.items() if item[1] > now}
        return values

    def _adjust_redis(self, keys: tuple[str, str], delta: int) -> None:
        if self._redis is None or not delta:
            return
        try:
            self._redis.eval(_ADJUST, len(keys), *keys, delta)
        except RedisError:
            # The process-local mirror remains usable during an outage.
            pass

    def _audit(self, scope: dict, event: str, attributes: dict, status: str = "ok") -> None:
        if self._audit_trail:
            self._audit_trail.emit(**scope, event=event, attributes=attributes, status=status)

    @staticmethod
    def _snapshot(policy: QuotaPolicy, daily: int, session: int) -> dict[str, int]:
        return {"daily_used": daily, "daily_quota": policy.daily_tokens,
                "session_used": session, "session_quota": policy.session_tokens}

    def get_usage_snapshot(self, *, tenant_id: str, agent_id: str, session_id: str) -> dict[str, int]:
        keys = self._keys(tenant_id, agent_id, session_id)
        quota = self.get_quota(tenant_id)
        with self._lock:
            daily, session = self._local_counts(keys)
        if self._redis is not None:
            try:
                remote_daily, remote_session = self._redis.mget(keys)
                daily, session = max(daily, int(remote_daily or 0)), max(session, int(remote_session or 0))
            except RedisError:
                pass
        return self._snapshot(quota, daily, session)

    @staticmethod
    def _exceeded(policy: QuotaPolicy, daily: int, session: int, requested: int) -> int:
        if policy.daily_tokens >= 0 and daily + requested > policy.daily_tokens:
            return 1
        if policy.session_tokens >= 0 and session + requested > policy.session_tokens:
            return 2
        return 0

    def _check(self, code: int, snapshot: dict, requested: int, scope: dict) -> None:
        if code:
            name = "daily" if code == 1 else "session"
            used, quota = snapshot[f"{name}_used"], snapshot[f"{name}_quota"]
            AGENT_FINOPS_CIRCUIT_BREAKER_TOTAL.inc()
            self._audit(scope, "finops_circuit_breaker_tripped", {
                "scope": name, "used_tokens": used, "requested_tokens": requested, "quota_tokens": quota,
            }, status="throttled")
            raise TokenQuotaExceededError(
                scope=name, tenant_id=scope["tenant_id"], session_id=scope["session_id"],
                used_tokens=used, requested_tokens=requested, quota_tokens=quota, trace_id=scope["trace_id"],
            )
        self._audit(scope, "finops_quota_checked", {**snapshot, "estimated_tokens": requested})

    def check_budget(self, *, estimated_tokens: int, trace_id: str, **scope) -> dict[str, int]:
        requested = max(0, int(estimated_tokens))
        snapshot = self.get_usage_snapshot(**scope)
        code = self._exceeded(
            QuotaPolicy(snapshot["daily_quota"], snapshot["session_quota"]),
            snapshot["daily_used"], snapshot["session_used"], requested,
        )
        self._check(code, snapshot, requested, {**scope, "trace_id": trace_id})
        return {**snapshot, "estimated_tokens": requested}

    def record_usage(self, *, tokens: int, trace_id: str, **scope) -> dict[str, int]:
        delta = max(0, int(tokens))
        keys = self._keys(**scope)
        with self._lock:
            self._adjust_local(keys, delta)
        self._adjust_redis(keys, delta)
        snapshot = {"delta_tokens": delta, **self.get_usage_snapshot(**scope)}
        self._audit({**scope, "trace_id": trace_id}, "finops_usage_recorded", snapshot)
        return snapshot

    @contextmanager
    def reserve(self, *, estimated_tokens: int, trace_id: str, **scope):
        requested = max(0, int(estimated_tokens))
        audit_scope = {**scope, "trace_id": trace_id}
        keys = self._keys(**scope)
        quota = self.get_quota(scope["tenant_id"])
        remote = None
        if self._redis is not None:
            try:
                remote = self._redis.eval(
                    _RESERVE, 2, *keys, requested, quota.daily_tokens, quota.session_tokens,
                )
            except RedisError:
                pass
        with self._lock:
            daily, session = self._local_counts(keys)
            if remote is None:
                code = self._exceeded(quota, daily, session, requested)
            else:
                code, daily, session = (int(value) for value in remote)
            if code == 0:
                self._adjust_local(keys, requested)
        self._check(code, self._snapshot(quota, daily, session), requested, audit_scope)
        charged = 0

        def charge(tokens: int) -> None:
            nonlocal charged
            charged = max(0, int(tokens))

        try:
            yield charge
        finally:
            delta = charged - requested
            with self._lock:
                final_daily, final_session = self._adjust_local(keys, delta)
            # Only reconcile an existing Redis reservation. If Redis was down on
            # admission, recording actual usage here is safe after it recovers.
            self._adjust_redis(keys, delta if remote is not None else charged)
            self._audit(audit_scope, "finops_usage_recorded", {
                "delta_tokens": charged,
                **self._snapshot(quota, final_daily, final_session),
            })


__all__ = ["FinOpsBudgetGuard", "QuotaPolicy", "TokenQuotaExceededError"]
