from __future__ import annotations

import logging
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

import redis

from app.agent_gateway.observability import AGENT_LOCK_WAIT_SECONDS, AuditTrail
from app.config.settings import settings

logger = logging.getLogger("agent_gateway.session_lock")


def build_session_key(tenant_id: str, agent_id: str, session_id: str) -> str:
    """Build canonical per-session isolation key: tenantId:agentId:sessionId."""
    t = str(tenant_id or "").strip()
    a = str(agent_id or "").strip()
    s = str(session_id or "").strip()
    if not t or not a or not s:
        raise ValueError("tenant_id, agent_id, and session_id must all be non-empty")
    return f"{t}:{a}:{s}"


class SessionLockTimeoutError(TimeoutError):
    """Raised when a request fails to acquire its per-session serial lock in time."""


@dataclass(slots=True)
class SessionLockLease:
    session_key: str
    token: str
    backend: str
    acquired_at: float
    wait_ms: float
    sequence_no: int
    _release_fn: object
    _released: bool = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._release_fn()


class SessionLockBackend(ABC):
    name: str = "abstract"

    @abstractmethod
    def acquire(
        self,
        session_key: str,
        *,
        ttl_seconds: int = 30,
        wait_timeout_seconds: float = 30.0,
    ) -> SessionLockLease:
        raise NotImplementedError


class _LocalKeyQueue:
    """Strict FIFO queue lock for one session key."""

    def __init__(self) -> None:
        self.cond = threading.Condition(threading.Lock())
        self.owner_token: str | None = None
        self.owner_expires_at: float = 0.0
        self.waiters: deque[str] = deque()
        self.sequence_counter: int = 0


class LocalSessionLockBackend(SessionLockBackend):
    """Thread-safe in-process FIFO serial queue lock per session key."""

    name = "local"

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._queues: dict[str, _LocalKeyQueue] = {}

    def _queue_for(self, session_key: str) -> _LocalKeyQueue:
        with self._guard:
            queue = self._queues.get(session_key)
            if queue is None:
                queue = _LocalKeyQueue()
                self._queues[session_key] = queue
            return queue

    def acquire(
        self,
        session_key: str,
        *,
        ttl_seconds: int = 30,
        wait_timeout_seconds: float = 30.0,
    ) -> SessionLockLease:
        queue = self._queue_for(session_key)
        token = uuid.uuid4().hex
        started = time.perf_counter()
        deadline = started + max(0.05, float(wait_timeout_seconds))

        with queue.cond:
            queue.waiters.append(token)
            try:
                while True:
                    now = time.monotonic()
                    if queue.owner_token is not None and now >= queue.owner_expires_at:
                        queue.owner_token = None
                    if queue.owner_token is None and queue.waiters and queue.waiters[0] == token:
                        queue.waiters.popleft()
                        queue.owner_token = token
                        queue.owner_expires_at = now + max(1.0, float(ttl_seconds))
                        queue.sequence_counter += 1
                        seq = queue.sequence_counter
                        break

                    remaining = deadline - time.perf_counter()
                    if remaining <= 0:
                        raise SessionLockTimeoutError(
                            f"Timed out waiting for session lock '{session_key}'"
                        )
                    wait_slice = min(remaining, 0.25)
                    queue.cond.wait(timeout=wait_slice)
            except BaseException:
                if token in queue.waiters:
                    queue.waiters.remove(token)
                queue.cond.notify_all()
                raise

        wait_ms = (time.perf_counter() - started) * 1000.0

        def _release() -> None:
            with queue.cond:
                if queue.owner_token == token:
                    queue.owner_token = None
                    queue.owner_expires_at = 0.0
                    queue.cond.notify_all()

        return SessionLockLease(
            session_key=session_key,
            token=token,
            backend=self.name,
            acquired_at=time.perf_counter(),
            wait_ms=round(wait_ms, 3),
            sequence_no=seq,
            _release_fn=_release,
        )


class RedisSessionLockBackend(SessionLockBackend):
    """Redis-backed distributed per-session serial queue lock (atomic SET NX + Lua release)."""

    name = "redis"

    _RELEASE_LUA = """
    if redis.call("get", KEYS[1]) == ARGV[1] then
        return redis.call("del", KEYS[1])
    else
        return 0
    end
    """
    _RENEW_LUA = """
    if redis.call("get", KEYS[1]) == ARGV[1] then
        return redis.call("expire", KEYS[1], ARGV[2])
    end
    return 0
    """

    def __init__(self, redis_client=None, *, key_prefix: str = "ascg:agent:lock:") -> None:
        self._client = redis_client
        self._key_prefix = key_prefix
        self._seq_lock = threading.Lock()
        self._seq: dict[str, int] = {}

    def _redis(self):
        if self._client is None:
            self._client = redis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_keepalive=False,
                socket_connect_timeout=1.0,
                socket_timeout=2.0,
            )
        return self._client

    def ping(self) -> bool:
        try:
            return bool(self._redis().ping())
        except Exception:
            return False

    def acquire(
        self,
        session_key: str,
        *,
        ttl_seconds: int = 30,
        wait_timeout_seconds: float = 30.0,
    ) -> SessionLockLease:
        client = self._redis()
        redis_key = f"{self._key_prefix}{session_key}"
        token = uuid.uuid4().hex
        started = time.perf_counter()
        deadline = started + max(0.05, float(wait_timeout_seconds))
        ttl = max(1, int(ttl_seconds))

        while True:
            acquired = client.set(redis_key, token, nx=True, ex=ttl)
            if acquired:
                break
            if time.perf_counter() >= deadline:
                raise SessionLockTimeoutError(
                    f"Timed out waiting for Redis session lock '{session_key}'"
                )
            time.sleep(0.02)

        wait_ms = (time.perf_counter() - started) * 1000.0
        with self._seq_lock:
            seq = self._seq.get(session_key, 0) + 1
            self._seq[session_key] = seq

        stop = threading.Event()

        def renew() -> None:
            while not stop.wait(ttl / 3):
                try:
                    if not client.eval(self._RENEW_LUA, 1, redis_key, token, ttl):
                        return
                except redis.RedisError:
                    logger.warning("Failed to renew agent session lock")
                    return

        threading.Thread(target=renew, name="agent-session-lock-renewal", daemon=True).start()

        def _release() -> None:
            stop.set()
            try:
                client.eval(self._RELEASE_LUA, 1, redis_key, token)
            except Exception:
                logger.warning("Failed to release Redis session lock '%s'", session_key)

        return SessionLockLease(
            session_key=session_key,
            token=token,
            backend=self.name,
            acquired_at=time.perf_counter(),
            wait_ms=round(wait_ms, 3),
            sequence_no=seq,
            _release_fn=_release,
        )


class SessionLockManager:
    """Facade combining Redis distributed lock with automatic local FIFO lock fallback."""

    def __init__(
        self,
        *,
        redis_backend: RedisSessionLockBackend | None = None,
        local_backend: LocalSessionLockBackend | None = None,
        prefer_redis: bool = True,
        audit_trail: AuditTrail | None = None,
    ) -> None:
        self._redis_backend = redis_backend if redis_backend is not None else (
            RedisSessionLockBackend() if prefer_redis else None
        )
        self._local_backend = local_backend or LocalSessionLockBackend()
        self._prefer_redis = prefer_redis
        self._audit_trail = audit_trail
        self._redis_available_checked = False
        self._redis_available = False

    def active_backend_name(self) -> str:
        if not self._prefer_redis or self._redis_backend is None:
            return self._local_backend.name
        if not self._redis_available_checked:
            self._redis_available = self._redis_backend.ping()
            self._redis_available_checked = True
        return self._redis_backend.name if self._redis_available else self._local_backend.name

    def _select_backend(self) -> SessionLockBackend:
        if self.active_backend_name() == "redis" and self._redis_backend is not None:
            return self._redis_backend
        return self._local_backend

    @contextmanager
    def session_lock(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        session_id: str,
        trace_id: str,
        ttl_seconds: int | None = None,
        wait_timeout_seconds: float | None = None,
    ) -> Iterator[SessionLockLease]:
        session_key = build_session_key(tenant_id, agent_id, session_id)
        ttl = int(ttl_seconds or settings.agent_session_lock_ttl_seconds)
        wait_timeout = float(
            wait_timeout_seconds
            if wait_timeout_seconds is not None
            else settings.agent_session_lock_wait_seconds
        )

        if self._audit_trail is not None:
            self._audit_trail.emit(
                trace_id=trace_id,
                event="session_lock_wait_start",
                tenant_id=tenant_id,
                agent_id=agent_id,
                session_id=session_id,
                attributes={"session_key": session_key},
            )

        backend = self._select_backend()
        try:
            lease = backend.acquire(
                session_key,
                ttl_seconds=ttl,
                wait_timeout_seconds=wait_timeout,
            )
        except SessionLockTimeoutError:
            raise
        except Exception:
            if backend is not self._local_backend:
                self._redis_available = False
                lease = self._local_backend.acquire(
                    session_key,
                    ttl_seconds=ttl,
                    wait_timeout_seconds=wait_timeout,
                )
            else:
                raise

        AGENT_LOCK_WAIT_SECONDS.observe(lease.wait_ms / 1000.0)
        if self._audit_trail is not None:
            self._audit_trail.emit(
                trace_id=trace_id,
                event="session_lock_acquired",
                tenant_id=tenant_id,
                agent_id=agent_id,
                session_id=session_id,
                duration_ms=lease.wait_ms,
                attributes={
                    "session_key": session_key,
                    "backend": lease.backend,
                    "sequence_no": lease.sequence_no,
                },
            )

        hold_start = time.perf_counter()
        try:
            yield lease
        finally:
            hold_ms = (time.perf_counter() - hold_start) * 1000.0
            lease.release()
            if self._audit_trail is not None:
                self._audit_trail.emit(
                    trace_id=trace_id,
                    event="session_lock_released",
                    tenant_id=tenant_id,
                    agent_id=agent_id,
                    session_id=session_id,
                    duration_ms=hold_ms,
                    attributes={
                        "session_key": session_key,
                        "backend": lease.backend,
                        "sequence_no": lease.sequence_no,
                    },
                )


__all__ = [
    "LocalSessionLockBackend",
    "RedisSessionLockBackend",
    "SessionLockBackend",
    "SessionLockLease",
    "SessionLockManager",
    "SessionLockTimeoutError",
    "build_session_key",
]
