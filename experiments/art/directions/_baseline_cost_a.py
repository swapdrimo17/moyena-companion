"""The same cost measurements as ``_harness_a.measure_cost``, taken on the
production Mochi Cloud v3 bubble (read-only use of ``SpeechBubble``), so the
directions can be compared with what ships. Offscreen, synthetic.

Run: QT_QPA_PLATFORM=offscreen uv run python experiments/art/directions/_baseline_cost_a.py
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _harness_a as h

from moyena.character.movement import Rect
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.ui import speech_bubble
from moyena.ui.speech_bubble import SpeechBubble

TONES = {
    "greeting": "GREETING",
    "check-in": "CHECK_IN",
    "break-offer": "BREAK",
    "acknowledgement": "ACK",
}


def main() -> int:
    QApplication.instance() or QApplication(sys.argv[:1])
    out = []
    bubble = SpeechBubble(animate=False)
    area = Rect(0, 0, 600, 230)
    anchor = Rect(433, 128, 86, 77)
    for case in h.CASES:
        for dark in (False, True):
            bubble.set_dark(dark)
            bubble.present(
                case.text,
                [(r, REPLY_LABELS[r]) for r in case.replies],
                anchor=anchor,
                areas=[area],
                tone=speech_bubble.BubbleTone[TONES[case.kind]],
            )
            QApplication.processEvents()
            row: dict[str, object] = {"kind": case.kind, "theme": "dark" if dark else "light"}
            cloud, _, outline = bubble._shapes()
            row["path_elements"] = cloud.elementCount() + outline.elementCount()
            row["window"] = f"{bubble.width()}x{bubble.height()}"
            for dpr in (1.0, 2.0):
                tag = f"{round(dpr)}x"
                times = []
                for _ in range(7):
                    bubble._body_pix = None
                    bubble._backdrop = None
                    t0 = time.perf_counter()
                    pix = bubble._backdrop_for(dpr)
                    times.append((time.perf_counter() - t0) * 1000)
                row[f"cold_{tag}_ms"] = round(statistics.median(times), 2)
                row[f"pixmap_{tag}_kib"] = round(
                    2 * pix.width() * pix.height() * 4 / 1024  # body layer + tail copy
                )
                img = QImage(
                    round(bubble.width() * dpr),
                    round(bubble.height() * dpr),
                    QImage.Format.Format_ARGB32_Premultiplied,
                )
                img.setDevicePixelRatio(dpr)
                paints = []
                for _ in range(60):
                    t0 = time.perf_counter()
                    p = QPainter(img)
                    bubble.render(p, QPoint(0, 0))
                    p.end()
                    paints.append((time.perf_counter() - t0) * 1000)
                row[f"paint_{tag}_ms"] = round(statistics.median(paints), 3)
            out.append(row)
            print(row)
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if target:
        target.write_text(json.dumps(out, indent=1))
    bubble.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
