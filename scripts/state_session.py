"""Phase 3 voluntary local observation: run the human-state engine while you
work normally, and record only what it decided (no measurements, no images).

Usage:  uv run python scripts/state_session.py [--minutes 30] [--camera]

Without --camera only the activity sensors are used (idle time, lock, sleep).
With --camera the face pipeline runs too (needs camera permission for the app
that starts this, e.g. Terminal, and the model from scripts/fetch_model.py).

Saved to measurements/phase3-session-*.json: sensor availability, counts of
state transitions per dimension with their reasons, proactive decisions with
their reasons, time shares per state, and engine tick cost. Keystrokes,
window titles, application names and camera frames are never read or saved.
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from moyena.character.interactions import InteractionOutcome
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import PresenceChanged, PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.state.activity import SleepDetector, create_activity_source
from moyena.state.engine import HumanStateEngine
from moyena.state.schema import BehaviourDecision


def deliver_at_once(engine: HumanStateEngine, decision: BehaviourDecision) -> None:
    """There is no character here: act as one that is always free. A proactive
    decision is displayed at once, so cooldowns start at the decision, exactly
    as in Phase 3 (Phase 4 starts them only when the character reports
    DISPLAYED)."""
    rid = decision.request_id
    if decision.proactive and rid is not None:
        for outcome in (InteractionOutcome.ACCEPTED, InteractionOutcome.DISPLAYED):
            engine.policy.acknowledge(rid, outcome, decision.timestamp, "offline session")


class Sink:
    def __init__(self) -> None:
        self.q: queue.Queue[object] = queue.Queue()

    def observation(self, observation: PerceptionObservation) -> None:
        self.q.put(observation)

    def camera_state(
        self, previous: CameraState, current: CameraState, detail: str, init_seconds: float | None
    ) -> None:
        self.q.put(CameraStateChanged(previous, current, detail, init_seconds))


def main() -> int:  # noqa: PLR0915 (one linear script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--camera", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    source = create_activity_source()
    engine = HumanStateEngine(
        activity_available=source.idle_available, lock_available=source.lock_available
    )
    bus = EventBus()
    tracker = PresenceTracker(bus)
    tracker.attach()
    bus.subscribe(PresenceChanged, lambda e: engine.on_camera_presence(e.current))
    bus.subscribe(CameraStateChanged, lambda e: engine.on_camera_state(e.current))
    bus.subscribe(PerceptionObservation, engine.on_observation)
    sink = Sink()
    perception = None
    if args.camera:
        from moyena.config import PerceptionSettings, model_path  # noqa: PLC0415
        from moyena.perception.camera import CameraSettings, OpenCVCamera  # noqa: PLC0415
        from moyena.perception.engine import PerceptionEngine  # noqa: PLC0415
        from moyena.perception.isolation.client import IsolatedFaceLandmarker  # noqa: PLC0415

        s = PerceptionSettings()
        cam = CameraSettings(s.camera_index, s.capture_width, s.capture_height, s.capture_fps)
        model = model_path(s)
        perception = PerceptionEngine(
            lambda: OpenCVCamera(cam), lambda: IsolatedFaceLandmarker(model), sink
        )
        perception.start()
    sleep = SleepDetector()
    sleep.poll()
    transitions: Counter[str] = Counter()
    decisions: list[dict[str, Any]] = []
    shares: dict[str, Counter[str]] = {d: Counter() for d in ("presence", "activity", "fatigue")}
    tick_ms: list[float] = []
    end = time.monotonic() + args.minutes * 60
    next_tick = time.monotonic()
    print(f"Running for {args.minutes:.0f} min; work normally. Ctrl-C stops early.")
    try:
        while time.monotonic() < end:
            try:
                item = sink.q.get(timeout=max(0.0, min(0.1, next_tick - time.monotonic())))
                if isinstance(item, PerceptionObservation | CameraStateChanged):
                    bus.publish(item)
            except queue.Empty:
                pass
            if time.monotonic() < next_tick:
                continue
            next_tick += 1.0
            c0 = time.perf_counter()
            woke = sleep.poll()
            if woke is not None:
                engine.on_system(woke)
            engine.on_activity(source.sample())
            out = engine.tick(time.monotonic())
            tick_ms.append((time.perf_counter() - c0) * 1000)
            deliver_at_once(engine, out.decision)
            st = out.state
            for dim, est in (
                ("presence", st.presence),
                ("activity", st.activity),
                ("fatigue", st.fatigue),
            ):
                shares[dim][est.state] += 1
            for t in out.transitions:
                transitions[t.split(":")[0] + ": " + t.split(":")[1].strip()] += 1
                print(f"  {time.strftime('%H:%M:%S')} {t}")
            if out.decision.proactive:
                decisions.append({"kind": out.decision.kind.value, "reason": out.decision.reason})
                print(f"  {time.strftime('%H:%M:%S')} DECISION {out.decision.kind.value}")
    except KeyboardInterrupt:
        pass
    finally:
        if perception is not None:
            perception.stop()
    ticks = sum(shares["presence"].values())
    report = {
        "minutes": round(ticks / 60, 1),
        "camera": args.camera,
        "sensors": {
            "idle": source.idle_available,
            "lock": source.lock_available,
        },
        "state_share": {
            d: {k: round(v / max(ticks, 1), 3) for k, v in c.items()} for d, c in shares.items()
        },
        "transitions": dict(transitions),
        "decisions": decisions,
        "tick_ms_mean": round(sum(tick_ms) / max(len(tick_ms), 1), 3),
        "tick_ms_max": round(max(tick_ms, default=0.0), 3),
        "tester_note": input("Anything notable (optional): ").strip(),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"phase3-session-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
