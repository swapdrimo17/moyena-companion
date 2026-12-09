"""Phase 3.1 evaluation: presence churn and fatigue methods on held-out data.

Usage:
  uv run python scripts/evaluate_phase31.py fatigue  [--seeds 3] [--jobs 4]
  uv run python scripts/evaluate_phase31.py presence [--seeds 3]

Everything is SYNTHETIC (``moyena.state.simulation``). It shows how rules
behave on plausible sequences, not how accurate they are on people.

Held-out data: Phase 3 tuned and reported on seeds 1-5 with one person
profile and one fatigue style in which every indicator moves together. Here
the seeds start at 101, and the sequences vary:
  * people: typical, narrow eyes, low and high blink rates, frequent glances
    at the keyboard;
  * fatigue styles: the Phase 3 style, a milder one, closures only, blinks only;
  * confounders that look partly like fatigue but are not: dry eyes (fast,
    slightly long blinks), a video call (long mouth openings), resting the
    eyes on purpose (a few long closures);
  * sensor reliability: 0% and 25% tracking dropouts.

Fatigue methods compared (all receive identical inputs):
  engine            Phase 3 engine: >= 2 indicators in 5 min, held 60 s, then
                    policy waits 120 s
  engine_fast       same indicators, held 30 s, policy waits 60 s
  engine_w180       indicators over a 3-minute window instead of 5
  engine_strong1    as engine, but >= 3 prolonged closures count as enough alone
  closure_rule      Phase 2.1 eye state only (adaptive 0.40 threshold with
                    hysteresis): >= 3 prolonged closures within 5 min
  fixed_strict      raw EAR < 0.15 for >= 2 s, three times within 5 min
  fixed_naive       Phase 3's comparison baseline: raw EAR < 0.20 for >= 1 s
All alerting methods except fixed_naive share a 30-minute cooldown, like the
engine's break cooldown; fixed_naive keeps its 30 s cooldown.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import time
from collections import Counter, deque
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from itertools import combinations, pairwise
from pathlib import Path
from typing import Any

from moyena.character.interactions import InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import PresenceChanged, PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.perception.temporal import ClosureKind
from moyena.state.activity import ActivitySample, SystemEvent
from moyena.state.engine import HumanStateEngine
from moyena.state.estimation import Context, FatigueConfig, FatigueEstimator
from moyena.state.evidence import EvidenceAggregator
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import BehaviourDecision, DecisionKind
from moyena.state.simulation import Generator, Item, Kind, Phase, Profile, Truth

try:  # absent from the Phase 3 code, so the presence experiment can run there too
    from moyena.state.simulation import FatigueStyle
except ImportError:  # pragma: no cover
    FatigueStyle = None  # type: ignore[assignment,misc]

COOLDOWN = 1800.0

PEOPLE = {
    "typical": Profile(),
    "narrow_eyes": Profile(open_ear=0.22),
    "low_blinker": Profile(blink_rate=8.0),
    "high_blinker": Profile(blink_rate=25.0),
    "keyboard_heavy": Profile(look_down_every=10.0),
}


def make_styles() -> dict[str, Any]:
    return {
        "phase3_style": FatigueStyle(),
        "mild": FatigueStyle(
            blink_rate=22.0,
            blink_duration=(0.18, 0.3),
            long_every=(90.0, 180.0),
            mouth_every=(120.0, 240.0),
        ),
        "closures_only": FatigueStyle(
            blink_rate=15.0, blink_duration=(0.1, 0.2), long_every=(40.0, 80.0), mouth_every=None
        ),
        "blinks_only": FatigueStyle(long_every=None, mouth_every=None),
        # Confounders: not fatigue.
        "dry_eyes": FatigueStyle(
            blink_rate=30.0,
            blink_duration=(0.15, 0.25),
            long_every=None,
            mouth_every=None,
            is_fatigue=False,
        ),
        "video_call": FatigueStyle(
            blink_rate=18.0,
            blink_duration=(0.1, 0.2),
            long_every=None,
            mouth_every=(20.0, 40.0),
            is_fatigue=False,
        ),
        "resting_eyes": FatigueStyle(
            blink_rate=15.0,
            blink_duration=(0.1, 0.2),
            long_every=(60.0, 120.0),
            long_duration=(1.5, 4.0),
            mouth_every=None,
            is_fatigue=False,
        ),
        "normal_work": None,  # no FATIGUE phase at all
    }


STYLES: dict[str, Any] = make_styles() if FatigueStyle is not None else {}

INDICATOR_KEYS = {
    "closures over 1 s": "prolonged",
    "slow eye closures": "slow",
    "blink rate": "blink_rate",
    "ms vs usual": "blink_duration",
    "mouth openings": "mouth",
}


# -- alternative fatigue estimators -------------------------------------------


class StrongClosureFatigue(FatigueEstimator):
    """>= 3 prolonged closures in the window count as two indicators."""

    def indicators(self, ctx: Context) -> list[str]:
        found = super().indicators(ctx)
        w = ctx.evidence.windows[self.config.window]
        if w.prolonged_closures >= 3 and len(found) == 1:
            found.append("(strong: 3+ prolonged closures)")
        return found


def make_engine(method: str) -> HumanStateEngine:
    if method == "engine":
        return HumanStateEngine(activity_available=True, lock_available=True)
    if method == "engine_fast":
        return HumanStateEngine(
            fatigue=FatigueEstimator(FatigueConfig(raise_after=30.0)),
            policy=BehaviourPolicy(PolicyConfig(fatigue_min_duration=60.0)),
            activity_available=True,
            lock_available=True,
        )
    if method == "engine_w180":
        return HumanStateEngine(
            evidence=EvidenceAggregator(windows=(15, 60, 180, 300)),
            fatigue=FatigueEstimator(FatigueConfig(window=180, min_eye_seconds=72.0)),
            activity_available=True,
            lock_available=True,
        )
    if method == "engine_strong1":
        return HumanStateEngine(
            fatigue=StrongClosureFatigue(), activity_available=True, lock_available=True
        )
    raise ValueError(method)


ENGINE_METHODS = ("engine", "engine_fast", "engine_w180", "engine_strong1")
RULE_METHODS = ("closure_rule", "fixed_strict", "fixed_naive")


def deliver_at_once(engine: HumanStateEngine, decision: BehaviourDecision) -> None:
    """There is no character here: act as one that is always free. A proactive
    decision is displayed at once, so cooldowns start at the decision, exactly
    as in Phase 3 (Phase 4 starts them only when the character reports
    DISPLAYED)."""
    rid = decision.request_id
    if decision.proactive and rid is not None:
        for outcome in (InteractionOutcome.ACCEPTED, InteractionOutcome.DISPLAYED):
            engine.policy.acknowledge(rid, outcome, decision.timestamp, "offline evaluation")


class EngineMethod:
    def __init__(self, method: str, engine: HumanStateEngine | None = None) -> None:
        self.engine = engine or make_engine(method)
        self.bus = EventBus()
        self.tracker = PresenceTracker(self.bus)
        self.tracker.attach()
        self.bus.subscribe(PresenceChanged, lambda e: self.engine.on_camera_presence(e.current))
        self.camera = CameraState.DISABLED
        self.alerts: list[float] = []
        self.indicator_ticks: list[tuple[float, frozenset[str]]] = []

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
            e.on_observation(payload)
        elif kind == "activity":
            assert isinstance(payload, ActivitySample)
            e.on_activity(payload)
        elif kind == "system":
            assert isinstance(payload, SystemEvent)
            e.on_system(payload)
        elif kind == "tick":
            assert isinstance(payload, float)
            out = e.tick(payload)
            d = out.decision
            deliver_at_once(e, d)
            if d.kind is DecisionKind.SUGGEST_BREAK and d.reason.startswith("fatigue"):
                self.alerts.append(payload)
            f = out.state.fatigue
            if f.state != "insufficient":
                found = frozenset(
                    v for text in f.evidence for k, v in INDICATOR_KEYS.items() if k in text
                )
                self.indicator_ticks.append((payload, found))


class RuleMethod:
    """Simple camera-only rules on the same observation stream."""

    def __init__(self, method: str) -> None:
        self.method = method
        self.alerts: list[float] = []
        self.events: deque[float] = deque()
        self.low_since: float | None = None
        self.counted = False
        self.last_alert = -math.inf

    def _alert(self, t: float, cooldown: float) -> None:
        if t - self.last_alert >= cooldown:
            self.last_alert = t
            self.alerts.append(t)
            self.events.clear()

    def _event(self, t: float, need: int) -> None:
        self.events.append(t)
        while self.events and t - self.events[0] > 300.0:
            self.events.popleft()
        if len(self.events) >= need:
            self._alert(t, COOLDOWN)

    def feed(self, kind: str, payload: object) -> None:
        if kind != "obs":
            return
        assert isinstance(payload, PerceptionObservation)
        t = payload.timestamp
        if self.method == "closure_rule":
            snap = payload.temporal
            if snap is not None:
                for ev in snap.closure_events:
                    if ev.kind is ClosureKind.PROLONGED:
                        self._event(t, 3)
            return
        f = payload.features
        if f is None:
            self.low_since, self.counted = None, False
            return
        limit, hold = (0.15, 2.0) if self.method == "fixed_strict" else (0.20, 1.0)
        if f.eye_openness < limit:
            self.low_since = self.low_since if self.low_since is not None else t
            if t - self.low_since >= hold and not self.counted:
                self.counted = True
                if self.method == "fixed_strict":
                    self._event(t, 3)
                else:
                    self._alert(t, 30.0)
        else:
            self.low_since, self.counted = None, False


# -- fatigue experiment ---------------------------------------------------------


@dataclass
class Case:
    person: str
    style: str
    dropout: float
    seed: int


def phases_for(case: Case) -> tuple[list[Phase], float | None]:
    warmup = Phase(Kind.WORK, 600, dropout=case.dropout)
    style = STYLES[case.style]
    if style is None:
        return [warmup, Phase(Kind.WORK, 1200, dropout=case.dropout)], None
    return [warmup, Phase(Kind.FATIGUE, 1200, dropout=case.dropout, style=style)], 600.0


def run_case(case: Case) -> dict[str, Any]:
    phases, onset = phases_for(case)
    gen = Generator(phases, seed=case.seed, profile=PEOPLE[case.person])
    items: list[Item] = list(gen)
    truth = [p for k, p in items if k == "truth" and isinstance(p, Truth)]
    start = gen.start
    is_fatigue = any(tr.fatigue for tr in truth)
    methods: dict[str, EngineMethod | RuleMethod] = {m: EngineMethod(m) for m in ENGINE_METHODS}
    methods.update({m: RuleMethod(m) for m in RULE_METHODS})
    for kind, payload in items:
        for m in methods.values():
            m.feed(kind, payload)
    hours_negative = len([tr for tr in truth if not tr.fatigue]) / 3600.0
    fatigue_start = start + onset if (onset is not None and is_fatigue) else None
    out: dict[str, Any] = {
        "case": case.__dict__,
        "is_fatigue": is_fatigue,
        "negative_hours": hours_negative,
        "methods": {},
    }
    for name, m in methods.items():
        if fatigue_start is not None:
            false = [a for a in m.alerts if a < fatigue_start]
            hits = [a for a in m.alerts if a >= fatigue_start]
            delay = hits[0] - fatigue_start if hits else None
        else:
            false, delay = list(m.alerts), None
        out["methods"][name] = {"false_alerts": len(false), "delay": delay}
    eng = methods["engine"]
    assert isinstance(eng, EngineMethod)
    out["indicator_ticks"] = [
        sorted(found)
        for t, found in eng.indicator_ticks
        if fatigue_start is None or (t >= fatigue_start) == is_fatigue
    ]
    return out


def summarise_fatigue(rows: list[dict[str, Any]]) -> dict[str, Any]:
    names = list(rows[0]["methods"])
    summary: dict[str, Any] = {}
    for name in names:
        neg_hours = sum(r["negative_hours"] for r in rows)
        false = sum(r["methods"][name]["false_alerts"] for r in rows)
        pos = [r for r in rows if r["is_fatigue"]]
        delays = [r["methods"][name]["delay"] for r in pos]
        found = [d for d in delays if d is not None]
        per_style: dict[str, Any] = {}
        for style in STYLES:
            sr = [r for r in rows if r["case"]["style"] == style]
            if not sr:
                continue
            if sr[0]["is_fatigue"]:
                ds = [r["methods"][name]["delay"] for r in sr]
                got = [d for d in ds if d is not None]
                per_style[style] = {
                    "detected": f"{len(got)}/{len(ds)}",
                    "median_delay_s": round(statistics.median(got), 1) if got else None,
                }
            else:
                h = sum(r["negative_hours"] for r in sr)
                n = sum(r["methods"][name]["false_alerts"] for r in sr)
                per_style[style] = {"false_alerts_per_h": round(n / h, 3) if h else None}
        summary[name] = {
            "false_alerts_per_h": round(false / neg_hours, 3) if neg_hours else None,
            "negative_hours": round(neg_hours, 1),
            "detected": f"{len(found)}/{len(delays)}",
            "median_delay_s": round(statistics.median(found), 1) if found else None,
            "p90_delay_s": (
                round(statistics.quantiles(found, n=10)[-1], 1) if len(found) >= 2 else None
            ),
            "per_style": per_style,
        }
    return summary


def correlation(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Phi coefficient between indicator flags over engine ticks, separately
    for fatigue and non-fatigue time, plus how often >= 2 fire together."""
    out: dict[str, Any] = {}
    keys = sorted(set(INDICATOR_KEYS.values()))
    for label, want in (("fatigue", True), ("not_fatigue", False)):
        ticks: list[list[str]] = [
            t for r in rows if r["is_fatigue"] == want for t in r["indicator_ticks"]
        ]
        if want is False:
            # pre-onset work in fatigue runs is not fatigue either
            pass
        n = len(ticks)
        if not n:
            continue
        sets = [set(t) for t in ticks]
        rates = {k: sum(k in s for s in sets) / n for k in keys}
        phi: dict[str, float | None] = {}
        for a, b in combinations(keys, 2):
            n11 = sum(a in s and b in s for s in sets)
            n10 = sum(a in s and b not in s for s in sets)
            n01 = sum(a not in s and b in s for s in sets)
            n00 = n - n11 - n10 - n01
            den = math.sqrt((n11 + n10) * (n01 + n00) * (n11 + n01) * (n10 + n00))
            phi[f"{a}~{b}"] = round((n11 * n00 - n10 * n01) / den, 3) if den else None
        combos = Counter(tuple(sorted(s)) for s in sets if len(s) >= 2)
        out[label] = {
            "ticks": n,
            "share_with_each": {k: round(v, 3) for k, v in rates.items()},
            "share_with_2_or_more": round(sum(len(s) >= 2 for s in sets) / n, 4),
            "phi": phi,
            "top_pairs": [[list(k), v] for k, v in combos.most_common(5)],
        }
    return out


def fatigue_cases(seeds: Iterable[int]) -> list[Case]:
    cases = [Case(p, s, 0.0, seed) for p in PEOPLE for s in STYLES for seed in seeds]
    cases += [Case("typical", s, 0.25, seed) for s in STYLES for seed in seeds]
    return cases


# -- presence experiment ---------------------------------------------------------


def presence_scenarios() -> dict[str, list[Phase]]:
    work_day = [
        Phase(Kind.WORK, 1500),
        Phase(Kind.AWAY, 180),
        Phase(Kind.WORK, 1200, dropout=0.1),
        Phase(Kind.READING, 600),
        Phase(Kind.AWAY, 40),
        Phase(Kind.WORK, 1500),
        Phase(Kind.AWAY, 300),
        Phase(Kind.WORK, 900),
    ]
    reading_day = [
        Phase(Kind.WORK, 600),
        Phase(Kind.READING, 1800),
        Phase(Kind.WORK, 300),
        Phase(Kind.READING, 1200),
        Phase(Kind.LOCKED, 900),
        Phase(Kind.WORK, 600),
    ]
    return {
        "work_day_camera_on": work_day,
        "work_day_camera_off": [Phase(p.kind, p.seconds, camera=False) for p in work_day],
        "reading_day_camera_off": [Phase(p.kind, p.seconds, camera=False) for p in reading_day],
        "reading_day_camera_on": reading_day,
    }


def presence_run(phases: list[Phase], seed: int, dwell: float | None) -> dict[str, Any]:
    if dwell is None:
        engine = HumanStateEngine(activity_available=True, lock_available=True)
    else:
        from moyena.state.estimation import PresenceConfig, PresenceEstimator  # noqa: PLC0415

        engine = HumanStateEngine(
            presence=PresenceEstimator(PresenceConfig(present_to_unknown_dwell=dwell)),
            activity_available=True,
            lock_available=True,
        )
    m = EngineMethod("engine", engine)
    camera_flips = [0]
    m.bus.subscribe(PresenceChanged, lambda _e: camera_flips.__setitem__(0, camera_flips[0] + 1))
    presence: list[str] = []
    greets: list[tuple[float, str]] = []
    breaks = 0
    gen = Generator(phases, seed=seed)
    truth: list[Truth] = []
    for kind, payload in gen:
        if kind == "truth":
            assert isinstance(payload, Truth)
            truth.append(payload)
            continue
        if kind == "tick":
            assert isinstance(payload, float)
            out = engine.tick(payload)
            deliver_at_once(engine, out.decision)
            presence.append(out.state.presence.state)
            d = out.decision
            if d.kind is DecisionKind.GREET:
                trig = getattr(d, "trigger", None)
                greets.append((payload, trig.value if trig is not None else "n/a"))
            elif d.kind is DecisionKind.SUGGEST_BREAK:
                breaks += 1
            continue
        m.feed(kind, payload)
    hours = len(truth) / 3600.0
    returns = []
    away_since = None
    for tr in truth:
        if not tr.present and away_since is None:
            away_since = tr.t
        elif tr.present and away_since is not None:
            if tr.t - away_since >= 60.0:
                returns.append(tr.t)
            away_since = None
    false_greets = [g for g in greets if not any(r - 5 <= g[0] <= r + 60 for r in returns)]
    flips = sum(1 for a, b in pairwise(presence) if a != b)
    return {
        "hours": hours,
        "presence_flips_per_h": flips / hours,
        "camera_presence_changes_per_h": camera_flips[0] / hours,
        "unknown_share": presence.count("unknown") / len(presence),
        "absent_share": presence.count("absent") / len(presence),
        "greets_per_h": len(greets) / hours,
        "false_greets_per_h": len(false_greets) / hours,
        "greet_triggers": dict(Counter(t for _, t in greets)),
        "true_returns": len(returns),
        "returns_greeted": len(returns)
        - sum(1 for r in returns if not any(r - 5 <= g[0] <= r + 60 for g in greets)),
        "visible_reactions_per_h": (len(greets) + breaks) / hours,
    }


def mean_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in rows[0]:
        vals = [r[k] for r in rows]
        if isinstance(vals[0], dict):
            merged: Counter[str] = Counter()
            for v in vals:
                merged.update(v)
            out[k] = dict(merged)
        else:
            out[k] = round(sum(vals) / len(vals), 3)
    out["runs"] = len(rows)
    return out


@dataclass
class Report:
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("experiment", choices=("fatigue", "presence"))
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--dwells", default="", help="comma list of present->unknown dwells")
    ap.add_argument("--out", type=Path, default=Path("docs/phase3_1/evaluation"))
    args = ap.parse_args()
    seeds = list(range(101, 101 + args.seeds))
    report: dict[str, Any] = {
        "kind": f"Phase 3.1 {args.experiment} evaluation (synthetic, held-out seeds)",
        "seeds": seeds,
        "python": platform.python_version(),
        "machine": platform.machine(),
    }
    started = time.monotonic()
    if args.experiment == "fatigue":
        cases = fatigue_cases(seeds)
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            rows = list(pool.map(run_case, cases, chunksize=2))
        report["cases"] = len(rows)
        report["summary"] = summarise_fatigue(rows)
        report["by_dropout"] = {
            str(d): summarise_fatigue(
                [r for r in rows if r["case"]["dropout"] == d and r["case"]["person"] == "typical"]
            )
            for d in (0.0, 0.25)
        }
        report["by_person"] = {
            p: summarise_fatigue(
                [r for r in rows if r["case"]["person"] == p and r["case"]["dropout"] == 0.0]
            )
            for p in PEOPLE
        }
        report["indicator_correlation"] = correlation(rows)
    else:
        dwells: list[float | None] = [None] + [float(x) for x in args.dwells.split(",") if x]
        res: dict[str, Any] = {}
        for name, phases in presence_scenarios().items():
            res[name] = {}
            for dwell in dwells:
                rows = [presence_run(phases, seed, dwell) for seed in seeds]
                res[name]["default" if dwell is None else f"dwell_{dwell:g}"] = mean_rows(rows)
            print(name, json.dumps(res[name]), flush=True)
        report["scenarios"] = res
    report["seconds"] = round(time.monotonic() - started, 1)
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"phase31-{args.experiment}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != "by_person"}, indent=2)[:6000])
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
