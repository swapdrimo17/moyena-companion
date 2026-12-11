"""Phase 2.1 labelled real-camera session (A1, A2, A5).

Usage:  uv run python scripts/labelled_session.py [--only ID ...] [--no-voice]

Guides you through labelled segments with spoken cues (macOS ``say``), so the
eyes-closed segments work without reading the screen. For each segment it
records, per camera frame, *numbers only*: observation status, raw eye aspect
ratios, mouth opening, head angles, tracking quality and whole-frame
brightness/contrast/detail. No image is ever stored.

Two files are written:

* A PRIVATE per-frame trace, outside the repository, in
  ``<Moyena data dir>/private/`` (on macOS: ~/Library/Application Support/
  Moyena/private/). It never leaves your machine unless you move it. It is the
  input for ``scripts/replay_eye_methods.py``. Delete it whenever you like.
* An aggregate summary (counts and ranges per segment, no per-frame data) in
  ``--out`` (default ``measurements/``), which is safe to share.

Segments (each starts when you press Enter; s skips, q stops):
  normal       look at the screen normally, blink naturally            40 s
  keyboard     look down at the keyboard and type, eyes open           40 s
  blinks       blink once at each spoken "blink" (12 cues)             ~32 s
  closures     close at "close", open at "open" (4 x 3 s)              ~30 s
  glasses      wear glasses, look at the screen, blink at cues         30 s
  two_people   a second person in view next to you                     20 s
  covered      cover the lens fully at "cover", uncover at "uncover"   30 s
  dark         room lights off, screen dimmed, sit normally            30 s
  cycles       automatic: camera on/off 20 times, no action needed     ~60 s
"""

from __future__ import annotations

import argparse
import json
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from moyena.config import PerceptionSettings, default_data_dir, model_path
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import PresenceChanged, PresenceTracker
from moyena.perception.camera import CameraSettings, OpenCVCamera
from moyena.perception.engine import PerceptionEngine
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.isolation.client import IsolatedFaceLandmarker
from moyena.perception.schema import CameraState

# (time offset in s, spoken word) cues; the label applies to the whole segment.
Cue = tuple[float, str]


@dataclass(frozen=True)
class Segment:
    id: str
    instruction: str
    seconds: float
    cues: tuple[Cue, ...] = ()
    # What the eyes are doing, for scoring: "open", "cued" (see cues) or None.
    eyes: str | None = "open"
    optional: bool = False


def _blink_cues(n: int, first: float, every: float) -> tuple[Cue, ...]:
    return tuple((first + i * every, "blink") for i in range(n))


def _closure_cues(n: int, first: float, closed: float, gap: float) -> tuple[Cue, ...]:
    cues: list[Cue] = []
    t = first
    for _ in range(n):
        cues += [(t, "close"), (t + closed, "open")]
        t += closed + gap
    return tuple(cues)


SEGMENTS = (
    Segment("normal", "Look at the screen normally and blink naturally.", 40.0),
    Segment(
        "keyboard",
        "Look down at your keyboard and type (anything), keeping your eyes open "
        "and on the keys. Do not look up until the end.",
        40.0,
    ),
    Segment(
        "blinks",
        "Look at the screen. Blink once, normally, each time you hear 'blink'.",
        33.0,
        _blink_cues(12, 2.0, 2.5),
        eyes="cued",
    ),
    Segment(
        "closures",
        "Look at the screen. Close your eyes at 'close' and open them at 'open'.",
        31.0,
        _closure_cues(4, 2.0, 3.0, 4.0),
        eyes="cued",
    ),
    Segment(
        "glasses",
        "Put on glasses, look at the screen, blink at each 'blink'. Skip with s if you have none.",
        30.0,
        _blink_cues(8, 3.0, 3.0),
        eyes="cued",
        optional=True,
    ),
    Segment(
        "two_people",
        "Have a second person lean into view next to you. Skip with s if nobody is around.",
        20.0,
        eyes=None,
        optional=True,
    ),
    Segment(
        "covered",
        "Cover the camera lens completely at 'cover' and uncover it at 'uncover'.",
        30.0,
        ((3.0, "cover"), (23.0, "uncover")),
        eyes=None,
    ),
    Segment(
        "dark",
        "Turn the room lights off and dim the screen as far as you can, then sit normally.",
        30.0,
        eyes=None,
        optional=True,
    ),
)

TRACE_COLUMNS = (
    "t",
    "status",
    "faces",
    "ear_left",
    "ear_right",
    "mouth",
    "yaw",
    "pitch",
    "roll",
    "quality",
    "brightness",
    "contrast",
    "detail",
    "inference_ms",
    "eye_state",
    "eye_closure_s",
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
            item = sink.q.get(timeout=min(remaining, 0.05))
        except queue.Empty:
            continue
        if isinstance(item, PerceptionObservation):
            out.append(item)
            bus.publish(item)
        elif isinstance(item, CameraStateChanged):
            print(f"  camera: {item.current.value} {item.detail}")
            bus.publish(item)
    return out


class Voice:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled and shutil.which("say") is not None

    def say(self, text: str) -> None:
        print(f"  >> {text}", flush=True)
        if self.enabled:
            subprocess.Popen(["say", "-r", "220", text])


def row(o: PerceptionObservation, start: float) -> list[Any]:
    f, tm, fs = o.features, o.temporal, o.frame_stats
    pose = f.head_pose if f else None

    def r(v: float | None, n: int = 4) -> float | None:
        return None if v is None else round(v, n)

    return [
        round(o.timestamp - start, 4),
        o.status.value,
        o.face_count,
        r(f.left_eye_openness) if f else None,
        r(f.right_eye_openness) if f else None,
        r(f.mouth_openness) if f else None,
        r(pose.yaw, 2) if pose else None,
        r(pose.pitch, 2) if pose else None,
        r(pose.roll, 2) if pose else None,
        r(o.quality, 3),
        r(fs.brightness, 1) if fs else None,
        r(fs.contrast, 2) if fs else None,
        r(fs.detail, 2) if fs else None,
        r(o.inference_time * 1000 if o.inference_time else None, 2),
        tm.eye_state.value if tm else None,
        r(tm.eye_closure_duration, 3) if tm else None,
    ]


def _range(values: list[float]) -> list[float] | None:
    return [round(min(values), 3), round(max(values), 3)] if values else None


def summarise(obs: list[PerceptionObservation], presence: list[str]) -> dict[str, Any]:
    """Aggregate numbers only; this is what may be committed."""
    valid = [o for o in obs if o.features is not None]
    events = [e for o in obs if o.temporal for e in o.temporal.closure_events]
    fs = [o.frame_stats for o in obs if o.frame_stats is not None]
    pitches = [o.features.head_pose.pitch for o in valid if o.features and o.features.head_pose]
    return {
        "observations": len(obs),
        "status_counts": dict(Counter(o.status.value for o in obs)),
        "eye_state_counts": dict(Counter(o.temporal.eye_state.value for o in obs if o.temporal)),
        "closure_events": dict(Counter(e.kind.value for e in events)),
        "pitch_range": _range(pitches),
        "brightness_range": _range([s.brightness for s in fs]),
        "contrast_range": _range([s.contrast for s in fs]),
        "detail_range": _range([s.detail for s in fs]),
        "presence_changes": presence,
    }


@dataclass
class Session:
    bus: EventBus
    sink: Sink
    voice: Voice
    changes: list[str] = field(default_factory=list)


def record(session: Session, seg: Segment) -> tuple[list[PerceptionObservation], float, list[Cue]]:
    for n in (3, 2, 1):
        print(f"  {n}…", flush=True)
        drain(session.sink, session.bus, 1.0)
    session.voice.say("start")
    session.changes.clear()
    start = time.monotonic()
    spoken: list[Cue] = []
    obs: list[PerceptionObservation] = []
    pending = list(seg.cues)
    while (elapsed := time.monotonic() - start) < seg.seconds:
        while pending and pending[0][0] <= elapsed:
            _, word = pending.pop(0)
            spoken.append((round(time.monotonic() - start, 3), word))
            session.voice.say(word)
        step = min(0.05, seg.seconds - elapsed)
        obs += [o for o in drain(session.sink, session.bus, step) if o.timestamp >= start]
    session.voice.say("done")
    return obs, start, spoken


def activation_cycles(make_engine: Callable[[Sink], PerceptionEngine], n: int) -> dict[str, Any]:
    starts: list[float] = []
    stops: list[float] = []
    unclean = 0
    for i in range(n):
        sink = Sink()
        engine = make_engine(sink)
        t = time.monotonic()
        engine.start()
        while engine.state is not CameraState.ACTIVE and time.monotonic() - t < 15.0:
            time.sleep(0.01)
        if engine.state is CameraState.ACTIVE:
            starts.append(time.monotonic() - t)
        time.sleep(1.0)
        t = time.monotonic()
        if not engine.stop():
            unclean += 1
        stops.append(time.monotonic() - t)
        print(f"  cycle {i + 1}/{n}: stop {stops[-1] * 1000:.0f} ms", flush=True)
    alive = [t.name for t in threading.enumerate() if t.name.startswith("moyena-")]

    def ms(v: list[float]) -> dict[str, float] | None:
        if not v:
            return None
        s = sorted(v)
        return {
            "mean": round(sum(v) / len(v) * 1000, 1),
            "p95": round(s[int(0.95 * (len(s) - 1))] * 1000, 1),
            "max": round(s[-1] * 1000, 1),
        }

    return {
        "cycles": n,
        "reached_active": len(starts),
        "start_to_active_ms": ms(starts),
        "stop_ms": ms(stops),
        "release_unconfirmed": unclean,
        "perception_threads_after": alive,
    }


def main() -> int:  # noqa: PLR0915 (one linear interactive script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--cycles", type=int, default=20)
    args = ap.parse_args()
    settings = PerceptionSettings()
    model = model_path(settings)
    if not model.is_file():
        print(f"Model missing at {model}. Run: uv run python scripts/fetch_model.py")
        return 1
    cam = CameraSettings(
        settings.camera_index, settings.capture_width, settings.capture_height, settings.capture_fps
    )

    def make_engine(sink: Sink) -> PerceptionEngine:
        return PerceptionEngine(
            lambda: OpenCVCamera(cam), lambda: IsolatedFaceLandmarker(model), sink
        )

    bus = EventBus()
    PresenceTracker(bus).attach()
    session = Session(bus, Sink(), Voice(not args.no_voice))
    bus.subscribe(PresenceChanged, lambda e: session.changes.append(e.current.value))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    private_dir = default_data_dir() / "private"
    summary: dict[str, Any] = {"started": stamp}
    trace: dict[str, Any] = {"columns": TRACE_COLUMNS, "segments": {}}
    engine = make_engine(session.sink)
    engine.start()
    try:
        drain(session.sink, bus, 3.0)
        if engine.state is not CameraState.ACTIVE:
            print(f"Camera is {engine.state.value}; stopping.")
            return 1
        for seg in SEGMENTS:
            if args.only and seg.id not in args.only:
                continue
            print(f"\n[{seg.id}] {seg.instruction} ({seg.seconds:.0f} s)")
            answer = input("Press Enter to record, s to skip, q to quit: ").strip().lower()
            if answer == "q":
                break
            if answer == "s":
                summary[seg.id] = "skipped"
                continue
            obs, start, spoken = record(session, seg)
            seg_summary = summarise(obs, list(session.changes))
            seg_summary["eyes_label"] = seg.eyes
            seg_summary["cues"] = spoken
            seg_summary["tester_note"] = input("  Anything notable (optional): ").strip()
            summary[seg.id] = seg_summary
            trace["segments"][seg.id] = {
                "eyes": seg.eyes,
                "cues": spoken,
                "rows": [row(o, start) for o in obs],
            }
            print(json.dumps({k: v for k, v in seg_summary.items() if k != "cues"}, indent=2))
    finally:
        engine.stop()
    if not args.only or "cycles" in args.only:
        print(f"\n[cycles] camera on/off {args.cycles} times; no action needed.")
        summary["cycles"] = activation_cycles(make_engine, args.cycles)
        print(json.dumps(summary["cycles"], indent=2))

    private_dir.mkdir(parents=True, exist_ok=True)
    trace_path = private_dir / f"phase21-labelled-{stamp}.trace.json"
    trace_path.write_text(json.dumps(trace))
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"phase21-labelled-{stamp}.json"
    out.write_text(json.dumps(summary, indent=2))
    print(f"\nSaved summary (shareable): {out}")
    print(f"Saved per-frame trace (PRIVATE, stays on this Mac): {trace_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
