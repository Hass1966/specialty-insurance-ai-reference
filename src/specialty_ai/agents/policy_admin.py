"""Client for the policy administration system, the system of record for quotes and referrals.

The real system would be reached over an API (or MCP) with its own credentials. Calls are idempotent
by key: a retry after a timeout updates the same record instead of creating a second quote.
"""

from __future__ import annotations

import hashlib
import threading
from typing import Any, Protocol

from ..intake.resilience import Clock, TransientError


class PolicyAdmin(Protocol):
    def upsert(self, key: str, record: dict[str, Any]) -> str: ...


class InMemoryPolicyAdmin:
    def __init__(self):
        self.records: dict[str, dict[str, Any]] = {}
        self.calls = 0
        self._lock = threading.Lock()

    def upsert(self, key: str, record: dict[str, Any]) -> str:
        with self._lock:
            self.calls += 1
            self.records[key] = {**self.records.get(key, {}), **record}
            return "PAS-" + hashlib.sha256(key.encode()).hexdigest()[:8].upper()


class FlakyPolicyAdmin(InMemoryPolicyAdmin):
    """Fails with a 503 during an outage window on the injected clock. Used by tests and the chaos run."""

    def __init__(self, clock: Clock, outage: tuple[float, float]):
        super().__init__()
        self.clock, self.outage = clock, outage
        self.failed_calls = 0

    def upsert(self, key: str, record: dict[str, Any]) -> str:
        start, end = self.outage
        if start <= self.clock.now() < end:
            with self._lock:
                self.failed_calls += 1
            raise TransientError("policy admin returned 503 Service Unavailable")
        return super().upsert(key, record)
