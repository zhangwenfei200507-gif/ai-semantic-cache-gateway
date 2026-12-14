from __future__ import annotations

import hashlib
import hmac
import json
from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.agent_gateway.finops import TokenQuotaExceededError
from app.agent_gateway.policy import ApprovalConflictError, ApprovalExpiredError
from app.agent_gateway.redaction import redact_text
from app.agent_gateway.session_lock import SessionLockTimeoutError
from app.agent_gateway.session_store import OptimisticLockConflictError, SessionBusyError
from app.agent_gateway.streaming import stream_events
from app.auth.dependencies import get_current_user
from app.auth.security import decode_access_token
from app.auth.service import get_user
from app.cache.cache_policy import CachePolicy
from app.config.settings import settings
from app.security.guards import public_error
from app.security.rate_limit import enforce_rate_limit, workspace_concurrency


DISALLOWED_CONSUMER_IM_SOURCES = {
    "whatsapp",
    "telegram",
    "imessage",
    "wechat-personal",
    "signal-personal",
}


def require_agent_gateway_enabled() -> None:
    if not settings.agent_gateway_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent Gateway is disabled (set AGENT_GATEWAY_ENABLED=true to enable).",
        )


router = APIRouter(
    prefix="/v1/agent",
    tags=["agent-gateway"],
    dependencies=[Depends(require_agent_gateway_enabled)],
)

_optional_bearer = HTTPBearer(auto_error=False)


class AgentRunRequest(BaseModel):
    agent_id: str = Field(default="default-agent", min_length=1, max_length=96)
    session_id: str = Field(min_length=1, max_length=128)
    model: str = Field(default="auto", min_length=1, max_length=160)
    messages: list[dict[str, Any]] | None = None
    input: str | None = None
    remember: bool = False
    max_steps: int | None = Field(default=None, ge=1, le=12)
    temperature: float | None = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=1024, ge=1, le=16384)
    page_context: dict[str, Any] | None = None


class AgentChatRequest(AgentRunRequest):
    agent_id: str = Field(default="console-assistant", pattern=r"^[A-Za-z0-9_.-]{1,96}$")
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=160)
    message: str | None = Field(default=None, min_length=1, max_length=64000)
    remember: bool = True
    stream: bool = True


class SessionCreateRequest(BaseModel):
    agent_id: str = Field(default="console-assistant", pattern=r"^[A-Za-z0-9_.-]{1,96}$")
    title: str = Field(default="New conversation", min_length=1, max_length=120)
    model: str = Field(default="auto", min_length=1, max_length=160)


class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(default="approve", pattern="^(approve|reject)$")
    reason: str | None = Field(default=None, max_length=500)


class AgentApproveRequest(ApprovalDecisionRequest):
    approval_id: str = Field(min_length=1, max_length=128)


class AgentMemoryWriteRequest(BaseModel):
    agent_id: str = Field(default="default-agent", min_length=1, max_length=96)
    session_id: str = Field(default="manual", min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=8000)
    tags: list[str] = Field(default_factory=list)


def _normalize_messages(payload: AgentRunRequest) -> list[dict[str, Any]]:
    if isinstance(payload, AgentChatRequest) and payload.message is not None:
        return [{"role": "user", "content": payload.message}]
    if payload.messages:
        return payload.messages
    if payload.input and payload.input.strip():
        return [{"role": "user", "content": payload.input.strip()}]
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Either non-empty 'messages' or 'input' must be provided",
    )


def _verify_webhook_auth(
    request: Request,
    raw_body: bytes,
    webhook_secret_header: str | None,
    hub_signature: str | None,
    credentials: HTTPAuthorizationCredentials | None,
) -> tuple[str, str | None]:
    """Authenticate enterprise webhooks via HMAC-SHA256 / shared secret OR Bearer token."""
    configured_secret = str(settings.agent_webhook_secret or "").strip()
    if configured_secret:
        if hub_signature and hub_signature.startswith("sha256="):
            expected = "sha256=" + hmac.new(
                configured_secret.encode("utf-8"),
                raw_body,
                hashlib.sha256,
            ).hexdigest()
            if hmac.compare_digest(hub_signature.strip(), expected):
                return "webhook-signature", None
        if webhook_secret_header and hmac.compare_digest(
            webhook_secret_header.strip(), configured_secret
        ):
            return "webhook-secret", None

    token = None
    if credentials and credentials.scheme.lower() == "bearer":
        token = credentials.credentials
    else:
        token = request.cookies.get("ascg_access_token")

    if token:
        try:
            decoded = decode_access_token(token)
            user = get_user(int(decoded["sub"]))
            if user and user.get("is_active"):
                return str(user["workspace"]["id"]), str(user["id"])
        except Exception:
            pass

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Webhook authentication required (valid HMAC signature, webhook secret, or Bearer token)",
    )


def _rate(request: Request, tenant_id: str) -> None:
    enforce_rate_limit(
        request, "workspace-agent-run", settings.workspace_request_rate_limit_per_minute,
        identity=f"workspace:{tenant_id}",
    )


def _translate_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, TokenQuotaExceededError):
        return HTTPException(429, exc.to_payload(), headers={"X-Trace-ID": exc.trace_id})
    if isinstance(exc, SessionLockTimeoutError):
        return HTTPException(423, "The agent session is busy")
    if isinstance(exc, OptimisticLockConflictError):
        return HTTPException(409, {"code": "SESSION_VERSION_CONFLICT", "detail": "The session changed"})
    if isinstance(exc, ApprovalExpiredError):
        return HTTPException(410, {"code": "APPROVAL_EXPIRED", "detail": str(exc)})
    if isinstance(exc, (ApprovalConflictError, SessionBusyError)):
        return HTTPException(409, redact_text(str(exc)))
    if isinstance(exc, KeyError):
        return HTTPException(404, "Agent session or approval not found")
    if isinstance(exc, ValueError):
        return HTTPException(400, redact_text(public_error(exc, "Invalid agent request")))
    return HTTPException(502, "Agent gateway operation failed")


@contextmanager
def _workspace_lease(tenant_id: str):
    lease = workspace_concurrency.acquire(tenant_id)
    try:
        yield
    finally:
        lease.release()


def _call(tenant_id: str, operation):
    try:
        with _workspace_lease(tenant_id):
            return operation()
    except Exception as exc:
        raise _translate_error(exc) from exc


def _sse_event(event_name: str, data: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _stream(tenant_id: str, operation, trace_id: str, *, legacy: bool = False) -> StreamingResponse:
    def produce(emit):
        with _workspace_lease(tenant_id):
            operation(emit)

    def frames():
        trace = trace_id
        try:
            for name, data in stream_events(produce):
                if name == "ping":
                    yield ": ping\n\n"
                    continue
                trace = data.get("trace_id", trace)
                if legacy and name == "approval_required":
                    data = {**data, "status": "APPROVAL_REQUIRED"}
                yield _sse_event(name, data)
        except Exception as exc:
            error = _translate_error(exc)
            detail = error.detail if isinstance(error.detail, dict) else {"detail": error.detail}
            yield _sse_event("error", {"status_code": error.status_code, "trace_id": trace, **detail})

    return StreamingResponse(
        frames(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Trace-ID": trace_id},
    )


def _chat(request, payload, user, x_trace_id, *, stream=False, legacy=False, source="api", background=False):
    from app.agent_gateway import get_agent_gateway
    from app.agent_gateway.observability import new_trace_id

    tenant_id = str(user["workspace"]["id"])
    _rate(request, tenant_id)
    trace_id = new_trace_id(x_trace_id)
    messages = _normalize_messages(payload)
    if stream and not legacy and payload.session_id:
        def check_session():
            session = get_agent_gateway().session_store.get(payload.session_id, tenant_id, str(user["id"]))
            if session["agent_id"] != payload.agent_id:
                raise KeyError(payload.session_id)

        _call(tenant_id, check_session)

    def execute(emit=None):
        return get_agent_gateway().run(
            tenant_id=tenant_id, agent_id=payload.agent_id, session_id=payload.session_id,
            messages=messages, user_id=str(user["id"]), model=payload.model, trace_id=trace_id,
            remember=payload.remember, max_steps=payload.max_steps, temperature=payload.temperature,
            max_tokens=payload.max_tokens if "max_tokens" in payload.model_fields_set else None,
            source=source, page_context=payload.page_context,
            create_missing=legacy, emit=emit, background=background,
        )

    if stream:
        return _stream(tenant_id, execute, trace_id, legacy=legacy)
    return _call(tenant_id, execute)


@router.post("/run")
def agent_run(
    payload: AgentRunRequest,
    http_request: Request,
    x_trace_id: str | None = Header(default=None, alias="X-Trace-ID"),
    user: dict = Depends(get_current_user),
):
    return _chat(http_request, payload, user, x_trace_id, legacy=True)


@router.post("/chat")
def agent_chat(
    payload: AgentChatRequest,
    http_request: Request,
    x_trace_id: str | None = Header(default=None, alias="X-Trace-ID"),
    user: dict = Depends(get_current_user),
):
    return _chat(http_request, payload, user, x_trace_id, stream=payload.stream, source="console-drawer")


@router.post("/chat/stream")
def agent_chat_stream(
    payload: AgentRunRequest,
    http_request: Request,
    x_trace_id: str | None = Header(default=None, alias="X-Trace-ID"),
    user: dict = Depends(get_current_user),
):
    return _chat(http_request, payload, user, x_trace_id, stream=True, legacy=True, source="console-drawer")


class AssistantSettings(BaseModel):
    model_config = {"extra": "forbid"}
    instructions: str = Field(default="", max_length=3000)
    max_steps: int = Field(ge=1, le=12)
    remember: bool = False
    disabled_tools: list[str] = Field(default_factory=list, max_length=100)
    approve_reads: bool = False
    max_output_tokens: int | None = Field(default=None, ge=1, le=16384)


class ProfileRequest(AssistantSettings):
    agent_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")


def _console(request, user, operation):
    from app.agent_gateway import get_agent_gateway

    tenant, owner = str(user["workspace"]["id"]), str(user["id"])
    _rate(request, tenant)
    return _call(tenant, lambda: operation(get_agent_gateway(), tenant, owner))


def _tool_catalog(runtime, tenant):
    cache_enabled = CachePolicy.default().for_workspace(tenant).enabled
    tools = []
    for schema in runtime.tool_registry.native_schemas():
        tool = schema["function"]
        category = runtime.tool_registry.get(tool["name"]).category
        available = tool["name"] != "flush_semantic_cache" or cache_enabled
        tools.append({**tool, "category": category, "available": available})
    return tools


def _default_profile():
    return AssistantSettings(max_steps=settings.agent_max_loop_steps, remember=True).model_dump()


def _save_profile(runtime, tenant, owner, agent_id, config):
    names = {s["function"]["name"] for s in runtime.tool_registry.native_schemas()}
    if set(config["disabled_tools"]) - names:
        raise ValueError("Unknown tool")
    runtime.control.configure(tenant, owner, agent_id, config)
    return {"agent_id": agent_id}


@router.get("/assistant")
def assistant_settings(request: Request, user: dict = Depends(get_current_user)):
    def read(runtime, tenant, owner):
        quota = runtime.finops_guard.get_quota(tenant)
        return {
            "profile": {**_default_profile(), **runtime.control.profile(tenant, owner, "console-assistant")},
            "tools": _tool_catalog(runtime, tenant),
            "limits": {"daily": quota.daily_tokens, "session": quota.session_tokens,
                       "output": min(16384, settings.agent_context_hard_token_limit // 2)},
        }
    return _console(request, user, read)


@router.put("/assistant")
def save_assistant_settings(payload: AssistantSettings, request: Request, user: dict = Depends(get_current_user)):
    if payload.max_output_tokens and payload.max_output_tokens > settings.agent_context_hard_token_limit // 2:
        raise HTTPException(422, "Output limit exceeds the gateway context budget")
    return _console(request, user, lambda g, t, u: _save_profile(
        g, t, u, "console-assistant", payload.model_dump(),
    ))


@router.get("/agents")
def agents(request: Request, user: dict = Depends(get_current_user)):
    def read(runtime, tenant, owner):
        profiles = runtime.control.profiles(tenant, owner)
        profiles.setdefault("console-assistant", _default_profile())
        return {"profiles": profiles, "tools": _tool_catalog(runtime, tenant),
                "policy_version": runtime.policy_engine.policy_version}

    return _console(request, user, read)


@router.put("/agents")
def configure_agent(payload: ProfileRequest, request: Request, user: dict = Depends(get_current_user)):
    def update(runtime, tenant, owner):
        return _save_profile(runtime, tenant, owner, payload.agent_id, payload.model_dump(exclude={"agent_id"}))

    return _console(request, user, update)


@router.post("/runs", status_code=202)
def enqueue_run(payload: AgentChatRequest, request: Request, user: dict = Depends(get_current_user)):
    return _chat(request, payload, user, None, source="background", background=True)


@router.get("/runs")
def runs(request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
         user: dict = Depends(get_current_user)):
    return _console(request, user, lambda g, t, u: g.control.runs(t, u, limit=limit, offset=offset))


@router.get("/runs/{run_id}")
def run_details(run_id: str, request: Request, user: dict = Depends(get_current_user)):
    return _console(request, user, lambda g, t, u: g.control.runs(t, u, run_id=run_id))


@router.get("/approvals")
def approvals(request: Request, user: dict = Depends(get_current_user)):
    return _console(request, user, lambda g, t, u: {"items": g.control.approvals(t, u)})


@router.get("/approvals/count")
def approval_count(request: Request, user: dict = Depends(get_current_user)):
    return _console(request, user, lambda g, t, u: {"count": g.control.approval_count(t, u)})


@router.get("/sessions")
def list_sessions(
    http_request: Request, agent_id: str = "console-assistant",
    limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
    user: dict = Depends(get_current_user),
):
    from app.agent_gateway import get_agent_gateway

    tenant_id, user_id = str(user["workspace"]["id"]), str(user["id"])
    _rate(http_request, tenant_id)
    def read():
        gateway = get_agent_gateway()
        return {
            **gateway.session_store.list(tenant_id, user_id, agent_id, limit=limit, offset=offset),
            "disabled_tools": sorted(gateway.disabled_tools(tenant_id, user_id, agent_id)),
        }

    return _call(tenant_id, read)


@router.post("/sessions", status_code=201)
def create_session(payload: SessionCreateRequest, http_request: Request, user: dict = Depends(get_current_user)):
    from app.agent_gateway import get_agent_gateway

    tenant_id, user_id = str(user["workspace"]["id"]), str(user["id"])
    _rate(http_request, tenant_id)
    return _call(tenant_id, lambda: get_agent_gateway().session_store.create(
        tenant_id, user_id, agent_id=payload.agent_id, title=payload.title, model=payload.model,
    ))


@router.get("/sessions/{session_id}/messages")
def session_messages(
    session_id: str, http_request: Request, include_archived: bool = True,
    limit: int = Query(100, ge=1, le=200), before_seq: int | None = Query(None, ge=1),
    user: dict = Depends(get_current_user),
):
    from app.agent_gateway import get_agent_gateway

    tenant_id, user_id = str(user["workspace"]["id"]), str(user["id"])
    _rate(http_request, tenant_id)

    def read():
        gateway = get_agent_gateway()
        scope = (session_id, tenant_id, user_id)
        session = gateway.session_store.get(*scope)
        messages = gateway.session_store.messages(
            *scope, include_archived=include_archived, limit=limit, before_seq=before_seq,
        )
        pending = gateway.approval_store.pending_for_session(*scope)
        return {"session": session, "messages": messages, "pending_approvals": pending}

    return _call(tenant_id, read)


def _reset_session(session_id, http_request, user, *, delete=False):
    from app.agent_gateway import get_agent_gateway

    tenant_id, user_id = str(user["workspace"]["id"]), str(user["id"])
    _rate(http_request, tenant_id)
    version = _call(tenant_id, lambda: get_agent_gateway().session_store.reset(
        session_id, tenant_id, user_id, delete=delete,
    ))
    if delete:
        return {"session_id": session_id, "deleted": True}
    return {"session_id": session_id, "status": "cleared", "version": version}


@router.post("/sessions/{session_id}/clear")
def clear_session(session_id: str, http_request: Request, user: dict = Depends(get_current_user)):
    return _reset_session(session_id, http_request, user)


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str, http_request: Request, user: dict = Depends(get_current_user)):
    return _reset_session(session_id, http_request, user, delete=True)


@router.post("/webhooks/{source}")
async def agent_webhook(
    source: str,
    http_request: Request,
    x_trace_id: str | None = Header(default=None, alias="X-Trace-ID"),
    x_webhook_secret: str | None = Header(default=None, alias="X-Agent-Webhook-Secret"),
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
):
    from app.agent_gateway import get_agent_gateway

    normalized_source = str(source or "").strip().lower()
    if not normalized_source or normalized_source in DISALLOWED_CONSUMER_IM_SOURCES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Webhook source '{normalized_source}' is not permitted; "
                "personal consumer IM integrations are explicitly out of scope."
            ),
        )

    raw_body = await http_request.body()
    auth_tenant, user_id = _verify_webhook_auth(
        http_request,
        raw_body,
        x_webhook_secret,
        x_hub_signature_256,
        credentials,
    )
    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook body must be valid JSON",
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook body must be a JSON object",
        )

    tenant_id = (
        str(body.get("tenant_id") or "default").strip()
        if auth_tenant in {"webhook-signature", "webhook-secret"}
        else auth_tenant
    )
    agent_id = str(body.get("agent_id") or f"webhook-{normalized_source}").strip()
    session_id = str(
        body.get("session_id")
        or body.get("delivery_id")
        or body.get("event_id")
        or f"{normalized_source}-default"
    ).strip()
    event_text = str(
        body.get("input")
        or body.get("message")
        or json.dumps(body.get("payload", body), ensure_ascii=False)
    ).strip()

    enforce_rate_limit(
        http_request,
        "workspace-agent-webhook",
        settings.workspace_request_rate_limit_per_minute,
        identity=f"webhook:{tenant_id}:{normalized_source}",
    )

    def execute():
        return get_agent_gateway().run(
            tenant_id=tenant_id,
            agent_id=agent_id,
            session_id=session_id,
            messages=[
                {
                    "role": "user",
                    "content": f"[webhook:{normalized_source}] {event_text}",
                }
            ],
            user_id=user_id,
            model=str(body.get("model") or "auto"),
            trace_id=x_trace_id,
            remember=bool(body.get("remember", False)),
            max_steps=body.get("max_steps"),
            source=f"webhook:{normalized_source}",
        )
    return await run_in_threadpool(_call, tenant_id, execute)


def _decide_approval(approval_id, payload, request, user, *, legacy=False):
    from app.agent_gateway import get_agent_gateway
    from app.agent_gateway.observability import new_trace_id

    tenant_id, user_id = str(user["workspace"]["id"]), str(user["id"])
    _rate(request, tenant_id)

    def execute(emit=None):
        return get_agent_gateway().decide_approval(
            approval_id=approval_id, tenant_id=tenant_id, decision=payload.decision,
            approver_id=user_id, user_id=user_id, reason=payload.reason, emit=emit,
        )

    if not legacy and "text/event-stream" in request.headers.get("accept", ""):
        def read_approval():
            pending = get_agent_gateway().approval_store.get(
                approval_id, tenant_id=tenant_id, user_id=user_id, include_webhooks=True,
            )
            if pending is None:
                raise KeyError(approval_id)
            return pending

        pending = _call(tenant_id, read_approval)
        return _stream(tenant_id, execute, new_trace_id(pending.trace_id))
    return _call(tenant_id, execute)


@router.post("/approve")
def agent_approve(payload: AgentApproveRequest, http_request: Request, user: dict = Depends(get_current_user)):
    return _decide_approval(payload.approval_id, payload, http_request, user, legacy=True)


@router.post("/runs/{run_id}/approve")
def approve_run(run_id: str, payload: ApprovalDecisionRequest, http_request: Request, user: dict = Depends(get_current_user)):
    return _decide_approval(run_id, payload, http_request, user)


@router.post("/runs/{run_id}/{action}")
def control_run(run_id: str, action: Literal["pause", "resume", "cancel", "retry"],
                request: Request, user: dict = Depends(get_current_user)):
    return _console(request, user, lambda g, t, u: g.control.command(t, u, run_id, action))


@router.get("/approvals/{approval_id}")
def get_approval(
    approval_id: str,
    user: dict = Depends(get_current_user),
):
    from app.agent_gateway import get_agent_gateway

    tenant_id = str(user["workspace"]["id"])
    record = get_agent_gateway().approval_store.get(
        approval_id, tenant_id=tenant_id, user_id=str(user["id"]), include_webhooks=True,
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Approval record not found",
        )
    return record.public_dict()


@router.get("/traces/{trace_id}")
def get_trace(
    trace_id: str,
    user: dict = Depends(get_current_user),
):
    from app.agent_gateway import get_agent_gateway

    tenant_id = str(user["workspace"]["id"])
    events = get_agent_gateway().audit_trail.get_trace(trace_id, tenant_id=tenant_id)
    return {"trace_id": trace_id, "tenant_id": tenant_id, "events": events}


@router.get("/memory")
def list_memory(
    agent_id: str = "console-assistant",
    limit: int = 50,
    user: dict = Depends(get_current_user),
):
    from app.agent_gateway import get_agent_gateway

    tenant_id = str(user["workspace"]["id"])
    records = get_agent_gateway().memory_middleware.memory_store.list_records(
        tenant_id=tenant_id,
        agent_id=agent_id,
    )
    items = [
        {
            "memory_id": r.memory_id,
            "tenant_id": r.tenant_id,
            "agent_id": r.agent_id,
            "session_id": r.session_id,
            "content": r.content,
            "tags": r.tags,
            "trace_id": r.trace_id,
            "created_at": r.created_at,
        }
        for r in reversed(records)
    ][: max(1, min(200, int(limit)))]
    return {"tenant_id": tenant_id, "agent_id": agent_id, "count": len(items), "items": items}


@router.post("/memory")
def write_memory(
    payload: AgentMemoryWriteRequest,
    user: dict = Depends(get_current_user),
):
    from app.agent_gateway import get_agent_gateway

    tenant_id = str(user["workspace"]["id"])
    record = get_agent_gateway().memory_middleware.memory_store.append(
        tenant_id=tenant_id,
        agent_id=payload.agent_id,
        session_id=payload.session_id,
        content=payload.content,
        tags=payload.tags,
    )
    return {
        "memory_id": record.memory_id,
        "tenant_id": record.tenant_id,
        "agent_id": record.agent_id,
        "created_at": record.created_at,
    }


@router.get("/skills")
def list_skills(user: dict = Depends(get_current_user)):
    from app.agent_gateway import get_agent_gateway

    registry = get_agent_gateway().skill_registry
    return {
        "count": len(registry.list_skills()),
        "skills": [doc.compact_dict() for doc in registry.list_skills()],
    }


@router.get("/health")
def agent_health():
    from app.agent_gateway import get_agent_gateway

    orchestrator = get_agent_gateway()
    return {
        "status": "ok",
        "enabled": bool(settings.agent_gateway_enabled),
        "lock_backend": orchestrator.lock_manager.active_backend_name(),
        "skills_loaded": len(orchestrator.skill_registry.list_skills()),
        "policy_version": orchestrator.policy_engine.policy_version,
    }


__all__ = ["router"]
