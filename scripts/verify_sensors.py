"""Phase 3.1, item 2: check the non-camera sensors and app states on a real Mac.

Usage:  uv run python scripts/verify_sensors.py [--minutes 20]

Runs Moyena (camera off unless you turn it on from the menu) and, once per
state tick, records the raw sensor readings next to what the engine made of
them. Only changes are printed and saved, with their time. Follow the guide
it prints; each step says what the expected outcome is, so a mismatch is
visible straight away.

For sleep it records three clocks at every tick: wall time (time.time),
time.monotonic() and the sleep-inclusive clock the SleepDetector uses. After
a wake the report puts the real gap in wall time next to the sleep length
the detector reported, which is the check the brief asks for.

Saves measurements/phase31-sensors-*.json. Nothing about the person is
recorded: sensor states, engine states and timings only. Ctrl-C ends early.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer

from moyena.app import MoyenaApp, create_qt_app
from moyena.state.activity import ActivitySample, _sleep_inclusive_clock

GUIDE = """
Steps (take them in order; times are approximate, the script keeps going):
  1. Sit and type or move the mouse for 30 s.         expect activity active, presence present
  2. Stop touching anything for 90 s.                  expect activity idle; presence unknown
                                                       after ~2 min, never absent
  3. Lock the screen (Ctrl-Cmd-Q) for 60 s, unlock.    expect computer locked -> available,
                                                       presence unknown (not absent), no greeting
                                                       (lock under 5 min)
  4. Lock again for 6 minutes, then unlock and type.   expect a session_resumed greeting
  5. Apple menu > Sleep. Wait 3 min, wake, unlock.     expect a wake with the sleep length,
                                                       computer sleeping noted, then available
  6. Pause from the menu for 30 s, then resume.        expect paused true -> false
  7. Turn the camera on, sit in view 30 s, turn it off. expect camera active -> stopping -> off
  8. Close the lid or cover nothing: just quit (Ctrl-C) when done.
"""

FIELDS = (
    "idle_s_bucket",
    "locked",
    "activity",
    "presence",
    "computer",
    "decision",
    "trigger",
    "camera",
    "paused",
)


def bucket(idle: float | None) -> str:
    if idle is None:
        return "unknown"
    for edge in (5, 30, 60, 120, 300):
        if idle < edge:
            return f"<{edge}s"
    return ">=300s"


def main() -> int:  # noqa: PLR0915 (one linear script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=20.0)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()

    qt = create_qt_app(sys.argv[:1])
    args.out.mkdir(parents=True, exist_ok=True)
    config_path = args.out / "verify-config.toml"  # throwaway; not the user's config
    app = MoyenaApp(qt, config_path)
    inclusive = _sleep_inclusive_clock()

    last_sample: list[ActivitySample | None] = [None]
    source = app.state.source
    original_sample = source.sample

    def sample() -> ActivitySample:
        s = original_sample()
        last_sample[0] = s
        return s

    source.sample = sample  # type: ignore[method-assign]

    wakes: list[dict[str, Any]] = []
    original_poll = app.state._sleep.poll

    def poll() -> Any:
        ev = original_poll()
        if ev is not None:
            wakes.append({"detector_seconds": ev.seconds, "at_wall": time.time()})
        return ev

    app.state._sleep.poll = poll  # type: ignore[method-assign]

    t0 = time.time()
    changes: list[dict[str, Any]] = []
    prev: dict[str, Any] = {}
    clocks: list[tuple[float, float, float]] = []  # (wall, monotonic, inclusive)
    gaps: list[dict[str, float]] = []
    original_tick = app.state.tick

    def tick() -> None:
        wall, mono, inc = time.time(), time.monotonic(), inclusive()
        if clocks:
            w0, m0, i0 = clocks[-1]
            if wall - w0 > 5.0:  # the tick loop stopped: sleep, or the app was suspended
                gaps.append(
                    {
                        "at_s": round(wall - t0, 1),
                        "wall_gap_s": round(wall - w0, 1),
                        "monotonic_gap_s": round(mono - m0, 1),
                        "inclusive_gap_s": round(inc - i0, 1),
                    }
                )
        clocks.append((wall, mono, inc))
        original_tick()
        out = app.state.last
        s = last_sample[0]
        now: dict[str, Any] = {
            "idle_s_bucket": bucket(s.idle_seconds if s else None),
            "locked": s.screen_locked if s else None,
            "camera": app.perception.camera_state.value,
            "paused": app.lifecycle.paused,
        }
        if out is not None:
            st = out.state
            now["activity"] = st.activity.state
            now["presence"] = st.presence.state
            now["computer"] = st.computer.state if st.computer else None
            now["decision"] = out.decision.kind.value if out.decision.proactive else None
            now["trigger"] = out.decision.trigger.value if out.decision.trigger else None
        diff = {k: (prev.get(k), now.get(k)) for k in FIELDS if prev.get(k) != now.get(k)}
        # A change can happen and undo itself within one tick (the computer is
        # recorded as SLEEPING at wake, then becomes locked or available), so
        # engine transitions are logged even when no sampled field differs.
        notes = list(out.transitions) if out is not None else []
        if diff or notes:
            row = {"t_s": round(wall - t0, 1), **{k: v[1] for k, v in diff.items()}}
            if notes:
                row["why"] = notes
            changes.append(row)
            stamp = time.strftime("%H:%M:%S")
            parts = [f"{k}: {a} -> {b}" for k, (a, b) in diff.items()] or notes
            print(stamp, "  ".join(parts), flush=True)
        prev.update(now)

    app.state._timer.timeout.disconnect()
    app.state._timer.timeout.connect(tick)
    app.state.tick = tick  # type: ignore[method-assign]

    def on_started() -> None:
        QTimer.singleShot(round(args.minutes * 60_000), lambda: app.lifecycle.request_quit("done"))

    print(f"Sensor check for up to {args.minutes:g} min. Camera is off.", flush=True)
    print(f"idle sensor: {source.idle_available}, lock sensor: {source.lock_available}")
    print(GUIDE, flush=True)
    app.run(on_started)

    sleep_checks = []
    for g in gaps:
        near = [w for w in wakes if abs((w["at_wall"] - t0) - g["at_s"]) < 10]
        sleep_checks.append(
            {
                **g,
                "detector_seconds": near[0]["detector_seconds"] if near else None,
                "detector_error_s": (
                    round(near[0]["detector_seconds"] - g["wall_gap_s"], 1)
                    if near and near[0]["detector_seconds"] is not None
                    else None
                ),
            }
        )
    report = {
        "machine": platform.platform(),
        "python": platform.python_version(),
        "sensors": {"idle": source.idle_available, "lock": source.lock_available},
        "minutes_run": round((time.time() - t0) / 60, 1),
        "changes": changes,
        "tick_gaps_and_wakes": sleep_checks,
        "wakes_without_gap": [
            w for w in wakes if not any(abs((w["at_wall"] - t0) - g["at_s"]) < 10 for g in gaps)
        ],
    }
    out = args.out / f"phase31-sensors-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(report, indent=2))
    config_path.unlink(missing_ok=True)
    print(json.dumps({"tick_gaps_and_wakes": sleep_checks}, indent=2))
    print(f"\nSaved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
