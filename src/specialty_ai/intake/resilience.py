"""Resilience primitives: error classes, retry with backoff and jitter, circuit breaker, timeouts.

The clock is injectable so every behaviour here is tested deterministically, without sleeping.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

T = TypeVar("T")


class TransientError(Exception):
    """Worth retrying: a timeout, a throttle, a dependency that is briefly down."""


class PermanentError(Exception):
    """Never worth retrying: a malformed message or a rule that can never pass. Goes straight to the DLQ."""


class CircuitOpenError(TransientError):
    """The dependency is known to be failing, so the call was not attempted."""


class Clock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class FakeClock(Clock):
    def __init__(self, start: float = 1000.0):
        self.t = start

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def advance(self, seconds: float) -> None:
        self.t += seconds


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay_s: float = 2.0
    max_delay_s: float = 120.0

    def delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Exponential backoff with full jitter: spreads retries so a recovering dependency is not stampeded."""
        cap = min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1))
        return (rng or random).uniform(0, cap)


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Opens after N consecutive failures, rejects calls while open, lets one trial call through after
    the reset timeout, and closes again only if that trial succeeds."""

    def __init__(self, name: str, failure_threshold: int = 3, reset_timeout_s: float = 30.0,
                 clock: Clock | None = None, on_change: Callable[[str, BreakerState], None] | None = None):
        self.name, self.failure_threshold, self.reset_timeout_s = name, failure_threshold, reset_timeout_s
        self.clock = clock or Clock()
        self.on_change = on_change
        self._state, self._failures, self._opened_at = BreakerState.CLOSED, 0, 0.0
        self._lock = threading.Lock()

    @property
    def state(self) -> BreakerState:
        with self._lock:
            if self._state == BreakerState.OPEN and self.clock.now() - self._opened_at >= self.reset_timeout_s:
                self._set(BreakerState.HALF_OPEN)
            return self._state

    def _set(self, s: BreakerState) -> None:
        if s != self._state:
            self._state = s
            if self.on_change:
                self.on_change(self.name, s)

    def allow(self) -> bool:
        return self.state != BreakerState.OPEN

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._set(BreakerState.CLOSED)

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state == BreakerState.HALF_OPEN or self._failures >= self.failure_threshold:
                self._opened_at = self.clock.now()
                self._set(BreakerState.OPEN)

    def call(self, fn: Callable[[], T]) -> T:
        if not self.allow():
            raise CircuitOpenError(f"circuit '{self.name}' is open")
        try:
            result = fn()
        except PermanentError:
            raise  # bad input says nothing about the dependency's health
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return result


_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="handler")


def with_timeout(fn: Callable[[], T], seconds: float) -> T:
    """Run fn with a deadline. A hung dependency must not hold a worker or a message forever."""
    future = _executor.submit(fn)
    try:
        return future.result(timeout=seconds)
    except FutureTimeout as exc:
        future.cancel()
        raise TransientError(f"timed out after {seconds}s") from exc
