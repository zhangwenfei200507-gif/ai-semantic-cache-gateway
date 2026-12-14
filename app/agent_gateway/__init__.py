from __future__ import annotations

import threading
from pathlib import Path

import redis

from app.agent_gateway.finops import FinOpsBudgetGuard, TokenQuotaExceededError
from app.agent_gateway.gateway_tools import GatewayTools
from app.agent_gateway.kb_cache import KnowledgeCache
from app.agent_gateway.memory import MemoryMiddleware, ReadableMemoryStore, SoulLoader
from app.agent_gateway.observability import AuditTrail
from app.agent_gateway.orchestrator import AgentGatewayOrchestrator
from app.agent_gateway.policy import ApprovalStore, PolicyEngine
from app.agent_gateway.session_lock import (
    LocalSessionLockBackend,
    RedisSessionLockBackend,
    SessionLockManager,
)
from app.agent_gateway.session_store import RouteWeightStore, SessionStore
from app.agent_gateway.skills import SkillRegistry
from app.db.runtime_storage import AgentStorageBackend
from app.agent_gateway.tools import SandboxedToolRegistry
from app.config.settings import settings
from app.gateway import get_gateway


_default_agent_gateway: AgentGatewayOrchestrator | None = None
_default_agent_gateway_lock = threading.Lock()


def create_agent_gateway(
    *,
    gateway_provider=None,
    policy_path: str | Path | None = None,
    soul_path: str | Path | None = None,
    skills_dir: str | Path | None = None,
    memory_dir: str | Path | None = None,
    state_dir: str | Path | None = None,
    prefer_redis_lock: bool = True,
    embedding_service=None,
    postgres: bool | None = None,
) -> AgentGatewayOrchestrator:
    resolved_state_dir = Path(state_dir or settings.agent_state_dir)
    resolved_state_dir.mkdir(parents=True, exist_ok=True)

    audit_trail = AuditTrail(audit_log_path=resolved_state_dir / "audit.jsonl")
    storage = AgentStorageBackend(resolved_state_dir / "agent_memory.db", postgres=postgres)
    session_store = SessionStore(storage, audit_trail=audit_trail)
    route_weight_store = RouteWeightStore(storage)
    redis_client = (
        redis.from_url(
            settings.redis_url, decode_responses=True, socket_connect_timeout=1.0, socket_timeout=2.0,
        ) if prefer_redis_lock else None
    )
    policy_engine = PolicyEngine(
        policy_path or settings.agent_policy_path,
        audit_trail=audit_trail,
    )
    finops_cfg = policy_engine.finops_config()
    finops_guard = FinOpsBudgetGuard(
        default_daily_quota=finops_cfg.get(
            "default_daily_token_quota", settings.agent_default_daily_token_quota
        ),
        default_session_quota=finops_cfg.get(
            "default_session_token_quota", settings.agent_default_session_token_quota
        ),
        tenant_quotas=finops_cfg.get("tenant_quotas"),
        audit_trail=audit_trail,
        redis_client=redis_client,
    )
    lock_manager = SessionLockManager(
        redis_backend=RedisSessionLockBackend(redis_client) if prefer_redis_lock else None,
        local_backend=LocalSessionLockBackend(),
        prefer_redis=prefer_redis_lock,
        audit_trail=audit_trail,
    )
    skill_registry = SkillRegistry(skills_dir or settings.agent_skills_dir)
    soul_loader = SoulLoader(soul_path or settings.agent_soul_path)
    memory_store = ReadableMemoryStore(memory_dir or settings.agent_memory_dir)
    memory_middleware = MemoryMiddleware(
        soul_loader=soul_loader,
        memory_store=memory_store,
        embedding_service=embedding_service,
        vector_weight=settings.agent_memory_vector_weight,
        top_k=settings.agent_memory_top_k,
        audit_trail=audit_trail,
    )
    approval_store = ApprovalStore(storage, legacy_path=resolved_state_dir / "approvals.db")
    tool_registry = SandboxedToolRegistry()
    resolve_gateway = gateway_provider or get_gateway
    if not callable(resolve_gateway):
        gateway_instance = resolve_gateway
        resolve_gateway = lambda: gateway_instance
    GatewayTools(
        resolve_gateway, route_weight_store,
        KnowledgeCache(redis_client, ttl_seconds=settings.agent_kb_cache_ttl_seconds),
        memory_middleware, skill_registry, audit_trail,
    ).register(tool_registry)

    return AgentGatewayOrchestrator(
        gateway_provider=resolve_gateway,
        lock_manager=lock_manager,
        skill_registry=skill_registry,
        memory_middleware=memory_middleware,
        policy_engine=policy_engine,
        approval_store=approval_store,
        finops_guard=finops_guard,
        tool_registry=tool_registry,
        audit_trail=audit_trail,
        session_store=session_store,
        route_weight_store=route_weight_store,
        redis_client=redis_client,
    )


def get_agent_gateway() -> AgentGatewayOrchestrator:
    global _default_agent_gateway
    if _default_agent_gateway is None:
        with _default_agent_gateway_lock:
            if _default_agent_gateway is None:
                _default_agent_gateway = create_agent_gateway()
    return _default_agent_gateway


def set_agent_gateway(instance: AgentGatewayOrchestrator | None) -> None:
    """Replace or reset the singleton instance (primarily for isolated tests)."""
    global _default_agent_gateway
    with _default_agent_gateway_lock:
        _default_agent_gateway = instance


__all__ = [
    "AgentGatewayOrchestrator",
    "TokenQuotaExceededError",
    "create_agent_gateway",
    "get_agent_gateway",
    "set_agent_gateway",
]
