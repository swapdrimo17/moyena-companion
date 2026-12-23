"""Rule-based, interpretable human-state estimation in separate dimensions.

Presence, activity and fatigue evidence are estimated independently; nothing
forces them into one mutually exclusive state. Every rule below is written so
that a person can read the estimate's ``evidence`` and see why it holds.

Principles:
* Missing sensors abstain; they never count as evidence about the user.
* A state must hold for a minimum time before it is reported (hysteresis),
  and strong evidence (keyboard or mouse input) beats weak evidence.
* Fatigue evidence needs several independent indicators at once, sustained
  for a minimum time. No single blink, closure, mouth opening or idle period
  can raise it. It describes evidence, not a diagnosis.
* Every verdict also carries a categorical ``summary`` (no measurements), so
  a transition can be logged without any biometric number in it. The facts
  with their numbers stay in ``evidence`` and ``transition_detail``, for the
  on-screen diagnostics only.
"""

from __future__ import annotations

from dataclasses import dataclass

from moyena.interpretation.presence import Presence
from moyena.state.baseline import BaselineSnapshot, BaselineStatus
from moyena.state.evidence import EvidenceSnapshot
from moyena.state.schema import (
    ActivityState,
    ComputerState,
    Estimate,
    FatigueEvidence,
    PresenceState,
    Reliability,
    SensorStatus,
)


@dataclass(frozen=True, slots=True)
class Context:
    """Everything an estimator may look at for one tick."""

    now: float
    evidence: EvidenceSnapshot
    baseline: BaselineSnapshot
    camera: SensorStatus
    camera_presence: Presence  # debounced camera-only presence
    activity_sensor: SensorStatus
    screen_locked: bool | None
    seconds_since_wake: float | None  # None if no sleep seen this session
    display_kept_awake: bool | None = None
    mic_in_use: bool | None = None
    display_asleep: bool | None = None


@dataclass(frozen=True, slots=True)
class _Verdict:
    state: str
    evidence: tuple[str, ...]
    reliability: Reliability
    coverage: float
    abstain: str | None = None
    summary: str = ""  # categorical, no measurements: the loggable "why"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


class _Tracked:
    """Holds a dimension's current state, when it began and why it changed."""

    def __init__(self, dimension: str, initial: str) -> None:
        self.dimension = dimension
        self.state = initial
        self.since: float | None = None
        self.reason: str | None = None  # categorical; safe to log
        self.detail: str | None = None  # with the facts and numbers; never logged
        self._candidate: str | None = None
        self._candidate_since = 0.0

    def propose(self, now: float, v: _Verdict, dwell: float) -> Estimate:
        """Adopt ``v.state`` once it has been proposed continuously for ``dwell``."""
        if self.since is None:
            self.since = now
        if v.state == self.state:
            self._candidate = None
        else:
            if self._candidate != v.state:
                self._candidate, self._candidate_since = v.state, now
            if now - self._candidate_since >= dwell:
                change = f"{self.state} -> {v.state}"
                self.reason = f"{change} ({v.summary})" if v.summary else change
                self.detail = f"{change}: " + ("; ".join(v.evidence) or v.abstain or "no evidence")
                self.state, self.since, self._candidate = v.state, now, None
        current = v if v.state == self.state else None
        return Estimate(
            dimension=self.dimension,
            state=self.state,
            evidence=current.evidence if current else (f"holding; {v.state} pending",),
            coverage=v.coverage,
            reliability=current.reliability if current else Reliability.LOW,
            timestamp=now,
            since=self.since,
            abstain_reason=current.abstain if current else None,
            transition_reason=self.reason,
            transition_detail=self.detail,
        )


# -- presence ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PresenceConfig:
    """Physical presence only. Computer activity is a separate dimension.

    Only the camera can say that someone has left. Inactivity, a locked screen
    or a sleeping computer make presence UNKNOWN, never ABSENT (Phase 3.1).
    """

    input_present: float = 5.0  # input this recent means someone is at the computer
    camera_absent_idle: float = 30.0  # camera "away" counts only without recent input
    leave_dwell: float = 5.0  # PRESENT -> ABSENT must hold this long
    present_to_unknown_dwell: float = 120.0  # PRESENT -> UNKNOWN (reading); Phase 3.1 study
    absent_to_unknown_dwell: float = 30.0  # ABSENT -> UNKNOWN (camera turned off)


class PresenceEstimator:
    def __init__(self, config: PresenceConfig | None = None) -> None:
        self.config = config or PresenceConfig()
        self._t = _Tracked("presence", PresenceState.UNKNOWN.value)

    @property
    def state(self) -> PresenceState:
        return PresenceState(self._t.state)

    def reset(self) -> None:
        self._t = _Tracked("presence", PresenceState.UNKNOWN.value)

    def forget_camera(self, ctx: Context) -> Estimate:
        """The camera ended (``ctx`` has no camera). Whatever it said goes at
        once, without the usual hold: a face in view no longer keeps the user
        PRESENT, and only the camera can say ABSENT. Presence becomes what
        keyboard and mouse input alone say now, with a categorical reason and
        no evidence text; the next ``update`` carries on from there."""
        old, v = self._t.state, self._verdict(ctx)
        if self._t.since is None:  # never estimated: nothing to forget
            return Estimate("presence", old, (), 0.0, Reliability.LOW, ctx.now, ctx.now)
        t = _Tracked("presence", v.state)
        if v.state != old:
            t.since = ctx.now
            t.reason = f"{old} -> {v.state} (camera off)"
        else:
            t.since = self._t.since
            # Whatever reason it had may have been the camera's.
            kept = self._t.reason
            if kept is not None and not kept.endswith("(camera off)"):
                kept = f"{old} (camera off)"
            t.reason = kept
        t.detail = t.reason  # categorical either way
        self._t = t
        return Estimate(
            dimension="presence",
            state=v.state,
            evidence=(),
            coverage=0.0,
            reliability=v.reliability,
            timestamp=ctx.now,
            since=t.since,
            abstain_reason="camera off" if v.abstain else None,
            transition_reason=t.reason,
            transition_detail=t.detail,
        )

    def _verdict(self, ctx: Context) -> _Verdict:
        c = self.config
        idle = ctx.evidence.seconds_since_input
        w15 = ctx.evidence.windows[15]
        coverage = max(w15.face_seen_coverage, w15.activity_coverage)
        if not ctx.screen_locked and idle is not None and idle <= c.input_present:
            fact = f"keyboard/mouse input {idle:.0f} s ago"
            return _Verdict("present", (fact,), Reliability.HIGH, coverage, summary="recent input")
        if ctx.camera_presence is Presence.PRESENT:
            rel = Reliability.HIGH if w15.face_seen_coverage >= 0.5 else Reliability.MEDIUM
            return _Verdict("present", ("face in view",), rel, coverage, summary="face in view")
        if ctx.camera_presence is Presence.ABSENT and (
            idle is None or idle >= c.camera_absent_idle
        ):
            facts = ["no face in view"]
            if idle is not None:
                facts.append(f"no input for {idle:.0f} s")
            return _Verdict(
                "absent", tuple(facts), Reliability.MEDIUM, coverage, summary="no face in view"
            )
        reasons, kinds = [], []
        if ctx.screen_locked:
            reasons.append("screen locked (the computer is unavailable, not proof you left)")
            kinds.append("screen locked")
        if ctx.camera is not SensorStatus.AVAILABLE:
            reasons.append(f"camera {ctx.camera.value}")
            kinds.append(f"camera {ctx.camera.value}")
        elif ctx.camera_presence is not Presence.ABSENT:
            reasons.append(f"camera presence {ctx.camera_presence.value}")
            kinds.append(f"camera presence {ctx.camera_presence.value}")
        if idle is None:
            reasons.append("idle time unknown")
            kinds.append("idle time unknown")
        elif not ctx.screen_locked:
            reasons.append(f"no input for {idle:.0f} s (could be reading or away)")
            kinds.append("no recent input")
        return _Verdict(
            "unknown", (), Reliability.LOW, coverage, "; ".join(reasons), "; ".join(kinds)
        )

    def update(self, ctx: Context) -> Estimate:
        v = self._verdict(ctx)
        c = self.config
        current = self._t.state
        if v.state == "unknown":
            dwell = (
                c.present_to_unknown_dwell if current == "present" else c.absent_to_unknown_dwell
            )
        elif v.state == "absent" and current == "present":
            dwell = c.leave_dwell
        else:
            dwell = 0.0  # arriving, or confirming, is immediate on positive evidence
        return self._t.propose(ctx.now, v, dwell)


# -- computer session ------------------------------------------------------------


class ComputerEstimator:
    """Available, locked, or (after the fact) sleeping. Separate from presence."""

    def __init__(self) -> None:
        self._t = _Tracked("computer", ComputerState.UNKNOWN.value)
        self._slept: tuple[float, float] | None = None  # (wake time, seconds asleep)

    @property
    def state(self) -> ComputerState:
        return ComputerState(self._t.state)

    def reset(self) -> None:
        self._t = _Tracked("computer", ComputerState.UNKNOWN.value)
        self._slept = None

    def note_sleep(self, woke_at: float, seconds: float) -> None:
        self._slept = (woke_at, seconds)

    def update(self, ctx: Context) -> Estimate:
        cov = ctx.evidence.windows[60].activity_coverage
        if self._slept is not None:
            woke_at, seconds = self._slept
            self._slept = None
            # Record the sleep as its own state, then leave it on this tick.
            self._t.state, self._t.since = ComputerState.SLEEPING.value, woke_at - seconds
            self._t.reason = f"{self._t.state} (seen on wake)"
            self._t.detail = f"{self._t.state} began {seconds / 60:.1f} min before wake"
        if ctx.screen_locked is None:
            why = "screen-lock state not available here"
            v = _Verdict("unknown", (), Reliability.LOW, cov, why, "no lock sensor")
        elif ctx.screen_locked:
            v = _Verdict(
                "locked", ("screen locked",), Reliability.HIGH, cov, summary="screen locked"
            )
        else:
            facts = ["screen unlocked"]
            if self._t.state == ComputerState.SLEEPING.value:
                facts.append("computer woke from sleep")
            v = _Verdict(
                "available", tuple(facts), Reliability.HIGH, cov, summary="screen unlocked"
            )
        return self._t.propose(ctx.now, v, 0.0)


# -- activity ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActivityConfig:
    active_below: float = 60.0  # seconds since input
    idle_above: float = 120.0  # hysteresis band between the two


class ActivityEstimator:
    def __init__(self, config: ActivityConfig | None = None) -> None:
        self.config = config or ActivityConfig()
        self._t = _Tracked("activity", ActivityState.UNKNOWN.value)

    @property
    def state(self) -> ActivityState:
        return ActivityState(self._t.state)

    def reset(self) -> None:
        self._t = _Tracked("activity", ActivityState.UNKNOWN.value)

    def update(self, ctx: Context) -> Estimate:
        c = self.config
        idle = ctx.evidence.seconds_since_input
        cov = ctx.evidence.windows[60].activity_coverage
        if ctx.screen_locked:
            v = _Verdict("idle", ("screen locked",), Reliability.HIGH, cov, summary="screen locked")
        elif idle is None:
            why = (
                "activity sensor not available on this system"
                if ctx.activity_sensor is not SensorStatus.AVAILABLE
                else "no recent activity reading"
            )
            v = _Verdict("unknown", (), Reliability.LOW, cov, why, why)
        elif idle < c.active_below:
            facts = (f"input {idle:.0f} s ago",)
            v = _Verdict("active", facts, Reliability.HIGH, cov, summary="recent input")
        elif idle >= c.idle_above:
            facts = (f"no input for {idle:.0f} s",)
            v = _Verdict("idle", facts, Reliability.HIGH, cov, summary="no recent input")
        else:  # inside the hysteresis band: keep whatever we had
            kept = self._t.state if self._t.state != "unknown" else "active"
            facts = (f"no input for {idle:.0f} s (holding)",)
            v = _Verdict(kept, facts, Reliability.MEDIUM, cov, summary="holding")
        return self._t.propose(ctx.now, v, 0.0)


# -- watching --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WatchingConfig:
    min_idle: float = 60.0  # seconds without input before it may be watching
    # A stretch survives this long without the signs: a nudge of the trackpad,
    # a volume key or a pause to answer a message is still the same film.
    grace: float = 120.0


class WatchingEstimator:
    """Whether the screen is being kept awake with nobody typing: unlocked,
    lit, no input for ``min_idle``, something asking macOS to keep the display
    on, and no microphone in use. It is a guess at a video, never more: a
    recipe page or a slide show looks the same. A sign that cannot be read
    (None) is no sign, except the microphone and the dark display, which only
    ever rule it out."""

    def __init__(self, config: WatchingConfig | None = None) -> None:
        self.config = config or WatchingConfig()
        self.watching = False
        self.since: float | None = None  # when the current stretch began
        self._last: float | None = None

    def update(self, ctx: Context) -> bool:
        idle = ctx.evidence.seconds_since_input
        self.watching = (
            ctx.screen_locked is False
            and ctx.display_kept_awake is True
            and ctx.mic_in_use is not True
            and ctx.display_asleep is not True
            and idle is not None
            and idle >= self.config.min_idle
        )
        if self.watching:
            if self.since is None:
                self.since = ctx.now
            self._last = ctx.now
        elif self._last is not None and (
            ctx.screen_locked is True or ctx.now - self._last > self.config.grace
        ):
            self.since = self._last = None
        return self.watching


# -- fatigue evidence ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FatigueConfig:
    window: int = 300
    min_eye_seconds: float = 120.0  # eye state measurable this long in the window
    prolonged_closures: int = 2
    slow_closures: int = 3
    blink_rate_ratio: float = 1.5  # vs the personal typical rate
    blink_rate_margin: float = 6.0  # and at least this many more per minute
    blink_duration_ratio: float = 1.3
    blink_duration_min_blinks: int = 10
    long_mouth_openings: int = 2
    min_indicators: int = 2
    raise_after: float = 30.0  # indicators must hold this long before ELEVATED (Phase 3.1 study)
    clear_after: float = 120.0  # and must be gone this long before LOW again


class FatigueEstimator:
    def __init__(self, config: FatigueConfig | None = None) -> None:
        self.config = config or FatigueConfig()
        self.reset()

    @property
    def state(self) -> FatigueEvidence:
        return FatigueEvidence(self._t.state)

    def reset(self) -> None:
        self._t = _Tracked("fatigue", FatigueEvidence.INSUFFICIENT.value)

    def indicators(self, ctx: Context) -> list[str]:
        """Independent indicators present in the window (each a readable fact)."""
        c = self.config
        w = ctx.evidence.windows[c.window]
        b = ctx.baseline
        found = []
        if w.prolonged_closures >= c.prolonged_closures:
            found.append(f"{w.prolonged_closures} eye closures over 1 s in 5 min")
        if w.slow_closures >= c.slow_closures:
            found.append(f"{w.slow_closures} slow eye closures (0.5-1 s) in 5 min")
        if (
            w.blink_rate is not None
            and b.blink_rate is not None
            and (
                w.blink_rate >= b.blink_rate * c.blink_rate_ratio
                and w.blink_rate - b.blink_rate >= c.blink_rate_margin
            )
        ):
            found.append(f"blink rate {w.blink_rate:.0f}/min vs usual {b.blink_rate:.0f}/min")
        if (
            w.mean_blink_duration is not None
            and b.blink_duration is not None
            and w.blinks >= c.blink_duration_min_blinks
            and w.mean_blink_duration >= b.blink_duration * c.blink_duration_ratio
        ):
            found.append(
                f"blinks {w.mean_blink_duration * 1000:.0f} ms vs usual "
                f"{b.blink_duration * 1000:.0f} ms"
            )
        if w.long_mouth_openings >= c.long_mouth_openings:
            found.append(f"{w.long_mouth_openings} long mouth openings in 5 min")
        return found

    def update(self, ctx: Context) -> Estimate:
        c = self.config
        w = ctx.evidence.windows[c.window]
        coverage = round(w.eye_known_seconds / c.window, 4)
        reasons, kinds = [], []
        if ctx.camera is not SensorStatus.AVAILABLE:
            reasons.append(f"camera {ctx.camera.value}")
            kinds.append(f"camera {ctx.camera.value}")
        if w.eye_known_seconds < c.min_eye_seconds:
            reasons.append(
                f"eyes measurable {w.eye_known_seconds:.0f} s of the last 5 min "
                f"(need {c.min_eye_seconds:.0f} s)"
            )
            kinds.append("eyes not measurable long enough")
        if ctx.baseline.status is not BaselineStatus.READY:
            reasons.append(f"personal baseline {ctx.baseline.status.value}")
            kinds.append(f"personal baseline {ctx.baseline.status.value}")
        if reasons:
            why, summary = "; ".join(reasons), "; ".join(kinds)
            v = _Verdict("insufficient", (), Reliability.LOW, coverage, why, summary)
            return self._t.propose(ctx.now, v, 0.0)
        found = self.indicators(ctx)
        rel = Reliability.HIGH if coverage >= 0.7 else Reliability.MEDIUM
        summary = _plural(len(found), "indicator")
        if len(found) >= c.min_indicators:
            v = _Verdict("elevated", tuple(found), rel, coverage, summary=summary)
            dwell = c.raise_after
        else:
            facts = tuple(found) or ("no indicator present",)
            v = _Verdict("low", facts, rel, coverage, summary=summary)
            dwell = c.clear_after if self._t.state == "elevated" else 0.0
        return self._t.propose(ctx.now, v, dwell)
