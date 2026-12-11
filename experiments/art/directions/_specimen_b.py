"""Type specimen for directions B: the candidate OFL fonts at the sizes a
bubble uses, 1x and 2x, on cream and on night ink.

Baloo 2, Quicksand and Comfortaa were evaluated in the first run (the saved
specimen shows them); only the fonts in use (Fredoka, Grandstander, plus the
bundled Nunito) are kept in the repository, so rows for missing fonts are
skipped.

Usage: QT_QPA_PLATFORM=offscreen uv run python -m experiments.art.directions._specimen_b
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QImage, QPainter

from . import _harness_b as hb

SAMPLES = (
    ("nunito", 800, 600),
    ("fredoka", 500, 500),
    ("fredoka", 600, 500),
    ("baloo2", 600, 600),
    ("grandstander", 600, 500),
    ("grandstander", 700, 600),
    ("quicksand", 700, 700),
    ("comfortaa", 700, 700),
)


def main() -> int:
    hb.app()
    have = hb.load_fonts()
    samples = [s for s in SAMPLES if s[0] in have]
    out = hb.OUT_ROOT / "liquid_jelly" / "type-specimen-in-use@{}x.png"
    for dpr in (1.0, 2.0):
        w, h = 760, 40 + 54 * len(samples)
        img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(QColor(250, 250, 250))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(hb.font("nunito", 13, 700))
        p.setPen(QColor(40, 40, 50))
        p.drawText(
            QPointF(10, 22),
            f"Candidate fonts, actual size @{round(dpr)}x (17 px message, 13 px answer)",
        )
        y = 40.0
        for key, wt, bw in samples:
            for col, (bg, fg) in enumerate(
                (
                    (QColor(252, 248, 238), QColor(60, 40, 30)),
                    (QColor(32, 30, 60), QColor(250, 240, 220)),
                )
            ):
                x = 10 + col * 375
                p.fillRect(QRectF(x, y, 365, 48), bg)
                p.setPen(fg)
                p.setFont(hb.font(key, 17, wt))
                p.drawText(QPointF(x + 8, y + 21), "Psst… 25 minutes already.")
                p.setFont(hb.font(key, 13, bw))
                p.drawText(
                    QPointF(x + 8, y + 41), f"Still working · Remind me later   [{key} {wt}]"
                )
            y += 54
        p.end()
        img.save(str(out).format(round(dpr)))
        print(str(out).format(round(dpr)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
