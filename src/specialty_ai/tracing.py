"""Append only trace store in SQLite.

Every RAG request and every agent step writes here, so evaluation can replay what happened and an
auditor can see what was searched, what came back and what was answered. In the AWS deployment the
same records go to CloudWatch Logs and an S3 audit bucket with object lock.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any


class TraceStore:
    def __init__(self, path: Path | str = ":memory:"):
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS traces (id INTEGER PRIMARY KEY, trace_id TEXT, ts REAL, stage TEXT, payload TEXT)"
        )
        self.conn.commit()

    @staticmethod
    def new_trace_id() -> str:
        return uuid.uuid4().hex[:16]

    def write(self, trace_id: str, stage: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO traces (trace_id, ts, stage, payload) VALUES (?, ?, ?, ?)",
                (trace_id, time.time(), stage, json.dumps(payload, default=str)),
            )
            self.conn.commit()

    def get(self, trace_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT stage, payload FROM traces WHERE trace_id = ? ORDER BY id", (trace_id,)
        ).fetchall()
        return [{"stage": s, **json.loads(p)} for s, p in rows]
