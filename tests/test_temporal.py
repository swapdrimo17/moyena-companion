from __future__ import annotations

import pytest

from moyena.perception.features import extract_features
from moyena.perception.schema import FaceFeatures
from moyena.perception.temporal import (
    ClosureKind,
    EyeState,
    TemporalConfig,
    TemporalProcessor,
    TemporalSnapshot,
)
from tests.synthetic import HEIGHT, WIDTH, make_face

DT = 1 / 30


def feats(ear: float = 0.30, mouth: float = 0.02) -> FaceFeatures:
    return extract_features(make_face(ear=ear, mouth=mouth), WIDTH, HEIGHT)


OPEN, CLOSED = feats(0.30), feats(0.08)


def run(
    tp: TemporalProcessor, t: float, f: FaceFeatures, seconds: float
) -> tuple[float, TemporalSnapshot]:
    snap = tp.update(t, f)
    end = t + seconds
    while t + DT <= end + 1e-9:
        t += DT
        snap = tp.update(t, f)
    return t, snap


def test_normal_blinks_are_counted_with_duration() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    for _ in range(3):
        t, _ = run(tp, t + DT, CLOSED, 0.1)
        t, snap = run(tp, t + DT, OPEN, 1.0)
    assert snap.blink_count == 3
    assert snap.last_blink_duration == pytest.approx(0.1 + DT, abs=DT)
    assert not snap.eyes_closed
    assert snap.eye_closure_duration == 0.0


def test_blink_completes_on_the_reopening_sample_only() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 0.5)
    t, snap = run(tp, t + DT, CLOSED, 0.1)
    assert snap.eyes_closed and not snap.blink_completed
    snap = tp.update(t + DT, OPEN)
    assert snap.blink_completed
    assert not tp.update(t + 2 * DT, OPEN).blink_completed


def test_sustained_closure_grows_and_is_not_a_blink() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, snap = run(tp, t + DT, CLOSED, 2.0)
    assert snap.eyes_closed
    assert snap.eye_closure_duration == pytest.approx(2.0, abs=DT)
    _, snap = run(tp, t + DT, OPEN, 0.2)
    assert snap.blink_count == 0


def test_tracking_loss_resets_closure_legacy_bug() -> None:
    """Closed eyes, then the face disappears, then it comes back. The closure
    from before the loss must not continue, and must not count as anything."""
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, snap = run(tp, t + DT, CLOSED, 1.5)
    assert snap.eye_closure_duration > 1.0
    tp.interrupt()  # face lost
    snap = tp.update(t + 5.0, CLOSED)  # face back, eyes closed again
    assert snap.eye_closure_duration == 0.0
    snap = tp.update(t + 5.0 + DT, OPEN)
    # Its start was not seen, so it is not a blink either; nothing is counted.
    assert snap.blink_count == 0


def test_gap_between_valid_samples_breaks_continuity() -> None:
    tp = TemporalProcessor(TemporalConfig(max_gap=0.3))
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, _ = run(tp, t + DT, CLOSED, 1.0)
    snap = tp.update(t + 0.5, CLOSED)  # 0.5 s with no samples
    assert snap.eye_closure_duration == 0.0


def test_out_of_order_sample_breaks_continuity() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, CLOSED, 0.5)
    assert tp.update(t - 0.1, CLOSED).eye_closure_duration == 0.0


def test_hysteresis_ignores_noise_between_thresholds() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    # 0.22 is between close (0.65*0.30=0.195) and open (0.80*0.30=0.24) thresholds.
    for i in range(30):
        tp.update(t + (i + 1) * DT, feats(0.22 if i % 2 else 0.25))
    snap = tp.update(t + 31 * DT, OPEN)
    assert snap.blink_count == 0


def test_blink_rate_needs_enough_observed_time() -> None:
    tp = TemporalProcessor()
    t, snap = run(tp, 0.0, OPEN, 5.0)
    assert snap.blinks_per_minute is None
    for _ in range(4):  # 4 blinks in ~20 s of observation
        t, _ = run(tp, t + DT, CLOSED, 0.1)
        t, snap = run(tp, t + DT, OPEN, 4.0)
    assert snap.blinks_per_minute is not None
    assert snap.blinks_per_minute == pytest.approx(4 * 60 / t, rel=0.1)


def test_mouth_open_duration_with_hysteresis_and_reset() -> None:
    tp = TemporalProcessor()
    t, snap = run(tp, 0.0, feats(mouth=0.5), 1.0)
    assert snap.mouth_open
    assert snap.mouth_open_duration == pytest.approx(1.0, abs=DT)
    t, snap = run(tp, t + DT, feats(mouth=0.25), 0.2)  # between thresholds: still open
    assert snap.mouth_open
    tp.interrupt()
    assert not tp.update(t + DT, feats(mouth=0.25)).mouth_open


def test_baseline_adapts_and_reset_forgets_it() -> None:
    tp = TemporalProcessor()
    run(tp, 0.0, feats(0.36), 2.0)
    assert tp.baseline == pytest.approx(0.36, abs=1e-3)
    tp.reset()
    assert tp.baseline == TemporalConfig().default_baseline
    assert tp.update(0.0, OPEN).blink_count == 0


def test_closure_whose_start_was_not_seen_is_not_a_blink() -> None:
    """Seen on the Mac: eyes closing, face lost for 4 frames, face back with
    eyes still closed, then open. That half-seen closure must not count."""
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    tp.update(t + DT, CLOSED)
    tp.interrupt()
    t += 0.2
    t, snap = run(tp, t, CLOSED, 0.1)
    assert snap.eyes_closed  # still reported as closed, timed from reacquisition
    snap = tp.update(t + DT, OPEN)
    assert snap.blink_count == 0 and not snap.blink_completed
    t, _ = run(tp, t + 2 * DT, CLOSED, 0.1)  # a normal, fully seen blink afterwards
    assert tp.update(t + DT, OPEN).blink_count == 1


# -- Phase 2.1: closure categories (A3) ------------------------------------


def closure(seconds: float) -> TemporalSnapshot:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, _ = run(tp, t + DT, CLOSED, seconds - DT)
    return tp.update(t + DT, OPEN)


@pytest.mark.parametrize(
    ("seconds", "kind"),
    [
        (0.2, ClosureKind.BLINK),
        (0.5, ClosureKind.BLINK),
        (0.8, ClosureKind.SLOW),
        (1.0, ClosureKind.SLOW),
        (1.6, ClosureKind.PROLONGED),
        (4.0, ClosureKind.PROLONGED),
    ],
)
def test_completed_closures_are_categorised_with_their_duration(
    seconds: float, kind: ClosureKind
) -> None:
    snap = closure(seconds)
    (event,) = snap.closure_events
    assert event.kind is kind
    assert event.reason == "completed"
    assert event.duration == pytest.approx(seconds, abs=1e-6)
    assert snap.blink_count == (1 if kind is ClosureKind.BLINK else 0)
    assert snap.slow_closure_count == (1 if kind is ClosureKind.SLOW else 0)
    assert snap.prolonged_closure_count == (1 if kind is ClosureKind.PROLONGED else 0)


def test_interrupted_closure_is_unknown_with_observed_duration() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, _ = run(tp, t + DT, CLOSED, 0.3)
    tp.interrupt()
    snap = tp.update(t + 1.0, OPEN)
    (event,) = snap.closure_events
    assert event.kind is ClosureKind.UNKNOWN
    assert event.reason == "tracking lost"
    assert event.duration == pytest.approx(0.3, abs=DT)
    assert snap.blink_count == 0 and snap.unknown_closure_count == 1


def test_closure_events_are_reported_once() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, _ = run(tp, t + DT, CLOSED, 0.1)
    assert len(tp.update(t + DT, OPEN).closure_events) == 1
    assert tp.update(t + 2 * DT, OPEN).closure_events == ()


def test_reset_clears_counts_and_pending_events() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    run(tp, t + DT, CLOSED, 0.3)
    tp.reset()
    snap = tp.update(0.0, OPEN)
    assert snap.closure_events == () and snap.unknown_closure_count == 0


# -- Phase 2.1: head-pose gate (A1) ----------------------------------------


def posed(ear: float, pitch: float = 0.0, yaw: float = 0.0) -> FaceFeatures:
    return extract_features(make_face(ear=ear, pitch=pitch, yaw=yaw), WIDTH, HEIGHT)


def test_looking_down_with_low_ear_is_unknown_not_closed() -> None:
    """A steep downward tilt (beyond the gate) with low EAR is UNKNOWN."""
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 2.0)
    t, snap = run(tp, t + DT, posed(0.12, pitch=20.0), 5.0)
    assert snap.eye_state is EyeState.UNKNOWN
    assert snap.eye_state_reason is not None and "looking down" in snap.eye_state_reason
    assert not snap.eyes_closed and snap.eye_closure_duration == 0.0
    snap = tp.update(t + DT, OPEN)
    assert snap.blink_count + snap.prolonged_closure_count + snap.unknown_closure_count == 0


def test_turning_away_mid_closure_ends_it_as_unknown() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, _ = run(tp, t + DT, CLOSED, 0.2)
    snap = tp.update(t + DT, posed(0.08, yaw=40.0))
    (event,) = snap.closure_events
    assert event.kind is ClosureKind.UNKNOWN and event.reason == "head pose"
    assert snap.eye_state is EyeState.UNKNOWN


def test_gate_has_hysteresis() -> None:
    tp = TemporalProcessor()  # gate at +15 (looking down), release at +12
    t, _ = run(tp, 0.0, OPEN, 1.0)
    assert tp.update(t + DT, posed(0.3, pitch=14.0)).eye_state is EyeState.OPEN
    assert tp.update(t + 2 * DT, posed(0.3, pitch=16.0)).eye_state is EyeState.UNKNOWN
    assert tp.update(t + 3 * DT, posed(0.3, pitch=13.0)).eye_state is EyeState.UNKNOWN
    assert tp.update(t + 4 * DT, posed(0.3, pitch=11.0)).eye_state is EyeState.OPEN


def test_looking_at_keyboard_is_not_a_closure() -> None:
    """Real Phase 2.1 data: keyboard EAR ~0.15-0.20 at pitch +2..+12 (open ~0.29)."""
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, posed(0.29, pitch=-2.0), 3.0)
    t, snap = run(tp, t + DT, posed(0.16, pitch=8.0), 5.0)
    assert snap.eye_state is EyeState.OPEN
    assert snap.prolonged_closure_count == snap.slow_closure_count == 0


def test_pitch_up_does_not_gate() -> None:
    """Negative pitch (head up on the measured camera) is not 'looking down'."""
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    assert tp.update(t + DT, posed(0.3, pitch=-20.0)).eye_state is EyeState.OPEN


def test_blink_after_looking_back_up_needs_an_open_sample_first() -> None:
    tp = TemporalProcessor()
    t, _ = run(tp, 0.0, OPEN, 1.0)
    t, _ = run(tp, t + DT, posed(0.10, pitch=25.0), 1.0)
    t, _ = run(tp, t + DT, CLOSED, 0.1)  # pose back, eyes low: start not seen
    snap = tp.update(t + DT, OPEN)
    assert snap.blink_count == 0
    assert [e.reason for e in snap.closure_events] == ["start not observed"]


def test_gated_time_does_not_count_towards_blink_rate() -> None:
    tp = TemporalProcessor()
    _, snap = run(tp, 0.0, posed(0.3, pitch=30.0), 20.0)
    assert snap.blinks_per_minute is None


def test_gate_can_be_disabled() -> None:
    tp = TemporalProcessor(TemporalConfig(eye_gate_pitch_down=None, eye_gate_yaw=None))
    t, _ = run(tp, 0.0, OPEN, 1.0)
    _, snap = run(tp, t + DT, posed(0.05, pitch=20.0), 1.0)
    assert snap.eye_state is EyeState.CLOSED


def test_raw_ear_is_kept_when_eye_state_is_unknown() -> None:
    f = posed(0.12, pitch=20.0)
    assert f.eye_openness == pytest.approx(0.12, abs=1e-3)
