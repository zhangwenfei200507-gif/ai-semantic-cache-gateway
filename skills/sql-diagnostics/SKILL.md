---
name: sql-diagnostics
summary: Analyze slow SQL queries with read-only EXPLAIN plans and recommend safe index or pool tuning without mutating schemas.
triggers:
  - sql
  - explain
  - slow query
  - database
  - index
  - 慢查询
  - 索引
tools:
  - name: sql_explain
    category: read_only
    description: Run a read-only EXPLAIN analysis on a SELECT statement to estimate scan cost and index usage.
    parameters:
      type: object
      required: [sql]
      properties:
        sql:
          type: string
          description: Read-only SELECT SQL query to analyze.
  - name: knowledge_search
    category: read_only
    description: Search internal database tuning runbooks for PostgreSQL and SQLite guidance.
    parameters:
      type: object
      required: [query]
      properties:
        query:
          type: string
          description: Database performance topic or error message.
---
# SQL Diagnostics & Query Optimization Guide

## Safety Rules
1. Only analyze `SELECT` queries via `sql_explain`. Never pass `DELETE`, `DROP`, `TRUNCATE`, `UPDATE`, `INSERT`, or `ALTER` statements to diagnostic tools.
2. Never recommend dropping production tables or disabling foreign key constraints to work around lock contention.

## Diagnostic Checklist
1. **Execution Plan Inspection**:
   - Use `sql_explain` to check for sequential scans on high-cardinality tables (`gateway_history`, `image_assets`, `provider_models`).
   - Identify missing composite indexes matching `(workspace_id, created_at DESC)` or `(workspace_id, id DESC)`.
2. **Connection Pool & Transaction Isolation**:
   - Check `DATABASE_POOL_MIN_SIZE` and `DATABASE_POOL_MAX_SIZE` against concurrent workspace request ceilings.
   - Verify long-running analytical reads do not starve transactional auth or credential lookups.
3. **Deliverable Structure**:
   - Provide the observed plan bottleneck, exact non-blocking `CREATE INDEX CONCURRENTLY` recommendation, expected latency impact, and rollback DDL.
