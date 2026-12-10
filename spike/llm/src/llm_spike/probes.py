"""UI responsiveness probe: a parent-process tick and how late it fires.

The app's UI runs in the parent while the child generates. This probe stands in
for its frame timer without Qt: a thread asks to wake every 10 ms and records how
late each wake-up was. Lateness comes from CPU and GPU contention with the
child, scheduler delays and the parent's own Python work (the memory sampler
runs in the same process, as the app's would). Architecture section 14, rule 7:
the UI tick must not exceed 100 ms.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from llm_spike.summary import percentile

TICK_S = 0.010
UI_TICK_LIMIT_MS = 100.0
MAX_SAMPLES = 400_000


class LagProbe(threading.Thread):
    """Records (phase, lateness ms) for every 10 ms tick. `phase` is read from a callable
    so the runner's current phase (idle, load, generate, cancel, ...) tags each sample."""

    def __init__(self, phase: Callable[[], str], tick_s: float = TICK_S) -> None:
        super().__init__(daemon=True, name="lag-probe")
        self.phase = phase
        self.tick_s = tick_s
        self.samples: list[tuple[str, float]] = []
        self._halt = threading.Event()

    def run(self) -> None:
        due = time.perf_counter() + self.tick_s
        while not self._halt.is_set():
            delay = due - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            now = time.perf_counter()
            if len(self.samples) < MAX_SAMPLES:
                self.samples.append((self.phase(), (now - due) * 1000))
            # Schedule from now, like a repeating UI timer that doesn't burst to catch up.
            due = now + self.tick_s

    def halt(self) -> None:
        self._halt.set()
        self.join(2)


def lag_stats(samples: list[tuple[str, float]]) -> dict[str, Any]:
    """Per phase and overall: ticks, p50, p95 and max lateness (ms), ticks over 100 ms."""

    def stats(values: list[float]) -> dict[str, Any]:
        return {
            "ticks": len(values),
            "p50_ms": _r(percentile(values, 50)),
            "p95_ms": _r(percentile(values, 95)),
            "max_ms": _r(max(values) if values else None),
            "over_100ms": sum(1 for v in values if v + TICK_S * 1000 > UI_TICK_LIMIT_MS),
        }

    phases: dict[str, list[float]] = {}
    for phase, late in samples:
        phases.setdefault(phase, []).append(late)
    return {
        "tick_ms": TICK_S * 1000,
        "all": stats([late for _, late in samples]),
        "phases": {name: stats(values) for name, values in sorted(phases.items())},
    }


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 2)
