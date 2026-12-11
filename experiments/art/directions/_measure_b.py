"""Measure directions B: WCAG contrast of every text run over every desktop,
and rendering cost. Also a rough cost reference for the Mochi Cloud v3
bubble (the production widget, 1x only, timed through ``grab()``).

Usage: QT_QPA_PLATFORM=offscreen uv run python -m experiments.art.directions._measure_b
Writes metrics.json into each direction's output folder and prints tables.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from dataclasses import asdict
from typing import Any

from moyena.character.movement import Rect
from moyena.dialogue.feedback import Reply
from moyena.ui import speech_bubble
from moyena.ui.speech_bubble import SpeechBubble

from . import _harness_b as hb
from .animated_fantasy.fantasy import AnimatedFantasy
from .liquid_jelly.jelly import LiquidJelly


def v3_reference() -> dict[str, Any]:
    """Mochi Cloud v3 at 1x: present() to the first grab (lays out, shows
    and builds its cached backdrop) and warm grabs, for the check-in.
    Includes widget overhead, so it is only a
    rough reference."""
    out: dict[str, Any] = {}
    replies = [
        (Reply.STILL_WORKING, "Still working"),
        (Reply.JUST_BROWSING, "Just browsing"),
        (Reply.DONT_DISTURB, "Quiet time"),
    ]
    colds, warms = [], []
    for _ in range(5):
        b = SpeechBubble(animate=False)
        b.set_dark(False)
        t0 = time.perf_counter()
        b.present(
            "Psst… 25 minutes already. Still at it?",
            replies,
            anchor=Rect(500, 130, 86, 77),
            areas=[Rect(0, 0, 800, 400)],
            tone=speech_bubble.BubbleTone.CHECK_IN,
        )
        hb.app().processEvents()
        b.grab()  # present + show + first paint: lays out and builds its backdrop
        colds.append((time.perf_counter() - t0) * 1000)
        for _ in range(20):
            t0 = time.perf_counter()
            b.grab()
            warms.append((time.perf_counter() - t0) * 1000)
        out["size"] = f"{b.width()}x{b.height()}"
        b.close()
    out["present_to_first_grab_ms"] = statistics.median(colds)
    out["warm_grab_ms"] = statistics.median(warms)
    out["backdrop_kb_1x"] = round(b.width() * b.height() * 4 / 1024, 1)
    return out


def main() -> int:
    hb.app()
    report: dict[str, Any] = {}
    for design in (LiquidJelly(), AnimatedFantasy()):
        # warm up fonts and numpy once, so the first timed build is fair
        design.build(hb.CASES[0], False).render_backdrop(1.0)
        rows = hb.measure_contrast(design, 1.0) + hb.measure_contrast(design, 2.0)
        cost = hb.measure_cost(design)
        worst = min(rows, key=lambda r: r.minimum)
        body = [r for r in rows if r.label not in _labels()]
        btn = [r for r in rows if r.label in _labels()]
        print(f"\n== {design.title}")
        print(
            f"contrast min overall {worst.minimum:.2f} "
            f"({worst.case}/{worst.theme}/{worst.bg} '{worst.label}')"
        )
        for name, sel in (("message", body), ("answers", btn)):
            if sel:
                w = min(sel, key=lambda r: r.minimum)
                print(
                    f"  {name}: min {w.minimum:.2f} ({w.case}/{w.theme}/{w.bg} '{w.label}'), "
                    f"p05-min {min(r.p05 for r in sel):.2f}"
                )
        per = {}
        for theme in hb.THEMES:
            for bg in hb.BACKGROUNDS:
                sel = [r for r in rows if r.theme == theme and r.bg == bg]
                per[f"{theme}/{bg}"] = round(min(r.minimum for r in sel), 2)
        print("  min by theme/desktop:", per)
        print("  case/theme size cold1x cold2x paint1x paint2x mem1x mem2x paths images")
        for c in cost:
            print(
                f"  {c.case}/{c.theme} {c.size} {c.cold_1x_ms:.1f} {c.cold_2x_ms:.1f} "
                f"{c.paint_1x_ms:.2f} {c.paint_2x_ms:.2f} {c.mem_1x_kb:.0f} {c.mem_2x_kb:.0f} "
                f"{c.paths} {c.images}"
            )
        props = hb.proportions(design)
        print("  proportions (bubble / body): case WxH  w h box-area ink-area")
        for q in props:
            print(
                f"  {q.case} {q.width:.0f}x{q.height:.0f} {q.w_ratio:.2f} {q.h_ratio:.2f} "
                f"{q.box_area_ratio:.2f} {q.ink_area_ratio:.2f}"
            )
        data = {
            "proportions": [asdict(q) for q in props],
            "contrast": [asdict(r) for r in rows],
            "contrast_min_by_theme_desktop": per,
            "cost": [asdict(c) for c in cost],
        }
        report[design.name] = data
        path = hb.OUT_ROOT / design.name / "metrics.json"
        path.write_text(json.dumps(data, indent=1))
    ref = v3_reference()
    print("\n== Mochi Cloud v3 reference (1x, via grab):", ref)
    (hb.OUT_ROOT / "liquid_jelly" / "v3-reference-cost.json").write_text(json.dumps(ref, indent=1))
    return 0


def _labels() -> set[str]:
    return {r for c in hb.CASES for r in c.replies}


if __name__ == "__main__":
    sys.exit(main())
