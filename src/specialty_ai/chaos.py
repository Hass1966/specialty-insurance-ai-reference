"""Failure injection: a five minute outage of the policy administration system during intake.

The run is deterministic: simulated time, a seeded random number generator, a fixed arrival schedule.
It reports what an on-call engineer would want to know: what was processed, what was retried, what
reached the dead letter queue and why, whether anything was duplicated, and how long work waited.

    specialty-ai chaos                  # with the fix from postmortem PM-001
    specialty-ai chaos --before-fix     # reproduces the incident
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from typing import Any

from .agents import FlakyPolicyAdmin, KillSwitch, UnderwritingService
from .config import Settings, get_settings
from .intake import CircuitBreaker, FakeClock, IdempotencyStore, IntakeConsumer, RetryPolicy, WorkQueue
from .rag.chunker import load_corpus
from .rag.index import HybridIndex
from .rules.underwriting import RulesEngine, load_rules

QUEUE = "submissions"
OUTAGE = (30.0, 330.0)  # seconds into the run
TICK_S = 5.0
RUN_UNTIL_S = 1200.0


@dataclass
class ChaosReport:
    fix_applied: bool
    outage_window_s: tuple[float, float]
    messages_sent: int
    processed: int
    duplicates_skipped: int
    retries_scheduled: int
    deferred_without_using_budget: int
    dead_lettered_permanent: int
    dead_lettered_exhausted: int
    replayed: int
    processed_after_replay: int
    policy_admin_failed_calls: int
    policy_admin_records: int
    duplicate_records_in_policy_admin: int
    breaker_transitions: list[tuple[float, str]] = field(default_factory=list)
    max_wait_s: float = 0.0
    dead_letters: list[dict[str, Any]] = field(default_factory=list)


def _poison() -> dict[str, Any]:
    return {"submission_id": "S-9999", "version": 1, "insured_name": "Malformed Ltd (fictional)",
            "class_of_business": "aviation", "activity": "unknown"}


def run(settings: Settings | None = None, fix_applied: bool = True, seed: int = 7) -> ChaosReport:
    s = settings or get_settings()
    clock = FakeClock(0.0)
    transitions: list[tuple[float, str]] = []
    pas = FlakyPolicyAdmin(clock, OUTAGE)
    svc = UnderwritingService(RulesEngine(load_rules(s.rules_file)),
                              HybridIndex(load_corpus(s.guidelines_dir, s.wordings_dir)), pas,
                              kill_switch=KillSwitch())
    queue, idem = WorkQueue(clock=clock, visibility_timeout_s=60), IdempotencyStore()
    breaker = CircuitBreaker("policy-admin", failure_threshold=3, reset_timeout_s=60, clock=clock,
                             on_change=lambda name, st: transitions.append((clock.now(), st.value)))
    consumer = IntakeConsumer(queue, idem, svc.handle, breaker,
                              RetryPolicy(max_attempts=4, base_delay_s=5, max_delay_s=60), timeout_s=10,
                              batch_size=4, rng=random.Random(seed), gates=[svc.kill.reason],
                              refund_attempt_when_circuit_open=fix_applied)

    subs = [json.loads(line) for line in s.submissions_file.read_text().splitlines()]
    # One submission every 15 seconds, then a broker resend of the first one and a malformed message.
    schedule = [(i * 15.0, sub) for i, sub in enumerate(subs)] + [(60.0, subs[0]), (75.0, _poison())]
    schedule.sort(key=lambda x: x[0])
    sent_at: dict[str, float] = {}

    def key_of(body: dict[str, Any]) -> str:
        return f"{body['submission_id']}:v{body.get('version', 1)}"

    while clock.now() <= RUN_UNTIL_S:
        while schedule and schedule[0][0] <= clock.now():
            _, body = schedule.pop(0)
            sent_at.setdefault(key_of(body), clock.now())
            queue.send(QUEUE, body, key_of(body))
        consumer.run_once()
        clock.advance(TICK_S)

    before_replay = consumer.metrics["processed"]
    dead = queue.dead_letters(QUEUE)
    # Operator action after the outage: replay only what failed for transient reasons.
    replay_ids = [d["message_id"] for d in dead if not d["reason"].startswith("permanent")]
    replayed = queue.replay(QUEUE, replay_ids) if replay_ids else 0
    for _ in range(40):
        consumer.run_once()
        clock.advance(TICK_S)

    done_at = {e["key"]: e["t"] for e in consumer.events if e["event"] == "processed"}
    waits = [done_at[k] - sent_at[k] for k in done_at if k in sent_at]
    m = consumer.metrics
    return ChaosReport(
        fix_applied=fix_applied, outage_window_s=OUTAGE,
        messages_sent=len(subs) + 2,
        processed=m["processed"], duplicates_skipped=m["duplicate_skipped"],
        retries_scheduled=m["retry_scheduled"], deferred_without_using_budget=m["deferred_circuit_open"],
        dead_lettered_permanent=m["dead_lettered_permanent"], dead_lettered_exhausted=m["dead_lettered_exhausted"],
        replayed=replayed, processed_after_replay=m["processed"] - before_replay,
        policy_admin_failed_calls=pas.failed_calls, policy_admin_records=len(pas.records),
        duplicate_records_in_policy_admin=0 if len(pas.records) == len(set(pas.records)) else 1,
        breaker_transitions=transitions, max_wait_s=max(waits, default=0.0), dead_letters=dead,
    )


def to_markdown(before: ChaosReport, after: ChaosReport) -> str:
    rows = [
        ("Messages sent (12 submissions, 1 resend, 1 malformed)", "messages_sent"),
        ("Processed before replay", None),
        ("Retries scheduled", "retries_scheduled"),
        ("Deferred while circuit open, budget kept", "deferred_without_using_budget"),
        ("Dead lettered: malformed message", "dead_lettered_permanent"),
        ("Dead lettered: retries exhausted", "dead_lettered_exhausted"),
        ("Replayed by operator", "replayed"),
        ("Processed after replay", "processed_after_replay"),
        ("Duplicate resend skipped", "duplicates_skipped"),
        ("Policy admin calls refused during outage", "policy_admin_failed_calls"),
        ("Records in policy admin (expected 12)", "policy_admin_records"),
        ("Longest wait from arrival to decision (s)", "max_wait_s"),
    ]
    out = ["| Measure | Before fix | After fix |", "|---|---|---|"]
    for label, attr in rows:
        if attr is None:
            b, a = before.processed - before.processed_after_replay, after.processed - after.processed_after_replay
        else:
            b, a = getattr(before, attr), getattr(after, attr)
        out.append(f"| {label} | {b:g} | {a:g} |")
    return "\n".join(out) + "\n"


def main(before_fix: bool = False, compare: bool = False) -> None:
    if compare:
        b, a = run(fix_applied=False), run(fix_applied=True)
        print(to_markdown(b, a))
        print("Breaker transitions (after fix):", a.breaker_transitions)
        return
    print(json.dumps(asdict(run(fix_applied=not before_fix)), indent=2, default=str))
