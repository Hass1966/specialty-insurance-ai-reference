import pytest

from specialty_ai.agents import (
    AGENTS,
    AuditLog,
    InMemoryPolicyAdmin,
    KillSwitch,
    KillSwitchEngaged,
    PermissionDenied,
    UnderwritingService,
)
from specialty_ai.intake import PermanentError
from specialty_ai.rag import Answer


def service(rules, index, **kw):
    return UnderwritingService(rules, index, kw.pop("pas", InMemoryPolicyAdmin()), audit=AuditLog(),
                               kill_switch=kw.pop("kill", KillSwitch()), **kw)


def test_routes_for_every_submission(rules, index, submissions):
    svc = service(rules, index)
    got = {sid: svc.handle(body)["status"] for sid, body in submissions.items()}
    assert got["S-1001"] == got["S-1009"] == got["S-1011"] == "quoted"
    assert got["S-1012"] == "information_requested"
    assert {got[s] for s in ("S-1002", "S-1003", "S-1004", "S-1005", "S-1006", "S-1007", "S-1008", "S-1010")} == {
        "awaiting_approval"}


def test_quotes_are_recorded_in_the_system_of_record(rules, index, submissions):
    pas = InMemoryPolicyAdmin()
    svc = service(rules, index, pas=pas)
    svc.handle(submissions["S-1001"])
    assert pas.records["S-1001:v1"]["status"] == "quoted"


def test_human_approval_resumes_the_workflow(rules, index, submissions):
    svc = service(rules, index)
    svc.handle(submissions["S-1002"])
    out = svc.approve("S-1002:v1", "ana", "underwriter", "approve", "agreed")
    assert out["status"] == "approved"
    actions = [(a["actor"], a["action"], a["outcome"]) for a in svc.audit.for_subject("S-1002:v1")]
    assert ("human:ana", "approval", "approved") in actions


def test_only_a_senior_underwriter_can_confirm_a_decline(rules, index, submissions):
    svc = service(rules, index)
    svc.handle(submissions["S-1008"])
    with pytest.raises(PermissionDenied):
        svc.approve("S-1008:v1", "sam", "underwriter")
    assert svc.approve("S-1008:v1", "lee", "senior_underwriter")["status"] == "approved"


def test_agents_cannot_call_tools_outside_their_scope(rules, index):
    svc = service(rules, index)
    with pytest.raises(PermissionDenied):
        svc.tools.call(AGENTS["evidence-agent"], "assess_rules", trace_id="t", subject="s", sub=None)
    assert svc.audit.for_subject("s")[0]["outcome"] == "denied"


def test_kill_switch_stops_new_work_and_approvals(rules, index, submissions):
    kill = KillSwitch()
    svc = service(rules, index, kill=kill)
    svc.handle(submissions["S-1005"])
    kill.engage("model misbehaving")
    with pytest.raises(KillSwitchEngaged):
        svc.handle(submissions["S-1001"])
    with pytest.raises(KillSwitchEngaged):
        svc.approve("S-1005:v1", "ana", "underwriter")
    kill.release()
    assert svc.approve("S-1005:v1", "ana", "underwriter")["status"] == "approved"


def test_malformed_submission_is_a_permanent_error(rules, index):
    with pytest.raises(PermanentError):
        service(rules, index).handle({"submission_id": "X"})


def test_evidence_failure_degrades_to_a_human_decision(rules, index, submissions):
    def broken(**_):
        raise TimeoutError("search timed out")
    svc = service(rules, index, evidence_search=broken)
    out = svc.handle(submissions["S-1001"])  # would normally quote automatically
    assert out["status"] == "awaiting_approval" and "evidence search failed" in out["warnings"][0]


def test_ungrounded_llm_explanation_is_replaced(rules, index, submissions):
    class Inventing:
        name = "inventing"

        def answer(self, question, context):
            return Answer(text=f"The premium is GBP 1. [{context[0].chunk_id}]", citations=[context[0].chunk_id])

    svc = service(rules, index, llm=Inventing())
    out = svc.handle(submissions["S-1001"])
    assert out["explanation_source"] == "template_after_ungrounded_llm"
    assert out["status"] == "awaiting_approval"  # a rejected explanation also removes automatic issue


def test_llm_outage_never_blocks_a_decision(rules, index, submissions):
    class Down:
        name = "down"

        def answer(self, question, context):
            raise ConnectionError("model endpoint unreachable")

    svc = service(rules, index, llm=Down())
    out = svc.handle(submissions["S-1002"])
    assert out["recommendation"] == "refer" and out["explanation_source"] == "template_after_llm_error"
