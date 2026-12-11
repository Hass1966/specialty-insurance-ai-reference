"""MCP server that gives other agents and tools scoped access to underwriting knowledge.

Least privilege: the scopes granted to this server process are set by SAI_MCP_SCOPES, and only the
tools those scopes allow are registered at all. A deployment for a broker facing assistant might get
"wordings:read" and nothing else.

Tool failures come back as structured results with a ``retryable`` flag rather than as exceptions,
so the calling agent can decide whether to retry, degrade or hand over to a person.

Run with:  SAI_MCP_SCOPES=guidelines:read,wordings:read,rules:execute specialty-ai mcp
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from .config import Settings, get_settings
from .intake.resilience import TransientError
from .models import Submission
from .rag.chunker import load_corpus
from .rag.index import HybridIndex
from .rules.underwriting import RulesEngine, load_rules

DEFAULT_SCOPES = "guidelines:read,wordings:read"


def _guard(fn) -> dict[str, Any]:
    """Run a tool body and turn failures into a structured result the calling agent can act on."""
    try:
        return {"ok": True, "result": fn()}
    except (ValidationError, ValueError, KeyError) as exc:
        return {"ok": False, "retryable": False, "error": f"{type(exc).__name__}: {exc}"}
    except TransientError as exc:
        return {"ok": False, "retryable": True, "error": str(exc)}


def create_server(settings: Settings | None = None, scopes: set[str] | None = None) -> MCPServer:
    s = settings or get_settings()
    granted = scopes if scopes is not None else set(os.environ.get("SAI_MCP_SCOPES", DEFAULT_SCOPES).split(","))
    index = HybridIndex(load_corpus(s.guidelines_dir, s.wordings_dir))
    rules = RulesEngine(load_rules(s.rules_file))
    server = MCPServer(name="kestrel-bay-underwriting", instructions="Fictional insurer. Synthetic data only.")

    def search(query: str, class_of_business: str, doc_type: str, top_k: int) -> list[dict[str, Any]]:
        if class_of_business not in rules.rules:
            raise ValueError(f"unknown class_of_business '{class_of_business}'")
        hits = index.search(query, min(top_k, 8), class_of_business, doc_type)
        return [{"chunk_id": h.chunk.chunk_id, "section": h.chunk.section, "text": h.chunk.text, "score": h.score}
                for h in hits]

    if "guidelines:read" in granted:
        def search_guidelines(query: str, class_of_business: str, top_k: int = 3) -> dict[str, Any]:
            """Search underwriting guidelines for one class of business. Returns cited chunks."""
            return _guard(lambda: search(query, class_of_business, "guideline", top_k))

        server.add_tool(search_guidelines)

    if "wordings:read" in granted:
        def search_wording(query: str, class_of_business: str, top_k: int = 3) -> dict[str, Any]:
            """Search the policy wording for one class of business. Returns cited chunks."""
            return _guard(lambda: search(query, class_of_business, "wording", top_k))

        server.add_tool(search_wording)

    if "rules:execute" in granted:
        def assess_submission(submission: dict[str, Any]) -> dict[str, Any]:
            """Dry run the underwriting rules on a submission. Read only: nothing is quoted or recorded."""
            return _guard(lambda: rules.assess(Submission.model_validate(submission)).model_dump(mode="json"))

        server.add_tool(assess_submission)

    return server


def main() -> None:
    create_server().run()
