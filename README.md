# Specialty insurance AI: a reference implementation

Agentic underwriting, RAG evaluation and resilient event-driven intake for **Kestrel Bay Specialty**,
a fictional specialty insurer writing marine cargo, commercial property, cyber and professional
indemnity.

> **About this repository.** This is my own code with synthetic data. It recreates the kind of
> architecture I have designed for insurance and banking clients, without any client code or client
> data, which I cannot share. Every company name, rate, rule and wording here is invented.
> Hassan Shuman, [hassanshuman.co.uk](https://hassanshuman.co.uk)

## What it shows

| Capability | Where | Evidence |
|---|---|---|
| Multi-agent workflow with LangGraph: state, checkpoints, routing, recovery | `src/specialty_ai/agents/underwriting.py` | `tests/test_agents.py` |
| Rules decide, the LLM only explains, grounded or replaced | [ADR 0001](docs/adr/0001-rules-decide-llm-explains.md) | `test_ungrounded_llm_explanation_is_replaced` |
| Human approval with delegated authority and role scopes | [ADR 0004](docs/adr/0004-governance-identity-approval-audit-kill-switch.md) | `test_only_a_senior_underwriter_can_confirm_a_decline` |
| Agent identity, least privilege tools, append only audit, kill switch | `src/specialty_ai/agents/governance.py` | `test_agents_cannot_call_tools_outside_their_scope` |
| MCP server with scoped tools and structured, retryable errors | `src/specialty_ai/mcp_server.py` | `tests/test_mcp_and_chaos.py` |
| RAG: clause aware chunking, hybrid retrieval, citations, fail closed | `src/specialty_ai/rag/` | `tests/test_rag.py` |
| Evaluation dataset, traces and failure triage by layer, CI gate | [ADR 0003](docs/adr/0003-hybrid-retrieval-and-evaluation-by-layer.md) | [Evaluation report](docs/evaluation-report.md) |
| Event-driven intake: idempotency, retries with jitter, circuit breaker, timeouts, backpressure, dead letters, replay | [ADR 0002](docs/adr/0002-durable-queue-idempotency-and-dead-letters.md) | `tests/test_intake.py` |
| Failure injection and a written postmortem with before and after numbers | `src/specialty_ai/chaos.py` | [PM-001](docs/postmortems/PM-001-policy-admin-outage.md) |
| AWS deployment design | [Architecture](docs/architecture.md) | |

## How it works

```mermaid
flowchart LR
  broker([Broker submission]) --> q[(Durable queue)] --> c[Consumer<br/>idempotency, retries,<br/>breaker, DLQ]
  c --> assess[rules-agent<br/>assess] --> ev[evidence-agent<br/>guideline RAG] --> ex[explainer-agent<br/>grounded LLM] --> route[router-agent<br/>route and record]
  route -->|inside delegated authority| quoted([Quoted])
  route -->|refer, decline, outside authority| human{{Underwriter approval}}
  route -->|missing data| info([Information requested])
  route --> pas[(Policy admin<br/>system of record)]
```

Twelve sample submissions cover every path: automatic quotes inside authority, referrals (limit,
United States fees, unsprinklered warehouse), declines (livestock, nightclub, no multi factor
authentication), quotes above authority and a submission with missing information.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

pytest                                   # 56 tests
specialty-ai eval                        # RAG evaluation and gate
specialty-ai demo                        # all submissions through intake and the agents
specialty-ai approve S-1002:v1 --approver ana --role underwriter
specialty-ai ask "What is the minimum deductible for flood claims?" --cob commercial_property --doc-type wording
specialty-ai chaos --compare             # policy admin outage, before and after the PM-001 fix
specialty-ai kill-switch engage --reason "investigating"
SAI_MCP_SCOPES=guidelines:read,wordings:read specialty-ai mcp
```

Use a real model for explanations and answers:

```bash
SAI_LLM_PROVIDER=ollama SAI_LLM_MODEL=llama3.1 specialty-ai eval
pip install -e ".[aws]"; SAI_LLM_PROVIDER=bedrock SAI_LLM_MODEL=<inference profile id> specialty-ai eval
```

## Results

**RAG evaluation** (deterministic baseline, 25 answerable and 4 unanswerable questions):
recall at 4 is 1.00, MRR 0.92, answer accuracy 0.96, groundedness 1.00, refusal accuracy 1.00.
The one failure is labelled **model**: the question says "tell us" and the wording says "call our
hotline", a paraphrase the baseline cannot bridge. It is left in the report on purpose; a real model
is compared on the same set. [Full report](docs/evaluation-report.md).

**Outage of the policy admin system** for five minutes during intake: no duplicate quotes, the
malformed message dead lettered at once, a broker resend skipped, and the breaker kept calls to the
failing system down to 7. The run also exposed a bug, now fixed: a call refused by the open circuit
used up a message's retry budget. [Postmortem PM-001](docs/postmortems/PM-001-policy-admin-outage.md).

## Honest limits

* The queue and stores are SQLite so everything runs on a laptop; [ADR 0002](docs/adr/0002-durable-queue-idempotency-and-dead-letters.md)
  maps each one to SQS, RabbitMQ or Kafka. The AWS design in [architecture](docs/architecture.md) is
  not deployed from this repository yet.
* The retrieval vector leg is TF-IDF; a dense embedding model drops in behind the same interface.
* A timed out handler thread cannot be killed in Python; it finishes in the background and its
  result is discarded by the idempotency store.

## Roadmap

Claims triage agent (coverage check against the wording, fraud indicators, routing), Terraform for
the AWS deployment, OpenTelemetry export, and a Bedrock model comparison in the evaluation report.

## Licence

MIT
