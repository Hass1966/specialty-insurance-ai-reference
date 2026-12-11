"""Retrieve, generate, check grounding, trace. Fails closed: an ungrounded answer becomes a refusal."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..config import Settings, get_settings
from ..tracing import TraceStore
from .chunker import Chunk, load_corpus
from .generator import LLM, REFUSAL, Answer, get_llm
from .grounding import check
from .index import Hit, HybridIndex


@dataclass
class RagResult:
    trace_id: str
    question: str
    hits: list[Hit]
    raw_answer: Answer
    grounded: bool
    problems: list[str] = field(default_factory=list)
    latency_ms: float = 0.0

    @property
    def final_text(self) -> str:
        return self.raw_answer.text if self.grounded else REFUSAL

    @property
    def refused(self) -> bool:
        return self.raw_answer.refused or not self.grounded


class RagPipeline:
    def __init__(self, index: HybridIndex, llm: LLM, traces: TraceStore | None = None, top_k: int = 4):
        self.index, self.llm, self.top_k = index, llm, top_k
        self.traces = traces or TraceStore()

    @classmethod
    def from_settings(cls, settings: Settings | None = None, traces: TraceStore | None = None) -> RagPipeline:
        s = settings or get_settings()
        chunks = load_corpus(s.guidelines_dir, s.wordings_dir)
        return cls(HybridIndex(chunks), get_llm(s.llm_provider, s.llm_model), traces, s.retrieval_top_k)

    def ask(self, question: str, class_of_business: str | None = None, doc_type: str | None = None,
            top_k: int | None = None, trace_id: str | None = None) -> RagResult:
        trace_id = trace_id or TraceStore.new_trace_id()
        k = top_k or self.top_k
        t0 = time.perf_counter()
        hits = self.index.search(question, k, class_of_business, doc_type)
        self.traces.write(trace_id, "retrieve", {
            "question": question, "filters": {"class_of_business": class_of_business, "doc_type": doc_type},
            "index_version": self.index.version, "top_k": k,
            "hits": [{"chunk_id": h.chunk.chunk_id, "score": h.score, "rank": h.rank} for h in hits],
        })
        context: list[Chunk] = [h.chunk for h in hits]
        t1 = time.perf_counter()
        answer = self.llm.answer(question, context)
        gen_ms = (time.perf_counter() - t1) * 1000
        g = check(answer, context)
        self.traces.write(trace_id, "generate", {
            "model": answer.model, "answer": answer.text, "citations": answer.citations, "refused": answer.refused,
            "grounded": g.grounded, "problems": g.problems, "latency_ms": round(gen_ms, 1),
            "input_tokens": answer.input_tokens, "output_tokens": answer.output_tokens,
        })
        return RagResult(trace_id, question, hits, answer, g.grounded, g.problems,
                         round((time.perf_counter() - t0) * 1000, 1))
