# Specialty insurance AI: a reference implementation

Agentic underwriting, RAG evaluation and resilient event-driven intake for **Kestrel Bay Specialty**,
a fictional specialty insurer writing marine cargo, commercial property, cyber and professional
indemnity.

> **About this repository.** An independent open source project, built on my own time with my own
> code. It applies patterns from more than 25 years of enterprise and AI architecture, rebuilt from
> scratch with synthetic data. It contains no client or employer code, data or documents, and every
> company name, rate, rule and wording here is invented. It is not affiliated with any employer.
> Hassan Shuman, [hassanshuman.co.uk](https://hassanshuman.co.uk)

## In two minutes

**The problem.** Specialty underwriters spend a large part of the day triaging broker submissions:
checking appetite, finding the right guideline and writing up why a risk is quoted, referred or
declined. AI can speed this up, but only if every decision is explainable, stays inside delegated
authority and leaves an audit trail a regulator would accept.

**What this does.** It takes a broker submission, applies the underwriting rules, finds the
supporting guideline with citations, writes a plain English rationale and routes the case: quote
inside authority, refer to an underwriter, decline, or ask the broker for missing information.

**Why it is safe to put in front of underwriters.** Rules make the decision and the AI only
explains it; an explanation that is not grounded in the evidence is replaced. Agents can only use
the tools their role allows, only a senior underwriter can confirm a decline, every action is
written to an append only audit log, and a kill switch stops the agents at once.

**The evidence.** 71 automated tests in CI. Retrieval evaluation: groundedness 1.00, answer
accuracy 0.96, refusal accuracy 1.00. A simulated five minute outage of the policy admin system
produced no duplicate quotes, and the bug it exposed is fixed and written up in a postmortem.

![Underwriting workbench demo](docs/demo/workbench-demo.gif)

*Forty seconds in the underwriter workbench: an automatic quote inside authority, an underwriter blocked from
confirming a decline, a senior underwriter approving it, the audit trail, a cited answer from the guidelines and
the kill switch. [Full quality video](docs/demo/workbench-demo.mp4).*

The rest of this page is for architects and engineers.

## Underwriter workbench

```bash
pip install -e ".[web]"
specialty-ai web                         # http://localhost:8000, then "Run submissions through the agents"
```

A single page UI on a small FastAPI layer. It decides nothing itself: it reads the same LangGraph state the
agents write, and an approval in the browser goes through the same `approve` call as the CLI and MCP server, so
role scopes, the kill switch and the audit log apply exactly as they do everywhere else (`tests/test_web.py`).

| Decision with evidence and rationale | Guardrail: only a senior underwriter can confirm a decline |
|---|---|
| ![Automatic quote](docs/images/workbench-auto-quote.png) | ![Decline guardrail](docs/images/workbench-decline-guardrail.png) |
| **Append only audit trail, agents and people** | **Ask the guidelines, cited or refused** |
| ![Audit trail](docs/images/workbench-audit-trail.png) | ![Ask the guidelines](docs/images/workbench-ask.png) |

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
| Underwriter workbench UI on the same guardrails | `src/specialty_ai/web/` | `tests/test_web.py` |
| AWS deployment: Terraform, ECS Fargate, Aurora, SQS, DynamoDB, Bedrock | [infra/aws](infra/aws), [Architecture](docs/architecture.md#4-aws-deployment-eu-west-2) | `tests/test_cloud.py` |

## Deploy on AWS

```bash
cd infra/aws
terraform init && terraform apply -var image_tag=bootstrap -target=aws_ecr_repository.app
docker buildx build --platform linux/arm64 -t <ecr_repository_url>:<git sha> --push ../..
terraform apply -var image_tag=<git sha>          # add -var public=true -var 'allowed_cidrs=["<your ip>/32"]' for a demo
```

Two services on ECS Fargate across two availability zones behind a load balancer, Aurora PostgreSQL
for shared checkpoints and the audit log, SQS with a dead letter queue, DynamoDB idempotency, the kill
switch in SSM and Bedrock through a VPC endpoint. Details, diagram and what is deliberately left out:
[architecture section 4](docs/architecture.md#4-aws-deployment-eu-west-2) and [infra/aws](infra/aws/README.md).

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

pytest                                   # 71 tests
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

* Locally the queue and stores are SQLite so everything runs on a laptop. The AWS adapters (SQS,
  DynamoDB, Aurora, SSM) are tested against moto and a real PostgreSQL in CI, and the Terraform is
  validated in CI, but I have not left a deployment running: it costs money while idle.
* The workbench takes the approver's role from the form. Deployed, it belongs behind your identity
  provider, with the role taken from the token.
* The retrieval vector leg is TF-IDF; a dense embedding model drops in behind the same interface.
* A timed out handler thread cannot be killed in Python; it finishes in the background and its
  result is discarded by the idempotency store.

## Roadmap

Claims triage agent (coverage check against the wording, fraud indicators, routing), Cognito on the
workbench, OpenTelemetry export, and a Bedrock model comparison in the evaluation report.

## Licence

MIT
