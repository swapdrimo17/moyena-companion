"""The UI-lag probe."""

from __future__ import annotations

import time

from llm_spike.probes import LagProbe, lag_stats


def test_lag_stats_per_phase() -> None:
    samples = [("idle", 0.5)] * 19 + [("idle", 3.0)] + [("generate", 1.0)] * 9
    samples.append(("generate", 120.0))
    stats = lag_stats(samples)
    assert stats["all"]["ticks"] == 30
    idle, gen = stats["phases"]["idle"], stats["phases"]["generate"]
    assert idle["p50_ms"] == 0.5 and idle["p95_ms"] == 0.5 and idle["max_ms"] == 3.0
    assert gen["max_ms"] == 120.0 and gen["over_100ms"] == 1
    assert idle["over_100ms"] == 0
    assert lag_stats([])["all"]["p95_ms"] is None


def test_probe_ticks_and_tags_phases() -> None:
    phase = {"now": "a"}
    probe = LagProbe(lambda: phase["now"])
    probe.start()
    time.sleep(0.15)
    phase["now"] = "b"
    time.sleep(0.15)
    probe.halt()
    stats = lag_stats(probe.samples)
    assert set(stats["phases"]) == {"a", "b"}
    assert 10 <= stats["all"]["ticks"] <= 40
    assert all(late >= -1.0 for _, late in probe.samples)
