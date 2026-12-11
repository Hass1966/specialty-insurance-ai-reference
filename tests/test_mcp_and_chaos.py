import asyncio
import json

from specialty_ai import chaos
from specialty_ai.mcp_server import create_server


def call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    return json.loads(res.content[0].text)


def test_mcp_registers_only_granted_tools():
    tools = asyncio.run(create_server(scopes={"wordings:read"}).list_tools())
    assert [t.name for t in tools] == ["search_wording"]


def test_mcp_search_returns_cited_chunks():
    out = call(create_server(scopes={"wordings:read"}), "search_wording",
               {"query": "incident response hotline", "class_of_business": "cyber", "top_k": 1})
    assert out["ok"] and out["result"][0]["chunk_id"].startswith("cyber-wording#")


def test_mcp_failures_are_structured_and_say_if_retryable():
    s = create_server(scopes={"rules:execute", "wordings:read"})
    bad = call(s, "assess_submission", {"submission": {"submission_id": "x"}})
    assert bad == {**bad, "ok": False, "retryable": False}
    unknown = call(s, "search_wording", {"query": "x", "class_of_business": "aviation"})
    assert not unknown["ok"] and not unknown["retryable"]


def test_chaos_after_fix_loses_nothing():
    r = chaos.run(fix_applied=True)
    assert r.processed == 12 and r.dead_lettered_exhausted == 0
    assert r.dead_lettered_permanent == 1 and r.duplicates_skipped == 1
    assert r.policy_admin_records == 12
    assert r.breaker_transitions[0][1] == "open" and r.breaker_transitions[-1][1] == "closed"


def test_chaos_before_fix_reproduces_the_incident():
    r = chaos.run(fix_applied=False)
    assert r.dead_lettered_exhausted >= 1
    assert any("circuit_open" in d["reason"] for d in r.dead_letters)
