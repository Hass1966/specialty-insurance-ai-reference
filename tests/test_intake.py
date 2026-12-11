import random
import time

import pytest

from specialty_ai.intake import (
    BreakerState,
    CircuitBreaker,
    CircuitOpenError,
    FakeClock,
    IdempotencyStore,
    IntakeConsumer,
    PermanentError,
    RetryPolicy,
    TransientError,
    WorkQueue,
    with_timeout,
)


def make(handler, clock=None, **kw):
    clock = clock or FakeClock()
    q = WorkQueue(clock=clock, visibility_timeout_s=30)
    breaker = CircuitBreaker("dep", failure_threshold=kw.pop("threshold", 3), reset_timeout_s=60, clock=clock)
    c = IntakeConsumer(q, IdempotencyStore(), handler, breaker, RetryPolicy(max_attempts=3, base_delay_s=1),
                       timeout_s=2, rng=random.Random(1), **kw)
    return q, c, clock


def drain(c, clock, ticks=200, step=5):
    for _ in range(ticks):
        c.run_once()
        clock.advance(step)


def test_backoff_is_bounded_and_grows():
    p = RetryPolicy(base_delay_s=2, max_delay_s=10)
    rng = random.Random(0)
    assert all(0 <= p.delay(1, rng) <= 2 for _ in range(50))
    assert all(0 <= p.delay(10, rng) <= 10 for _ in range(50))


def test_breaker_opens_half_opens_and_closes():
    clock = FakeClock()
    b = CircuitBreaker("x", failure_threshold=2, reset_timeout_s=10, clock=clock)
    for _ in range(2):
        with pytest.raises(TransientError):
            b.call(lambda: (_ for _ in ()).throw(TransientError("down")))
    assert b.state == BreakerState.OPEN
    with pytest.raises(CircuitOpenError):
        b.call(lambda: 1)
    clock.advance(10)
    assert b.state == BreakerState.HALF_OPEN
    assert b.call(lambda: 1) == 1 and b.state == BreakerState.CLOSED


def test_breaker_ignores_permanent_errors():
    b = CircuitBreaker("x", failure_threshold=1, clock=FakeClock())
    with pytest.raises(PermanentError):
        b.call(lambda: (_ for _ in ()).throw(PermanentError("bad input")))
    assert b.state == BreakerState.CLOSED


def test_timeout_becomes_a_transient_error():
    with pytest.raises(TransientError):
        with_timeout(lambda: time.sleep(0.5), 0.05)


def test_success_is_recorded_and_acked():
    q, c, clock = make(lambda body, msg: {"status": "ok"})
    q.send("submissions", {"a": 1}, "k1")
    drain(c, clock, 2)
    assert q.counts("submissions")["done"] == 1 and c.idem.get("k1") == {"status": "ok"}


def test_duplicate_delivery_is_processed_once():
    calls = []
    q, c, clock = make(lambda body, msg: calls.append(1) or {"status": "ok"})
    q.send("submissions", {"a": 1}, "same-key")
    q.send("submissions", {"a": 1}, "same-key")
    drain(c, clock, 3)
    assert len(calls) == 1 and c.metrics["duplicate_skipped"] == 1


def test_permanent_error_goes_straight_to_the_dlq():
    def bad(body, msg):
        raise PermanentError("malformed")
    q, c, clock = make(bad)
    q.send("submissions", {}, "k")
    drain(c, clock, 3)
    dead = q.dead_letters("submissions")
    assert len(dead) == 1 and dead[0]["attempts"] == 1 and dead[0]["reason"].startswith("permanent")


def test_transient_errors_retry_then_dead_letter_then_replay():
    healthy = {"up": False}

    def flaky(body, msg):
        if not healthy["up"]:
            raise TransientError("503")
        return {"status": "ok"}

    q, c, clock = make(flaky, threshold=100)
    q.send("submissions", {}, "k")
    drain(c, clock, 50)
    dead = q.dead_letters("submissions")
    assert len(dead) == 1 and dead[0]["attempts"] == 3 and c.metrics["retry_scheduled"] == 2
    healthy["up"] = True
    assert q.replay("submissions") == 1
    drain(c, clock, 3)
    assert q.counts("submissions")["done"] == 1


def test_crashed_worker_message_is_redelivered_after_visibility_timeout():
    q, c, clock = make(lambda body, msg: {"status": "ok"})
    q.send("submissions", {}, "k")
    assert len(q.receive("submissions")) == 1  # a worker claims it and dies without acking
    assert q.receive("submissions") == []
    clock.advance(31)
    assert len(q.receive("submissions")) == 1


def test_open_circuit_pauses_intake_and_keeps_the_retry_budget():
    def down(body, msg):
        raise TransientError("503")
    q, c, clock = make(down, threshold=1)
    for i in range(4):
        q.send("submissions", {}, f"k{i}")
    c.run_once()  # first fails and opens the circuit; the other three are refused without being tried
    assert c.metrics["deferred_circuit_open"] == 3
    assert c.run_once() == 0 and c.metrics["paused_circuit_open"] == 1
    rows = dict(q.db.execute("SELECT idempotency_key, attempts FROM messages").fetchall())
    assert rows == {"k0": 1, "k1": 0, "k2": 0, "k3": 0}


def test_gate_stops_intake():
    q, c, clock = make(lambda b, m: {"status": "ok"}, gates=[lambda: "kill switch engaged"])
    q.send("submissions", {}, "k")
    assert c.run_once() == 0 and q.counts("submissions")["ready"] == 1
