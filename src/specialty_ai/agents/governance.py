"""Governance built into the agent runtime: identity, least privilege tools, audit, kill switch.

* Every agent has its own identity and a fixed set of scopes. A tool call outside those scopes is
  refused and audited, whatever the model asked for.
* The audit log is append only: there is no update or delete method.
* The kill switch is checked before every agent step and before the consumer pulls work.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..intake.resilience import TransientError


@dataclass(frozen=True)
class AgentIdentity:
    agent_id: str
    purpose: str
    scopes: frozenset[str]


AGENTS: dict[str, AgentIdentity] = {a.agent_id: a for a in [
    AgentIdentity("intake-agent", "Validates and records submissions", frozenset({"submissions:read"})),
    AgentIdentity("rules-agent", "Runs the deterministic underwriting rules", frozenset({"rules:execute"})),
    AgentIdentity("evidence-agent", "Finds guideline evidence for the decision", frozenset({"guidelines:read"})),
    AgentIdentity("explainer-agent", "Writes a grounded explanation of a decision already made",
                  frozenset({"llm:invoke", "guidelines:read"})),
    AgentIdentity("router-agent", "Routes to automatic quote, human approval or information request",
                  frozenset({"decisions:route"})),
]}

# People, not agents, hold the approve scope.
HUMAN_ROLES: dict[str, frozenset[str]] = {
    "senior_underwriter": frozenset({"decisions:approve", "decisions:decline"}),
    "underwriter": frozenset({"decisions:approve"}),
    "assistant": frozenset(),
}


class PermissionDenied(Exception):
    pass


class KillSwitchEngaged(TransientError):
    """Transient on purpose: work stays queued and resumes once the switch is released."""


class AuditLog:
    def __init__(self, path: Path | str = ":memory:"):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, ts REAL, trace_id TEXT, "
                        "subject TEXT, actor TEXT, action TEXT, outcome TEXT, detail TEXT)")
        self.db.commit()

    def record(self, *, trace_id: str, subject: str, actor: str, action: str, outcome: str,
               detail: dict[str, Any] | None = None) -> None:
        with self._lock:
            self.db.execute("INSERT INTO audit (ts, trace_id, subject, actor, action, outcome, detail) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (time.time(), trace_id, subject, actor, action, outcome,
                             json.dumps(detail or {}, default=str)))
            self.db.commit()

    def timeline(self, subject: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT ts, actor, action, outcome, detail FROM audit WHERE subject=? ORDER BY id",
                               (subject,)).fetchall()
        return [{"ts": t, "actor": a, "action": b, "outcome": c, "detail": json.loads(d)} for t, a, b, c, d in rows]

    def for_subject(self, subject: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT actor, action, outcome, detail FROM audit WHERE subject=? ORDER BY id",
                               (subject,)).fetchall()
        return [{"actor": a, "action": b, "outcome": c, "detail": json.loads(d)} for a, b, c, d in rows]


class KillSwitch:
    """Engaged by creating a file (or calling engage). An operator can stop every agent in one step."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._engaged_reason: str | None = None

    def engage(self, reason: str) -> None:
        self._engaged_reason = reason
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(reason)

    def release(self) -> None:
        self._engaged_reason = None
        if self.path and self.path.exists():
            self.path.unlink()

    def reason(self) -> str | None:
        if self._engaged_reason:
            return self._engaged_reason
        if self.path and self.path.exists():
            return self.path.read_text() or "engaged"
        return None

    def check(self) -> None:
        r = self.reason()
        if r:
            raise KillSwitchEngaged(f"kill switch engaged: {r}")


class ToolRegistry:
    def __init__(self, audit: AuditLog):
        self.audit = audit
        self._tools: dict[str, tuple[str, Callable[..., Any]]] = {}

    def register(self, name: str, scope: str, fn: Callable[..., Any]) -> None:
        self._tools[name] = (scope, fn)

    def call(self, agent: AgentIdentity, name: str, *, trace_id: str, subject: str, **kwargs: Any) -> Any:
        scope, fn = self._tools[name]
        if scope not in agent.scopes:
            self.audit.record(trace_id=trace_id, subject=subject, actor=agent.agent_id, action=f"tool:{name}",
                              outcome="denied", detail={"required_scope": scope})
            raise PermissionDenied(f"{agent.agent_id} lacks scope {scope} for tool {name}")
        t0 = time.perf_counter()
        try:
            result = fn(**kwargs)
        except Exception as exc:
            self.audit.record(trace_id=trace_id, subject=subject, actor=agent.agent_id, action=f"tool:{name}",
                              outcome="error", detail={"error": f"{type(exc).__name__}: {exc}"})
            raise
        self.audit.record(trace_id=trace_id, subject=subject, actor=agent.agent_id, action=f"tool:{name}",
                          outcome="ok", detail={"ms": round((time.perf_counter() - t0) * 1000, 1)})
        return result
