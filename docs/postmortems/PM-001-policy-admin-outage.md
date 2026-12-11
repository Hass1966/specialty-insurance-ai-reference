# PM-001: Submission dead lettered during a policy admin outage

| | |
|---|---|
| Status | Resolved, fix merged |
| Type | Failure injection exercise (game day), not a production incident |
| Date | 11 December 2026 |
| Author | Hassan Shuman |
| Severity if it happened in production | Medium: one broker submission delayed by about 20 minutes and needing a manual replay |

This repository uses synthetic data for a fictional insurer. The exercise is reproducible: run
`specialty-ai chaos --compare` to get the numbers below.

## Summary

We injected a five minute outage of the policy administration system (the system of record for
quotes) while 14 messages arrived over three minutes. The circuit breaker opened as designed and the
consumer stopped pulling work. One submission (S-1003) was still sent to the dead letter queue as
"retries exhausted", although its last attempt was refused by the open circuit and never reached the
dependency. It was only processed after an operator replayed it, 1,175 seconds after it arrived.

Root cause: a call refused by an open circuit counted against the message's retry budget. The fix
stops counting those refusals. After the fix nothing exhausts its retries and the longest wait falls
to 320 seconds, about the length of the outage itself.

## Impact

| Measure | Before fix | After fix |
|---|---|---|
| Messages sent (12 submissions, 1 resend, 1 malformed) | 14 | 14 |
| Processed before replay | 11 | 12 |
| Retries scheduled | 17 | 7 |
| Deferred while circuit open, budget kept | 0 | 11 |
| Dead lettered: malformed message | 1 | 1 |
| Dead lettered: retries exhausted | 1 | 0 |
| Replayed by operator | 1 | 0 |
| Duplicate resend skipped | 1 | 1 |
| Policy admin calls refused during outage | 7 | 7 |
| Records in policy admin (expected 12) | 12 | 12 |
| Longest wait from arrival to decision (s) | 1175 | 320 |

What went right in both runs:

* No duplicate quotes. The broker's resend of S-1001 was skipped by the idempotency store, and the
  policy admin upsert is keyed by submission and version, so retries updated one record each.
* The malformed message (unknown class of business) went to the dead letter queue on its first
  attempt with the validation reason, and was never retried. It did not trip the circuit breaker,
  because a bad message says nothing about the health of a dependency.
* Backpressure worked: while the circuit was open the consumer stopped pulling work, so 7 calls
  reached the failing system instead of one per message per retry.

## Timeline (simulated seconds from the start of the run)

| Time | Event |
|---|---|
| 0 | First submission arrives; one arrives every 15 seconds after that |
| 30 | Policy admin starts returning 503 Service Unavailable |
| 40 | Third consecutive failure; circuit opens; consumer pauses |
| 100, 160, 220, 280 | Circuit half opens, trial call fails, circuit opens again |
| 330 | Policy admin recovers |
| 340 | Trial call succeeds; circuit closes; backlog drains |
| 30 to 40 (before fix) | S-1003 arrives as the outage starts; its first three attempts fail for real and help open the circuit |
| 100 (before fix) | Its fourth and last attempt is refused by the circuit after the trial call fails; the refusal is counted and S-1003 is dead lettered |
| 1205 (before fix) | S-1003 is processed after the operator replays the dead letter queue |

## Root cause

When the circuit was half open, the consumer pulled a batch of four messages. The first was the
trial call; when it failed, the circuit opened again and the rest of the batch was refused with
`CircuitOpenError`. The consumer treated that refusal like any other transient error: it scheduled a
retry and counted the attempt. S-1003 had already used three attempts on real failures at the start
of the outage, so the refusal at 100 seconds was its fourth and last, and it was dead lettered
without a fourth real try.

## Fix

`IntakeConsumer` now handles `CircuitOpenError` separately: the message is released with a delay of
the breaker's reset timeout plus jitter, and the attempt is refunded
(`WorkQueue.release(..., refund_attempt=True)`). Real failures still count, so a message that
genuinely fails four times is still dead lettered. The old behaviour is kept behind
`refund_attempt_when_circuit_open=False` so the incident can be reproduced.

Tests: `test_open_circuit_pauses_intake_and_keeps_the_retry_budget`,
`test_chaos_after_fix_loses_nothing` and `test_chaos_before_fix_reproduces_the_incident`.

## Lessons and follow ups

1. **A refusal is not an attempt.** Count retries against work that was tried. Done.
2. **Half open should admit one call, not a batch.** The breaker currently lets every call through
   while half open; limiting it to a single trial call would also have prevented this. Open.
3. **Alert on dead letter reasons, not only on depth.** A dead letter whose reason is
   `circuit_open` is a platform problem, not a bad message, and should page the platform owner.
   Open.
4. **Replay is an operator decision.** The replay command takes message ids so permanent failures
   are never replayed by accident. Done.

## How this maps to AWS

On AWS the queue is SQS with a redrive policy to a dead letter queue, and the refund is done by
calling `ChangeMessageVisibility` on a refused message instead of letting the receive count grow
towards `maxReceiveCount`. See [ADR 0002](../adr/0002-durable-queue-idempotency-and-dead-letters.md).
