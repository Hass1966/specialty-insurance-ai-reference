"""The intake consumer: the one place where delivery guarantees, retries and dead lettering meet.

For each message:
1. If its idempotency key already has a result, ack it and stop (duplicate delivery or a broker resend).
2. Run the handler behind a circuit breaker and a timeout.
3. Success: record the result under the idempotency key, then ack.
4. Permanent error: dead letter at once with the reason.
5. Transient error: release with exponential backoff and jitter, or dead letter after the last attempt.

Backpressure: while the dependency's circuit is open the consumer stops pulling work, so messages
wait safely in the queue instead of burning their retry budget against a dependency that is down.
"""

from __future__ import annotations

import logging
import random
from collections import Counter
from collections.abc import Callable
from typing import Any

from .queue import IdempotencyStore, Message, WorkQueue
from .resilience import (
    BreakerState,
    CircuitBreaker,
    CircuitOpenError,
    PermanentError,
    RetryPolicy,
    TransientError,
    with_timeout,
)

log = logging.getLogger("specialty_ai.intake")

Handler = Callable[[dict[str, Any], Message], dict[str, Any]]


class IntakeConsumer:
    def __init__(self, queue: WorkQueue, idempotency: IdempotencyStore, handler: Handler,
                 breaker: CircuitBreaker, retry: RetryPolicy | None = None, timeout_s: float = 20.0,
                 queue_name: str = "submissions", batch_size: int = 4, rng: random.Random | None = None,
                 gates: list[Callable[[], str | None]] | None = None,
                 refund_attempt_when_circuit_open: bool = True):
        self.queue, self.idem, self.handler, self.breaker = queue, idempotency, handler, breaker
        self.retry = retry or RetryPolicy()
        self.timeout_s, self.queue_name, self.batch_size = timeout_s, queue_name, batch_size
        self.rng = rng or random.Random()
        # A gate returns a reason to stop pulling work (for example the kill switch), or None.
        self.gates = gates or []
        # Fix from postmortem PM-001: a call the breaker refused was never attempted, so it must not
        # use up the message's retry budget. Set False only to reproduce the incident.
        self.refund_attempt_when_circuit_open = refund_attempt_when_circuit_open
        self.metrics: Counter[str] = Counter()
        self.events: list[dict[str, Any]] = []

    def _event(self, kind: str, msg: Message | None = None, **extra: Any) -> None:
        e = {"t": round(self.queue.clock.now(), 2), "event": kind, **extra}
        if msg:
            e.update(key=msg.idempotency_key, attempt=msg.attempts, trace_id=msg.trace_id)
        self.events.append(e)
        self.metrics[kind] += 1
        log.info(kind, extra={"event": e})

    def run_once(self) -> int:
        for gate in self.gates:
            reason = gate()
            if reason:
                self._event("paused_gate", reason=reason)
                return 0
        if self.breaker.state == BreakerState.OPEN:
            self._event("paused_circuit_open")
            return 0
        msgs = self.queue.receive(self.queue_name, self.batch_size)
        for m in msgs:
            self.process(m)
        return len(msgs)

    def process(self, msg: Message) -> None:
        previous = self.idem.get(msg.idempotency_key)
        if previous is not None:
            self.queue.ack(msg.message_id)
            self._event("duplicate_skipped", msg)
            return
        try:
            result = self.breaker.call(lambda: with_timeout(lambda: self.handler(msg.body, msg), self.timeout_s))
        except PermanentError as exc:
            self.queue.dead_letter(msg.message_id, f"permanent: {exc}")
            self._event("dead_lettered_permanent", msg, reason=str(exc))
            return
        except CircuitOpenError as exc:
            if self.refund_attempt_when_circuit_open:
                delay = self.breaker.reset_timeout_s + self.retry.delay(1, self.rng)
                self.queue.release(msg.message_id, delay, refund_attempt=True)
                self._event("deferred_circuit_open", msg, delay_s=round(delay, 2))
                return
            self._retry_or_dead_letter(msg, "circuit_open", exc)
            return
        except Exception as exc:
            kind = "transient" if isinstance(exc, TransientError) else "unexpected"
            self._retry_or_dead_letter(msg, kind, exc)
            return
        if self.idem.put(msg.idempotency_key, result):
            self._event("processed", msg, status=result.get("status"))
        else:
            self._event("duplicate_completed", msg)
        self.queue.ack(msg.message_id)

    def _retry_or_dead_letter(self, msg: Message, kind: str, exc: Exception) -> None:
        if msg.attempts >= self.retry.max_attempts:
            self.queue.dead_letter(msg.message_id, f"exhausted {msg.attempts} attempts, last error ({kind}): {exc}")
            self._event("dead_lettered_exhausted", msg, reason=str(exc))
        else:
            delay = self.retry.delay(msg.attempts, self.rng)
            self.queue.release(msg.message_id, delay)
            self._event("retry_scheduled", msg, error=kind, delay_s=round(delay, 2))
