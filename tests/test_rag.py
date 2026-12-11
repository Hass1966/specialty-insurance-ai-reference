from pathlib import Path

from specialty_ai.config import REPO_ROOT
from specialty_ai.evals import GATE, evaluate, load_cases
from specialty_ai.rag import REFUSAL, Answer, ExtractiveLLM, RagPipeline, chunk_markdown
from specialty_ai.rag.grounding import check
from specialty_ai.rag.index import HybridIndex

GOLD = REPO_ROOT / "evals" / "gold_rag.jsonl"


class InventingLLM:
    """Answers with a figure that is not in the documents."""
    name = "inventing"

    def answer(self, question, context):
        return Answer(text=f"You have 14 days to notify us. [{context[0].chunk_id}]", citations=[context[0].chunk_id])


class BrokenLLM:
    name = "broken"

    def answer(self, question, context):
        raise RuntimeError("model endpoint returned 500")


def test_chunker_keeps_clauses_whole_and_skips_the_disclaimer():
    text = "# T\n\nFictional insurer.\n\n## Exclusions\n\nWe will not pay for A.\nWe will not pay for B.\n\n## Deductible\n\nGBP 1."
    chunks = chunk_markdown("cyber-wording", "wording", text)
    assert [c.section for c in chunks] == ["Exclusions", "Deductible"]
    assert chunks[0].text == "We will not pay for A. We will not pay for B."
    assert all("Fictional" not in c.text for c in chunks)


def test_long_sections_split_with_overlap():
    body = " ".join(f"Sentence number {i} talks about flood cover." for i in range(60))
    chunks = chunk_markdown("cyber-wording", "wording", f"## Long\n\n{body}", max_tokens=40)
    assert len(chunks) > 1
    first_last = chunks[0].text.split(". ")[-1]
    assert first_last.rstrip(".") in chunks[1].text


def test_filters_scope_retrieval(index):
    hits = index.search("deductible", 8, "cyber", "wording")
    assert hits and all(h.chunk.class_of_business == "cyber" and h.chunk.doc_type == "wording" for h in hits)


def test_grounding_rejects_invented_figures(chunks):
    ctx = [c for c in chunks if c.chunk_id.startswith("cyber-wording#claims")]
    g = check(Answer(text=f"Notify within 14 days. [{ctx[0].chunk_id}]", citations=[ctx[0].chunk_id]), ctx)
    assert not g.grounded and "14" in " ".join(g.problems)


def test_pipeline_fails_closed_on_ungrounded_answer(index):
    r = RagPipeline(index, InventingLLM()).ask("How quickly must we be notified?", "cyber", "wording")
    assert not r.grounded and r.final_text == REFUSAL


def test_trace_records_every_stage(index):
    p = RagPipeline(index, ExtractiveLLM())
    r = p.ask("What is the waiting period for business interruption?", "cyber", "wording")
    stages = [t["stage"] for t in p.traces.get(r.trace_id)]
    assert stages == ["retrieve", "generate"]


def test_baseline_passes_the_gate(index):
    report = evaluate(RagPipeline(index, ExtractiveLLM()), load_cases(GOLD))
    assert report.passed_gate(), report.to_markdown()
    assert report.metrics["groundedness"] == GATE["groundedness"]


def test_triage_labels_a_model_failure(index):
    report = evaluate(RagPipeline(index, InventingLLM()), load_cases(GOLD)[:3])
    assert all(c.layer == "model" for c in report.cases)


def test_triage_labels_an_application_failure(index):
    report = evaluate(RagPipeline(index, BrokenLLM()), load_cases(GOLD)[:2])
    assert all(c.layer == "application" for c in report.cases)


def test_triage_labels_a_data_failure(chunks):
    without_cyber_wording = [c for c in chunks if c.doc_id != "cyber-wording"]
    report = evaluate(RagPipeline(HybridIndex(without_cyber_wording), ExtractiveLLM()), load_cases(GOLD)[:2])
    assert all(c.layer == "data" for c in report.cases)


def test_triage_labels_a_retrieval_failure(index):
    class WrongSectionIndex(HybridIndex):
        def search(self, query, top_k=4, class_of_business=None, doc_type=None):
            return [h for h in super().search(query, 8, class_of_business, doc_type)
                    if "claims-notification" not in h.chunk.chunk_id][:top_k]

    wrong = WrongSectionIndex(index.chunks)
    case = [c for c in load_cases(GOLD) if c.id == "w-mc-01"]
    report = evaluate(RagPipeline(wrong, ExtractiveLLM()), case)
    assert report.cases[0].layer == "retrieval"


def test_gold_set_has_refusal_cases():
    cases = load_cases(Path(GOLD))
    assert sum(not c.answerable for c in cases) >= 4
