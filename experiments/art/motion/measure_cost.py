"""CPU cost of each motion, in real time on the offscreen platform.

Usage:
    QT_QPA_PLATFORM=offscreen uv run python -m experiments.art.motion.measure_cost OUT.json \
        [--scale 1|2] [--repeat 5]

Each motion plays on the real widget with the real event loop (the
animation framework's ~60 Hz tick): paints are counted and every
``paintEvent`` is timed with ``perf_counter``. Moyena's reactions are timed
as ``CharacterRenderer.draw`` calls into an image the size of its window,
once per 60 Hz frame (the overlay already repaints while it animates). The
current v3 bubble (production code, ``animate=True``) is measured the same
way for comparison. Offscreen raster painting on this machine, not a Mac:
compare the rows with each other, not with a Mac's absolute numbers.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter, QPaintEvent
from PySide6.QtWidgets import QApplication

from experiments.art.motion import timelines as tl
from experiments.art.motion.bubble import MotionSpeechBubble
from experiments.art.motion.paint import paint_character
from experiments.art.motion.timing import Frame, MotionPrefs, Timeline, Variant
from moyena.appearance.skins import skin_named
from moyena.character.movement import Rect
from moyena.dialogue.feedback import Reply
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import SpeechBubble


def main() -> int:  # noqa: PLR0912, PLR0915
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--scale", type=int, default=1, choices=(1, 2))
    ap.add_argument("--repeat", type=int, default=5)
    args = ap.parse_args()
    if args.scale != 1:
        os.environ.setdefault("QT_SCALE_FACTOR", str(args.scale))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    app = QApplication.instance() or QApplication(sys.argv[:1])
    area = Rect(0, 0, 900, 500)
    anchor = Rect(700, 330, 86, 77)
    replies = [
        (Reply.STILL_WORKING, "Still working"),
        (Reply.JUST_BROWSING, "Just browsing"),
        (Reply.DONT_DISTURB, "Quiet time"),
    ]
    text = "Psst… 25 minutes already. Still at it?"

    def pump(ms: float) -> None:
        end = time.perf_counter() + ms / 1000
        while time.perf_counter() < end:
            app.processEvents()
            time.sleep(0.001)

    class TimedV3(SpeechBubble):
        def __init__(self) -> None:
            super().__init__(animate=True)
            self.paints = 0
            self.paint_seconds = 0.0

        def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
            t0 = time.perf_counter()
            super().paintEvent(event)
            self.paints += 1
            self.paint_seconds += time.perf_counter() - t0

    rows: list[dict[str, Any]] = []

    def record(name: str, runs: list[tuple[int, float, float, int]]) -> None:
        paints = statistics.median(r[0] for r in runs)
        total = statistics.median(r[1] for r in runs) * 1000
        dur = statistics.median(r[2] for r in runs)
        idle = max(r[3] for r in runs)
        rows.append(
            {
                "motion": name,
                "duration_ms": round(dur),
                "paints": paints,
                "avg_paint_ms": round(total / paints, 3) if paints else 0.0,
                "total_paint_ms": round(total, 2),
                "idle_paints_after": idle,
            }
        )
        print(rows[-1], flush=True)

    # -- the current v3 bubble ---------------------------------------------------------
    for label, leave in (
        ("v3 entrance (production fade+scale)", False),
        ("v3 exit (production fade)", True),
    ):
        runs = []
        b3 = TimedV3()
        b3.present(text, replies, anchor=anchor, areas=[area])
        b3.finish_motion()
        pump(60)
        for _ in range(args.repeat):
            if leave:
                b3.present(text, replies, anchor=anchor, areas=[area])
                b3.finish_motion()
                pump(40)
            else:
                b3.hide()
                pump(20)
            p0, s0, t0 = b3.paints, b3.paint_seconds, time.perf_counter()
            if leave:
                b3.dismiss()
            else:
                b3.present(text, replies, anchor=anchor, areas=[area])
            while b3.animating:
                app.processEvents()
                time.sleep(0.0005)
            dur = (time.perf_counter() - t0) * 1000
            pump(40)
            p1, s1 = b3.paints, b3.paint_seconds
            pump(1000 if _ == 0 else 200)
            runs.append((p1 - p0, s1 - s0, dur, b3.paints - p1))
        b3.close()
        record(label, runs)

    # -- the new motion ----------------------------------------------------------------
    def bubble_only(src: Timeline, pick: str = "bubble") -> Timeline:
        def at(t: float) -> Frame:
            f = src.at(t)
            return Frame(bubble=f.ack if pick == "ack" else f.bubble)

        return Timeline(src.name, src.duration_ms, at)

    cases: list[tuple[str, Variant, Timeline]] = []
    for v in Variant:
        cases.append(
            (
                f"4a wind-up + droplet entrance (droplet+spring+squash) [{v.value}]",
                v,
                bubble_only(tl.build("4a-anticipation", v)),
            )
        )
    cases += [
        (
            "1 emergence, ease (droplet, lobes) [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("1-emergence", Variant.NORMAL)),
        ),
        (
            "2 squash and stretch (cached art) [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("2-squash-stretch", Variant.NORMAL)),
        ),
        (
            "3 elastic spring (cached art) [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("3-elastic", Variant.NORMAL)),
        ),
        (
            "8 everyday entrance (wind-up, cached art, spring + squash) [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("8-everyday-entrance", Variant.NORMAL)),
        ),
        (
            "5a entrance + word fade-in [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("5a-word-fade", Variant.NORMAL)),
        ),
        (
            "5b entrance + text pulse [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("5b-text-pulse", Variant.NORMAL)),
        ),
        (
            "6 pills: hover, press, release, glow, question exits [normal]",
            Variant.NORMAL,
            bubble_only(tl.build("6-buttons", Variant.NORMAL)),
        ),
    ]
    for v in Variant:
        cases.append(
            (f"7 disappearance [{v.value}]", v, bubble_only(tl.build("7-disappearance", v)))
        )

    for label, v, timeline in cases:
        b = MotionSpeechBubble(MotionPrefs(reduced=v is Variant.REDUCED, calm=v is Variant.CALM))
        b.present(text, replies, anchor=anchor, areas=[area])
        b.finish_motion()
        pump(60)
        runs = []
        for i in range(args.repeat):
            p0, s0, t0 = b.paints, b.paint_seconds, time.perf_counter()
            b.motion.play(timeline)
            while b.animating:
                app.processEvents()
                time.sleep(0.0005)
            dur = (time.perf_counter() - t0) * 1000
            pump(40)
            p1, s1 = b.paints, b.paint_seconds
            pump(1000 if i == 0 else 200)
            runs.append((p1 - p0, s1 - s0, dur, b.paints - p1))
            b.motion.play(Timeline("reset", 0.0, lambda _t: Frame()))
            pump(30)
        b.close()
        record(label, runs)

    # -- Moyena's reactions: renderer.draw per 60 Hz frame -------------------------------
    renderer = CharacterRenderer(skin_named("jelly_mochi"))
    scale = float(args.scale)
    rect = QRectF(0, 0, 102, 120)
    for name in ("4a-anticipation", "4b-take-a-break", "4c-still-working"):
        timeline = tl.build(name, Variant.NORMAL)
        n = int(timeline.duration_ms * 60 / 1000) + 1
        times = []
        for _ in range(args.repeat):
            img = QImage(
                round(102 * scale), round(120 * scale), QImage.Format.Format_ARGB32_Premultiplied
            )
            img.setDevicePixelRatio(scale)
            t0 = time.perf_counter()
            for i in range(n):
                img.fill(0)
                p = QPainter(img)
                paint_character(p, renderer, rect, timeline.at(i * 1000 / 60).character)
                p.end()
            times.append(time.perf_counter() - t0)
        total = statistics.median(times) * 1000
        rows.append(
            {
                "motion": f"Moyena {name} (renderer.draw, 60 Hz)",
                "duration_ms": round(timeline.duration_ms),
                "paints": n,
                "avg_paint_ms": round(total / n, 3),
                "total_paint_ms": round(total, 2),
                "idle_paints_after": 0,
            }
        )
        print(rows[-1], flush=True)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"scale": args.scale, "rows": rows}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
