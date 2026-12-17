"""PostgreSQL adapters for the AWS deployment (Aurora PostgreSQL).

Two things must be shared by every task behind the load balancer and survive a restart: the LangGraph
checkpoints (so an approval made on one task resumes a workflow paused on another) and the audit log.
Both move to Aurora; the interfaces are the same as the local SQLite versions.

The code only ever inserts into the audit table. To make it append only in the database as well, run
infra/aws/sql/app_role.sql: the application then logs in as a role with INSERT and SELECT on audit and
nothing more, so not even a bug in this code can rewrite history.
"""

from __future__ import annotations

import json
import time
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS audit (
    id BIGSERIAL PRIMARY KEY, ts DOUBLE PRECISION NOT NULL, trace_id TEXT, subject TEXT NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL, detail JSONB NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_audit_subject ON audit (subject, id);
"""


def connect(database_url: str, max_size: int = 10) -> ConnectionPool:
    return ConnectionPool(database_url, min_size=1, max_size=max_size, open=True,
                          kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})


def checkpointer(pool: ConnectionPool) -> PostgresSaver:
    saver = PostgresSaver(pool)  # type: ignore[arg-type]
    saver.setup()  # creates or migrates the checkpoint tables; safe to run on every start
    return saver


class PostgresAuditLog:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool
        with pool.connection() as conn:
            for statement in filter(None, (x.strip() for x in AUDIT_DDL.split(";"))):
                conn.execute(statement)

    def record(self, *, trace_id: str, subject: str, actor: str, action: str, outcome: str,
               detail: dict[str, Any] | None = None) -> None:
        with self.pool.connection() as conn:
            conn.execute("INSERT INTO audit (ts, trace_id, subject, actor, action, outcome, detail) "
                         "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                         (time.time(), trace_id, subject, actor, action, outcome,
                          json.dumps(detail or {}, default=str)))

    def timeline(self, subject: str) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            rows = conn.execute("SELECT ts, actor, action, outcome, detail FROM audit WHERE subject=%s ORDER BY id",
                                (subject,)).fetchall()
        return [dict(r) for r in rows]

    def for_subject(self, subject: str) -> list[dict[str, Any]]:
        return [{k: r[k] for k in ("actor", "action", "outcome", "detail")} for r in self.timeline(subject)]
