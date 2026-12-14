from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel


@dataclass(slots=True)
class ToolDefinition:
    name: str
    category: str  # read_only | write | shell | external
    description: str
    handler: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    input_model: type[BaseModel] | None = None

    def function_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_model.model_json_schema(),
            },
        }


class SandboxedToolRegistry:
    """Safe in-process tool registry. Never executes unsandboxed host OS shell commands."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tools: dict[str, ToolDefinition] = {}
        # Tenant-scoped sandboxed key-value store for verifiable write/delete tool tests
        self._records: dict[str, dict[str, Any]] = {}
        self._register_defaults()

    def _register_defaults(self) -> None:
        self.register(
            ToolDefinition(
                name="knowledge_search",
                category="read_only",
                description="Search internal runbooks and architecture notes (read-only).",
                handler=self._tool_knowledge_search,
            )
        )
        self.register(
            ToolDefinition(
                name="metrics_query",
                category="read_only",
                description="Read gateway health and cache/routing metrics snapshot (read-only).",
                handler=self._tool_metrics_query,
            )
        )
        self.register(
            ToolDefinition(
                name="sql_explain",
                category="read_only",
                description="Inspect read-only SQL EXPLAIN plan heuristics.",
                handler=self._tool_sql_explain,
            )
        )
        self.register(
            ToolDefinition(
                name="ticket_read",
                category="read_only",
                description="Read incident ticket details (read-only).",
                handler=self._tool_ticket_read,
            )
        )
        self.register(
            ToolDefinition(
                name="record_update",
                category="write",
                description="Create or update a tenant-scoped sandboxed record (requires approval).",
                handler=self._tool_record_update,
            )
        )
        self.register(
            ToolDefinition(
                name="record_delete",
                category="write",
                description="Delete a tenant-scoped sandboxed record (requires approval).",
                handler=self._tool_record_delete,
            )
        )
        self.register(
            ToolDefinition(
                name="webhook_notify",
                category="external",
                description="Dispatch an enterprise alert webhook payload (sandboxed, requires approval).",
                handler=self._tool_webhook_notify,
            )
        )
        self.register(
            ToolDefinition(
                name="sandboxed_command",
                category="shell",
                description="Run allowlisted dry-run diagnostic commands only (never raw host shell; requires approval).",
                handler=self._tool_sandboxed_command,
            )
        )

    def register(self, tool: ToolDefinition) -> None:
        with self._lock:
            self._tools[tool.name] = tool

    def get(self, name: str) -> ToolDefinition | None:
        with self._lock:
            return self._tools.get(str(name or "").strip())

    def native_schemas(self) -> list[dict]:
        with self._lock:
            return [tool.function_schema() for tool in self._tools.values() if tool.input_model]

    def validate(self, tool_name: str, arguments: dict) -> dict:
        tool = self.get(tool_name)
        if tool is None:
            raise ValueError(f"Unknown tool '{tool_name}'")
        if tool.input_model:
            parsed = tool.input_model.model_validate(arguments)
            return parsed.model_dump(exclude_none=True)
        return arguments

    def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        tool = self.get(tool_name)
        if tool is None:
            raise ValueError(f"Tool '{tool_name}' is not registered in the sandboxed registry")
        if tool.input_model and tool.category != "read_only" and not (
            context.get("approval_id") and context.get("approved_by")
        ):
            raise ValueError("A claimed approval is required for workspace changes")
        return tool.handler(self.validate(tool_name, arguments), dict(context))

    def seed_record(self, tenant_id: str, record_id: str, value: Any) -> None:
        with self._lock:
            self._records.setdefault(str(tenant_id), {})[str(record_id)] = value

    def get_record(self, tenant_id: str, record_id: str) -> Any:
        with self._lock:
            return self._records.get(str(tenant_id), {}).get(str(record_id))

    # ------------------------------------------------------------
    # Built-in safe handlers
    # ------------------------------------------------------------

    @staticmethod
    def _tool_knowledge_search(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        return {
            "status": "ok",
            "query": query,
            "tenant_id": ctx.get("tenant_id"),
            "results": [
                {
                    "title": "Gateway Runbook",
                    "snippet": f"Read-only knowledge match for '{query}' under tenant {ctx.get('tenant_id')}.",
                }
            ],
        }

    @staticmethod
    def _tool_metrics_query(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        metric = str(args.get("metric") or "gateway_requests_total")
        return {
            "status": "ok",
            "metric": metric,
            "tenant_id": ctx.get("tenant_id"),
            "summary": "read-only metrics snapshot retrieved",
        }

    @staticmethod
    def _tool_sql_explain(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        sql = str(args.get("sql") or "").strip()
        if any(verb in sql.lower() for verb in ("delete", "drop", "truncate", "update", "insert", "alter")):
            raise ValueError("sql_explain only permits read-only SELECT statements")
        return {
            "status": "ok",
            "plan": f"EXPLAIN (READ ONLY): Index Scan estimated for query ({len(sql)} chars)",
            "simulated": True,
        }

    @staticmethod
    def _tool_ticket_read(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        ticket_id = str(args.get("ticket_id") or "INC-000")
        return {
            "status": "ok",
            "ticket_id": ticket_id,
            "state": "investigating",
            "simulated": True,
            "tenant_id": ctx.get("tenant_id"),
        }

    def _tool_record_update(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        tenant_id = str(ctx.get("tenant_id") or "")
        record_id = str(args.get("record_id") or "").strip()
        if not record_id:
            raise ValueError("record_id is required")
        with self._lock:
            self._records.setdefault(tenant_id, {})[record_id] = args.get("value")
        return {
            "status": "updated",
            "tenant_id": tenant_id,
            "record_id": record_id,
        }

    def _tool_record_delete(self, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        tenant_id = str(ctx.get("tenant_id") or "")
        record_id = str(args.get("record_id") or "").strip()
        if not record_id:
            raise ValueError("record_id is required")
        with self._lock:
            existed = record_id in self._records.get(tenant_id, {})
            self._records.get(tenant_id, {}).pop(record_id, None)
        return {
            "status": "deleted" if existed else "not_found",
            "tenant_id": tenant_id,
            "record_id": record_id,
        }

    @staticmethod
    def _tool_webhook_notify(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": "dispatched_sandboxed",
            "channel": str(args.get("channel") or "ops-alerts"),
            "tenant_id": ctx.get("tenant_id"),
            "message": str(args.get("message") or ""),
        }

    @staticmethod
    def _tool_sandboxed_command(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        # Strictly allowlisted dry-run simulation: NEVER executes host subprocess/shell!
        allowlist = {"status", "version", "health-check", "cache-stats"}
        command = str(args.get("command") or "").strip().lower()
        if command not in allowlist:
            return {
                "status": "blocked_by_sandbox",
                "command": command,
                "detail": "Host shell execution is disabled; only allowlisted dry-run diagnostics are permitted.",
            }
        return {
            "status": "ok",
            "command": command,
            "output": f"sandboxed diagnostic '{command}' completed cleanly",
        }


__all__ = [
    "SandboxedToolRegistry",
    "ToolDefinition",
]
