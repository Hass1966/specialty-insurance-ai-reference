# ADR 0003: Hybrid retrieval, and evaluation that labels failures by layer

**Status:** accepted

## Context

Questions about guidelines and wordings mix exact terms (flood zone 3, 72 hours, GBP 25,000) with
loose phrasing. A wrong answer about cover is worse than no answer. When the system gets something
wrong, the team needs to know which part to fix, because the owners and fixes differ.

## Decision

* **Chunking:** split on clause headings so a clause stays whole; the heading travels with the chunk
  and is cited. Long clauses split on sentences with one sentence of overlap.
* **Retrieval:** BM25 for exact terms plus TF-IDF cosine for phrasing, fused by reciprocal rank,
  filtered by class of business and document type, with a light rerank on heading overlap. A dense
  embedding model (for example Titan or Cohere embeddings on Bedrock) can replace the TF-IDF leg behind
  the same `search` interface.
* **Generation:** answer only from the retrieved chunks, cite chunk ids, refuse when the context does
  not answer. The groundedness check rejects answers with uncited or invented figures, and the
  pipeline fails closed.
* **Evaluation:** a gold set (`evals/gold_rag.jsonl`) with expected sections, required facts and
  questions that must be refused. Each failure is labelled with the first layer that failed:
  data, retrieval, model or application. Tests prove the triage labels each layer correctly.
* **Gate:** CI fails if recall at k is below 0.9, answer accuracy below 0.85, or groundedness or
  refusal accuracy below 1.0.
* **Traces:** every request records the query, filters, index version, chunks and scores, the
  answer, citations, grounding result, latency and tokens.

## Consequences

* The deterministic baseline makes the gate reproducible with no credentials. Real models are
  compared on the same questions by setting `SAI_LLM_PROVIDER`.
* The baseline's remaining failure (w-cy-01, "tell us" against "call our hotline") is a model layer
  paraphrase gap; it is left visible in the report rather than tuned away.
