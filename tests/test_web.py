"""The workbench API goes through the same service, so the same guardrails must hold from the browser."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from specialty_ai.agents import build_service
from specialty_ai.web import create_app


@pytest.fixture()
def client(settings, tmp_path):
    s = replace(settings, var_dir=tmp_path)
    c = TestClient(create_app(s, build_service(s)))
    assert c.post("/api/cases/run").status_code == 200
    return c


def statuses(client):
    return {c["key"]: c["status"] for c in client.get("/api/cases").json()["cases"]}


def test_page_and_cases_load(client):
    assert "Underwriting workbench" in client.get("/").text
    st = statuses(client)
    assert len(st) == 12
    assert st["S-1001:v1"] == "quoted"
    assert st["S-1003:v1"] == "awaiting_approval"
    assert st["S-1012:v1"] == "information_requested"


def test_running_again_creates_no_duplicates(client):
    again = client.post("/api/cases/run").json()
    assert again["processed"] == [] and len(again["skipped"]) == 12


def test_case_detail_shows_evidence_rationale_and_audit(client):
    c = client.get("/api/cases/S-1001:v1").json()
    assert c["recommendation"] == "quote" and c["pas_reference"]
    assert c["evidence"] and all(f"[{e['chunk_id']}]" in c["explanation"] for e in c["evidence"])
    assert {r["actor"] for r in c["audit"]} >= {"rules-agent", "evidence-agent", "router-agent"}


def test_underwriter_cannot_confirm_a_decline_from_the_ui(client):
    r = client.post("/api/cases/S-1003:v1/decision", json={"approver": "ana", "role": "underwriter"})
    assert r.status_code == 403
    audit = client.get("/api/cases/S-1003:v1").json()["audit"]
    assert any(a["actor"] == "human:ana" and a["outcome"] == "denied" for a in audit)
    assert statuses(client)["S-1003:v1"] == "awaiting_approval"


def test_senior_underwriter_confirms_a_decline(client):
    r = client.post("/api/cases/S-1003:v1/decision",
                    json={"approver": "sam", "role": "senior_underwriter", "note": "outside appetite"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert client.post("/api/cases/S-1003:v1/decision",
                       json={"approver": "sam", "role": "senior_underwriter"}).status_code == 409


def test_kill_switch_blocks_approvals(client):
    assert client.post("/api/kill-switch", json={"engaged": True}).json()["engaged"]
    r = client.post("/api/cases/S-1002:v1/decision", json={"approver": "ana", "role": "underwriter"})
    assert r.status_code == 423
    client.post("/api/kill-switch", json={"engaged": False})
    assert client.post("/api/cases/S-1002:v1/decision",
                       json={"approver": "ana", "role": "underwriter"}).status_code == 200


def test_ask_answers_with_citations_and_refuses_off_topic(client):
    r = client.post("/api/ask", json={"question": "What is the minimum deductible for flood claims?",
                                      "class_of_business": "commercial_property"}).json()
    assert not r["refused"] and r["citations"]
    off = client.post("/api/ask", json={"question": "Do you cover satellites in orbit?"}).json()
    assert off["refused"]
