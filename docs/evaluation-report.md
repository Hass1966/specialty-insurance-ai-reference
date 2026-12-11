# RAG evaluation report

Model `extractive-baseline`, index version `a3a0980c96c5`, top k 4, 29 questions.

| Metric | Value | Gate |
|---|---|---|
| recall_at_k | 1.000 | >= 0.9 |
| mrr | 0.920 |  |
| answer_accuracy | 0.960 | >= 0.85 |
| groundedness | 1.000 | >= 1.0 |
| refusal_accuracy | 1.000 | >= 1.0 |
| mean_latency_ms | 0.824 |  |

**Gate:** passed

## Failures by layer

* **model**: w-cy-01

## Failed cases

| Id | Layer | Reason |
|---|---|---|
| w-cy-01 | model | refused although the right section was retrieved |
