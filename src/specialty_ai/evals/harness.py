"""RAG evaluation with failure triage by layer.

Each gold question is run through the real pipeline. A question that fails is labelled with the first
layer that went wrong, because each layer has a different owner and a different fix:

* data:        the expected section is not in the index, or the expected fact is in no chunk at all
* retrieval:   the expected section is indexed but did not reach the top k
* model:       the right section was retrieved but the answer is wrong, ungrounded or refused
* application: the request raised an error or the filters excluded the right document

Run it with ``specialty-ai eval``. CI runs the deterministic baseline and fails if the gate is missed.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..rag.pipeline import RagPipeline
from ..rag.text import slug

GATE = {"recall_at_k": 0.9, "answer_accuracy": 0.85, "groundedness": 1.0, "refusal_accuracy": 1.0}


@dataclass
class Case:
    id: str
    question: str
    class_of_business: str | None
    doc_type: str | None
    expected_sections: list[str]
    must_contain: list[str]
    answerable: bool


@dataclass
class CaseResult:
    id: str
    passed: bool
    layer: str | None
    reason: str
    retrieved_sections: list[str]
    reciprocal_rank: float
    answer: str
    grounded: bool
    refused: bool
    latency_ms: float
    trace_id: str = ""


@dataclass
class Report:
    model: str
    index_version: str
    top_k: int
    metrics: dict
    failures_by_layer: dict
    cases: list[CaseResult] = field(default_factory=list)

    def passed_gate(self) -> bool:
        return all(self.metrics[k] >= v for k, v in GATE.items())

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def to_markdown(self) -> str:
        lines = [
            "# RAG evaluation report", "",
            f"Model `{self.model}`, index version `{self.index_version}`, top k {self.top_k}, "
            f"{len(self.cases)} questions.", "",
            "| Metric | Value | Gate |", "|---|---|---|",
        ]
        for k, v in self.metrics.items():
            gate = GATE.get(k)
            lines.append(f"| {k} | {v:.3f} | {'' if gate is None else f'>= {gate}'} |")
        lines += ["", f"**Gate:** {'passed' if self.passed_gate() else 'FAILED'}", "",
                  "## Failures by layer", ""]
        if not any(self.failures_by_layer.values()):
            lines.append("None.")
        for layer, ids in self.failures_by_layer.items():
            if ids:
                lines.append(f"* **{layer}**: {', '.join(ids)}")
        failed = [c for c in self.cases if not c.passed]
        if failed:
            lines += ["", "## Failed cases", "", "| Id | Layer | Reason |", "|---|---|---|"]
            lines += [f"| {c.id} | {c.layer} | {c.reason} |" for c in failed]
        return "\n".join(lines) + "\n"


def load_cases(path: Path) -> list[Case]:
    return [Case(**json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def _section_of(chunk_id: str) -> str:
    doc, sec = chunk_id.split("#", 1)
    return f"{doc}#{sec.rsplit('-', 1)[0]}"


def evaluate(pipeline: RagPipeline, cases: list[Case], top_k: int | None = None) -> Report:
    k = top_k or pipeline.top_k
    indexed_sections = pipeline.index.section_ids()
    all_text = " ".join(c.text for c in pipeline.index.chunks).lower()
    results: list[CaseResult] = []

    for case in cases:
        t0 = time.perf_counter()
        try:
            res = pipeline.ask(case.question, case.class_of_business, case.doc_type, top_k=k)
        except Exception as exc:  # an evaluation must never crash on one bad case
            results.append(CaseResult(case.id, False, "application", f"{type(exc).__name__}: {exc}", [], 0.0,
                                      "", False, False, (time.perf_counter() - t0) * 1000))
            continue

        retrieved = [_section_of(h.chunk.chunk_id) for h in res.hits]
        rr = next((1 / (i + 1) for i, s in enumerate(retrieved) if s in case.expected_sections), 0.0)
        answer = res.final_text
        layer, reason = None, "ok"

        if not case.answerable:
            if not res.refused:
                layer, reason = "model", "answered a question the documents cannot answer"
        else:
            expected_docs = {s.split("#")[0] for s in case.expected_sections}
            filtered_out = all(
                not any(c.doc_id == d and (case.class_of_business in (None, c.class_of_business))
                        and (case.doc_type in (None, c.doc_type)) for c in pipeline.index.chunks)
                for d in expected_docs
            ) and any(c.doc_id in expected_docs for c in pipeline.index.chunks)
            if filtered_out:
                layer, reason = "application", "filters excluded the document that holds the answer"
            elif not set(case.expected_sections) & indexed_sections or not all(
                    m.lower() in all_text for m in case.must_contain):
                layer, reason = "data", "the expected section or fact is not in the index"
            elif rr == 0.0:
                layer, reason = "retrieval", f"expected section not in top {k}: got {retrieved}"
            elif not res.grounded:
                layer, reason = "model", f"ungrounded answer: {'; '.join(res.problems)}"
            elif res.refused:
                layer, reason = "model", "refused although the right section was retrieved"
            elif not all(m.lower() in answer.lower() for m in case.must_contain):
                layer, reason = "model", f"answer lacks {case.must_contain}"

        results.append(CaseResult(case.id, layer is None, layer, reason, retrieved, rr, answer, res.grounded,
                                  res.refused, res.latency_ms, res.trace_id))

    answerable = [r for r, c in zip(results, cases, strict=True) if c.answerable]
    unanswerable = [r for r, c in zip(results, cases, strict=True) if not c.answerable]
    attempted = [r for r in results if not r.refused]
    metrics = {
        "recall_at_k": sum(r.reciprocal_rank > 0 for r in answerable) / max(len(answerable), 1),
        "mrr": sum(r.reciprocal_rank for r in answerable) / max(len(answerable), 1),
        "answer_accuracy": sum(r.passed for r in answerable) / max(len(answerable), 1),
        "groundedness": sum(r.grounded for r in attempted) / max(len(attempted), 1),
        "refusal_accuracy": sum(r.passed for r in unanswerable) / max(len(unanswerable), 1),
        "mean_latency_ms": sum(r.latency_ms for r in results) / max(len(results), 1),
    }
    metrics = {k2: round(v, 4) for k2, v in metrics.items()}
    layers = {layer: [r.id for r in results if r.layer == layer]
              for layer in ("data", "retrieval", "model", "application")}
    return Report(pipeline.llm.name, pipeline.index.version, k, metrics, layers, results)


__all__ = ["GATE", "Case", "Report", "evaluate", "load_cases", "slug"]
