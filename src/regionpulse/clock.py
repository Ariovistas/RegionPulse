"""Clocks. Wall time (UTC epoch seconds) and a monotonic clock are kept apart, as the plan asks."""

from __future__ import annotations

import time


class SystemClock:
    def now(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()


class SimClock:
    """Deterministic clock for tests and the simulated demo.

    ``advance`` moves both clocks. ``skew_wall`` moves only wall time, which is how a
    clock step during a probe is simulated: durations still come from the monotonic clock.
    """

    def __init__(self, start: float = 1_797_465_600.0) -> None:  # 2026-12-17T00:00:00Z
        self._wall = float(start)
        self._mono = 0.0

    def now(self) -> float:
        return self._wall

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("simulated time only moves forward")
        self._wall += seconds
        self._mono += seconds

    def skew_wall(self, seconds: float) -> None:
        self._wall += seconds
