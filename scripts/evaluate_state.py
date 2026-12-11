"""Phase 3 evaluation (B8): the human-state engine vs a fixed-threshold baseline.

Usage:  uv run python scripts/evaluate_state.py [--seeds 5] [--out measurements/evaluation]

Both methods receive exactly the same synthetic input streams
(``moyena.state.simulation``). Everything here is SYNTHETIC: it shows how the
rules behave on plausible sequences, not how accurate they are on people.

Fixed-threshold baseline (what a simple webcam companion does, and roughly the
Phase 2 / legacy behaviour):
  * presence: camera only (the Phase 2 PresenceTracker); no activity sensor
  * greet: every time presence becomes PRESENT, 30 s cooldown
  * fatigue alert: mean raw EAR < 0.20 for >= 1.0 s (no pose gate), 30 s cooldown

Metrics per scenario (per hour of simulated time where relevant):
  false_alerts_per_h   fatigue alerts while the truth is "not fatigued"
  session_break_offers_per_h  time-on-task break offers (engine only; by design)
  false_greets_per_h   greetings not preceded by a true absence of >= 60 s
  missed_returns       true returns after >= 60 s away with no greeting
  presence_flips_per_h presence state changes (stability)
  presence_agreement   share of seconds where a known presence matches truth
  presence_known       share of seconds where presence is not unknown
  detection_delay_s    fatigue phase start -> first alert (fatigue scenario)
Engine cost: CPU time per observation and per tick, and tracemalloc peak.
"""

from __future__ import annotations

import argparse
import json
import platform
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from moyena.character.interactions import InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import Presence, PresenceChanged, PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySample, SystemEvent
from moyena.state.engine import HumanStateEngine
from moyena.state.schema import BehaviourDecision, DecisionKind
from moyena.state.simulation import Generator, Item, Kind, Phase, Truth

MIN_ABSENCE = 60.0


def scenarios() -> dict[str, tuple[list[Phase], bool]]:
    """name -> (phases, activity sensor available)."""
    work_day = [
        Phase(Kind.WORK, 1500),
        Phase(Kind.AWAY, 180),
        Phase(Kind.WORK, 1200, dropout=0.1),
        Phase(Kind.READING, 600),
        Phase(Kind.AWAY, 40, label="short_away"),
        Phase(Kind.WORK, 1500),
        Phase(Kind.AWAY, 300),
        Phase(Kind.WORK, 900),
    ]
    return {
        "work_day_camera_on": (work_day, True),
        "work_day_camera_off": ([Phase(p.kind, p.seconds, camera=False) for p in work_day], True),
        "heavy_dropouts": ([Phase(Kind.WORK, 3600, dropout=0.3)], True),
        "fatigue_onset": ([Phase(Kind.WORK, 1800), Phase(Kind.FATIGUE, 1800)], True),
        "no_activity_sensor": (work_day[:4], False),
        "covered_camera": (
            [Phase(Kind.WORK, 900), Phase(Kind.WORK, 600, obstructed=True), Phase(Kind.WORK, 900)],
            True,
        ),
        "lock_and_sleep": (
            [
                Phase(Kind.WORK, 1200, camera=False),
                Phase(Kind.LOCKED, 60, camera=False),
                Phase(Kind.SLEEP, 1800),
                Phase(Kind.WORK, 1200, camera=False),
            ],
            True,
        ),
    }


@dataclass
class Tally:
    alerts: list[float] = field(default_factory=list)  # fatigue-based alerts/suggestions
    session_breaks: list[float] = field(default_factory=list)  # time-on-task offers
    greets: list[float] = field(default_factory=list)
    presence: list[tuple[float, str]] = field(default_factory=list)  # per tick


class FixedThreshold:
    """The comparison baseline, fed the same items."""

    def __init__(self) -> None:
        self.bus = EventBus()
        self.tracker = PresenceTracker(self.bus)
        self.tracker.attach()
        self.bus.subscribe(PresenceChanged, self._on_presence)
        self.camera = CameraState.DISABLED
        self.low_since: float | None = None
        self.last_alert = -1e9
        self.last_greet = -1e9
        self.tally = Tally()

    def _on_presence(self, e: PresenceChanged) -> None:
        if e.current is Presence.PRESENT and self.now - self.last_greet >= 30.0:
            self.last_greet = self.now
            self.tally.greets.append(self.now)

    now = 0.0

    def feed(self, kind: str, payload: object) -> None:
        if kind == "camera":
            assert isinstance(payload, CameraState)
            self.bus.publish(CameraStateChanged(self.camera, payload))
            self.camera = payload
        elif kind == "obs":
            assert isinstance(payload, PerceptionObservation)
            self.now = payload.timestamp
            self.bus.publish(payload)
            f = payload.features
            if f is None:
                self.low_since = None
                return
            if f.eye_openness < 0.20:
                self.low_since = self.low_since if self.low_since is not None else self.now
                if self.now - self.low_since >= 1.0 and self.now - self.last_alert >= 30.0:
                    self.last_alert = self.now
                    self.tally.alerts.append(self.now)
            else:
                self.low_since = None
        elif kind == "tick":
            assert isinstance(payload, float)
            self.now = payload
            p = self.tracker.state
            state = p.value if p in (Presence.PRESENT, Presence.ABSENT) else "unknown"
            self.tally.presence.append((payload, state))


def deliver_at_once(engine: HumanStateEngine, decision: BehaviourDecision) -> None:
    """There is no character here: act as one that is always free. A proactive
    decision is displayed at once, so cooldowns start at the decision, exactly
    as in Phase 3 (Phase 4 starts them only when the character reports
    DISPLAYED)."""
    rid = decision.request_id
    if decision.proactive and rid is not None:
        for outcome in (InteractionOutcome.ACCEPTED, InteractionOutcome.DISPLAYED):
            engine.policy.acknowledge(rid, outcome, decision.timestamp, "offline evaluation")


class EngineRunner:
    def __init__(self, activity: bool) -> None:
        self.engine = HumanStateEngine(activity_available=activity, lock_available=activity)
        self.bus = EventBus()
        self.tracker = PresenceTracker(self.bus)
        self.tracker.attach()
        self.bus.subscribe(PresenceChanged, lambda e: self.engine.on_camera_presence(e.current))
        self.camera = CameraState.DISABLED
        self.tally = Tally()
        self.obs_cpu = 0.0
        self.obs_n = 0
        self.tick_cpu = 0.0
        self.tick_n = 0

    def feed(self, kind: str, payload: object) -> None:
        e = self.engine
        if kind == "camera":
            assert isinstance(payload, CameraState)
            self.bus.publish(CameraStateChanged(self.camera, payload))
            e.on_camera_state(payload)
            self.camera = payload
        elif kind == "obs":
            assert isinstance(payload, PerceptionObservation)
            self.bus.publish(payload)
            c0 = time.process_time()
            e.on_observation(payload)
            self.obs_cpu += time.process_time() - c0
            self.obs_n += 1
        elif kind == "activity":
            assert isinstance(payload, ActivitySample)
            e.on_activity(payload)
        elif kind == "system":
            assert isinstance(payload, SystemEvent)
            e.on_system(payload)
        elif kind == "tick":
            assert isinstance(payload, float)
            c0 = time.process_time()
            out = e.tick(payload)
            self.tick_cpu += time.process_time() - c0
            deliver_at_once(e, out.decision)
            self.tick_n += 1
            self.tally.presence.append((payload, out.state.presence.state))
            if out.decision.kind is DecisionKind.GREET:
                self.tally.greets.append(payload)
            elif out.decision.kind is DecisionKind.SUGGEST_BREAK:
                if out.decision.reason.startswith("fatigue"):
                    self.tally.alerts.append(payload)
                else:
                    self.tally.session_breaks.append(payload)


def score(tally: Tally, truth: list[Truth], fatigue_start: float | None) -> dict[str, Any]:
    by_t = {round(tr.t, 3): tr for tr in truth}
    hours = len(truth) / 3600.0
    # True absences (>= MIN_ABSENCE) and the moment each ended.
    returns: list[float] = []
    away_since: float | None = None
    for tr in truth:
        if not tr.present and away_since is None:
            away_since = tr.t
        elif tr.present and away_since is not None:
            if tr.t - away_since >= MIN_ABSENCE:
                returns.append(tr.t)
            away_since = None
    good_greets = 0
    for r in returns:
        if any(r - 5 <= g <= r + 30 for g in tally.greets):
            good_greets += 1
    false_greets = sum(1 for g in tally.greets if not any(r - 5 <= g <= r + 30 for r in returns))
    false_alerts = [a for a in tally.alerts if fatigue_start is None or a < fatigue_start]
    flips = sum(1 for a, b in zip(tally.presence, tally.presence[1:], strict=False) if a[1] != b[1])
    known = [(t, s) for t, s in tally.presence if s != "unknown"]
    agree = 0
    for t, s in known:
        match = by_t.get(round(t, 3))
        if match is not None and (s == "present") == match.present:
            agree += 1
    delay = None
    if fatigue_start is not None:
        later = [a for a in tally.alerts if a >= fatigue_start]
        delay = round(later[0] - fatigue_start, 1) if later else None
    return {
        "hours": round(hours, 2),
        "false_alerts_per_h": round(len(false_alerts) / hours, 2),
        "session_break_offers_per_h": round(len(tally.session_breaks) / hours, 2),
        "false_greets_per_h": round(false_greets / hours, 2),
        "true_returns": len(returns),
        "missed_returns": len(returns) - good_greets,
        "presence_flips_per_h": round(flips / hours, 2),
        "presence_known": round(len(known) / max(len(tally.presence), 1), 3),
        "presence_agreement": round(agree / len(known), 3) if known else None,
        "detection_delay_s": delay,
    }


def run_scenario(
    phases: list[Phase], activity: bool, seed: int
) -> tuple[dict[str, Any], dict[str, Any], dict[str, float]]:
    gen = Generator(phases, seed=seed, activity_sensor=activity)
    fatigue_start = None
    t = gen.start
    for ph in phases:
        if ph.kind is Kind.FATIGUE and fatigue_start is None:
            fatigue_start = t
        if ph.kind is not Kind.SLEEP:
            t += ph.seconds
    items: list[Item] = list(gen)
    truth = [p for k, p in items if k == "truth" and isinstance(p, Truth)]
    fixed = FixedThreshold()
    engine = EngineRunner(activity)
    for kind, payload in items:
        fixed.feed(kind, payload)
    tracemalloc.start()
    for kind, payload in items:
        engine.feed(kind, payload)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    cost = {
        "cpu_us_per_observation": round(engine.obs_cpu / max(engine.obs_n, 1) * 1e6, 1),
        "cpu_ms_per_tick": round(engine.tick_cpu / max(engine.tick_n, 1) * 1e3, 3),
        "tracemalloc_peak_mb": round(peak / 1e6, 2),
    }
    return (
        score(fixed.tally, truth, fatigue_start),
        score(engine.tally, truth, fatigue_start),
        cost,
    )


def mean(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in rows[0]:
        vals = [r[key] for r in rows if r[key] is not None]
        out[key] = round(sum(vals) / len(vals), 3) if vals else None
    out["runs"] = len(rows)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--out", type=Path, default=Path("measurements/evaluation"))
    args = ap.parse_args()
    report: dict[str, Any] = {
        "kind": "synthetic evaluation (exploratory; not validated on people)",
        "python": platform.python_version(),
        "machine": platform.machine(),
        "seeds": args.seeds,
        "scenarios": {},
    }
    log: Callable[[str], None] = lambda s: print(s, flush=True)  # noqa: E731
    for name, (phases, activity) in scenarios().items():
        fixed_rows, engine_rows, costs = [], [], []
        for seed in range(1, args.seeds + 1):
            f, e, c = run_scenario(phases, activity, seed)
            fixed_rows.append(f)
            engine_rows.append(e)
            costs.append(c)
        report["scenarios"][name] = {
            "fixed_threshold": mean(fixed_rows),
            "engine": mean(engine_rows),
            "engine_cost": mean(costs),
        }
        log(f"{name}: {json.dumps(report['scenarios'][name])}")
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"phase3-synthetic-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2))
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
