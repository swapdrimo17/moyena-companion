"""Probe for ``test_r1_first_bubble_of_a_fresh_app_is_quick``; run in its own
process, so nothing (fonts, page images) is warm yet. Not a test module.

Builds the app on a temporary config with no camera, leaves it idle for a
second (time for any bounded pre-warming), then has its own policy offer a
break and times the first bubble: words chosen and laid out, window shown
and its first frame painted. Prints one JSON line with the timings.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the repository, for tests.*


def main() -> int:
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415

    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415
    from moyena.state.events import BehaviourDecided  # noqa: PLC0415
    from moyena.state.schema import (  # noqa: PLC0415
        DecisionKind,
        Estimate,
        HumanState,
        Reliability,
        SensorReport,
        SensorStatus,
    )
    from tests.acceptance.conftest import ScriptedActivity, refusing_camera  # noqa: PLC0415
    from tests.synthetic import FakeExtractor  # noqa: PLC0415

    t0 = time.perf_counter()
    qt = create_qt_app([])
    with tempfile.TemporaryDirectory() as tmp:
        app = MoyenaApp(
            qt,
            Path(tmp) / "config.toml",
            camera_factory=refusing_camera,
            extractor_factory=FakeExtractor,
            activity_source=ScriptedActivity(),
        )
        app.lifecycle.start()
        app.overlay.place(None)
        app.overlay.show()
        built = time.perf_counter() - t0
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.01)
        try:
            now = time.monotonic()

            def est(dim: str, state: str, since: float) -> Estimate:
                return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)

            sensors = SensorReport(
                SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE
            )
            state = HumanState(
                est("presence", "present", now - 600),
                est("activity", "active", now - 600),
                est("fatigue", "elevated", now - 120),
                sensors,
                now,
                est("computer", "available", now - 600),
            )
            policy = app.state.engine.policy
            # A fresh app holds unsolicited bubbles for the mode's minimum gap
            # (Milestone 1); this probe times the bubble, not that hold.
            policy.config = replace(policy.config, startup_hold=False)
            decision = policy.decide(state)
            if decision.kind is not DecisionKind.SUGGEST_BREAK:
                print(f"unexpected decision {decision}", file=sys.stderr)
                return 1
            bubble = app.speech.bubble
            t1 = time.perf_counter()
            app.bus.publish(BehaviourDecided(decision))
            bubble.grab()
            first = time.perf_counter() - t1
            if not bubble.isVisible():
                print("the bubble did not show", file=sys.stderr)
                return 1
        finally:
            app.lifecycle.stop()
    print(json.dumps({"build_s": round(built, 4), "first_bubble_s": round(first, 4)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
