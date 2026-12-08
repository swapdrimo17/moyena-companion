"""Phase 3.1, item 6: blink and closure accuracy at lower processing rates.

Usage:  uv run python scripts/replay_frame_rates.py TRACE [--out measurements]

TRACE is a private ``*.trace.json`` from scripts/labelled_session.py, recorded
at the camera's full rate (about 30 fps). For each target rate the trace is
thinned the way the engine's ``process_fps`` cap thins frames (keep a frame
once 0.9 x the interval has passed since the last kept one) and replayed
through the real ``TemporalProcessor``. The 30 fps replay is the reference.

Per segment and rate (aggregate only, safe to share):
  * blinks counted, and recall against the 30 fps reference: a reference
    blink counts as found if a blink at the lower rate ends within 0.4 s;
  * slow / prolonged / unknown closures;
  * for prolonged closures matched to the reference (ends within 1 s), the
    mean and max absolute error of the measured closure duration;
  * in the cued segments, blinks against the number of cues.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from replay_eye_methods import rows, to_features

from moyena.perception.temporal import ClosureEvent, ClosureKind, TemporalProcessor

RATES = (30.0, 20.0, 15.0, 10.0, 7.5, 5.0)


def thin(samples: list[tuple[float, Any]], rate: float) -> list[tuple[float, Any]]:
    interval = 0.9 / rate
    kept, next_due = [], -1e9
    for t, f in samples:
        if t >= next_due:
            kept.append((t, f))
            next_due = t + interval
    return kept


def replay(samples: list[tuple[float, Any]]) -> list[ClosureEvent]:
    tp = TemporalProcessor()
    events: list[ClosureEvent] = []
    for t, f in samples:
        if f is None:
            tp.interrupt()
            continue
        events.extend(tp.update(t, f).closure_events)
    return events


def match(ref: list[ClosureEvent], got: list[ClosureEvent], tol: float) -> list[tuple[Any, Any]]:
    pairs, used = [], set()
    for r in ref:
        best = None
        for i, g in enumerate(got):
            if i in used:
                continue
            d = abs(g.ended_at - r.ended_at)
            if d <= tol and (best is None or d < best[0]):
                best = (d, i)
        if best is not None:
            used.add(best[1])
            pairs.append((r, got[best[1]]))
    return pairs


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("trace", type=Path)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    trace = json.loads(args.trace.read_text())
    columns = list(trace["columns"])
    result: dict[str, Any] = {"source": "private labelled trace (not committed)", "segments": {}}
    for name, seg in trace["segments"].items():
        samples = [(r["t"], to_features(r)) for r in rows(seg, columns)]
        if sum(1 for _, f in samples if f is not None) < 100:
            continue
        span = samples[-1][0] - samples[0][0] if len(samples) > 1 else 0.0
        entry: dict[str, Any] = {
            "frames": len(samples),
            "recorded_fps": round(len(samples) / span, 1) if span else None,
            "cues": dict(Counter(w for _, w in seg["cues"])),
            "rates": {},
        }
        ref = replay(samples)
        ref_blinks = [e for e in ref if e.kind is ClosureKind.BLINK]
        ref_long = [e for e in ref if e.kind is ClosureKind.PROLONGED]
        for rate in RATES:
            got = replay(thin(samples, rate))
            blinks = [e for e in got if e.kind is ClosureKind.BLINK]
            longs = [e for e in got if e.kind is ClosureKind.PROLONGED]
            found = match(ref_blinks, blinks, 0.4)
            paired = match(ref_long, longs, 1.0)
            errors = [abs(r.duration - g.duration) for r, g in paired]
            entry["rates"][f"{rate:g}"] = {
                "closures": dict(Counter(e.kind.value for e in got)),
                "blink_recall_vs_30fps": (
                    round(len(found) / len(ref_blinks), 3) if ref_blinks else None
                ),
                "prolonged_matched": f"{len(paired)}/{len(ref_long)}",
                "prolonged_duration_abs_error_s": {
                    "mean": round(sum(errors) / len(errors), 3) if errors else None,
                    "max": round(max(errors), 3) if errors else None,
                },
            }
        result["segments"][name] = entry
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"phase31-frame-rates-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    print(f"\nSaved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
