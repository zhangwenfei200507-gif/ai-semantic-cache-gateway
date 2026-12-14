from __future__ import annotations

import hashlib
import math
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.agent_gateway.observability import AGENT_MEMORY_RECALLS_TOTAL, AuditTrail
from app.agent_gateway.redaction import redact_text


_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")
_ENTRY_SPLIT_RE = re.compile(r"(?m)^## Memory Entry:\s*")


def _safe_segment(value: str, label: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", str(value or "").strip()).strip("._")
    if not cleaned or ".." in cleaned:
        raise ValueError(f"Invalid {label}")
    return cleaned[:96]


def _tokenize(text: str) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(str(text or ""))]


def _fallback_hash_embedding(text: str, dim: int = 128) -> list[float]:
    """Deterministic local vector fallback when sentence-transformers is offline/disabled."""
    tokens = _tokenize(text)
    vec = [0.0] * dim
    if not tokens:
        return vec
    # Combine unigrams and character bigrams for semantic robustness across EN/ZH.
    features = list(tokens)
    for idx in range(len(tokens) - 1):
        features.append(f"{tokens[idx]}_{tokens[idx + 1]}")
    for feat in features:
        digest = hashlib.sha256(feat.encode("utf-8")).digest()
        slot = int.from_bytes(digest[:2], "big") % dim
        sign = 1.0 if digest[2] % 2 == 0 else -1.0
        vec[slot] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _keyword_score(query: str, document: str) -> float:
    q_tokens = set(_tokenize(query))
    d_tokens = set(_tokenize(document))
    if not q_tokens or not d_tokens:
        return 0.0
    overlap = len(q_tokens & d_tokens)
    return overlap / len(q_tokens)


class SoulLoader:
    """Loads human-readable SOUL.md defining stable Agent persona."""

    DEFAULT_SOUL = (
        "# Agent Soul\n\n"
        "You are an enterprise Agent Gateway assistant. Be accurate, auditable, "
        "security-conscious, and strictly follow tool approval and tenant isolation rules."
    )

    def __init__(self, soul_path: str | Path) -> None:
        self.soul_path = Path(soul_path)
        self._lock = threading.Lock()
        self._cached_mtime: float | None = None
        self._cached_content: str = self.DEFAULT_SOUL

    def load(self, agent_id: str | None = None) -> str:
        candidates: list[Path] = []
        if agent_id:
            try:
                safe_agent = _safe_segment(agent_id, "agent_id")
                candidates.append(self.soul_path.parent / "agents" / safe_agent / "SOUL.md")
            except ValueError:
                pass
        candidates.append(self.soul_path)

        for candidate in candidates:
            if candidate.is_file():
                try:
                    mtime = candidate.stat().st_mtime
                    with self._lock:
                        if candidate == self.soul_path and self._cached_mtime == mtime:
                            return self._cached_content
                        content = candidate.read_text(encoding="utf-8").strip()
                        if candidate == self.soul_path:
                            self._cached_mtime = mtime
                            self._cached_content = content or self.DEFAULT_SOUL
                        return content or self.DEFAULT_SOUL
                except OSError:
                    continue
        return self.DEFAULT_SOUL


@dataclass(slots=True)
class MemoryRecord:
    memory_id: str
    tenant_id: str
    agent_id: str
    session_id: str
    content: str
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    trace_id: str = ""
    tags: list[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        tags_str = ", ".join(self.tags) if self.tags else "general"
        return (
            f"## Memory Entry: {self.memory_id}\n"
            f"- tenant_id: {self.tenant_id}\n"
            f"- agent_id: {self.agent_id}\n"
            f"- session_id: {self.session_id}\n"
            f"- trace_id: {self.trace_id}\n"
            f"- created_at: {self.created_at}\n"
            f"- tags: {tags_str}\n\n"
            f"{self.content.strip()}\n"
        )


@dataclass(slots=True)
class MemoryHit:
    record: MemoryRecord
    vector_score: float
    keyword_score: float
    hybrid_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.record.memory_id,
            "tenant_id": self.record.tenant_id,
            "agent_id": self.record.agent_id,
            "session_id": self.record.session_id,
            "created_at": self.record.created_at,
            "tags": self.record.tags,
            "content": self.record.content,
            "vector_score": round(self.vector_score, 4),
            "keyword_score": round(self.keyword_score, 4),
            "hybrid_score": round(self.hybrid_score, 4),
        }


class ReadableMemoryStore:
    """Human-readable, auditable, strictly tenant-isolated Markdown memory store."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def memory_file_path(self, tenant_id: str, agent_id: str) -> Path:
        safe_tenant = _safe_segment(tenant_id, "tenant_id")
        safe_agent = _safe_segment(agent_id, "agent_id")
        target = (self.base_dir / safe_tenant / safe_agent / "MEMORY.md").resolve()
        if not target.is_relative_to(self.base_dir):
            raise ValueError("Memory path escapes configured memory directory")
        return target

    def append(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        session_id: str,
        content: str,
        trace_id: str = "",
        tags: list[str] | None = None,
    ) -> MemoryRecord:
        record = MemoryRecord(
            memory_id=f"mem_{uuid.uuid4().hex[:12]}",
            tenant_id=str(tenant_id),
            agent_id=str(agent_id),
            session_id=str(session_id),
            content=redact_text(str(content)).strip(),
            trace_id=trace_id,
            tags=[redact_text(str(t)).strip() for t in (tags or []) if str(t).strip()],
        )
        path = self.memory_file_path(tenant_id, agent_id)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            is_new = not path.exists()
            with path.open("a", encoding="utf-8") as handle:
                if is_new:
                    handle.write(
                        f"# Agent Memory Ledger (tenant={record.tenant_id}, agent={record.agent_id})\n\n"
                    )
                handle.write(record.to_markdown() + "\n")
        return record

    def list_records(self, *, tenant_id: str, agent_id: str) -> list[MemoryRecord]:
        path = self.memory_file_path(tenant_id, agent_id)
        if not path.is_file():
            return []
        with self._lock:
            raw = path.read_text(encoding="utf-8")
        parts = _ENTRY_SPLIT_RE.split(raw)
        records: list[MemoryRecord] = []
        for chunk in parts[1:]:
            lines = chunk.splitlines()
            if not lines:
                continue
            memory_id = lines[0].strip()
            meta: dict[str, str] = {}
            body_start = 1
            for idx, line in enumerate(lines[1:], start=1):
                if not line.strip():
                    body_start = idx + 1
                    break
                if line.startswith("- ") and ":" in line:
                    k, v = line[2:].split(":", 1)
                    meta[k.strip()] = v.strip()
                else:
                    body_start = idx
                    break
            body = "\n".join(lines[body_start:]).strip()
            rec_tenant = meta.get("tenant_id", str(tenant_id))
            # Enforce strict tenant boundary on read as well as path isolation.
            if rec_tenant != str(tenant_id):
                continue
            tags = [t.strip() for t in meta.get("tags", "").split(",") if t.strip()]
            records.append(
                MemoryRecord(
                    memory_id=memory_id,
                    tenant_id=rec_tenant,
                    agent_id=meta.get("agent_id", str(agent_id)),
                    session_id=meta.get("session_id", ""),
                    content=body,
                    created_at=meta.get("created_at", ""),
                    trace_id=meta.get("trace_id", ""),
                    tags=tags,
                )
            )
        return records


class MemoryMiddleware:
    """Injects SOUL.md persona + hybrid (vector + keyword) recalled tenant memories."""

    def __init__(
        self,
        *,
        soul_loader: SoulLoader,
        memory_store: ReadableMemoryStore,
        embedding_service: Any | None = None,
        vector_weight: float = 0.55,
        top_k: int = 4,
        min_score: float = 0.08,
        audit_trail: AuditTrail | None = None,
    ) -> None:
        self.soul_loader = soul_loader
        self.memory_store = memory_store
        self.embedding_service = embedding_service
        self.vector_weight = max(0.0, min(1.0, float(vector_weight)))
        self.top_k = max(1, int(top_k))
        self.min_score = float(min_score)
        self._audit_trail = audit_trail

    def _embed(self, text: str) -> list[float]:
        if self.embedding_service is not None:
            # Reuse existing EmbeddingService only if already ready or explicitly mocked,
            # avoiding unexpected remote HuggingFace downloads in offline environments.
            is_ready = getattr(self.embedding_service, "is_ready", True)
            if is_ready:
                try:
                    vec = self.embedding_service.encode(text)
                    if vec:
                        return list(vec)
                except Exception:
                    pass
        return _fallback_hash_embedding(text)

    def recall(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        session_id: str,
        query: str,
        trace_id: str,
        top_k: int | None = None,
        exclude_current_session: bool = False,
    ) -> list[MemoryHit]:
        records = self.memory_store.list_records(tenant_id=tenant_id, agent_id=agent_id)
        if exclude_current_session:
            records = [record for record in records if record.session_id != session_id]
        if not records or not str(query or "").strip():
            hits: list[MemoryHit] = []
        else:
            q_vec = self._embed(query)
            scored: list[MemoryHit] = []
            for rec in records:
                searchable = f"{rec.content} {' '.join(rec.tags)}"
                d_vec = self._embed(searchable)
                v_score = _cosine_similarity(q_vec, d_vec)
                k_score = _keyword_score(query, searchable)
                hybrid = self.vector_weight * v_score + (1.0 - self.vector_weight) * k_score
                if hybrid >= self.min_score:
                    scored.append(
                        MemoryHit(
                            record=rec,
                            vector_score=v_score,
                            keyword_score=k_score,
                            hybrid_score=hybrid,
                        )
                    )
            scored.sort(key=lambda item: (-item.hybrid_score, item.record.created_at))
            hits = scored[: (top_k or self.top_k)]

        AGENT_MEMORY_RECALLS_TOTAL.inc()
        if self._audit_trail is not None:
            self._audit_trail.emit(
                trace_id=trace_id,
                event="memory_recall",
                tenant_id=tenant_id,
                agent_id=agent_id,
                session_id=session_id,
                attributes={
                    "recalled_count": len(hits),
                    "memory_ids": [h.record.memory_id for h in hits],
                    "scores": [round(h.hybrid_score, 4) for h in hits],
                },
            )
        return hits

    def build_persona_and_memory_system_prompt(
        self,
        *,
        tenant_id: str,
        agent_id: str,
        session_id: str,
        query: str,
        trace_id: str,
        page_block: str = "",
        exclude_current_session: bool = False,
    ) -> tuple[str, list[MemoryHit]]:
        soul = self.soul_loader.load(agent_id=agent_id)
        hits = self.recall(
            tenant_id=tenant_id,
            agent_id=agent_id,
            session_id=session_id,
            query=query,
            trace_id=trace_id,
            exclude_current_session=exclude_current_session,
        )
        sections = [
            "## Agent Persona (SOUL.md)",
            soul,
        ]
        if page_block:
            sections.append(page_block)
        if hits:
            mem_lines = [
                "## Tenant-Isolated Historical Memory (Hybrid Vector + Keyword Recall)",
                f"Tenant: `{tenant_id}` | Agent: `{agent_id}`",
            ]
            for hit in hits:
                mem_lines.append(
                    f"- [{hit.record.memory_id}] (score={hit.hybrid_score:.2f}): {hit.record.content}"
                )
            sections.append("\n".join(mem_lines))
        return "\n\n".join(sections), hits


__all__ = [
    "MemoryHit",
    "MemoryMiddleware",
    "MemoryRecord",
    "ReadableMemoryStore",
    "SoulLoader",
]
