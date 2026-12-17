"""Underwriter workbench: a small web API and single page UI on top of the underwriting service.

The UI never decides anything itself. It reads the same LangGraph state the agents write, and an approval
in the browser goes through `UnderwritingService.approve`, the same call the CLI and an MCP client use, so
role scopes, the kill switch and the audit log apply exactly as they do everywhere else.

    pip install -e ".[web]"
    specialty-ai web            # http://localhost:8000
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..agents import HUMAN_ROLES, KillSwitchEngaged, PermissionDenied, UnderwritingService, build_service
from ..cloud import make_queue
from ..config import Settings, get_settings
from ..rag import RagPipeline

STATIC = Path(__file__).parent / "static"


class Decision(BaseModel):
    approver: str = Field(min_length=1, max_length=60)
    role: str
    decision: str = Field(default="approve", pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=500)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=400)
    class_of_business: str | None = None


class KillSwitchChange(BaseModel):
    engaged: bool
    reason: str = Field(default="engaged from the workbench", max_length=200)


def create_app(settings: Settings | None = None, service: UnderwritingService | None = None) -> FastAPI:
    s = settings or get_settings()
    svc = service or build_service(s)
    rag = RagPipeline(svc.index, svc.llm, top_k=s.retrieval_top_k)
    queue = make_queue(s)[0] if s.queue_url else None
    app = FastAPI(title="Kestrel Bay Specialty underwriting workbench (fictional)", version="0.1.0")

    def submissions() -> list[dict[str, Any]]:
        return [json.loads(line) for line in s.submissions_file.read_text().splitlines() if line.strip()]

    def key_of(body: dict[str, Any]) -> str:
        return f"{body['submission_id']}:v{body.get('version', 1)}"

    def snapshot(key: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        snap = svc.graph.get_state({"configurable": {"thread_id": key}})
        pending = None
        if snap.next and "human_approval" in snap.next and snap.tasks and snap.tasks[0].interrupts:
            pending = snap.tasks[0].interrupts[0].value
        return dict(snap.values), pending

    def summary(body: dict[str, Any]) -> dict[str, Any]:
        key = key_of(body)
        v, pending = snapshot(key)
        a = v.get("assessment") or {}
        status = "awaiting_approval" if pending else v.get("status", "not_processed")
        return {
            "key": key, "insured_name": body["insured_name"], "broker": body["broker"],
            "class_of_business": body["class_of_business"], "status": status,
            "recommendation": a.get("recommendation"), "premium": (a.get("indication") or {}).get("premium"),
            "within_delegated_authority": a.get("within_delegated_authority"),
        }

    def audit(key: str) -> list[dict[str, Any]]:
        return svc.audit.timeline(key)

    def find(key: str) -> dict[str, Any]:
        for body in submissions():
            if key_of(body) == key:
                return body
        raise HTTPException(404, f"no submission {key}")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/cases")
    def cases() -> dict[str, Any]:
        items = [summary(b) for b in submissions()]
        return {"cases": items, "kill_switch": svc.kill.reason()}

    @app.post("/api/cases/run")
    def run_all() -> dict[str, Any]:
        """Send every sample submission through the agents. Already processed versions are skipped.

        Deployed with a queue (SAI_QUEUE_URL), submissions go onto SQS and the worker service processes
        them, exactly as a broker portal would send them; locally they are handled in process."""
        done, skipped, queued = [], [], []
        for body in submissions():
            key = key_of(body)
            if snapshot(key)[0]:
                skipped.append(key)
                continue
            if queue is not None:
                queue.send("submissions", body, key)
                queued.append(key)
                continue
            try:
                done.append(svc.handle(body)["key"])
            except KillSwitchEngaged as exc:
                raise HTTPException(423, str(exc)) from exc
        return {"processed": done, "skipped": skipped, "queued": queued}

    @app.get("/api/cases/{key}")
    def case(key: str) -> dict[str, Any]:
        body = find(key)
        v, pending = snapshot(key)
        return {
            **summary(body), "submission": body, "assessment": v.get("assessment"),
            "evidence": v.get("evidence", []), "explanation": v.get("explanation"),
            "explanation_source": v.get("explanation_source"), "route": v.get("route"),
            "pas_reference": v.get("pas_reference"), "approval": v.get("approval"),
            "warnings": v.get("warnings", []), "pending": pending, "audit": audit(key),
        }

    @app.post("/api/cases/{key}/decision")
    def decide(key: str, d: Decision) -> dict[str, Any]:
        find(key)
        if d.role not in HUMAN_ROLES:
            raise HTTPException(422, f"unknown role {d.role}")
        try:
            svc.approve(key, d.approver, d.role, d.decision, d.note)
        except PermissionDenied as exc:
            raise HTTPException(403, str(exc)) from exc
        except KillSwitchEngaged as exc:
            raise HTTPException(423, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return case(key)

    @app.post("/api/ask")
    def ask(q: Question) -> dict[str, Any]:
        r = rag.ask(q.question, q.class_of_business or None)
        return {"answer": r.final_text, "grounded": r.grounded, "refused": r.refused,
                "citations": [{"chunk_id": h.chunk.chunk_id, "section": h.chunk.section, "text": h.chunk.text}
                              for h in r.hits]}

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/kill-switch")
    def kill_state() -> dict[str, Any]:
        return {"engaged": svc.kill.reason() is not None, "reason": svc.kill.reason()}

    @app.post("/api/kill-switch")
    def kill_change(k: KillSwitchChange) -> dict[str, Any]:
        svc.kill.engage(k.reason) if k.engaged else svc.kill.release()
        return kill_state()

    return app


def main(host: str = "127.0.0.1", port: int = 8000) -> None:
    import uvicorn

    uvicorn.run(create_app(), host=host, port=port)
