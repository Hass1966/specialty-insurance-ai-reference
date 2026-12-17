"""Command line entry point: specialty-ai <command>."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import REPO_ROOT, get_settings


def _cmd_ask(a: argparse.Namespace) -> int:
    from .rag import RagPipeline

    r = RagPipeline.from_settings().ask(a.question, a.cob, a.doc_type)
    print(r.final_text)
    print(f"\ntrace {r.trace_id}  grounded={r.grounded}  retrieved={[h.chunk.chunk_id for h in r.hits]}")
    return 0


def _cmd_eval(a: argparse.Namespace) -> int:
    from .evals import evaluate, load_cases
    from .rag import RagPipeline

    report = evaluate(RagPipeline.from_settings(), load_cases(Path(a.gold)), a.top_k)
    md = report.to_markdown()
    print(md)
    if a.out:
        Path(a.out).write_text(md)
    if a.json:
        Path(a.json).write_text(report.to_json())
    return 0 if report.passed_gate() else 1


def _cmd_demo(a: argparse.Namespace) -> int:
    from .agents import build_service
    from .intake import CircuitBreaker, IdempotencyStore, IntakeConsumer, WorkQueue

    s = get_settings()
    svc = build_service(s, persistent=True)
    q, idem = WorkQueue(s.db("queue")), IdempotencyStore(s.db("idempotency"))
    for line in s.submissions_file.read_text().splitlines():
        body = json.loads(line)
        q.send("submissions", body, f"{body['submission_id']}:v{body['version']}")
    consumer = IntakeConsumer(q, idem, svc.handle, CircuitBreaker("policy-admin"), gates=[svc.kill.reason])
    while consumer.run_once():
        pass
    print(f"{'submission':<12} {'status':<22} {'recommendation':<20} premium")
    for line in s.submissions_file.read_text().splitlines():
        key = f"{json.loads(line)['submission_id']}:v1"
        r = idem.get(key) or {}
        prem = f"{r['premium']:,.0f}" if r.get("premium") else ""
        print(f"{key:<12} {str(r.get('status')):<22} {str(r.get('recommendation')):<20} {prem}")
    print("\nApprove with: specialty-ai approve S-1002:v1 --approver you --role underwriter")
    return 0


def _cmd_approve(a: argparse.Namespace) -> int:
    from .agents import build_service

    print(json.dumps(build_service(persistent=True).approve(a.key, a.approver, a.role, a.decision, a.note), indent=2))
    return 0


def _cmd_kill(a: argparse.Namespace) -> int:
    from .agents import KillSwitch

    ks = KillSwitch(get_settings().var_dir / "KILL_SWITCH")
    ks.engage(a.reason) if a.action == "engage" else ks.release()
    print(f"kill switch {a.action}d")
    return 0


def _cmd_chaos(a: argparse.Namespace) -> int:
    from . import chaos

    chaos.main(before_fix=a.before_fix, compare=a.compare)
    return 0


def _cmd_worker(a: argparse.Namespace) -> int:
    """Long running intake consumer: the ECS worker service runs this."""
    import time

    from .agents import build_service
    from .cloud import make_queue
    from .intake import CircuitBreaker, IntakeConsumer

    s = get_settings()
    svc = build_service(s, persistent=True)
    queue, idem = make_queue(s)
    consumer = IntakeConsumer(queue, idem, svc.handle, CircuitBreaker("policy-admin"), timeout_s=s.handler_timeout_s,
                              gates=[svc.kill.reason])
    logging.getLogger("specialty_ai").setLevel(logging.INFO)
    logging.getLogger("specialty_ai").info("worker started")
    while True:
        if consumer.run_once() == 0:
            time.sleep(a.idle_s)  # paused (kill switch, open circuit) or the queue is empty after a long poll
        if a.once:
            return 0


def _cmd_web(a: argparse.Namespace) -> int:
    from .web import main as web_main

    print(f"Underwriting workbench on http://{a.host}:{a.port}")
    web_main(a.host, a.port)
    return 0


def _cmd_mcp(_: argparse.Namespace) -> int:
    from .mcp_server import main

    main()
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING)
    p = argparse.ArgumentParser(prog="specialty-ai", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("ask", help="ask the guidelines and wordings a question")
    s.add_argument("question")
    s.add_argument("--cob", help="class of business, for example cyber")
    s.add_argument("--doc-type", choices=["guideline", "wording"])
    s.set_defaults(fn=_cmd_ask)

    s = sub.add_parser("eval", help="run the RAG evaluation and gate")
    s.add_argument("--gold", default=str(REPO_ROOT / "evals" / "gold_rag.jsonl"))
    s.add_argument("--top-k", type=int)
    s.add_argument("--out", help="write the markdown report here")
    s.add_argument("--json", help="write the full JSON report here")
    s.set_defaults(fn=_cmd_eval)

    s = sub.add_parser("demo", help="run every sample submission through intake and the agents")
    s.set_defaults(fn=_cmd_demo)

    s = sub.add_parser("approve", help="approve or override a decision waiting for a human")
    s.add_argument("key")
    s.add_argument("--approver", required=True)
    s.add_argument("--role", required=True, choices=["underwriter", "senior_underwriter", "assistant"])
    s.add_argument("--decision", default="approve", choices=["approve", "reject"])
    s.add_argument("--note", default="")
    s.set_defaults(fn=_cmd_approve)

    s = sub.add_parser("kill-switch", help="stop or restart all agents")
    s.add_argument("action", choices=["engage", "release"])
    s.add_argument("--reason", default="engaged by operator")
    s.set_defaults(fn=_cmd_kill)

    s = sub.add_parser("chaos", help="inject a policy admin outage during intake")
    s.add_argument("--before-fix", action="store_true")
    s.add_argument("--compare", action="store_true", help="print before and after side by side")
    s.set_defaults(fn=_cmd_chaos)

    s = sub.add_parser("worker", help="consume submissions from the queue until stopped (ECS worker service)")
    s.add_argument("--idle-s", type=float, default=2.0)
    s.add_argument("--once", action="store_true", help="process one batch and exit (for tests)")
    s.set_defaults(fn=_cmd_worker)

    s = sub.add_parser("web", help="run the underwriter workbench UI (needs the web extra)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=_cmd_web)

    s = sub.add_parser("mcp", help="run the MCP server over stdio")
    s.set_defaults(fn=_cmd_mcp)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
