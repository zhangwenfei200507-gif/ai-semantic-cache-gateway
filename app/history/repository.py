from __future__ import annotations

import sqlite3
import math
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.cost.cost_calculator import cost_calculator
from app.db.postgres import get_postgres_connection, postgres_configured


def _agent_recent(conn, *, workspace_id, user_id, since=None, status=None, min_latency_ms=None,
                  model=None, provider=None, keyword=None, limit=50, metrics_only=False):
    if workspace_id is None or not str(workspace_id).strip() or not str(user_id or "").strip():
        raise ValueError("Workspace and user scope are required for agent history")
    clauses = ["workspace_id = ?", "user_id = ?"]
    params = [workspace_id, str(user_id)]
    for clause, value in (
        ("created_at >= ?", since),
        ("latency_ms >= ?", min_latency_ms),
        ("model = ?", model),
        ("provider = ?", provider),
    ):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    if status == "error":
        clauses.append("status IN ('error', 'failed')")
    elif status == "success":
        clauses.append("status = 'success'")
    if keyword:
        clauses.append("(question LIKE ? OR answer LIKE ? OR error LIKE ? OR request_id LIKE ?)")
        params.extend([f"%{keyword}%"] * 4)
    fields = "status, cache_hit, cache_type, latency_ms, total_tokens, cost, saved_cost" if metrics_only else "*"
    return conn.execute(
        f"SELECT {fields} FROM gateway_history WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()


def _agent_metrics_summary(totals) -> dict:
    count = int(totals["total_requests"])
    lookups = int(totals["lookups"])
    return {
        "total_requests": count,
        "exact_hits": int(totals["exact_hits"] or 0),
        "semantic_hits": int(totals["semantic_hits"] or 0),
        "cache_lookups": lookups,
        "cache_hit_rate": round((totals["hits"] or 0) / lookups, 4) if lookups else 0.0,
        "error_rate": round((totals["errors"] or 0) / count, 4) if count else 0.0,
        "avg_latency_ms": round(float(totals["avg_latency_ms"] or 0), 2),
        "p50_latency_ms": round(float(totals["p50_latency_ms"] or 0), 2),
        "p95_latency_ms": round(float(totals["p95_latency_ms"] or 0), 2),
        "total_tokens": int(totals["total_tokens"] or 0),
        "total_cost": round(float(totals["total_cost"] or 0), 10),
        "saved_cost": round(float(totals["saved_cost"] or 0), 10),
    }


class HistoryRepository:
    """
    SQLite based gateway request history storage.

    Responsible for:
    - saving requests
    - listing requests
    - searching requests
    - request detail lookup
    - dashboard statistics
    """

    def __init__(
        self,
        db_path: str = "data/gateway.db",
    ) -> None:

        self.db_path = Path(db_path)

        self.db_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.lock = threading.Lock()

        self._initialize()


    # ============================================================
    # Database
    # ============================================================

    def _connect(self):

        connection = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
        )

        connection.row_factory = sqlite3.Row

        return connection

    @staticmethod
    def _with_cost(record: dict[str, Any]) -> dict[str, Any]:
        if not record.get("cost") and record.get("total_tokens"):
            priced = cost_calculator.calculate(
                str(record.get("model") or ""),
                {
                    "prompt_tokens": record.get("prompt_tokens", 0),
                    "completion_tokens": record.get("completion_tokens", 0),
                },
            )
            if priced["total_cost"] > 0:
                record["cost"] = priced["total_cost"]
        return record



    def _initialize(self):

        with self.lock:

            conn = self._connect()

            cursor = conn.cursor()


            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS gateway_history
                (

                    id INTEGER PRIMARY KEY AUTOINCREMENT,

                    request_id TEXT UNIQUE,

                    user_id TEXT,

                    provider TEXT,

                    model TEXT,


                    question TEXT,

                    answer TEXT,


                    cache_hit INTEGER DEFAULT 0,

                    cache_type TEXT,

                    similarity REAL,

                    threshold REAL,


                    prompt_tokens INTEGER DEFAULT 0,

                    completion_tokens INTEGER DEFAULT 0,

                    total_tokens INTEGER DEFAULT 0,


                    cost REAL DEFAULT 0,

                    saved_cost REAL DEFAULT 0,


                    latency_ms REAL DEFAULT 0,

                    provider_latency_ms REAL DEFAULT 0,


                    status TEXT DEFAULT 'success',

                    error TEXT,


                    created_at TEXT

                )
                """
            )


            columns = {row["name"] for row in cursor.execute("PRAGMA table_info(gateway_history)")}
            if "workspace_id" not in columns:
                try:
                    cursor.execute("ALTER TABLE gateway_history ADD COLUMN workspace_id TEXT")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise
            cursor.execute(
                """CREATE INDEX IF NOT EXISTS idx_gateway_history_agent_scope
                   ON gateway_history(workspace_id, user_id, id DESC)"""
            )
            conn.commit()

            conn.close()



    # ============================================================
    # Insert
    # ============================================================

    def save(
        self,
        data: dict[str, Any],
    ) -> dict[str, Any]:


        request_id = (
            data.get("request_id")
            or
            f"req_{uuid.uuid4().hex[:12]}"
        )


        created_at = data.get("created_at") or datetime.now(timezone.utc).isoformat()


        record = {

            "request_id":
                request_id,

            "user_id":
                data.get("user_id"),
            "workspace_id": data.get("workspace_id"),


            "provider":
                data.get("provider"),


            "model":
                data.get("model"),


            "question":
                data.get("question",""),


            "answer":
                data.get("answer",""),


            "cache_hit":
                1 if data.get("cache_hit")
                else 0,


            "cache_type":
                data.get("cache_type"),


            "similarity":
                data.get("similarity"),


            "threshold":
                data.get("threshold"),


            "prompt_tokens":
                data.get("prompt_tokens",0),


            "completion_tokens":
                data.get(
                    "completion_tokens",
                    0,
                ),


            "total_tokens":
                data.get(
                    "total_tokens",
                    0,
                ),


            "cost":
                data.get("cost",0),


            "saved_cost":
                data.get(
                    "saved_cost",
                    0,
                ),


            "latency_ms":
                data.get(
                    "latency_ms",
                    0,
                ),


            "provider_latency_ms":
                data.get(
                    "provider_latency_ms",
                    0,
                ),


            "status":
                data.get(
                    "status",
                    "success",
                ),


            "error":
                data.get("error"),


            "created_at":
                created_at,

        }



        with self.lock:

            conn = self._connect()

            cursor = conn.cursor()


            cursor.execute(
                """
                INSERT INTO gateway_history
                (
                    request_id,
                    user_id,
                    workspace_id,
                    provider,
                    model,
                    question,
                    answer,
                    cache_hit,
                    cache_type,
                    similarity,
                    threshold,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    cost,
                    saved_cost,
                    latency_ms,
                    provider_latency_ms,
                    status,
                    error,
                    created_at
                )

                VALUES
                (
                    :request_id,
                    :user_id,
                    :workspace_id,
                    :provider,
                    :model,
                    :question,
                    :answer,
                    :cache_hit,
                    :cache_type,
                    :similarity,
                    :threshold,
                    :prompt_tokens,
                    :completion_tokens,
                    :total_tokens,
                    :cost,
                    :saved_cost,
                    :latency_ms,
                    :provider_latency_ms,
                    :status,
                    :error,
                    :created_at
                )

                """,
                record,
            )


            conn.commit()

            conn.close()


        return record



    # ============================================================
    # Query
    # ============================================================

    def agent_recent(self, **filters) -> list[dict]:
        with self.lock, closing(self._connect()) as conn:
            return [self._with_cost(dict(row)) for row in _agent_recent(conn, **filters)]

    def agent_metrics(self, *, workspace_id, user_id, since, limit=5000) -> dict:
        with self.lock, closing(self._connect()) as conn:
            rows = _agent_recent(
                conn, workspace_id=workspace_id, user_id=user_id, since=since, limit=limit, metrics_only=True,
            )
        latencies = sorted(float(row["latency_ms"] or 0) for row in rows)

        def percentile(fraction):
            if not latencies:
                return 0
            index = (len(latencies) - 1) * fraction
            lower, upper = math.floor(index), math.ceil(index)
            return latencies[lower] + (index - lower) * (latencies[upper] - latencies[lower])

        return _agent_metrics_summary({
            "total_requests": len(rows),
            "lookups": sum(bool(row["cache_hit"]) or row["cache_type"] == "miss" for row in rows),
            "hits": sum(bool(row["cache_hit"]) for row in rows),
            "exact_hits": sum(row["cache_type"] == "exact" and bool(row["cache_hit"]) for row in rows),
            "semantic_hits": sum(row["cache_type"] == "semantic" and bool(row["cache_hit"]) for row in rows),
            "errors": sum(row["status"] in {"error", "failed"} for row in rows),
            "avg_latency_ms": sum(latencies) / len(rows) if rows else 0,
            "p50_latency_ms": percentile(0.5),
            "p95_latency_ms": percentile(0.95),
            "total_tokens": sum(int(row["total_tokens"] or 0) for row in rows),
            "total_cost": sum(float(row["cost"] or 0) for row in rows),
            "saved_cost": sum(float(row["saved_cost"] or 0) for row in rows),
        })

    def list(
        self,
        limit: int = 50,
        user_id: str | None = None,
        workspace_id: int | str | None = None,
    ) -> list[dict[str, Any]]:


        with self.lock:

            conn = self._connect()

            cursor = conn.cursor()


            cursor.execute(
                """
                SELECT *
                FROM gateway_history
                WHERE (? IS NULL OR user_id = ?)
                ORDER BY id DESC

                LIMIT ?
                """,
                (
                    user_id,
                    user_id,
                    limit,
                ),
            )


            rows = cursor.fetchall()

            conn.close()


        return [
            self._with_cost(dict(row))
            for row in rows
        ]



    def search(
        self,
        keyword: str | None = None,
        cache_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
        user_id: str | None = None,
        workspace_id: int | str | None = None,
    ) -> list[dict[str,Any]]:


        sql = """
        SELECT *
        FROM gateway_history
        WHERE 1=1
        """

        params = []

        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(str(user_id))


        if keyword:

            sql += """
            AND
            (
                question LIKE ?
                OR answer LIKE ?
                OR request_id LIKE ?
                OR user_id LIKE ?
            )
            """

            value = f"%{keyword}%"

            params.extend(
                [
                    value,
                    value,
                    value,
                    value,
                ]
            )



        if cache_type:

            sql += """
            AND cache_type = ?
            """

            params.append(
                cache_type
            )



        if status:

            sql += """
            AND status = ?
            """

            params.append(
                status
            )



        sql += """
        ORDER BY id DESC
        LIMIT ?
        """


        params.append(
            limit
        )



        with self.lock:

            conn = self._connect()

            cursor = conn.cursor()


            cursor.execute(
                sql,
                params,
            )


            rows = cursor.fetchall()

            conn.close()



        return [
            self._with_cost(dict(row))
            for row in rows
        ]



    def get(
        self,
        request_id: str,
        user_id: str | None = None,
        workspace_id: int | str | None = None,
    ) -> dict[str,Any] | None:


        with self.lock:

            conn = self._connect()

            cursor = conn.cursor()


            cursor.execute(
                """
                SELECT *
                FROM gateway_history
                WHERE request_id = ?
                AND (? IS NULL OR user_id = ?)
                """,
                (
                    request_id,
                    user_id,
                    user_id,
                ),
            )


            row = cursor.fetchone()

            conn.close()



        if row is None:
            return None


        return self._with_cost(dict(row))



    # ============================================================
    # Statistics
    # ============================================================

    def count(self):

        with self.lock:

            conn = self._connect()

            cursor = conn.cursor()


            cursor.execute(
                """
                SELECT COUNT(*)
                FROM gateway_history
                """
            )


            result = cursor.fetchone()[0]

            conn.close()


        return result



    def clear(self, user_id: str | None = None, workspace_id: int | str | None = None) -> None:
        """Remove all persisted gateway history records."""
        with self.lock:
            conn = self._connect()
            try:
                if user_id is None:
                    conn.execute("DELETE FROM gateway_history")
                else:
                    conn.execute("DELETE FROM gateway_history WHERE user_id = ?", (str(user_id),))
                conn.commit()
            finally:
                conn.close()


    def stats(self, user_id: str | None = None, workspace_id: int | str | None = None):

        records = self.list(100000, user_id=user_id)


        total = len(records)


        if total == 0:

            return {

                "total":0,

                "hit_rate":0,

                "cost":0,

                "saved_cost":0,

                "tokens":0,

            }



        hits = sum(
            1
            for x in records
            if x["cache_hit"]
        )


        return {

            "total":
                total,

            "hit_rate":
                round(
                    hits / total * 100,
                    2,
                ),

            "cost":
                sum(
                    x["cost"]
                    or 0
                    for x in records
                ),

            "saved_cost":
                sum(
                    x["saved_cost"]
                    or 0
                    for x in records
                ),

            "tokens":
                sum(
                    x["total_tokens"]
                    or 0
                    for x in records
                ),

        }



class PostgresHistoryRepository:
    """PostgreSQL implementation with the same public API as SQLite history."""

    def __init__(self) -> None:
        from app.db.schema import require_schema

        require_schema()

    @staticmethod
    def _with_cost(record: dict[str, Any]) -> dict[str, Any]:
        if not record.get("cost") and record.get("total_tokens"):
            priced = cost_calculator.calculate(
                str(record.get("model") or ""),
                {
                    "prompt_tokens": record.get("prompt_tokens", 0),
                    "completion_tokens": record.get("completion_tokens", 0),
                },
            )
            if priced["total_cost"] > 0:
                record["cost"] = priced["total_cost"]
        return record

    @staticmethod
    def _workspace_for_user(conn, user_id: str | None) -> int | None:
        if user_id is None or not str(user_id).isdigit():
            return None
        row = conn.execute(
            "SELECT id FROM workspaces WHERE owner_user_id = %s",
            (int(user_id),),
        ).fetchone()
        return int(row["id"]) if row else None

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        request_id = data.get("request_id") or f"req_{uuid.uuid4().hex[:12]}"
        created_at = data.get("created_at") or datetime.now(timezone.utc).isoformat()
        user_id = data.get("user_id")
        record = {
            "request_id": request_id,
            "user_id": user_id,
            "workspace_id": data.get("workspace_id"),
            "legacy_user_id": data.get("legacy_user_id"),
            "provider": data.get("provider"),
            "model": data.get("model"),
            "question": data.get("question", ""),
            "answer": data.get("answer", ""),
            "cache_hit": bool(data.get("cache_hit")),
            "cache_type": data.get("cache_type"),
            "similarity": data.get("similarity"),
            "threshold": data.get("threshold"),
            "prompt_tokens": data.get("prompt_tokens", 0),
            "completion_tokens": data.get("completion_tokens", 0),
            "total_tokens": data.get("total_tokens", 0),
            "cost": data.get("cost", 0),
            "saved_cost": data.get("saved_cost", 0),
            "latency_ms": data.get("latency_ms", 0),
            "provider_latency_ms": data.get("provider_latency_ms", 0),
            "status": data.get("status", "success"),
            "error": data.get("error"),
            "created_at": created_at,
        }
        with get_postgres_connection() as conn:
            if record["workspace_id"] is None:
                record["workspace_id"] = self._workspace_for_user(conn, user_id)
            else:
                # Named webhook tenants have no numeric workspaces FK. Never
                # attribute their history to a different workspace by fallback.
                workspace = str(record["workspace_id"])
                record["workspace_id"] = int(workspace) if workspace.isdecimal() else None
            conn.execute(
                """
                INSERT INTO gateway_history
                (request_id, user_id, workspace_id, legacy_user_id, provider, model,
                 question, answer, cache_hit, cache_type, similarity, threshold,
                 prompt_tokens, completion_tokens, total_tokens, cost, saved_cost,
                 latency_ms, provider_latency_ms, status, error, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                tuple(record.values()),
            )
        return record

    def agent_recent(self, *, workspace_id, **filters) -> list[dict]:
        with get_postgres_connection() as conn:
            return [
                self._with_cost(dict(row))
                for row in _agent_recent(conn, workspace_id=int(workspace_id), **filters)
            ]

    def agent_metrics(self, *, workspace_id, user_id, since, limit=5000) -> dict:
        if workspace_id is None or not str(user_id or "").strip():
            raise ValueError("Workspace and user scope are required for agent metrics")
        with get_postgres_connection() as conn:
            totals = conn.execute(
                """SELECT COUNT(*) AS total_requests,
                          COUNT(*) FILTER (WHERE cache_hit OR cache_type = 'miss') AS lookups,
                          COUNT(*) FILTER (WHERE cache_hit) AS hits,
                          COUNT(*) FILTER (WHERE cache_type = 'exact' AND cache_hit) AS exact_hits,
                          COUNT(*) FILTER (WHERE cache_type = 'semantic' AND cache_hit) AS semantic_hits,
                          COUNT(*) FILTER (WHERE status IN ('error', 'failed')) AS errors,
                          AVG(latency_ms) AS avg_latency_ms,
                          PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50_latency_ms,
                          PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_latency_ms,
                          SUM(total_tokens) AS total_tokens, SUM(cost) AS total_cost, SUM(saved_cost) AS saved_cost
                   FROM (
                       SELECT cache_hit, cache_type, status, latency_ms, total_tokens, cost, saved_cost
                       FROM gateway_history WHERE workspace_id = ? AND user_id = ? AND created_at >= ?
                       ORDER BY id DESC LIMIT ?
                   ) AS recent""",
                (int(workspace_id), str(user_id), since, limit),
            ).fetchone()
        return _agent_metrics_summary(totals)

    def list(
        self,
        limit: int = 50,
        user_id: str | None = None,
        workspace_id: int | str | None = None,
    ) -> list[dict[str, Any]]:
        with get_postgres_connection() as conn:
            if workspace_id is not None:
                rows = conn.execute(
                    "SELECT * FROM gateway_history WHERE workspace_id = %s ORDER BY id DESC LIMIT %s",
                    (int(workspace_id), limit),
                ).fetchall()
            elif user_id is None:
                rows = conn.execute(
                    "SELECT * FROM gateway_history ORDER BY id DESC LIMIT %s",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM gateway_history WHERE user_id = %s ORDER BY id DESC LIMIT %s",
                    (str(user_id), limit),
                ).fetchall()
        return [self._with_cost(dict(row)) for row in rows]

    def search(
        self,
        keyword: str | None = None,
        cache_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
        user_id: str | None = None,
        workspace_id: int | str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM gateway_history WHERE 1=1"
        params: list[Any] = []
        if workspace_id is not None:
            sql += " AND workspace_id = %s"
            params.append(int(workspace_id))
        elif user_id is not None:
            sql += " AND user_id = %s"
            params.append(str(user_id))
        if keyword:
            sql += " AND (question LIKE %s OR answer LIKE %s OR request_id LIKE %s OR user_id LIKE %s)"
            value = f"%{keyword}%"
            params.extend([value, value, value, value])
        if cache_type:
            sql += " AND cache_type = %s"
            params.append(cache_type)
        if status:
            sql += " AND status = %s"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT %s"
        params.append(limit)
        with get_postgres_connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._with_cost(dict(row)) for row in rows]

    def get(
        self,
        request_id: str,
        user_id: str | None = None,
        workspace_id: int | str | None = None,
    ) -> dict[str, Any] | None:
        with get_postgres_connection() as conn:
            if workspace_id is not None:
                row = conn.execute(
                    "SELECT * FROM gateway_history WHERE request_id = %s AND workspace_id = %s",
                    (request_id, int(workspace_id)),
                ).fetchone()
            elif user_id is None:
                row = conn.execute(
                    "SELECT * FROM gateway_history WHERE request_id = %s",
                    (request_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM gateway_history WHERE request_id = %s AND user_id = %s",
                    (request_id, str(user_id)),
                ).fetchone()
        return self._with_cost(dict(row)) if row else None

    def count(self) -> int:
        with get_postgres_connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS count FROM gateway_history").fetchone()
        return int(row["count"])

    def clear(self, user_id: str | None = None, workspace_id: int | str | None = None) -> None:
        with get_postgres_connection() as conn:
            if workspace_id is not None:
                conn.execute("DELETE FROM gateway_history WHERE workspace_id = %s", (int(workspace_id),))
            elif user_id is None:
                conn.execute("DELETE FROM gateway_history")
            else:
                conn.execute("DELETE FROM gateway_history WHERE user_id = %s", (str(user_id),))

    def stats(self, user_id: str | None = None, workspace_id: int | str | None = None):
        records = self.list(100000, user_id=user_id, workspace_id=workspace_id)
        total = len(records)
        if total == 0:
            return {"total": 0, "hit_rate": 0, "cost": 0, "saved_cost": 0, "tokens": 0}
        hits = sum(1 for item in records if item["cache_hit"])
        return {
            "total": total,
            "hit_rate": round(hits / total * 100, 2),
            "cost": sum(item["cost"] or 0 for item in records),
            "saved_cost": sum(item["saved_cost"] or 0 for item in records),
            "tokens": sum(item["total_tokens"] or 0 for item in records),
        }


history_repository = PostgresHistoryRepository() if postgres_configured() else HistoryRepository()
