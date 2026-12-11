# ADR 0004: Agent identity, least privilege, human approval, audit and kill switch

**Status:** accepted

## Context

Agents act on behalf of the insurer. A regulator, an auditor or the underwriting manager must be
able to see who (or what) did what, stop everything quickly, and be sure that binding decisions were
made by an authorised person.

## Decision

* **Agent identity:** each workflow step runs as a named agent (`rules-agent`, `evidence-agent`,
  `explainer-agent`, `router-agent`) with a fixed set of scopes.
* **Least privilege tools:** tools are registered with the scope they need. A call outside the
  agent's scopes is refused and audited. The MCP server registers only the tools its deployment's
  scopes allow, and returns failures as structured results with a `retryable` flag.
* **Human approval:** quotes inside delegated authority (premium up to GBP 25,000, limit up to
  GBP 5,000,000, evidence found, explanation grounded) are issued automatically. Everything else pauses
  at a LangGraph interrupt. Approving needs `decisions:approve`; confirming a decline needs
  `decisions:decline`, held only by senior underwriters. State is checkpointed, so an approval
  resumes the workflow even after a restart.
* **Audit:** every step, tool call, denial and approval is written to an append only log with the
  trace id. There is no update or delete method.
* **Kill switch:** checked before every agent step, before any approval and before the consumer
  pulls work. While engaged, work stays queued; nothing is lost and nothing is dead lettered.

## Consequences

* On AWS each agent identity maps to its own IAM role (or Bedrock AgentCore identity), the audit log
  to an S3 bucket with object lock plus CloudWatch, and the kill switch to an SSM parameter or
  AppConfig feature flag read by every task.
* Delegated authority limits live in `rules.json`, so they are changed by configuration with review,
  not by prompt.
