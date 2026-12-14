from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from redis.exceptions import RedisError

from app.agent_gateway.context_builder import ContextBuilder, tool_safe_messages
from app.config.settings import settings
from app.token_counter import count_tokens


logger = logging.getLogger(__name__)


class AsyncSessionSummarizer:
    def __init__(self, store, context: ContextBuilder, summarize, redis_client=None) -> None:
        self.store = store
        self.context = context
        self.summarize = summarize
        self.redis = redis_client
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-summary")
        self._working: set[str] = set()
        self._lock = threading.Lock()

    def schedule(self, session: dict, trace_id: str) -> bool:
        if session["active_tokens"] <= settings.agent_summary_token_threshold:
            return False
        if session["last_seq"] - session["summary_upto_seq"] <= settings.agent_short_term_window_size:
            return False
        session_id = session["session_id"]
        with self._lock:
            if session_id in self._working or len(self._working) >= 32:
                return False
            self._working.add(session_id)
        self._pool.submit(self._run, session, trace_id)
        return True

    def _run(self, session: dict, trace_id: str) -> None:
        scope = self.context.scope(session)
        lease = None
        acquired = False
        try:
            if self.redis is not None:
                try:
                    lease = self.redis.lock(
                        f"ascg:agent:summarize_lock:{scope[1]}:{scope[0]}", timeout=120,
                    )
                    acquired = lease.acquire(blocking=False)
                    if not acquired:
                        return
                except RedisError:
                    pass
            current = self.store.get(*scope)
            window = self.context.window(current)
            if not window:
                return
            records = self.store.messages(
                *scope, limit=64, before_seq=window[0]["seq_no"], include_archived=False,
                oldest_first=True,
            )
            if not records:
                return
            # Keep an exchange whole if the oldest-first batch ends inside it.
            trailing_call = next(
                (index for index in range(len(records) - 1, -1, -1) if records[index]["role"] != "tool"),
                -1,
            )
            if trailing_call >= 0 and records[trailing_call].get("tool_calls"):
                if not tool_safe_messages(records[trailing_call:]):
                    records = records[:trailing_call]
            if not records:
                return
            # Choose a prefix that fits the summarizer without dropping content from
            # any message whose sequence number will be archived.
            while records:
                payload = json.dumps(
                    {"summary": current["summary"], "messages": tool_safe_messages(records)},
                    ensure_ascii=False,
                )
                if count_tokens(payload) <= 8000:
                    break
                records.pop()
                while records and (records[-1]["role"] == "tool" or records[-1].get("tool_calls")):
                    records.pop()
            if records:
                summary = self.summarize(current, trace_id, payload)
                if summary.strip():
                    self.store.apply_summary(
                        *scope, summary.strip(), records[-1]["seq_no"],
                        expected_watermark=current["summary_upto_seq"],
                    )
        except Exception as exc:
            logger.info("Agent summary skipped (%s)", type(exc).__name__)
        finally:
            try:
                if acquired:
                    lease.release()
            except RedisError:
                pass
            with self._lock:
                self._working.discard(scope[0])
