"""Render every Liquid jelly preview.

Usage: QT_QPA_PLATFORM=offscreen uv run python -m experiments.art.directions.liquid_jelly.render
"""

from __future__ import annotations

import sys
from pathlib import Path

from .. import _harness_b as hb
from .jelly import LiquidJelly

OUT = hb.OUT_ROOT / "liquid_jelly"


def main() -> int:
    hb.app()
    design = LiquidJelly()
    quick = "--quick" in sys.argv
    if quick:
        out = Path(sys.argv[sys.argv.index("--quick") + 1])
        out.mkdir(parents=True, exist_ok=True)
        rows = []
        for case in hb.CASES:
            for theme in hb.THEMES:
                art = design.build(case, theme == "dark")
                panels = [hb.compose(art, case, bg, 2.0) for bg in hb.BACKGROUNDS]
                rows.append((f"{case.name}/{theme}", hb.row(panels, 2.0)))
        for i in range(0, len(rows), 4):
            path = out / f"quick-{i // 4}.png"
            hb.sheet(rows[i : i + 4], 2.0, design.title).save(str(path))
            print(path)
        return 0
    for saved in hb.render_all(design, OUT, lambda o: hb.hero(design, o)):
        print(saved)
    return 0


if __name__ == "__main__":
    sys.exit(main())
