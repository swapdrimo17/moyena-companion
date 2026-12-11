"""Extra false-alert check for the Phase 3.1 fatigue comparison.

Runs only the non-fatigue scenarios (dry eyes, video call, resting eyes,
normal work) for every person profile on seeds 201-206, which the main
evaluation never used. Synthetic data only.

    uv run python scripts/evaluate_phase31_negatives.py
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import evaluate_phase31 as ev

NEGATIVES = ("dry_eyes", "video_call", "resting_eyes", "normal_work")
SEEDS = range(201, 207)


def main() -> int:
    cases = [ev.Case(p, s, 0.0, seed) for p in ev.PEOPLE for s in NEGATIVES for seed in SEEDS]
    with ProcessPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(ev.run_case, cases, chunksize=2))
    summary = ev.summarise_fatigue(rows)
    out = {"cases": len(rows), "seeds": "201-206", "summary": summary}
    path = Path("measurements/evaluation/phase31-fatigue-negatives-seeds201-206.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2))
    for name, v in summary.items():
        print(name, v["false_alerts_per_h"], v["negative_hours"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
