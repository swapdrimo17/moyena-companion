"""Phase 3 human-state engine: evidence, baseline, estimation, policy, engine.

Everything runs on synthetic inputs with explicit monotonic timestamps.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from moyena.character.interactions import InteractionOutcome
from moyena.interpretation.presence import Presence
from moyena.perception.events import PerceptionObservation
from moyena.perception.schema import CameraState, FaceFeatures, HeadPose, ObservationStatus
from moyena.perception.temporal import TemporalProcessor
from moyena.state.activity import (
    ActivitySample,
    NullActivitySource,
    SleepDetector,
    SystemEvent,
    SystemEventKind,
)
from moyena.state.baseline import BaselineConfig, BaselineStatus, PersonalBaseline
from moyena.state.engine import EngineOutput, HumanStateEngine
from moyena.state.estimation import (
    ActivityEstimator,
    Context,
    FatigueEstimator,
    PresenceEstimator,
)
from moyena.state.evidence import EvidenceAggregator
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import (
    ActivityState,
    ComputerState,
    DecisionKind,
    Estimate,
    FatigueEvidence,
    GreetTrigger,
    HumanState,
    PresenceState,
    Reliability,
    SensorReport,
    SensorStatus,
)
from moyena.state.simulation import Generator, Kind, Phase, drive
from tests.conftest import per_kind_rules

S = ObservationStatus
DT = 0.05
T0 = 1000.0


def feats(ear: float = 0.30, pitch: float = -3.0, mouth: float = 0.03) -> FaceFeatures:
    return FaceFeatures(ear, ear, mouth, HeadPose(0.0, pitch, 0.0), 0.3, 0.9)


class Feed:
    """Valid observations through a real TemporalProcessor."""

    def __init__(self, sink: list[PerceptionObservation] | None = None) -> None:
        self.tp = TemporalProcessor()
        self.t = T0
        self.out: list[PerceptionObservation] = [] if sink is None else sink

    def valid(self, seconds: float, f: FaceFeatures | None = None) -> None:
        end = self.t + seconds
        while self.t < end - 1e-9:
            ff = f or feats()
            snap = self.tp.update(self.t, ff)
            self.out.append(PerceptionObservation(S.VALID, self.t, 1, ff, snap, quality=0.9))
            self.t += DT

    def status(self, status: ObservationStatus, seconds: float) -> None:
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.tp.interrupt()
            self.out.append(PerceptionObservation(status, self.t))
            self.t += DT

    def blink(self, closed: float = 0.15) -> None:
        self.valid(closed, feats(0.06))
        self.valid(0.5)


# -- evidence ------------------------------------------------------------------


def test_missing_frames_add_no_eye_evidence() -> None:
    agg = EvidenceAggregator()
    feed = Feed()
    feed.valid(10.0)
    feed.status(S.MISSING_FRAME, 40.0)
    for o in feed.out:
        agg.add_observation(o)
    w = agg.snapshot(feed.t).windows[60]
    assert w.eye_known_seconds == pytest.approx(10.0, abs=0.2)
    assert w.blink_rate is None  # 10 s of eye time is not enough for a 60 s rate
    assert w.eye_closed_share == pytest.approx(0.0)
    assert w.visual_coverage == pytest.approx(10.0 / 50.0, abs=0.02)


def test_blink_rate_uses_only_eye_measurable_time() -> None:
    agg = EvidenceAggregator()
    feed = Feed()
    feed.valid(0.5)
    for _ in range(10):
        feed.blink()
        feed.valid(2.35)
    feed.valid(29.0, feats(0.19, pitch=22.0))  # steep look down: eye state unknown
    for o in feed.out:
        agg.add_observation(o)
    w = agg.snapshot(feed.t).windows[60]
    assert w.blinks == 10
    assert w.eye_known_seconds == pytest.approx(30.5, abs=1.0)
    assert w.blink_rate == pytest.approx(10 * 60 / w.eye_known_seconds, rel=1e-6)
    assert w.looking_down_share == pytest.approx(0.49, abs=0.05)


def test_long_mouth_opening_is_counted_once() -> None:
    agg = EvidenceAggregator()
    feed = Feed()
    feed.valid(1.0)
    feed.valid(4.0, feats(mouth=0.5))
    feed.valid(1.0)
    for o in feed.out:
        agg.add_observation(o)
    assert agg.snapshot(feed.t).windows[15].long_mouth_openings == 1


def test_windows_are_bounded() -> None:
    agg = EvidenceAggregator()
    for i in range(3600):
        agg.add_activity(ActivitySample(T0 + i, 0.0, False))
    assert len(agg._buckets) <= 300
    w = agg.snapshot(T0 + 3599).windows[300]
    assert w.input_active_share == pytest.approx(1.0)
    assert w.activity_coverage == pytest.approx(1.0, abs=0.01)


def test_unknown_activity_is_not_inactivity() -> None:
    agg = EvidenceAggregator()
    for i in range(60):
        agg.add_activity(ActivitySample(T0 + i, None, None))
    snap = agg.snapshot(T0 + 59)
    assert snap.seconds_since_input is None
    assert snap.windows[60].input_active_share is None


# -- baseline ------------------------------------------------------------------


def test_baseline_learns_only_from_reliable_open_eyes_and_resets() -> None:
    b = PersonalBaseline(BaselineConfig(open_ear_min=50))
    feed = Feed()
    feed.valid(5.0, feats(0.19, pitch=25.0))  # pose-gated: not learned
    for o in feed.out:
        b.add_observation(o)
    assert b.snapshot(feed.t).open_ear_samples == 0
    feed.out.clear()
    feed.valid(20.0, feats(0.31))
    for o in feed.out:
        b.add_observation(o)
    snap = b.snapshot(feed.t)
    assert snap.open_ear == pytest.approx(0.31, abs=1e-6)
    b.reset()
    assert b.snapshot(feed.t).status is BaselineStatus.EMPTY


def test_baseline_freezes_after_a_prolonged_closure() -> None:
    b = PersonalBaseline()
    feed = Feed()
    feed.valid(2.0)
    feed.valid(2.0, feats(0.05))
    feed.valid(1.0, feats(0.29))
    for o in feed.out:
        b.add_observation(o)
    snap = b.snapshot(feed.t)
    assert snap.frozen_reason is not None
    count = snap.open_ear_samples
    feed.out.clear()
    feed.valid(3.0)
    for o in feed.out:
        b.add_observation(o)
    assert b.snapshot(feed.t).open_ear_samples == count  # still frozen


def test_baseline_package_never_writes_files() -> None:
    root = Path(__file__).parents[1] / "src" / "moyena" / "state"
    for path in root.glob("*.py"):
        text = path.read_text()
        for word in ("open(", "write_text", "write_bytes", "pickle", "shelve", "sqlite"):
            assert word not in text, f"{path.name} contains {word}"


# -- estimation ------------------------------------------------------------------


def ctx(
    now: float,
    *,
    idle: float | None = 2.0,
    camera: SensorStatus = SensorStatus.DISABLED,
    presence: Presence = Presence.DISABLED,
    locked: bool | None = False,
    agg: EvidenceAggregator | None = None,
) -> Context:
    agg = agg or EvidenceAggregator()
    if idle is not None:
        agg.add_activity(ActivitySample(now, idle, locked))
    return Context(
        now=now,
        evidence=agg.snapshot(now),
        baseline=PersonalBaseline().snapshot(now),
        camera=camera,
        camera_presence=presence,
        activity_sensor=SensorStatus.AVAILABLE if idle is not None else SensorStatus.UNAVAILABLE,
        screen_locked=locked,
        seconds_since_wake=None,
    )


def test_presence_from_input_without_camera() -> None:
    p = PresenceEstimator()
    est = p.update(ctx(T0, idle=1.0))
    assert est.state == "present" and est.reliability is Reliability.HIGH
    assert "input" in est.evidence[0]


def test_lock_and_long_idle_make_presence_unknown_never_absent() -> None:
    """Phase 3.1: only the camera can say the user left. A locked screen or a
    long idle stretch means the computer is unavailable or unused, not that
    the person is gone."""
    p = PresenceEstimator()
    p.update(ctx(T0, idle=1.0))
    states = {p.update(ctx(T0 + i, idle=1.0 + i, locked=True)).state for i in range(1, 3600, 10)}
    assert states == {"present", "unknown"}
    est = p.update(ctx(T0 + 3600, idle=3600.0, locked=True))
    assert est.abstain_reason is not None and "screen locked" in est.abstain_reason
    q = PresenceEstimator()
    q.update(ctx(T0, idle=1.0))
    for i in range(1, 3600):
        est = q.update(ctx(T0 + i, idle=1.0 + i))
        assert est.state != "absent"
    assert est.state == "unknown"
    assert est.abstain_reason is not None and "reading or away" in est.abstain_reason


def test_obstructed_camera_never_makes_presence_absent() -> None:
    p = PresenceEstimator()
    for i in range(300):
        est = p.update(
            ctx(T0 + i, idle=None, camera=SensorStatus.OBSTRUCTED, presence=Presence.OBSTRUCTED)
        )
    assert est.state == "unknown"


def test_activity_hysteresis_and_missing_sensor() -> None:
    a = ActivityEstimator()
    assert a.update(ctx(T0, idle=1.0)).state == "active"
    assert a.update(ctx(T0 + 1, idle=90.0)).state == "active"  # inside the band
    assert a.update(ctx(T0 + 2, idle=130.0)).state == "idle"
    assert a.update(ctx(T0 + 3, idle=90.0)).state == "idle"  # still inside the band
    assert a.update(ctx(T0 + 4, idle=10.0)).state == "active"
    est = ActivityEstimator().update(ctx(T0, idle=None))
    assert est.state == "unknown" and est.abstain_reason


def test_fatigue_abstains_without_camera() -> None:
    est = FatigueEstimator().update(ctx(T0))
    assert est.state == "insufficient"
    assert est.abstain_reason is not None and "camera disabled" in est.abstain_reason


# -- policy ----------------------------------------------------------------------


def estimate(dim: str, state: str, now: float, since: float) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def human(  # noqa: PLR0917 (test helper with defaults)
    now: float,
    presence: str = "present",
    psince: float = 0.0,
    activity: str = "active",
    fatigue: str = "insufficient",
    fsince: float = 0.0,
) -> HumanState:
    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        estimate("presence", presence, now, psince),
        estimate("activity", activity, now, now),
        estimate("fatigue", fatigue, now, fsince),
        sensors,
        now,
    )


def test_greets_once_after_a_confirmed_return() -> None:
    pol = BehaviourPolicy()
    pol.decide(human(T0, "present", T0))
    pol.decide(human(T0 + 10, "absent", T0 + 10, "idle"))
    d = pol.decide(human(T0 + 200, "present", T0 + 200))
    assert d.kind is DecisionKind.GREET
    assert pol.decide(human(T0 + 201, "present", T0 + 200)).kind is DecisionKind.NONE


def test_short_absence_and_cooldown_suppress_greeting() -> None:
    pol = BehaviourPolicy()
    pol.decide(human(T0, "absent", T0, "idle"))
    d = pol.decide(human(T0 + 20, "present", T0 + 20))
    assert d.kind is DecisionKind.NONE and "away only" in d.suppressed[0]
    pol.decide(human(T0 + 30, "absent", T0 + 30, "idle"))
    d = pol.decide(human(T0 + 200, "present", T0 + 200))
    assert d.kind is DecisionKind.GREET and d.request_id is not None
    # Phase 4: the cooldown starts when the greeting is shown, not when decided.
    assert pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, T0 + 200)
    pol.decide(human(T0 + 210, "absent", T0 + 210, "idle"))
    d = pol.decide(human(T0 + 400, "present", T0 + 400))
    assert d.kind is DecisionKind.NONE and "cooldown" in d.suppressed[0]


def test_quiet_mode_suppresses_everything_proactive() -> None:
    pol = BehaviourPolicy()
    pol.set_quiet(True)
    pol.decide(human(T0, "absent", T0, "idle"))
    d = pol.decide(human(T0 + 300, "present", T0 + 300))
    assert d.kind is DecisionKind.NONE and "quiet mode" in d.suppressed[0]
    d = pol.decide(human(T0 + 600, fatigue="elevated", fsince=T0 + 300))
    assert d.kind is DecisionKind.NONE and any("quiet mode" in s for s in d.suppressed)


def test_break_needs_sustained_evidence_and_respects_dismissal() -> None:
    pol = BehaviourPolicy(PolicyConfig(fatigue_min_duration=120))
    assert pol.decide(human(T0 + 60, fatigue="elevated", fsince=T0)).kind is DecisionKind.NONE
    d = pol.decide(human(T0 + 130, fatigue="elevated", fsince=T0))
    assert d.kind is DecisionKind.SUGGEST_BREAK
    # Same episode never suggested twice.
    d = pol.decide(human(T0 + 4000, fatigue="elevated", fsince=T0))
    assert d.kind is DecisionKind.NONE and "already suggested" in d.suppressed[0]
    pol.dismiss(T0 + 4000)
    d = pol.decide(human(T0 + 4200, fatigue="elevated", fsince=T0 + 4000))
    assert d.kind is DecisionKind.NONE and "dismissed" in d.suppressed[0]


def test_long_session_offers_one_break_and_a_real_pause_resets_it() -> None:
    pol = BehaviourPolicy(PolicyConfig(session_limit=600, break_resets_session=120))
    kinds = [pol.decide(human(T0 + i)).kind for i in range(0, 1300, 10)]
    assert kinds.count(DecisionKind.SUGGEST_BREAK) == 1
    for i in range(1300, 1500, 10):
        pol.decide(human(T0 + i, activity="idle"))
    assert pol.session_seconds(T0 + 1500) == 0.0


def test_idle_or_away_means_stay_quiet() -> None:
    pol = BehaviourPolicy()
    assert pol.decide(human(T0, activity="idle")).kind is DecisionKind.STAY_QUIET
    assert pol.decide(human(T0 + 1, "absent", T0 + 1, "idle")).kind is DecisionKind.STAY_QUIET


# -- engine on simulated sequences ---------------------------------------------


def run(phases: list[Phase], *, activity_available: bool) -> list[EngineOutput]:
    eng = HumanStateEngine(activity_available=activity_available)
    return drive(eng, Generator(phases, activity_sensor=activity_available)).outputs


def test_camera_off_operation_still_tracks_presence_and_activity() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 120, camera=False),
                Phase(Kind.LOCKED, 400, camera=False),
                Phase(Kind.WORK, 60, camera=False),
            ]
        ),
    ).outputs
    assert out[100].state.presence.state == "present"
    assert out[100].state.activity.state == "active"
    assert out[100].state.fatigue.state == "insufficient"
    assert out[100].state.sensors.camera is SensorStatus.DISABLED
    locked = out[300].state
    assert locked.presence.state == "unknown"  # locked is not proof of leaving
    assert locked.activity.state == "idle"
    assert locked.computer is not None and locked.computer.state == ComputerState.LOCKED.value
    greets = [o for o in out if o.decision.kind is DecisionKind.GREET]
    assert len(greets) == 1 and greets[0].state.timestamp >= T0 + 520
    assert greets[0].decision.trigger is GreetTrigger.SESSION_RESUMED


def test_short_lock_is_not_greeted() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 120, camera=False),
                Phase(Kind.LOCKED, 120, camera=False),
                Phase(Kind.WORK, 60, camera=False),
            ]
        ),
    ).outputs
    assert not any(o.decision.kind is DecisionKind.GREET for o in out)
    assert any("computer unavailable only" in x for o in out for x in o.decision.suppressed)


def test_reading_without_typing_is_never_greeted() -> None:
    """Long reading with the camera off: presence goes unknown, then input
    returns. That is not a return from anywhere."""
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 120, camera=False),
                Phase(Kind.READING, 1500, camera=False),
                Phase(Kind.WORK, 120, camera=False),
                Phase(Kind.READING, 1500, camera=False),
                Phase(Kind.WORK, 120, camera=False),
            ]
        ),
    ).outputs
    assert not any(o.decision.kind is DecisionKind.GREET for o in out)
    assert not any(o.state.presence.state == "absent" for o in out)


def test_visual_return_is_greeted_with_its_own_trigger() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 120),
                Phase(Kind.AWAY, 300),
                Phase(Kind.WORK, 60),
            ]
        ),
    ).outputs
    greets = [o.decision for o in out if o.decision.kind is DecisionKind.GREET]
    assert len(greets) == 1 and greets[0].trigger is GreetTrigger.VISUAL_RETURN


def test_sleep_is_recorded_as_a_computer_state() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 60, camera=False),
                Phase(Kind.SLEEP, 1800),
                Phase(Kind.WORK, 60, camera=False),
            ]
        ),
    ).outputs
    log = [t for o in out for t in o.transitions]
    assert any("asleep for 30.0 min" in t for t in log)
    woke = next(o for o in out if any("asleep" in t for t in o.transitions))
    assert woke.state.computer is not None
    assert woke.state.computer.state == ComputerState.AVAILABLE.value
    assert woke.state.computer.transition_reason is not None
    assert woke.state.computer.transition_reason.startswith("sleeping -> available")


def test_tracking_dropouts_cause_no_transitions_or_alerts() -> None:
    steady = run([Phase(Kind.WORK, 600)], activity_available=True)
    noisy = run([Phase(Kind.WORK, 600, dropout=0.3)], activity_available=True)
    for out in (steady, noisy):
        changes = [t for o in out for t in o.transitions]
        assert not any("presence" in c for c in changes)
        assert not any(o.decision.proactive for o in out)


def test_without_activity_sensor_activity_is_unknown_not_idle() -> None:
    out = run([Phase(Kind.WORK, 120)], activity_available=False)
    last = out[-1].state
    assert last.activity.state == "unknown"
    assert last.presence.state == "present"  # camera still works


def test_sustained_fatigue_like_sequence_raises_evidence_and_one_break() -> None:
    eng = HumanStateEngine(activity_available=True)
    out = drive(eng, Generator([Phase(Kind.WORK, 900), Phase(Kind.FATIGUE, 900)])).outputs
    normal = out[:900]
    assert all(o.state.fatigue.state != "elevated" for o in normal)
    elevated = [o for o in out[900:] if o.state.fatigue.state == "elevated"]
    assert elevated, "fatigue-like behaviour should eventually be reported"
    assert len(elevated[0].state.fatigue.evidence) >= 2  # never a single indicator
    breaks = [o for o in out if o.decision.kind is DecisionKind.SUGGEST_BREAK]
    assert len(breaks) == 1


def test_single_prolonged_closure_does_not_raise_fatigue() -> None:
    eng = HumanStateEngine(activity_available=True)
    gen = Generator([Phase(Kind.WORK, 600)])
    items: list[tuple[str, object]] = list(gen)
    # Inject one 3 s closure into the stream at t = +400 s.
    tp = TemporalProcessor()
    start = gen.start + 400
    extra: list[tuple[str, object]] = []
    for i in range(80):
        t = start + i * 0.05
        f = feats(0.06 if 10 <= i < 70 else 0.30)
        extra.append(("obs", PerceptionObservation(S.VALID, t, 1, f, tp.update(t, f), 0.9)))

    def when(item: tuple[str, object]) -> float:
        p = item[1]
        if isinstance(p, float):
            return p
        return float(getattr(p, "timestamp", getattr(p, "t", 0.0)))

    merged = sorted(items + extra, key=when)
    out = drive(eng, iter(merged)).outputs
    assert all(o.state.fatigue.state != "elevated" for o in out)


def test_sleep_is_a_discontinuity_and_wake_can_greet() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 120, camera=False),
                Phase(Kind.LOCKED, 30, camera=False),
                Phase(Kind.SLEEP, 3600),
                Phase(Kind.WORK, 60, camera=False),
            ]
        ),
    ).outputs
    assert any(e.kind is SystemEventKind.WOKE for e in eng.events)
    greets = [o.decision for o in out if o.decision.kind is DecisionKind.GREET]
    assert len(greets) == 1 and greets[0].trigger is GreetTrigger.SESSION_RESUMED


def test_reset_baseline() -> None:
    eng = HumanStateEngine()
    drive(eng, Generator([Phase(Kind.WORK, 200)]))
    assert eng.baseline.snapshot(0).status is not BaselineStatus.EMPTY
    eng.reset_baseline()
    assert eng.baseline.snapshot(0).status is BaselineStatus.EMPTY


# -- sensors and layering --------------------------------------------------------


def test_sleep_detector() -> None:
    mono = [0.0]
    wall = [0.0]
    d = SleepDetector(monotonic=lambda: mono[0], inclusive=lambda: wall[0])
    assert d.poll() is None
    mono[0], wall[0] = 1.0, 1.0
    assert d.poll() is None
    mono[0], wall[0] = 2.0, 602.0  # slept ten minutes
    event = d.poll()
    assert event is not None and event.kind is SystemEventKind.WOKE
    assert event.seconds == pytest.approx(600.0)


def test_null_activity_source_reports_unknown() -> None:
    s = NullActivitySource(lambda: 5.0)
    assert not s.idle_available
    assert s.sample() == ActivitySample(5.0, None, None)


def test_state_engine_has_no_qt_dependency() -> None:
    code = (
        "import sys, moyena.state.engine, moyena.state.simulation, moyena.state.activity;"
        "print(any(m.startswith('PySide6') for m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.strip() == "False"


def test_system_events_are_kept_bounded() -> None:
    eng = HumanStateEngine()
    for i in range(100):
        eng.on_system(SystemEvent(SystemEventKind.APP_SHOWN, float(i)))
    assert len(eng.events) == 20


def test_enum_values_match_state_strings() -> None:
    assert {p.value for p in PresenceState} == {"present", "absent", "unknown"}
    assert {a.value for a in ActivityState} == {"active", "idle", "unknown"}
    assert {f.value for f in FatigueEvidence} == {"insufficient", "low", "elevated"}
    assert CameraState.ACTIVE.value == "active"


def test_break_reminder_can_be_turned_off_and_its_interval_set() -> None:
    def offers(policy: BehaviourPolicy) -> int:
        eng = HumanStateEngine(policy=policy, activity_available=True, lock_available=True)
        out = drive(eng, Generator([Phase(Kind.WORK, 2700, camera=False)])).outputs
        return sum(o.decision.kind is DecisionKind.SUGGEST_BREAK for o in out)

    assert offers(BehaviourPolicy()) == 0  # 45 min < default 60
    short = BehaviourPolicy()
    short.set_session_reminder(True, 30)
    assert offers(short) == 1
    off = BehaviourPolicy()
    off.set_session_reminder(False, 30)
    assert offers(off) == 0


def test_looking_down_share_counts_positive_pitch_only() -> None:
    """Measured on the Mac: head down reads as positive pitch (Phase 2.1)."""
    agg = EvidenceAggregator()
    feed = Feed()
    feed.valid(20.0, feats(pitch=8.0))  # above +5: looking down
    feed.valid(20.0, feats(pitch=-20.0))  # head up: not looking down
    feed.valid(20.0, feats(pitch=3.0))  # neutral
    for o in feed.out:
        agg.add_observation(o)
    w = agg.snapshot(feed.t).windows[60]
    assert w.looking_down_share == pytest.approx(1 / 3, abs=0.05)


def test_short_pause_in_input_keeps_presence_without_camera() -> None:
    """Phase 3.1 churn study: with the camera off, presence holds for 120 s
    without input before it becomes unknown (was 30 s), and never absent."""
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator([Phase(Kind.WORK, 120, camera=False), Phase(Kind.READING, 400, camera=False)]),
    ).outputs
    reading = [o for o in out if o.state.timestamp - out[0].state.timestamp > 120]
    first_unknown = next(o for o in reading if o.state.presence.state == "unknown")
    gap = first_unknown.state.timestamp - out[0].state.timestamp - 120
    assert gap >= 120  # never sooner than the dwell; the simulated reader scrolls now and then
    assert not any(o.state.presence.state == "absent" for o in out)


def test_phase31_fatigue_timing_defaults() -> None:
    from moyena.state.estimation import FatigueConfig  # noqa: PLC0415

    assert FatigueConfig().raise_after == 30.0
    assert PolicyConfig().fatigue_min_duration == 60.0


def test_sleep_while_locked_as_measured_on_the_mac() -> None:
    """Phase 3.1 Mac run: locked 4 min with an 81 s sleep inside. The wake is
    recorded (sleeping, then locked), and with lock + sleep under 5 min there
    is no greeting on unlock."""
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(
        eng,
        Generator(
            [
                Phase(Kind.WORK, 120, camera=False),
                Phase(Kind.LOCKED, 60, camera=False),
                Phase(Kind.SLEEP, 81),
                Phase(Kind.LOCKED, 100, camera=False),
                Phase(Kind.WORK, 60, camera=False),
            ]
        ),
    ).outputs
    log = [t for o in out for t in o.transitions]
    assert any("asleep for 1.4 min" in t or "asleep for 1.3 min" in t for t in log)
    woke = next(o for o in out if any("asleep" in t for t in o.transitions))
    assert woke.state.computer is not None
    assert woke.state.computer.transition_reason is not None
    assert woke.state.computer.transition_reason.startswith("sleeping -> locked")
    assert not any(o.decision.kind is DecisionKind.GREET for o in out)
    assert not any(o.state.presence.state == "absent" for o in out)


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
