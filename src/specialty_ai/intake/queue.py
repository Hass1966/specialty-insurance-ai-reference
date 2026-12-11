"""A durable work queue in SQLite with the semantics of Amazon SQS plus a dead letter queue.

* At least once delivery: a claimed message is invisible until it is acked, released or its
  visibility timeout runs out, so a worker that crashes mid-message never loses it.
* Delayed redelivery: a failed message comes back after a backoff delay, not immediately.
* Dead letter queue: after the last attempt, or at once for a permanent error, the message moves to
  the DLQ with the reason, and replay moves it back.

The interface (send, receive, ack, release, dead_letter, replay) maps one to one onto SQS with a
redrive policy, and onto RabbitMQ with a dead letter exchange; see ADR 0002.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .resilience import Clock


@dataclass
class Message:
    message_id: str
    queue: str
    body: dict[str, Any]
    attempts: int
    idempotency_key: str
    trace_id: str


class WorkQueue:
    def __init__(self, path: Path | str = ":memory:", clock: Clock | None = None, visibility_timeout_s: float = 60):
        self.clock = clock or Clock()
        self.visibility_timeout_s = visibility_timeout_s
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS messages (
                message_id TEXT PRIMARY KEY, queue TEXT, body TEXT, idempotency_key TEXT, trace_id TEXT,
                attempts INTEGER DEFAULT 0, state TEXT DEFAULT 'ready', available_at REAL,
                dead_reason TEXT, updated_at REAL);
            CREATE INDEX IF NOT EXISTS ix_ready ON messages(queue, state, available_at);
        """)
        self.db.commit()

    def send(self, queue: str, body: dict[str, Any], idempotency_key: str, trace_id: str | None = None) -> str:
        mid = uuid.uuid4().hex
        now = self.clock.now()
        with self._lock:
            self.db.execute(
                "INSERT INTO messages (message_id, queue, body, idempotency_key, trace_id, available_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, queue, json.dumps(body), idempotency_key, trace_id or uuid.uuid4().hex[:16], now, now))
            self.db.commit()
        return mid

    def receive(self, queue: str, max_messages: int = 1) -> list[Message]:
        now = self.clock.now()
        with self._lock:
            # Messages whose visibility timed out (a crashed worker) become ready again.
            self.db.execute("UPDATE messages SET state='ready' WHERE queue=? AND state='inflight' AND available_at<=?",
                            (queue, now))
            rows = self.db.execute(
                "SELECT message_id, body, attempts, idempotency_key, trace_id FROM messages "
                "WHERE queue=? AND state='ready' AND available_at<=? ORDER BY available_at LIMIT ?",
                (queue, now, max_messages)).fetchall()
            out = []
            for mid, body, attempts, key, trace in rows:
                self.db.execute("UPDATE messages SET state='inflight', attempts=attempts+1, available_at=?, updated_at=?"
                                " WHERE message_id=?", (now + self.visibility_timeout_s, now, mid))
                out.append(Message(mid, queue, json.loads(body), attempts + 1, key, trace))
            self.db.commit()
        return out

    def ack(self, message_id: str) -> None:
        self._set(message_id, "done")

    def release(self, message_id: str, delay_s: float, refund_attempt: bool = False) -> None:
        """Give the message back for another attempt after a backoff delay. With refund_attempt the try
        does not count against the retry budget, because the work was never attempted."""
        self._set(message_id, "ready", available_at=self.clock.now() + delay_s)
        if refund_attempt:
            with self._lock:
                self.db.execute("UPDATE messages SET attempts=MAX(attempts-1, 0) WHERE message_id=?", (message_id,))
                self.db.commit()

    def dead_letter(self, message_id: str, reason: str) -> None:
        self._set(message_id, "dead", reason=reason)

    def replay(self, queue: str, message_ids: list[str] | None = None) -> int:
        """Move dead letters back to the queue with a fresh attempt count. Idempotency keys are kept, so a
        message that did in fact complete before it was dead lettered is not processed twice."""
        now = self.clock.now()
        sql = "UPDATE messages SET state='ready', attempts=0, available_at=?, dead_reason=NULL, updated_at=? " \
              "WHERE queue=? AND state='dead'"
        args: list[Any] = [now, now, queue]
        if message_ids:
            sql += f" AND message_id IN ({','.join('?' * len(message_ids))})"
            args += message_ids
        with self._lock:
            n = self.db.execute(sql, args).rowcount
            self.db.commit()
        return n

    def _set(self, message_id: str, state: str, available_at: float | None = None, reason: str | None = None):
        with self._lock:
            self.db.execute(
                "UPDATE messages SET state=?, available_at=COALESCE(?, available_at), dead_reason=COALESCE(?, dead_reason),"
                " updated_at=? WHERE message_id=?", (state, available_at, reason, self.clock.now(), message_id))
            self.db.commit()

    def counts(self, queue: str) -> dict[str, int]:
        rows = self.db.execute("SELECT state, COUNT(*) FROM messages WHERE queue=? GROUP BY state", (queue,)).fetchall()
        return {"ready": 0, "inflight": 0, "done": 0, "dead": 0, **dict(rows)}

    def dead_letters(self, queue: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT message_id, idempotency_key, attempts, dead_reason FROM messages "
                               "WHERE queue=? AND state='dead' ORDER BY updated_at", (queue,)).fetchall()
        return [dict(zip(("message_id", "idempotency_key", "attempts", "reason"), r, strict=True)) for r in rows]


class IdempotencyStore:
    """Remembers which idempotency keys have produced a result, and the result itself.

    Recording the result and acking are separate steps, so a crash between them causes a redelivery.
    The store turns that redelivery into a no op that returns the first result."""

    def __init__(self, path: Path | str = ":memory:"):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS processed (key TEXT PRIMARY KEY, result TEXT)")
        self.db.commit()

    def get(self, key: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT result FROM processed WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key: str, result: dict[str, Any]) -> bool:
        """Returns False if the key was already there (someone else finished first)."""
        with self._lock:
            try:
                self.db.execute("INSERT INTO processed (key, result) VALUES (?, ?)", (key, json.dumps(result, default=str)))
                self.db.commit()
                return True
            except sqlite3.IntegrityError:
                return False
