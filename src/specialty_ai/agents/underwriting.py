"""Underwriting workflow as a LangGraph state machine.

    assess -> gather_evidence -> explain -> route -> record -> finalise
                                                     |
                                                     +-> human_approval -> finalise

* Rules decide (rules-agent). The LLM only explains a decision already made (explainer-agent).
* Every step runs as a named agent identity, checks the kill switch first and is audited.
* Quotes inside delegated authority are issued automatically. Declines, referrals and anything
  outside authority pause at an interrupt until a person with the right scope approves.
* State is checkpointed per submission, so an approval can resume the workflow after a restart.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from ..intake.queue import Message
from ..intake.resilience import CircuitBreaker, PermanentError
from ..models import Assessment, Recommendation, Submission
from ..rag.chunker import Chunk
from ..rag.generator import LLM, ExtractiveLLM
from ..rag.grounding import check
from ..rag.index import HybridIndex
from ..rules.underwriting import RulesEngine
from .governance import AGENTS, HUMAN_ROLES, AuditLog, KillSwitch, PermissionDenied, ToolRegistry
from .policy_admin import PolicyAdmin


class UWState(TypedDict, total=False):
    key: str
    trace_id: str
    submission: dict[str, Any]
    assessment: dict[str, Any]
    evidence: list[dict[str, Any]]
    explanation: str
    explanation_source: str
    route: str
    pas_reference: str
    approval: dict[str, Any]
    status: str
    warnings: list[str]


class UnderwritingService:
    def __init__(self, rules: RulesEngine, index: HybridIndex, policy_admin: PolicyAdmin, *,
                 llm: LLM | None = None, audit: AuditLog | None = None, kill_switch: KillSwitch | None = None,
                 checkpoint_path: str = ":memory:", evidence_search: Callable[..., Any] | None = None,
                 llm_breaker: CircuitBreaker | None = None, checkpointer: Any = None):
        self.rules, self.index, self.pas = rules, index, policy_admin
        self.llm = llm or ExtractiveLLM()
        self.audit = audit or AuditLog()
        self.kill = kill_switch or KillSwitch()
        self.llm_breaker = llm_breaker or CircuitBreaker("llm", failure_threshold=3, reset_timeout_s=60)
        self.tools = ToolRegistry(self.audit)
        self.tools.register("assess_rules", "rules:execute", self.rules.assess)
        self.tools.register("search_guidelines", "guidelines:read", evidence_search or self._search_guidelines)
        self.tools.register("invoke_llm", "llm:invoke", lambda question, context: self.llm_breaker.call(
            lambda: self.llm.answer(question, context)))
        self.checkpointer = checkpointer or SqliteSaver(sqlite3.connect(checkpoint_path, check_same_thread=False))
        self.graph = self._build().compile(checkpointer=self.checkpointer)

    # ---- tools ------------------------------------------------------------------------------
    def _search_guidelines(self, query: str, class_of_business: str, top_k: int = 2) -> list[Chunk]:
        return [h.chunk for h in self.index.search(query, top_k, class_of_business, "guideline")]

    # ---- step wrapper -----------------------------------------------------------------------
    def _step(self, agent_id: str, fn: Callable[[UWState], dict[str, Any]]) -> Callable[[UWState], dict[str, Any]]:
        agent = AGENTS.get(agent_id)

        def run(state: UWState) -> dict[str, Any]:
            subject, trace = state.get("key", "?"), state.get("trace_id", "")
            self.kill.check()
            try:
                out = fn(state)
            except GraphInterrupt:
                self.audit.record(trace_id=trace, subject=subject, actor=agent_id, action="step", outcome="paused")
                raise
            except Exception as exc:
                self.audit.record(trace_id=trace, subject=subject, actor=agent_id, action="step", outcome="error",
                                  detail={"error": f"{type(exc).__name__}: {exc}"})
                raise
            self.audit.record(trace_id=trace, subject=subject, actor=agent_id, action="step", outcome="ok",
                              detail={k: v for k, v in out.items() if k in ("route", "status", "explanation_source")})
            return out

        run.__name__ = fn.__name__
        run.agent = agent  # type: ignore[attr-defined]
        return run

    def _call(self, agent_id: str, tool: str, state: UWState, **kwargs: Any) -> Any:
        return self.tools.call(AGENTS[agent_id], tool, trace_id=state["trace_id"], subject=state["key"], **kwargs)

    # ---- nodes ------------------------------------------------------------------------------
    def assess(self, state: UWState) -> dict[str, Any]:
        sub = Submission.model_validate(state["submission"])
        a: Assessment = self._call("rules-agent", "assess_rules", state, sub=sub)
        return {"assessment": a.model_dump(mode="json"), "warnings": []}

    def gather_evidence(self, state: UWState) -> dict[str, Any]:
        a = state["assessment"]
        cob = state["submission"]["class_of_business"]
        queries = [h["reason"] for h in a["rule_hits"]] or ["appetite and preferred risks"]
        if a["recommendation"] == Recommendation.QUOTE:
            queries.append("base rate and loads")
        found: dict[str, Chunk] = {}
        try:
            for q in queries:
                for c in self._call("evidence-agent", "search_guidelines", state, query=q, class_of_business=cob):
                    found.setdefault(c.chunk_id, c)
        except PermissionDenied:
            raise
        except Exception as exc:  # degrade: no evidence means no automatic issue, never a crash
            return {"evidence": [], "warnings": [*state.get("warnings", []), f"evidence search failed: {exc}"]}
        ev = [{"chunk_id": c.chunk_id, "section": c.section, "text": c.text} for c in list(found.values())[:3]]
        return {"evidence": ev}

    def explain(self, state: UWState) -> dict[str, Any]:
        a, ev = state["assessment"], state.get("evidence", [])
        template = _template_explanation(state["submission"], a, ev)
        if isinstance(self.llm, ExtractiveLLM):
            return {"explanation": template, "explanation_source": "template"}
        facts = Chunk("facts#decision-0", "facts", "facts", state["submission"]["class_of_business"], "decision", template)
        context = [facts] + [Chunk(e["chunk_id"], e["chunk_id"].split("#")[0], "guideline",
                                   state["submission"]["class_of_business"], e["section"], e["text"]) for e in ev]
        try:
            ans = self._call("explainer-agent", "invoke_llm", state,
                             question=f"Explain to a broker why the recommendation is {a['recommendation']}.",
                             context=context)
        except Exception as exc:
            return {"explanation": template, "explanation_source": "template_after_llm_error",
                    "warnings": [*state.get("warnings", []), f"llm unavailable: {exc}"]}
        g = check(ans, context)
        if ans.refused or not g.grounded:
            return {"explanation": template, "explanation_source": "template_after_ungrounded_llm",
                    "warnings": [*state.get("warnings", []), f"llm explanation rejected: {g.problems}"]}
        return {"explanation": ans.text, "explanation_source": self.llm.name}

    def route(self, state: UWState) -> dict[str, Any]:
        a = state["assessment"]
        if a["recommendation"] == Recommendation.REQUEST_INFO:
            r = "information"
        elif (a["recommendation"] == Recommendation.QUOTE and a["within_delegated_authority"]
              and state.get("evidence") and not state.get("warnings")):
            r = "automatic"
        else:
            r = "human"
        return {"route": r}

    def record(self, state: UWState) -> dict[str, Any]:
        a = state["assessment"]
        status = {"automatic": "quoted", "human": "pending_approval", "information": "information_requested"}[state["route"]]
        ref = self.pas.upsert(state["key"], {
            "status": status, "recommendation": a["recommendation"],
            "premium": (a.get("indication") or {}).get("premium"), "trace_id": state["trace_id"],
        })
        return {"pas_reference": ref, "status": status}

    def human_approval(self, state: UWState) -> dict[str, Any]:
        a = state["assessment"]
        needed = "decisions:decline" if a["recommendation"] == Recommendation.DECLINE else "decisions:approve"
        decision = interrupt({
            "key": state["key"], "recommendation": a["recommendation"], "required_scope": needed,
            "premium": (a.get("indication") or {}).get("premium"),
            "reasons": [h["reason"] for h in a["rule_hits"]], "explanation": state.get("explanation"),
        })
        if needed not in HUMAN_ROLES.get(decision.get("role", ""), frozenset()):
            raise PermissionDenied(f"role {decision.get('role')} cannot give {needed}")
        outcome = "approved" if decision["decision"] == "approve" else "overridden"
        self.pas.upsert(state["key"], {"status": outcome, "approver": decision["approver"]})
        self.audit.record(trace_id=state["trace_id"], subject=state["key"], actor=f"human:{decision['approver']}",
                          action="approval", outcome=outcome, detail={"note": decision.get("note", ""),
                                                                       "recommendation": a["recommendation"]})
        return {"approval": decision, "status": outcome}

    def finalise(self, state: UWState) -> dict[str, Any]:
        return {"status": state["status"]}

    def _build(self) -> StateGraph:
        g = StateGraph(UWState)
        for name, agent in [("assess", "rules-agent"), ("gather_evidence", "evidence-agent"),
                            ("explain", "explainer-agent"), ("route", "router-agent"), ("record", "router-agent"),
                            ("human_approval", "router-agent"), ("finalise", "router-agent")]:
            g.add_node(name, self._step(agent, getattr(self, name)))
        g.set_entry_point("assess")
        g.add_edge("assess", "gather_evidence")
        g.add_edge("gather_evidence", "explain")
        g.add_edge("explain", "route")
        g.add_edge("route", "record")
        g.add_conditional_edges("record", lambda s: "human_approval" if s["route"] == "human" else "finalise",
                                ["human_approval", "finalise"])
        g.add_edge("human_approval", "finalise")
        g.add_edge("finalise", END)
        return g

    # ---- public API -------------------------------------------------------------------------
    def handle(self, body: dict[str, Any], msg: Message | None = None) -> dict[str, Any]:
        """Intake handler: one submission message in, one decision record out."""
        try:
            sub = Submission.model_validate(body)
        except ValidationError as exc:
            raise PermanentError(f"invalid submission: {exc.error_count()} validation errors") from exc
        key = sub.idempotency_key
        trace = msg.trace_id if msg else key
        self.kill.check()
        out = self.graph.invoke({"key": key, "trace_id": trace, "submission": sub.model_dump(mode="json")},
                                {"configurable": {"thread_id": key}})
        return self._summary(key, out)

    def approve(self, key: str, approver: str, role: str, decision: str = "approve", note: str = "") -> dict[str, Any]:
        cfg = {"configurable": {"thread_id": key}}
        snap = self.graph.get_state(cfg)
        if not snap.next or "human_approval" not in snap.next:
            raise ValueError(f"{key} is not waiting for approval")
        needed = snap.tasks[0].interrupts[0].value["required_scope"]
        if needed not in HUMAN_ROLES.get(role, frozenset()):
            self.audit.record(trace_id=snap.values.get("trace_id", ""), subject=key, actor=f"human:{approver}",
                              action="approval", outcome="denied", detail={"role": role, "required_scope": needed})
            raise PermissionDenied(f"role '{role}' cannot give {needed}")
        self.kill.check()
        out = self.graph.invoke(Command(resume={"approver": approver, "role": role, "decision": decision,
                                                "note": note}), cfg)
        return self._summary(key, out)

    def state(self, key: str) -> dict[str, Any]:
        return dict(self.graph.get_state({"configurable": {"thread_id": key}}).values)

    @staticmethod
    def _summary(key: str, out: dict[str, Any]) -> dict[str, Any]:
        a = out.get("assessment", {})
        status = "awaiting_approval" if "__interrupt__" in out else out.get("status")
        return {"key": key, "status": status, "recommendation": a.get("recommendation"),
                "premium": (a.get("indication") or {}).get("premium"), "route": out.get("route"),
                "pas_reference": out.get("pas_reference"), "explanation_source": out.get("explanation_source"),
                "warnings": out.get("warnings", [])}


def _template_explanation(sub: dict[str, Any], a: dict[str, Any], evidence: list[dict[str, Any]]) -> str:
    rec = a["recommendation"].replace("_", " ")
    parts = [f"Recommendation for {sub['insured_name']}: {rec}."]
    if a["missing_fields"]:
        parts.append(f"We need: {', '.join(f.replace('_', ' ') for f in a['missing_fields'])}.")
    parts += [f"{h['reason']}." for h in a["rule_hits"] if h["rule_id"].split(".")[-1] != "required"]
    ind = a.get("indication")
    if ind and a["recommendation"] != Recommendation.DECLINE:
        loads = ", ".join(f"{k.replace('_', ' ')} {v:g}%" for k, v in ind["loads_pct"].items()) or "no loads"
        parts.append(f"Indicative premium GBP {ind['premium']:,.2f} at a base rate of {ind['base_rate_pct']}% "
                     f"with {loads}, deductible GBP {ind['deductible']:,.0f}.")
    if evidence:
        parts.append("Guideline evidence: " + " ".join(f"[{e['chunk_id']}]" for e in evidence))
    return " ".join(parts)
