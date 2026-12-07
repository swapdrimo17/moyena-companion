"""Guided manual test with the real camera. You act out each scenario; the
script records what perception reported, so results are measured, not guessed.

Usage:  uv run python scripts/manual_check.py [--seconds 12] [--only ID ...]

For each scenario it prints an instruction, waits for Enter (type "s" to skip
it, "q" to stop), counts down, then records for the given time. It prints a
summary per scenario and saves everything to measurements/phase2-manual-*.json.
Nothing from the camera is saved: only status counts and numbers.

Runs the perception engine directly (no character window).
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from moyena.config import PerceptionSettings, model_path
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import PresenceChanged, PresenceTracker
from moyena.perception.camera import CameraSettings, OpenCVCamera
from moyena.perception.engine import PerceptionEngine
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.landmarks import MediaPipeFaceLandmarker
from moyena.perception.schema import CameraState


@dataclass(frozen=True)
class Scenario:
    id: str
    instruction: str


SCENARIOS = (
    Scenario(
        "normal_light", "Sit normally in normal lighting, look at the screen, blink naturally."
    ),
    Scenario("blinks", "Blink deliberately 5 times, about one second apart. Count them."),
    Scenario("closure", "Close your eyes and keep them closed until the recording ends."),
    Scenario("head_rotation", "Slowly turn your head left, then right, then look up and down."),
    Scenario("partial_obstruction", "Cover your mouth and chin with your hand."),
    Scenario("glasses", "Put on glasses (skip if you have none) and blink naturally."),
    Scenario("low_light", "Dim the room or screen lighting as much as is practical."),
    Scenario(
        "leave_desk", "When recording starts, leave the camera's view and come back near the end."
    ),
    Scenario("multiple_people", "Have a second person lean into view next to you."),
    Scenario("cover_camera", "Cover the camera lens completely with a finger or paper."),
)


class Sink:
    def __init__(self) -> None:
        self.q: queue.Queue[object] = queue.Queue()

    def observation(self, observation: PerceptionObservation) -> None:
        self.q.put(observation)

    def camera_state(
        self, previous: CameraState, current: CameraState, detail: str, init_seconds: float | None
    ) -> None:
        self.q.put(CameraStateChanged(previous, current, detail, init_seconds))


def drain(sink: Sink, bus: EventBus, seconds: float) -> list[PerceptionObservation]:
    out: list[PerceptionObservation] = []
    end = time.monotonic() + seconds
    while (remaining := end - time.monotonic()) > 0:
        try:
            item = sink.q.get(timeout=min(remaining, 0.1))
        except queue.Empty:
            continue
        if isinstance(item, PerceptionObservation):
            out.append(item)
            bus.publish(item)
        elif isinstance(item, CameraStateChanged):
            print(f"  camera: {item.current.value} {item.detail}")
            bus.publish(item)
    return out


def summarise(obs: list[PerceptionObservation], presence: list[str], secs: float) -> dict[str, Any]:
    valid = [o for o in obs if o.is_valid and o.temporal and o.features]
    poses = [o.features.head_pose for o in valid if o.features and o.features.head_pose]
    blinks = [o.temporal.blink_count for o in valid if o.temporal]
    return {
        "seconds": secs,
        "observations": len(obs),
        "status_counts": dict(Counter(o.status.value for o in obs)),
        "valid_fraction": round(len(valid) / len(obs), 3) if obs else 0.0,
        "blinks_counted": (blinks[-1] - blinks[0]) if len(blinks) > 1 else 0,
        "max_eye_closure_s": round(
            max((o.temporal.eye_closure_duration for o in valid if o.temporal), default=0.0), 2
        ),
        "ear_range": [
            round(min((o.features.eye_openness for o in valid if o.features), default=0), 3),
            round(max((o.features.eye_openness for o in valid if o.features), default=0), 3),
        ],
        "max_mouth_open_s": round(
            max((o.temporal.mouth_open_duration for o in valid if o.temporal), default=0.0), 2
        ),
        "yaw_range": [
            round(min((p.yaw for p in poses), default=0), 1),
            round(max((p.yaw for p in poses), default=0), 1),
        ],
        "pitch_range": [
            round(min((p.pitch for p in poses), default=0), 1),
            round(max((p.pitch for p in poses), default=0), 1),
        ],
        "presence_changes": presence,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=12.0)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    settings = PerceptionSettings()
    model = model_path(settings)
    if not model.is_file():
        print(f"Model missing at {model}. Run: uv run python scripts/fetch_model.py")
        return 1
    bus = EventBus()
    tracker = PresenceTracker(bus)
    tracker.attach()
    changes: list[str] = []
    bus.subscribe(PresenceChanged, lambda e: changes.append(e.current.value))
    sink = Sink()
    cam = CameraSettings(
        settings.camera_index, settings.capture_width, settings.capture_height, settings.capture_fps
    )
    engine = PerceptionEngine(
        lambda: OpenCVCamera(cam), lambda: MediaPipeFaceLandmarker(model), sink
    )
    results: dict[str, Any] = {}
    engine.start()
    try:
        drain(sink, bus, 3.0)
        if engine.state is not CameraState.ACTIVE:
            print(f"Camera is {engine.state.value}; stopping.")
            results["camera_state"] = engine.state.value
            return 1
        for sc in SCENARIOS:
            if args.only and sc.id not in args.only:
                continue
            print(f"\n[{sc.id}] {sc.instruction}")
            answer = input("Press Enter to record, s to skip, q to quit: ").strip().lower()
            if answer == "q":
                break
            if answer == "s":
                results[sc.id] = "skipped"
                continue
            for n in (3, 2, 1):
                print(f"  {n}…", flush=True)
                drain(sink, bus, 1.0)
            print("  recording", flush=True)
            changes.clear()
            obs = drain(sink, bus, args.seconds)
            summary = summarise(obs, list(changes), args.seconds)
            note = input("  Anything notable (optional, Enter to continue): ").strip()
            summary["tester_note"] = note
            results[sc.id] = summary
            print(json.dumps(summary, indent=2))
    finally:
        engine.stop()
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"phase2-manual-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(results, indent=2))
    print(f"\nSaved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
