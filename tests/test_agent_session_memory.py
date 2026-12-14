from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.agent_gateway import create_agent_gateway
from app.agent_gateway.context_builder import ContextBuilder, tool_safe_messages
from app.agent_gateway.policy import ApprovalConflictError, ApprovalStore, PendingApproval
from app.agent_gateway.session_store import OptimisticLockConflictError, RouteWeightStore, SessionStore
from app.db.runtime_storage import AgentStorageBackend, utcnow
from app.config.settings import settings
from app.db import schema
from app.db.postgres import close_pool
from app.gateway import AIGateway
from app.history.repository import PostgresHistoryRepository
from app.routing.capability_registry import ModelCapability
from app.routing.modality_router import ModalityRouter
from app.routing.model_router import ModelRouter
from app.schemas.gateway_response import GatewayResponse
from app.schemas.llm_response import LLMResponse


@pytest.fixture(params=["sqlite", "postgres"])
def storage(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        return AgentStorageBackend(tmp_path / "agent.db", postgres=False)
    url = os.environ.get("AGENT_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set AGENT_TEST_POSTGRES_URL to an isolated PostgreSQL database")
    close_pool()
    monkeypatch.setattr(settings, "database_url", url)
    monkeypatch.setattr(schema, "_schema_verified", False)
    schema.apply_schema(url)
    assert schema.apply_schema(url)["already_applied"] is True
    yield_storage = AgentStorageBackend(tmp_path / "unused.db", postgres=True)
    request.addfinalizer(close_pool)
    return yield_storage


def test_occ_sequence_and_tenant_isolation(storage):
    store_a = SessionStore(storage)
    store_b = SessionStore(storage)
    session = store_a.create("tenant-a", "user-a")
    scope = (session["session_id"], "tenant-a", "user-a")
    gate = threading.Barrier(2)

    def append(store, content):
        gate.wait(3)
        store.append_messages(*scope, [{"role": "user", "content": content}])

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(append, store_a, "first")
        second = pool.submit(append, store_b, "second")
        first.result(timeout=5)
        second.result(timeout=5)
    assert store_a.get(*scope)["version"] == 3
    records = store_b.messages(*scope)
    assert [message["seq_no"] for message in records] == [1, 2]
    assert {message["content"] for message in records} == {"first", "second"}
    with pytest.raises(OptimisticLockConflictError):
        store_a.append_messages(*scope, [{"role": "assistant", "content": "stale"}], expected_version=1)
    for tenant, user in (("tenant-b", "user-a"), ("tenant-a", "user-b")):
        with pytest.raises(KeyError):
            store_b.messages(scope[0], tenant, user)
    assert store_b.list("tenant-b", "user-a", "console-assistant", limit=30, offset=0)["total"] == 0
    assert store_b.reset(*scope) == 4
    assert store_a.messages(*scope) == []
    assert store_a.get(*scope)["message_count"] == 0
    store_b.reset(*scope, delete=True)
    with pytest.raises(KeyError):
        store_a.get(*scope)


def test_window_fetches_whole_exchange_and_rejects_orphaned_calls(storage, monkeypatch):
    monkeypatch.setattr(settings, "agent_short_term_window_size", 2)
    store = SessionStore(storage)
    record = store.create("tenant", "user")
    scope = ContextBuilder.scope(record)
    call = {"id": "call_1", "type": "function", "function": {"name": "query_recent_logs", "arguments": "{}"}}
    store.append_messages(*scope, [
        {"role": "user", "content": "test"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "content": "log result", "tool_call_id": "call_1"},
        {"role": "assistant", "content": "final"},
    ])
    builder = ContextBuilder(store)
    assert [message["role"] for message in builder.build(record, system_prompt="system")] == [
        "system", "assistant", "tool", "assistant",
    ]
    assert tool_safe_messages([{"role": "assistant", "content": "", "tool_calls": [call]}]) == []


def test_summary_clamps_drift_and_occ_retry_identifies_agent(storage, monkeypatch):
    audit = Mock()
    store = SessionStore(storage, audit_trail=audit)
    session = store.create("tenant", "user", agent_id="ops-assistant")
    scope = ContextBuilder.scope(session)
    original = store._get
    stale = True

    def read_stale_once(*args, **kwargs):
        nonlocal stale
        row = original(*args, **kwargs)
        if stale:
            stale = False
            return {**dict(row), "version": row["version"] - 1}
        return row

    monkeypatch.setattr(store, "_get", read_stale_once)
    store.append_messages(*scope, [{"role": "user", "content": "a long message " * 10, "trace_id": "qa"}])
    audit.emit.assert_called_once_with(
        event="session_occ_retry", trace_id="qa", agent_id="ops-assistant",
        tenant_id="tenant", session_id=scope[0], attributes={"attempt": 1},
    )
    with storage.connect(write=True) as conn:
        conn.execute("UPDATE agent_sessions SET active_tokens = 0 WHERE session_id = ?", (scope[0],))
    assert store.apply_summary(*scope, "short", 1, expected_watermark=0)
    assert store.get(*scope)["active_tokens"] == 0


def _pending_run(storage):
    session = SessionStore(storage).create("test-tenant", "test-user")
    run_id = "run_" + uuid4().hex[:16]
    SessionStore(storage).start_run(session, run_id, "trace_qa")
    candidate = ApprovalStore(storage).create(PendingApproval(
        approval_id="appr_" + uuid4().hex[:16], run_id=run_id, conversation_run_id=run_id,
        trace_id="trace_qa", session_id=session["session_id"], tenant_id="test-tenant",
        agent_id="console-assistant", user_id="test-user", model="auto", tool_name="flush_semantic_cache",
        tool_arguments={"reason": "Storage QA"}, category="write", reason="Approval required",
        matched_rule="test", prompt_injection_detected=False, tool_call_id="call_qa",
        messages_snapshot=[], loaded_skills=[], step_index=1, max_steps=5,
    ))
    return session, candidate


def test_rejection_commits_both_statuses_before_orchestrator_resumes(storage):
    session, candidate = _pending_run(storage)
    approvals = ApprovalStore(storage)
    approvals.claim(candidate, execute=False, approver="test-user", reason="Rejected")
    assert approvals.get(candidate.run_id, tenant_id="test-tenant").status == "REJECTED"
    with storage.connect() as conn:
        row = conn.execute("SELECT status FROM agent_runs WHERE run_id = ?", (candidate.run_id,)).fetchone()
    assert row["status"] == "REJECTED"
    with pytest.raises(ApprovalConflictError):
        approvals.claim(candidate, execute=True, approver="test-user", reason="Retry")
    SessionStore(storage).start_run(session, "run_" + uuid4().hex[:16], "next")


def test_approval_claim_survives_reopening_storage_and_is_atomic(storage):
    _, candidate = _pending_run(storage)
    run_id = candidate.run_id
    gate = threading.Barrier(2)

    def take(_):
        adapter = ApprovalStore(AgentStorageBackend(storage.path, postgres=storage.postgres))
        record = adapter.get(run_id, tenant_id="test-tenant", user_id="test-user")
        gate.wait(3)
        try:
            adapter.claim(record, execute=True, approver="test-user", reason="Confirmed")
        except ApprovalConflictError:
            return "conflict"
        return "claimed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(take, range(2))) == ["claimed", "conflict"]
    assert ApprovalStore(storage).get(candidate.approval_id, tenant_id="other") is None
    assert ApprovalStore(storage).get(run_id, tenant_id="test-tenant").status == "EXECUTING"


def test_persisted_weight_changes_real_route_order(storage):
    def capability(name):
        return ModelCapability("deepseek", name, *([0.7] * 9))

    models = [capability("route-a"), capability("route-b")]
    router = ModelRouter(
        embedding_service=SimpleNamespace(encode=lambda _: [1.0, 0.0, 0.0]),
        registry=SimpleNamespace(configured=lambda: models),
    )
    router.modality_router = ModalityRouter(
        classifier_client=Mock(classify=Mock(return_value={"modality": "text", "confidence": 1.0})),
    )
    messages = [{"role": "user", "content": "Explain a chart in one sentence."}]
    baseline = router.route(messages)
    assert router.route(messages, route_weights={("deepseek", baseline.model): 1.0}).candidates == baseline.candidates
    key = uuid4().hex
    weight_store = RouteWeightStore(storage)
    assert weight_store.update(
        key, baseline.provider, baseline.model, weight=0, reason="Approved change",
        approver="test-user", trace_id="trace_qa",
    ) == 1.0
    routed = router.route(messages, route_weights=RouteWeightStore(storage).list(key))
    assert routed.model != baseline.model
    assert routed.candidates[-1].model == baseline.model
    assert routed.candidates[-1].final_score == 0
    assert router.route(messages, route_weights=weight_store.list(key + "-other")).model == baseline.model


@pytest.mark.parametrize("storage", ["postgres"], indirect=True)
def test_postgres_named_webhook_history_has_no_workspace_fallback(storage):
    repo = PostgresHistoryRepository()
    request_id = "req_" + uuid4().hex
    saved = repo.save({"workspace_id": "default", "request_id": request_id})
    try:
        assert saved["workspace_id"] is None
        assert saved["created_at"].endswith("+00:00")
        assert repo.get(request_id)["workspace_id"] is None
    finally:
        with storage.connect(write=True) as conn:
            conn.execute("DELETE FROM gateway_history WHERE request_id = ?", (request_id,))


@pytest.mark.parametrize("storage", ["postgres"], indirect=True)
def test_postgres_metrics_aggregate_only_the_requested_scope(storage):
    now = utcnow()
    key = uuid4().hex
    with storage.connect(write=True) as conn:
        user = conn.execute(
            "INSERT INTO users(email, created_at, updated_at) VALUES(?, ?, ?) RETURNING id",
            (f"{key}@example.com", now, now),
        ).fetchone()["id"]
        workspace = conn.execute(
            """INSERT INTO workspaces(owner_user_id, name, created_at, updated_at)
               VALUES(?, 'Agent metrics QA', ?, ?) RETURNING id""",
            (user, now, now),
        ).fetchone()["id"]
    repo = PostgresHistoryRepository()
    try:
        for index, owner in enumerate((str(user), str(user), "other-user")):
            saved = repo.save({
                "request_id": f"{key}_{index}", "user_id": owner, "workspace_id": str(workspace),
                "latency_ms": 100 + 100 * index, "created_at": now,
            })
            assert saved["workspace_id"] == workspace
        metrics = repo.agent_metrics(workspace_id=workspace, user_id=str(user), since=now)
        assert metrics["total_requests"] == 2
        assert metrics["p50_latency_ms"] == 150
        assert metrics["p95_latency_ms"] == 195
        assert len(repo.agent_recent(workspace_id=workspace, user_id=str(user))) == 2
    finally:
        with storage.connect(write=True) as conn:
            conn.execute("DELETE FROM gateway_history WHERE workspace_id = ?", (workspace,))
            conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace,))
            conn.execute("DELETE FROM users WHERE id = ?", (user,))


def test_async_summary_archives_only_prefix_and_charges_tokens(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "agent_short_term_window_size", 2)
    monkeypatch.setattr(settings, "agent_summary_token_threshold", 15)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def chat(messages, **options):
        calls.append((messages, options))
        started.set()
        assert release.wait(4)
        return GatewayResponse(LLMResponse("retained request IDs", "summary-model", prompt_tokens=17))

    agent = create_agent_gateway(
        gateway_provider=lambda: SimpleNamespace(chat=chat), state_dir=tmp_path / "state",
        memory_dir=tmp_path / "memory", prefer_redis_lock=False, postgres=False,
    )
    store = agent.session_store
    record = store.create("test", "user")
    scope = ContextBuilder.scope(record)
    store.append_messages(*scope, [
        {"role": "user", "content": "meaningful data " * 30},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "new generation"},
        {"role": "assistant", "content": "keep this reply"},
    ])
    assert agent.summarizer.schedule(store.get(*scope), "trace_test")
    try:
        assert started.wait(4)
        assert not agent.summarizer.schedule(store.get(*scope), "trace_other")
    finally:
        release.set()
        agent.summarizer._pool.shutdown(wait=True)
    assert len(calls) == 1 and calls[0][1]["bypass_cache"]
    assert [record["is_archived"] for record in store.messages(*scope)] == [True, True, False, False]
    summary = store.get(*scope)
    assert summary["summary_upto_seq"] == 2 and "retained request IDs" in summary["summary"]
    assert agent.finops_guard.get_usage_snapshot(
        tenant_id="test", agent_id="console-assistant", session_id=scope[0],
    )["daily_used"] == 17


@pytest.mark.parametrize("options", [
    {"bypass_cache": True},
    {"session_id": "existing_session"},
    {"tools": [{"type": "function", "function": {"name": "example"}}]},
])
def test_agent_chat_has_zero_cache_reads_and_writes(monkeypatch, options):
    monkeypatch.setattr(settings, "agent_gateway_enabled", False)
    monkeypatch.setattr(settings, "byok_enabled", False)
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "database_url", None)
    cache = Mock()
    cache.embedding_service.encode.return_value = [1.0, 0.0, 0.0]
    gateway = AIGateway(cache=cache)
    gateway._lookup_cache = Mock()
    gateway._save_history = Mock()
    gateway._resolve_routing = Mock(return_value=SimpleNamespace(
        candidates=[SimpleNamespace(provider="deepseek", model="deepseek-chat")],
        to_dict=lambda: {"mode": "auto"}, provider="deepseek", model="deepseek-chat",
    ))
    provider = Mock()
    provider.chat.return_value = LLMResponse("result", "deepseek-chat", provider="deepseek")
    gateway._get_provider = Mock(return_value=provider)
    result = gateway.chat([{"role": "user", "content": "hello"}], **options)
    assert result.answer == "result"
    assert gateway._save_history.call_args.args[0]["cache_type"] == "bypassed"
    gateway._lookup_cache.assert_not_called()
    cache.set.assert_not_called()
    if options.get("tools"):
        assert provider.chat.call_args.kwargs["tools"] == options["tools"]


def test_runtime_recovery_claim_and_uncertain_write(storage):
    from app.agent_gateway.run_control import RunControl
    from app.agent_gateway.orchestrator import RunState

    control = RunControl(storage)
    store = SessionStore(storage)
    tenant = uuid4().hex
    session = store.create(tenant, "owner")
    run_id = uuid4().hex
    store.start_run(session, run_id, "trace")
    state = RunState(session, run_id, "trace", "auto", "test", 3, 64, 0.2)
    control.checkpoint(state, 1)
    with storage.connect(write=True) as conn:
        conn.execute("UPDATE agent_run_control SET changed_at=? WHERE run_id=?", ("2001-01-01", run_id))
    job = control.next_run()
    assert job["run_id"] == run_id
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: control.claim(job), range(2)))
    assert len([claim for claim in claims if claim]) == 1
    assert control.command(tenant, "owner", run_id, "pause")["status"] == "PAUSING"
    assert control.checkpoint(state, 2) == "PAUSED"
    assert control.runs(tenant, "owner", run_id=run_id)["status"] == "PAUSED"
    control.command(tenant, "owner", run_id, "resume")
    assert control.claim(job)[0] == 2
    with storage.connect(write=True) as conn:
        conn.execute("UPDATE agent_runs SET status='EXECUTING',updated_at=? WHERE run_id=?", ("2001-01-01", run_id))
    control.reconcile()
    item = control.runs(tenant, "owner", run_id=run_id)
    assert item["status"] == "FAILED" and not item["retryable"] and "Verify" in item["error"]
    assert control.claim(job) is None
