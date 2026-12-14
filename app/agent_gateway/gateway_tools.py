from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.agent_gateway.redaction import redact_text
from app.agent_gateway.tools import ToolDefinition
from app.cache.cache_service import CacheService
from app.config.settings import BASE_DIR, settings
from app.history.repository import history_repository
from app.providers.workspace_store import WorkspaceProviderStore


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


def _whole_number(value: object) -> object:
    return int(value) if isinstance(value, float) and value.is_integer() else value


ToolInteger = Annotated[int, BeforeValidator(_whole_number)]


class MetricsArgs(Arguments):
    window_hours: ToolInteger = Field(default=24, ge=1, le=168)


class LogArgs(Arguments):
    status: Literal["error", "success"] | None = None
    min_latency_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    model: str | None = Field(default=None, max_length=160)
    provider: str | None = Field(default=None, max_length=100)
    keyword: str | None = Field(default=None, max_length=160)
    limit: ToolInteger = Field(default=10, ge=1, le=50)


class WeightArgs(Arguments):
    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=160)
    weight: float = Field(ge=0, le=2, allow_inf_nan=False)
    reason: str = Field(min_length=1, max_length=300)


class FlushArgs(Arguments):
    scope: Literal["workspace"] = "workspace"
    reason: str = Field(min_length=1, max_length=300)


class KnowledgeArgs(Arguments):
    query: str = Field(min_length=1, max_length=300)


def _workspace(context: dict) -> str:
    tenant = str(context.get("tenant_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", tenant):
        raise ValueError("A valid workspace is required")
    return tenant


def _history_scope(context: dict) -> dict:
    tenant = _workspace(context)
    user = str(context.get("user_id") or "").strip()
    if not user or user == "webhook":
        raise ValueError("Authenticated user scope is required for history")
    return {"workspace_id": tenant, "user_id": user}


class GatewayTools:
    def __init__(self, gateway_provider, weights, knowledge_cache, memory, skills, audit) -> None:
        self.gateway = gateway_provider
        self.weights = weights
        self.knowledge_cache = knowledge_cache
        self.memory = memory
        self.skills = skills
        self.audit = audit

    def register(self, registry) -> None:
        for name, category, description, handler, schema in (
            ("get_gateway_metrics", "read_only", "Summarize scoped gateway requests, latency, cache and cost.",
             self.metrics, MetricsArgs),
            ("query_recent_logs", "read_only", "Find recent requests by status, latency, model or keyword.",
             self.logs, LogArgs),
            ("list_model_routes", "read_only", "List configured model routes, weights and workspace health.",
             self.routes, Arguments),
            ("update_route_weight", "write", "Update one automatic text route's weight after approval.",
             self.update_weight, WeightArgs),
            ("flush_semantic_cache", "write", "Clear this workspace's semantic cache after approval.",
             self.flush, FlushArgs),
            ("knowledge_search", "read_only", "Search gateway docs, runbooks and workspace memory.",
             self.knowledge_search, KnowledgeArgs),
            ("metrics_query", "read_only", "Read current gateway metrics.", self.legacy_metrics, None),
        ):
            registry.register(ToolDefinition(name, category, description, handler, schema))

    def metrics(self, args: dict, context: dict) -> dict:
        scope = _history_scope(context)
        window = MetricsArgs(window_hours=args.get("window_hours", 24)).window_hours
        since = (datetime.now(timezone.utc) - timedelta(hours=window)).isoformat()
        totals = history_repository.agent_metrics(**scope, since=since, limit=5000)
        gateway = self.gateway()
        cache = getattr(gateway, "cache", None)
        if isinstance(cache, CacheService):
            cache = cache.for_workspace(scope["workspace_id"])
        cache_info = {}
        if cache and getattr(cache, "enabled", True):
            try:
                cache_info = cache.info(workspace_id=scope["workspace_id"])
            except Exception:
                cache_info = {"ping": False}
        return {
            "status": "ok", "window_hours": window, "sample_limit": 5000,
            **totals,
            "cache": {key: cache_info[key] for key in ("size", "ping", "vector_index_ready") if key in cache_info},
            "performance": gateway.model_router.performance.snapshot(workspace_id=scope["workspace_id"]),
        }

    def logs(self, args: dict, context: dict) -> dict:
        rows = history_repository.agent_recent(**_history_scope(context), **args)
        fields = ("request_id", "status", "model", "provider", "created_at", "latency_ms",
                  "provider_latency_ms", "question", "answer", "error")
        return {
            "status": "ok",
            "logs": [
                {key: redact_text(val)[:300] if isinstance(val, str) else val
                 for key in fields if (val := row.get(key)) is not None}
                for row in rows
            ],
        }

    def legacy_metrics(self, args: dict, context: dict) -> dict:
        return {
            **self.metrics(args, context), "metric": redact_text(str(args.get("metric") or "gateway_requests_total")),
            "tenant_id": _workspace(context), "summary": "Workspace metrics snapshot retrieved",
        }

    def _routes(self, tenant: str):
        workspace_config = bool(settings.database_url or settings.byok_required)
        registry = (
            WorkspaceProviderStore(tenant).capabilities()
            if workspace_config else self.gateway().model_router.registry
        )
        return registry.configured(), "workspace" if workspace_config else "global"

    def routes(self, args: dict, context: dict) -> dict:
        tenant = _workspace(context)
        models, scope = self._routes(tenant)
        weights = self.weights.list(tenant)
        stats = self.gateway().model_router.performance.snapshot(workspace_id=tenant)
        routes = []
        for model in models:
            weight = weights.get((model.provider, model.model), 1.0)
            stat = stats.get(f"{model.provider}/{model.model}", {})
            reliability = stat.get("reliability")
            health = "healthy" if reliability is not None else "unknown"
            if weight == 0 or (reliability is not None and reliability < 0.9):
                health = "degraded"
            routes.append({
                "provider": model.provider, "model": model.model, "weight": weight, "health": health,
                "latency_ms": stat.get("latency_ms"), "reliability": reliability,
                "sample_count": stat.get("samples", 0),
            })
        return {"status": "ok", "scope": scope, "routes": routes}

    def update_weight(self, args: dict, context: dict) -> dict:
        tenant = _workspace(context)
        models, _ = self._routes(tenant)
        provider, model = args["provider"], args["model"]
        if not any(item.provider == provider and item.model == model and getattr(item, "text_capable", True)
                   for item in models):
            raise ValueError("The requested provider/model is not configured for text routing in this workspace")
        previous = self.weights.update(
            tenant, provider, model, weight=args["weight"], reason=args["reason"],
            approver=context["approved_by"], trace_id=context["trace_id"],
        )
        output = {"status": "ok", "provider": provider, "model": model,
                  "previous_weight": previous, "new_weight": args["weight"]}
        self._audit_write("route_weight_updated", context, output, args["reason"])
        return output

    def flush(self, args: dict, context: dict) -> dict:
        tenant = _workspace(context)
        cache = getattr(self.gateway(), "cache", None)
        if isinstance(cache, CacheService):
            cache = cache.for_workspace(tenant)
        if not cache or not getattr(cache, "enabled", True):
            raise ValueError("Response caching is disabled")
        before = cache.size(workspace_id=tenant)
        deleted = cache.clear_workspace(tenant)
        result = {"status": "ok", "scope": "workspace", "before_count": before, "cleared_entries": deleted}
        self._audit_write("workspace_cache_flushed", context, result, args["reason"])
        return result

    def _audit_write(self, event: str, context: dict, output: dict, reason: str) -> None:
        self.audit.emit(
            event=event, trace_id=context["trace_id"], tenant_id=context["tenant_id"],
            agent_id=context["agent_id"], session_id=context["session_id"],
            attributes={**output, "reason": reason, "approver_id": context["approved_by"],
                        "approval_id": context["approval_id"]},
        )

    def knowledge_search(self, args: dict, context: dict) -> dict:
        tenant = _workspace(context)
        agent_id = context["agent_id"]
        query = args["query"]

        def load():
            hits = self.memory.recall(tenant_id=tenant, agent_id=agent_id, session_id=context["session_id"],
                                      query=query, trace_id=context["trace_id"])
            results = [
                {"title": "Workspace memory", "snippet": redact_text(hit.record.content)[:300],
                 "source": hit.record.memory_id}
                for hit in hits
            ]
            terms = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", query.lower()))
            docs_dir = BASE_DIR / "docs"
            sources: list[tuple[str, Path]] = [
                (doc.relative_to(docs_dir).as_posix(), doc)
                for doc in sorted(docs_dir.rglob("*.md"))[:100]
                if doc.resolve().is_relative_to(docs_dir.resolve())
            ]
            sources.extend((skill.name, skill.source_path) for skill in self.skills.list_skills())
            matches = []
            for title, path in sources:
                try:
                    with path.open(encoding="utf-8") as stream:
                        body = stream.read(64000)
                except (OSError, UnicodeError):
                    continue
                for block in re.split(r"\n\s*\n", body):
                    words = set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", f"{title} {block}".lower()))
                    if overlap := len(words & terms):
                        matches.append((overlap, title, redact_text(block.strip())[:300]))
            for _, title, snippet in sorted(matches, reverse=True)[:5]:
                results.append({"title": title, "snippet": snippet})
            return {"status": "ok", "results": results[:8]}

        return {
            **self.knowledge_cache.get_or_load(tenant, f"{agent_id}\n{query}", load),
            "tenant_id": tenant, "query": redact_text(query),
        }
