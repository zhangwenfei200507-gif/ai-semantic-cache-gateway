from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict

from redis.exceptions import RedisError


class KnowledgeCache:
    """Bounded TTL cache for knowledge results within one tenant."""

    def __init__(self, redis_client=None, *, ttl_seconds: int = 300, max_entries: int = 256) -> None:
        self.redis = redis_client
        self.ttl = max(1, ttl_seconds)
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._local: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def get_or_load(self, tenant_id: str, query: str, load):
        if not tenant_id or ":" in tenant_id:
            raise ValueError("A valid workspace is required")
        digest = hashlib.sha256(" ".join(query.lower().split()).encode("utf-8")).hexdigest()
        key = f"ascg:agent:kb_cache:{tenant_id}:{digest}"
        if self.redis is not None:
            try:
                if cached := self.redis.get(key):
                    return json.loads(cached)
            except (RedisError, ValueError):
                pass
        with self._lock:
            entry = self._local.get(key)
            if entry and entry[0] > time.monotonic():
                self._local.move_to_end(key)
                return json.loads(entry[1])
        result = load()
        encoded = json.dumps(result, ensure_ascii=False)
        if self.redis is not None:
            try:
                self.redis.setex(key, self.ttl, encoded)
                return result
            except RedisError:
                pass
        with self._lock:
            self._local[key] = (time.monotonic() + self.ttl, encoded)
            self._local.move_to_end(key)
            while len(self._local) > self.max_entries:
                self._local.popitem(last=False)
        return result
