# ADR 0001: Rules decide, the LLM explains

**Status:** accepted

## Context

Underwriting decisions (appetite, referral, price, authority) must be repeatable, explainable to a
regulator and identical for identical inputs. An LLM is good at reading and writing text and poor at
all four of those. A model that is down, slow or wrong must not change a decision.

## Decision

* A deterministic rules engine (`rules/underwriting.py`) reads `data/guidelines/rules.json` and makes
  every decision: appetite, referral triggers, missing information, premium indication and whether the
  quote is inside delegated authority.
* The LLM only writes the explanation of a decision that has already been made, from the decision's
  facts and the guideline text retrieved as evidence.
* Every explanation passes the groundedness check (`rag/grounding.py`). If it cites a figure that is
  not in the facts or the evidence, or the model is down, the explanation falls back to a template.
* A rejected or template explanation also removes automatic issue: the case goes to a person.
* A test checks that `rules.json` and the guideline documents agree on rates, loads, limits and
  deductibles, so the evidence shown to people never contradicts the rule that was applied.

## Consequences

* Decisions can be unit tested exhaustively (`tests/test_rules.py`).
* Swapping the model (extractive baseline, Ollama, Bedrock) is configuration, not a code change.
* Guideline changes need both the document and `rules.json` updated; the drift test enforces it.
