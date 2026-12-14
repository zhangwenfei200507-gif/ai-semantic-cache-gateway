from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.db.postgres import get_postgres_connection, postgres_configured
from app.db.schema import AGENT_SCHEMA_SQL, require_schema


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentStorageBackend:
    """Transactions using the application's pool or a local SQLite WAL database."""

    def __init__(self, path: str | Path, *, postgres: bool | None = None) -> None:
        self.postgres = postgres_configured() if postgres is None else postgres
        self.path = Path(path)
        if self.postgres:
            require_schema()
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(AGENT_SCHEMA_SQL)

    @contextmanager
    def connect(self, *, write: bool = False):
        if self.postgres:
            with get_postgres_connection() as conn:
                yield conn
            return
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn
        finally:
            conn.close()
