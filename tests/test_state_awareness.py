"""Milestone 1: the state controller feeds App Awareness before the policy decides."""

from __future__ import annotations

import os
from datetime import date
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")

from moyena.awareness.model import (
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    Moment,
    MomentCandidate,
)
from moyena.core.event_bus import EventBus
from moyena.state.activity import ActivitySample
from moyena.state.policy import MOMENT_TOPIC
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock

APP = AppIdentity("org.example.editor", "Editor", AppCategory.CODE)


class Sensor:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.enabled = False

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.calls.append("sensor")
        self.enabled = settings.enabled

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        assert self.enabled, "read while off"
        self.calls.append(f"read:{source.value}")
        return ForegroundObservation(at, APP, source)


class Activity:
    idle_available = True
    lock_available = True

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock

    def sample(self) -> ActivitySample:
        return ActivitySample(self.clock(), 0.0, False)


def build(calls: list[str]) -> tuple[StateController, FakeClock]:
    clock = FakeClock(1000.0)
    sc = StateController(
        EventBus(),
        activity_source=Activity(clock),
        clock=clock,
        app_sensor=Sensor(calls),
        today=lambda: date(2026, 12, 16),
    )
    return sc, clock


def spy(calls: list[str], obj: Any, name: str, label: str) -> None:
    original = getattr(obj, name)

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        calls.append(label)
        return original(*args, **kwargs)

    setattr(obj, name, wrapper)


def test_settings_reach_the_parts_in_order_and_off_forgets() -> None:
    calls: list[str] = []
    sc, _clock = build(calls)
    spy(calls, sc.tracker, "set_settings", "tracker")
    spy(calls, sc.memory, "set_settings", "memory")
    spy(calls, sc.policy, "apply_awareness", "policy")
    spy(calls, sc.policy, "forget_app_context", "forget")
    calls.clear()
    sc.set_awareness(AwarenessSettings(enabled=True))
    assert calls == ["sensor", "tracker", "memory", "policy", "read:poll"]
    calls.clear()
    sc.set_awareness(AwarenessSettings(enabled=False))
    assert calls == ["sensor", "tracker", "memory", "policy", "forget"]
    calls.clear()
    sc.set_awareness(AwarenessSettings(enabled=True))
    calls.clear()
    sc.set_awareness(AwarenessSettings(enabled=True, private_apps=frozenset({"x.y"})))
    # Making an app private: the policy drops what it knew about that app
    # itself (inside apply_awareness), after the tracker and the memory.
    assert calls[-1] == "policy"
    assert calls.index("memory") < calls.index("policy")


def test_context_is_set_before_the_policy_decides() -> None:
    calls: list[str] = []
    sc, clock = build(calls)
    sc.set_awareness(AwarenessSettings(enabled=True))
    spy(calls, sc.tracker, "sample", "sample")
    spy(calls, sc.memory, "update", "update")
    spy(calls, sc.policy, "set_context", "context")
    spy(calls, sc.policy, "decide", "decide")
    calls.clear()
    clock.advance(1.0)
    sc.tick()
    assert calls == ["sample", "update", "context", "decide"]
    assert sc.memory.front_app(clock()) == APP
    clock.advance(31.0)
    calls.clear()
    sc.tick()
    assert calls == ["sample", "read:poll", "update", "context", "decide"]


def test_switch_reads_only_while_on() -> None:
    calls: list[str] = []
    sc, _clock = build(calls)
    assert sc.on_app_switched() is False
    sc.set_awareness(AwarenessSettings(enabled=True))
    calls.clear()
    assert sc.on_app_switched() is True
    assert calls == ["read:switch"]
    sc.note_switch_time(0.5)
    sc.note_switch_time(1.5)
    sc.note_switch_time(0.25)
    summary = sc.switch_timing_summary()
    assert summary is not None
    assert summary.startswith(
        "App switch reads: 3, first 0.50 ms, median 0.50 ms, max 1.50 ms; slowest: read "
    )


def test_the_switch_summary_says_where_the_slowest_switch_went() -> None:
    sc, _clock = build([])
    sc.set_awareness(AwarenessSettings(enabled=True))
    assert sc.on_app_switched() is True
    sc.note_switch_time(9.0)
    sc._switch_parts = (0.2, 0.1, 0.3)
    sc.note_switch_time(1.0)  # faster: the slowest one's parts are kept
    summary = sc.switch_timing_summary()
    assert summary is not None
    assert summary.startswith("App switch reads: 2, first 9.00 ms, median 5.00 ms, max 9.00 ms")
    assert "; slowest: read " in summary and " ms, tracker " in summary
    assert summary.endswith(" ms") and "CPU time " in summary
    assert "read 0.20 ms" not in summary


def test_the_switch_summary_keeps_the_arrival_jump_apart() -> None:
    sc, _clock = build([])
    sc.note_switch_time(0.5, handler_ms=8.0)
    sc.note_switch_time(0.25, handler_ms=2.0)
    assert sc.switch_timing_summary() == (
        "App switch reads: 2, first 0.50 ms, median 0.38 ms, max 0.50 ms; "
        "whole handler with arrival jump: first 8.00 ms, median 5.00 ms, max 8.00 ms"
    )


def test_the_held_back_summary_counts_reasons_without_numbers_or_apps() -> None:
    sc, clock = build([])
    assert sc.held_back_summary() is None  # App Awareness never ran
    sc.tick()
    assert sc.held_back_summary() is None  # off: nothing is counted
    sc.set_awareness(AwarenessSettings(enabled=True))
    for _ in range(5):
        clock.advance(1.0)
        sc.tick()
    summary = sc.held_back_summary()
    assert summary is not None
    assert summary.startswith("Ticks with App Awareness on: 5. Held back: ")
    assert "Moments on offer: " in summary
    sc._note_held(("greet: cooldown 41 s", "greet: cooldown 40 s", "x: request #7 waiting"))
    summary = sc.held_back_summary()
    assert summary is not None
    assert summary.startswith("Ticks with App Awareness on: 6. Held back: ")
    assert "greet: cooldown N s 2" in summary and "x: request N waiting 1" in summary
    assert "org.example.editor" not in summary and "Editor" not in summary


def test_a_moment_the_policy_has_no_topic_for_is_held_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    sc, clock = build(calls)
    sc.set_awareness(AwarenessSettings(enabled=True))
    known = next(iter(MOMENT_TOPIC))
    unknown = [m for m in Moment if m not in MOMENT_TOPIC]
    offered = [MomentCandidate(m, clock(), 1.0) for m in [known, *unknown]]
    monkeypatch.setattr(sc.memory, "moments", lambda now: offered)
    seen: list[list[Moment]] = []
    original = sc.policy.set_context

    def record(now: float, moments: Any = (), front_app: Any = None) -> None:
        seen.append([m.moment for m in moments])
        original(now, moments, front_app)

    monkeypatch.setattr(sc.policy, "set_context", record)
    clock.advance(1.0)
    sc.tick()
    assert seen == [[known]]
