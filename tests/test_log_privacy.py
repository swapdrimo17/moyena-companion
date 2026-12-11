"""No biometric measurement may reach the log file.

The owner's rule: never store camera frames or biometric measurements. The
log file is stored, so everything the state engine and the perception side
log must be categorical. This runs a simulated session (baseline, fatigue,
break offers, camera off) through the real state controller, character
reactions and event bus, with logging set up at DEBUG by the app's own
``setup_logging`` into a temporary folder, and then reads the file back.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.__main__ import setup_logging
from moyena.app import create_qt_app
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.interpretation.presence import PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.engine import HumanStateEngine
from moyena.state.events import HumanStateUpdated
from moyena.state.evidence import _CAMERA_FIELDS, _Bucket
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import DecisionKind
from moyena.state.simulation import Generator, Kind, Phase, drive
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock

# A number followed by a unit of a body measurement, or a measured quantity.
MEASUREMENT = re.compile(
    r"\d\s*ms\b"  # blink durations
    r"|\d\s*/\s*min"  # blink rates
    r"|\d\s*min\b"  # how long someone was away
    r"|\d\s*(°|deg)"  # head pose
    r"|\b\d+ (eye closures|slow eye closures|long mouth openings|blinks)\b"
    r"|eyes measurable \d"
    r"|\b(ear|eye_openness|mouth_openness|pitch|yaw|roll)\s*[=:]\s*-?\d"
    r"|\b0\.\d{2,}"  # EAR-like ratios
    r"|(PerceptionObservation|FaceFeatures|HeadPose|EngineOutput|EvidenceSnapshot"
    r"|BaselineSnapshot|WindowEvidence)\(",  # a dumped event or snapshot
    re.IGNORECASE,
)


class ScriptedActivity:
    """Hands the controller the activity sample the simulation produced."""

    idle_available = True
    lock_available = True

    def __init__(self) -> None:
        self.next = ActivitySample(0.0, None, None)

    def sample(self) -> ActivitySample:
        return self.next


class Presenter:
    """Shows every other request, so both reaction log lines are written."""

    def __init__(self) -> None:
        self.calls = 0
        self.state = CharacterState.IDLE

    def _show(self) -> bool:
        self.calls += 1
        return self.calls % 2 == 0

    def greet(self) -> bool:
        return self._show()

    def suggest_break(self) -> bool:
        return self._show()

    def check_in(self) -> bool:  # Phase 5C check-ins
        return self._show()

    def next_deadline(self) -> float | None:
        return None


@pytest.fixture
def log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The app's logging setup at DEBUG, writing into ``tmp_path``; the
    test runner's own handlers are put back afterwards."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    root.handlers.clear()
    path = tmp_path / "logs" / "moyena.log"
    try:
        setup_logging("DEBUG", path)
        yield path
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def _file_text(path: Path) -> str:
    for handler in logging.getLogger().handlers:
        handler.flush()
    return "".join(p.read_text(encoding="utf-8") for p in sorted(path.parent.glob("moyena.log*")))


def _run_session(bus: EventBus) -> None:
    """Baseline, then fatigue-like behaviour long enough for a fatigue break
    offer, a time-on-task offer, then the camera turned off."""
    clock = FakeClock(0.0)
    activity = ScriptedActivity()
    controller = StateController(
        bus,
        activity_source=activity,
        sleep_detector=SleepDetector(monotonic=clock, inclusive=clock),
        policy_config=PolicyConfig(session_limit=1500.0, break_cooldown=0.0, retry_interval=0.0),
        clock=clock,
    )
    StateReactions(bus, Presenter(), policy=controller.engine.policy, clock=clock).attach()
    tracker = PresenceTracker(bus)
    tracker.attach()
    phases = [
        Phase(Kind.WORK, 900),
        Phase(Kind.FATIGUE, 900),
        Phase(Kind.WORK, 120, camera=False),
    ]
    camera = CameraState.DISABLED
    for kind, payload in Generator(phases):
        if kind == "obs":
            assert isinstance(payload, PerceptionObservation)
            bus.publish(payload)
        elif kind == "camera":
            assert isinstance(payload, CameraState)
            bus.publish(CameraStateChanged(camera, payload))
            camera = payload
        elif kind == "activity":
            assert isinstance(payload, ActivitySample)
            activity.next = payload
        elif kind == "tick":
            assert isinstance(payload, float)
            clock.now = payload
            controller.tick()
    tracker.detach()
    controller.stop()


def test_a_simulated_session_writes_no_measurement_to_the_log_file(log_file: Path) -> None:
    create_qt_app([])
    bus = EventBus()
    failed: set[type] = set()

    def fails_once(event: object) -> None:
        # A failing handler makes the bus log the event; it must not dump it.
        if type(event) not in failed:
            failed.add(type(event))
            raise RuntimeError("handler failed")

    bus.subscribe(PerceptionObservation, fails_once)
    bus.subscribe(HumanStateUpdated, fails_once)
    _run_session(bus)
    logging.getLogger("moyena.state").debug("debug line 12 ms, 0.287 EAR")
    text = _file_text(log_file)

    # The session exercised every path that used to leak.
    assert "State fatigue: insufficient -> low" in text
    assert "State fatigue: low -> elevated (" in text
    assert "Decision suggest_break: fatigue evidence elevated" in text
    assert "Decision suggest_break: active without a break" in text
    assert "Character: suggest_break (" in text
    assert "Character busy (idle); suggest_break not shown (" in text
    assert "failed for PerceptionObservation" in text
    assert "failed for HumanStateUpdated" in text
    # The file handler stays at INFO even when the app runs at DEBUG.
    assert logging.getLogger().level == logging.DEBUG
    assert " DEBUG " not in text and "debug line" not in text

    leaks = [line for line in text.splitlines() if MEASUREMENT.search(line)]
    assert leaks == []


def test_transitions_and_decisions_keep_details_for_the_diagnostics_only() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(eng, Generator([Phase(Kind.WORK, 900), Phase(Kind.FATIGUE, 900)])).outputs
    raised = next(
        o for o in out if any(t.startswith("fatigue: low -> elevated") for t in o.transitions)
    )
    logged = [t for t in raised.transitions if t.startswith("fatigue")]
    shown = [t for t in raised.transition_details if t.startswith("fatigue")]
    assert re.fullmatch(r"fatigue: low -> elevated \(\d indicators\)", logged[0])
    assert MEASUREMENT.search(shown[0])  # the diagnostics keep the evidence
    offers = [o.decision for o in out if o.decision.proactive]
    assert offers and all(not MEASUREMENT.search(d.reason) for d in offers)
    assert any(MEASUREMENT.search(d.detail) for d in offers)
    ledger = eng.policy.interactions.snapshot()
    reasons = [r.reason for r in (*ledger.open, *ledger.recent)]
    assert reasons and not any(MEASUREMENT.search(r) for r in reasons)


def test_a_greeting_logs_the_return_but_not_how_long_the_user_was_away() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    phases = [Phase(Kind.WORK, 300), Phase(Kind.AWAY, 600), Phase(Kind.WORK, 60)]
    out = drive(eng, Generator(phases)).outputs
    greets = [o.decision for o in out if o.decision.kind is DecisionKind.GREET]
    assert greets and all(d.reason.startswith("user back after being away") for d in greets)
    assert any(re.fullmatch(r"gone for \d+\.\d min", d.detail) for d in greets)


def test_every_way_the_camera_can_end_forgets_camera_data() -> None:
    keeps = {
        CameraState.ACTIVE,
        CameraState.STARTING,
        CameraState.AWAITING_PERMISSION,
        CameraState.RECONNECTING,
    }
    for state in set(CameraState) - keeps:
        eng = HumanStateEngine(activity_available=True, lock_available=True)
        run = drive(eng, Generator([Phase(Kind.WORK, 120)]))
        now = run.outputs[-1].state.timestamp
        assert eng.baseline.snapshot(now).open_ear_samples > 0
        eng.on_camera_state(state)
        assert eng.baseline.snapshot(now).open_ear_samples == 0, state


def test_turning_the_camera_off_forgets_camera_data_but_not_activity() -> None:
    assert set(_CAMERA_FIELDS) | {"second", "activity_known", "input_active"} == set(
        _Bucket.__slots__
    )
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    run = drive(eng, Generator([Phase(Kind.WORK, 600)]))
    now = run.outputs[-1].state.timestamp
    before = eng.evidence.snapshot(now).windows[300]
    assert eng.baseline.snapshot(now).open_ear_samples > 0
    assert before.blinks > 0 and before.activity_coverage > 0

    eng.on_camera_state(CameraState.DISABLED)
    after = eng.evidence.snapshot(now)
    w = after.windows[300]
    assert eng.baseline.snapshot(now).open_ear_samples == 0
    assert eng.baseline.snapshot(now).blink_minutes == 0
    assert (w.blinks, w.eye_known_seconds, w.camera_coverage, w.mean_pitch) == (0, 0.0, 0.0, None)
    assert after.last_visual_observation is None
    assert w.activity_coverage == before.activity_coverage  # idle-time evidence stays


def test_a_short_camera_glitch_keeps_the_baseline() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    run = drive(eng, Generator([Phase(Kind.WORK, 300)]))
    now = run.outputs[-1].state.timestamp
    samples = eng.baseline.snapshot(now).open_ear_samples
    eng.on_camera_state(CameraState.RECONNECTING)
    assert eng.baseline.snapshot(now).open_ear_samples == samples > 0


def test_time_on_task_break_offers_work_with_the_camera_turned_off() -> None:
    eng = HumanStateEngine(
        policy=BehaviourPolicy(PolicyConfig(session_limit=600.0)),
        activity_available=True,
        lock_available=True,
    )
    out = drive(
        eng, Generator([Phase(Kind.WORK, 300), Phase(Kind.WORK, 600, camera=False)])
    ).outputs
    offers = [o.decision for o in out if o.decision.proactive]
    assert [d.reason for d in offers] == ["active without a break"]
    assert offers[0].detail.startswith("active for 10 min")
