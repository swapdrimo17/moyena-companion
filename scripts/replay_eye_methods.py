"""Compare eye-state methods offline on a private labelled trace (Phase 2.1, A1).

Usage:  uv run python scripts/replay_eye_methods.py TRACE [--out measurements]

TRACE is a ``*.trace.json`` written by ``scripts/labelled_session.py`` (kept in
the private data folder, never in the repository). The output is an aggregate
comparison (counts and fractions per segment and method), safe to share.

Methods, each replayed through the real ``TemporalProcessor``:

  phase2     no head-pose handling (the Phase 2 behaviour)
  gate       pose gate: eye state UNKNOWN beyond 12° down or 25° yaw (shipped)
  pitch_bin  pitch-conditioned baseline: EAR is divided by the open-eye level
             (90th percentile, last 30 s) seen at a similar pitch (±4°);
             UNKNOWN until there are enough samples near that pitch
  comp       pose-compensated EAR: EAR divided by a linear pitch correction
             fitted on THIS session's eyes-open data, both pitch signs
             (optimistic: fitted and tested on the same person and session;
             exploratory only)
  up_gate_N  pose gate in the OTHER pitch direction (pitch > +N°): on the
             first real Mac session looking down read as POSITIVE pitch
  rel_gate_N gate on pitch relative to a neutral pitch (median pitch of the
             "normal" segment, i.e. a calibration at the start): UNKNOWN when
             the pitch moves more than N° in either direction

  thr_F      no pitch gate; eyes count as closed below F x open-eye baseline
             (shipped 0.65). Real data: closed eyes ~0.02 EAR, looking down
             ~0.15-0.20, open ~0.29, so a deeper threshold may separate them
  tilt_F_N   shipped threshold normally, but F x baseline once the pitch is
             more than N degrees from neutral (deeper closure needed when the
             head is tilted, instead of abstaining)

Per segment the output also has EAR and pitch percentiles (aggregate only), so
thresholds can be chosen from the distribution rather than guessed.

Metrics per segment: completed blinks / slow / prolonged / unknown closures,
fraction of measurable time with eyes CLOSED, and fraction with eye state
UNKNOWN (the price of abstaining). "False closure" = a slow, prolonged or
unknown closure of more than 0.5 s, or CLOSED time, in a segment where the
eyes were open throughout (normal, keyboard).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np

from moyena.perception.frame_quality import (
    FrameQualityConfig,
    FrameStats,
    ObstructionDetector,
    classify,
)
from moyena.perception.schema import FaceFeatures, HeadPose
from moyena.perception.temporal import (
    ClosureKind,
    EyeState,
    TemporalConfig,
    TemporalProcessor,
)

NO_GATE = TemporalConfig(eye_gate_pitch_down=None, eye_gate_yaw=None)
FORCE_GATE = HeadPose(yaw=0.0, pitch=-90.0, roll=0.0)  # makes the gate say UNKNOWN

Row = dict[str, Any]
# (t, features) or (t, None) for a non-valid observation.
Sample = tuple[float, FaceFeatures | None]
Transform = Callable[[float, FaceFeatures], FaceFeatures]


def rows(segment: dict[str, Any], columns: list[str]) -> Iterator[Row]:
    for values in segment["rows"]:
        yield dict(zip(columns, values, strict=True))


def to_features(r: Row) -> FaceFeatures | None:
    if r["status"] != "valid" or r["ear_left"] is None:
        return None
    pose = None
    if r["pitch"] is not None:
        pose = HeadPose(yaw=r["yaw"], pitch=r["pitch"], roll=r["roll"])
    return FaceFeatures(
        left_eye_openness=r["ear_left"],
        right_eye_openness=r["ear_right"],
        mouth_openness=r["mouth"] or 0.0,
        head_pose=pose,
        face_width=0.3,
        tracking_quality=r["quality"] or 1.0,
    )


def with_ear(f: FaceFeatures, ear: float, pose: HeadPose | None) -> FaceFeatures:
    return FaceFeatures(ear, ear, f.mouth_openness, pose, f.face_width, f.tracking_quality)


def score(samples: list[Sample], config: TemporalConfig, transform: Transform | None) -> Row:
    tp = TemporalProcessor(config)
    kinds: Counter[str] = Counter()
    long_false = 0
    time_in: dict[str, float] = defaultdict(float)
    last_t: float | None = None
    last_state: EyeState | None = None
    open_closure = 0.0  # a closure still in progress when the segment ended
    for t, f in samples:
        if f is None:
            tp.interrupt()
            last_t = last_state = None
            continue
        snap = tp.update(t, transform(t, f) if transform else f)
        if last_t is not None and last_state is not None and t - last_t <= config.max_gap:
            time_in[last_state.value] += t - last_t
        last_t, last_state = t, snap.eye_state
        open_closure = snap.eye_closure_duration
        for e in snap.closure_events:
            kinds[e.kind.value] += 1
            if e.kind is not ClosureKind.BLINK and e.duration > config.max_blink:
                long_false += 1
    if last_state is EyeState.CLOSED and open_closure > config.max_blink:
        kinds["still_closed_at_end"] += 1
        long_false += 1
    total = sum(time_in.values())
    return {
        "closures": dict(kinds),
        "closures_over_0_5s": long_false,
        "measured_s": round(total, 1),
        "closed_fraction": round(time_in["closed"] / total, 4) if total else None,
        "unknown_fraction": round(time_in["unknown"] / total, 4) if total else None,
    }


class PitchNeighbourhood:
    """EAR normalised by the open-eye level recently seen at a similar pitch:
    the 90th percentile of EAR over the last 30 s among samples within ±4° of
    the current pitch. UNKNOWN until at least 15 such samples exist."""

    LEVEL = 0.30  # normalised open-eye EAR; the processor's fixed baseline

    def __init__(self, radius: float = 4.0, window: float = 30.0, min_samples: int = 15) -> None:
        self.radius, self.window, self.min_samples = radius, window, min_samples
        self.samples: deque[tuple[float, float, float]] = deque()

    def __call__(self, t: float, f: FaceFeatures) -> FaceFeatures:
        pose = f.head_pose
        if pose is None:
            return f
        self.samples.append((t, pose.pitch, f.eye_openness))
        while self.samples and t - self.samples[0][0] > self.window:
            self.samples.popleft()
        near = [e for _, p, e in self.samples if abs(p - pose.pitch) <= self.radius]
        if len(near) < self.min_samples:
            return with_ear(f, f.eye_openness, FORCE_GATE)
        level = float(np.percentile(near, 90))
        neutral = HeadPose(yaw=pose.yaw, pitch=0.0, roll=pose.roll)
        return with_ear(f, f.eye_openness * self.LEVEL / max(level, 1e-6), neutral)


# Fixed baseline at the normalised level; the pose gate stays on only so that
# FORCE_GATE can mark "not enough samples at this pitch yet".
PITCH_CONFIG = TemporalConfig(default_baseline=PitchNeighbourhood.LEVEL, baseline_min_samples=10**9)


def fit_compensation(segments: dict[str, list[Sample]]) -> tuple[float, float] | None:
    """Least squares EAR = a + b * pitch on eyes-open segments (either sign)."""
    xs, ys = [], []
    for name in ("normal", "keyboard"):
        for _, f in segments.get(name, []):
            if f is not None and f.head_pose is not None:
                xs.append(f.head_pose.pitch)
                ys.append(f.eye_openness)
    if len(xs) < 50 or np.ptp(xs) < 5.0:
        return None
    b, a = np.polyfit(np.array(xs), np.array(ys), 1)
    return float(a), float(b)


def compensator(a: float, b: float) -> Transform:
    def apply(_t: float, f: FaceFeatures) -> FaceFeatures:
        pose = f.head_pose
        if pose is None:
            return f
        factor = max((a + b * pose.pitch) / a, 0.3)
        neutral = HeadPose(yaw=pose.yaw, pitch=0.0, roll=pose.roll)
        return with_ear(f, f.eye_openness / factor, neutral)

    return apply


def pitch_shift(neutral: float, both: bool) -> Transform:
    """Re-express pitch so the shipped gate (pitch < -limit) fires when the head
    moves *up in measured pitch* from ``neutral`` (or, with ``both``, when it
    moves away from ``neutral`` in either direction)."""

    def apply(_t: float, f: FaceFeatures) -> FaceFeatures:
        pose = f.head_pose
        if pose is None:
            return f
        d = pose.pitch - neutral
        shifted = -abs(d) if both else -d
        return with_ear(f, f.eye_openness, HeadPose(yaw=pose.yaw, pitch=shifted, roll=pose.roll))

    return apply


def threshold_config(fraction: float) -> TemporalConfig:
    return TemporalConfig(
        eye_gate_pitch_down=None,
        close_fraction=fraction,
        open_fraction=min(fraction + 0.15, 0.85),
    )


def tilt_scaler(neutral: float, limit: float, fraction: float) -> Transform:
    """Scale EAR up when tilted so the shipped 0.65 threshold acts like ``fraction``.
    Pitch is passed through unchanged (gate disabled in the paired config)."""
    k = TemporalConfig().close_fraction / fraction

    def apply(_t: float, f: FaceFeatures) -> FaceFeatures:
        pose = f.head_pose
        if pose is None or abs(pose.pitch - neutral) <= limit:
            return f
        return with_ear(f, f.eye_openness * k, pose)

    return apply


def gate_config(limit: float) -> TemporalConfig:
    return TemporalConfig(eye_gate_pitch_down=limit, eye_gate_pitch_release=max(limit - 2.0, 0.5))


def percentiles(samples: list[Sample]) -> Row:
    ear = [f.eye_openness for _, f in samples if f is not None]
    pitch = [f.head_pose.pitch for _, f in samples if f is not None and f.head_pose is not None]
    q = (5, 25, 50, 75, 95)

    def pct(v: list[float]) -> dict[str, float] | None:
        if not v:
            return None
        return {f"p{k}": round(float(x), 4) for k, x in zip(q, np.percentile(v, q), strict=True)}

    return {"ear": pct(ear), "pitch": pct(pitch)}


def neutral_pitch(segments: dict[str, list[Sample]]) -> float | None:
    p = [f.head_pose.pitch for _, f in segments.get("normal", []) if f and f.head_pose]
    return float(np.median(p)) if len(p) >= 50 else None


def obstruction(segment: dict[str, Any], columns: list[str]) -> Row:
    """Timing and status mix around the cover/uncover cues."""
    cues = {word: t for t, word in segment["cues"]}
    data = list(rows(segment, columns))
    cover, uncover = cues.get("cover"), cues.get("uncover")
    out: Row = {"cues": segment["cues"]}
    if cover is None or uncover is None:
        return out
    during = [r for r in data if cover + 1.5 <= r["t"] < uncover]
    outside = [r for r in data if r["t"] < cover or r["t"] >= uncover + 2.0]
    first = next(
        (r["t"] for r in data if r["t"] >= cover and r["status"] == "camera_obstructed"), None
    )
    back = next((r["t"] for r in data if r["t"] >= uncover and r["status"] == "valid"), None)
    out.update(
        {
            "status_while_covered": dict(Counter(r["status"] for r in during)),
            "status_uncovered": dict(Counter(r["status"] for r in outside)),
            "cover_to_obstructed_s": round(first - cover, 2) if first is not None else None,
            "uncover_to_valid_s": round(back - uncover, 2) if back is not None else None,
            "covered_contrast_max": max(
                (r["contrast"] for r in during if r["contrast"] is not None), default=None
            ),
            "covered_detail_max": max(
                (r["detail"] for r in during if r["detail"] is not None), default=None
            ),
            "uncovered_contrast_min": min(
                (r["contrast"] for r in outside if r["contrast"] is not None), default=None
            ),
            "uncovered_detail_min": min(
                (r["detail"] for r in outside if r["detail"] is not None), default=None
            ),
        }
    )
    return out


OBSTRUCTION_RULES = {  # (max contrast, max detail) for a UNIFORM frame
    "shipped_6_3": (6.0, 3.0),
    "c10_d2": (10.0, 2.0),
    "c12_d2.5": (12.0, 2.5),
    "c15_d2.5": (15.0, 2.5),
    "c15_d2": (15.0, 2.0),
    "detail_1.5": (1e9, 1.5),
    "detail_2": (1e9, 2.0),
}


def obstruction_sweep(segment: dict[str, Any], columns: list[str]) -> Row:
    """For each candidate rule: seconds of confirmed obstruction in this segment,
    and (when cued) seconds from 'cover' to confirmation and confirmed time
    outside the covered window. Aggregate only."""
    cues = {word: t for t, word in segment["cues"]}
    data = [r for r in rows(segment, columns) if r["contrast"] is not None]
    out: Row = {}
    for name, (c_max, d_max) in OBSTRUCTION_RULES.items():
        cfg = FrameQualityConfig(max_uniform_contrast=c_max, max_uniform_detail=d_max)
        det = ObstructionDetector(cfg)
        total = outside = 0.0
        first: float | None = None
        last_t: float | None = None
        for r in data:
            stats = FrameStats(r["brightness"] or 0.0, r["contrast"], r["detail"])
            on = det.update(r["t"], classify(stats, cfg))
            if on and last_t is not None:
                dt = min(r["t"] - last_t, 0.5)
                total += dt
                cover, uncover = cues.get("cover"), cues.get("uncover")
                if cover is None or not (cover <= r["t"] < (uncover or 1e9) + 1.0):
                    outside += dt
                if cover is not None and first is None and r["t"] >= cover:
                    first = r["t"] - cover
            last_t = r["t"]
        out[name] = {
            "obstructed_s": round(total, 1),
            "obstructed_outside_cover_s": round(outside, 1),
            "cover_to_confirmed_s": None if first is None else round(first, 2),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("trace", type=Path)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    trace = json.loads(args.trace.read_text())
    columns = list(trace["columns"])
    segments: dict[str, list[Sample]] = {
        name: [(r["t"], to_features(r)) for r in rows(seg, columns)]
        for name, seg in trace["segments"].items()
    }
    fit = fit_compensation(segments)
    methods: dict[str, tuple[TemporalConfig, Callable[[], Transform | None]]] = {
        "phase2": (NO_GATE, lambda: None),
        "gate": (TemporalConfig(), lambda: None),
        "pitch_bin": (PITCH_CONFIG, PitchNeighbourhood),
    }
    if fit is not None:
        a, b = fit
        methods["comp"] = (NO_GATE, lambda: compensator(a, b))
    for limit in (3.0, 5.0, 7.0, 9.0):
        methods[f"up_gate_{limit:g}"] = (gate_config(limit), lambda: pitch_shift(0.0, both=False))
    neutral = neutral_pitch(segments)
    if neutral is not None:
        n = neutral
        for limit in (4.0, 6.0, 8.0, 10.0):
            methods[f"rel_gate_{limit:g}"] = (gate_config(limit), lambda: pitch_shift(n, both=True))
    for frac in (0.5, 0.4, 0.3, 0.2):
        methods[f"thr_{frac:g}"] = (threshold_config(frac), lambda: None)
    if neutral is not None:
        n = neutral
        for frac in (0.4, 0.3):
            for limit in (3.0, 5.0):
                methods[f"tilt_{frac:g}_{limit:g}"] = (
                    NO_GATE,
                    partial(tilt_scaler, n, limit, frac),
                )
    result: Row = {
        "source": "private labelled trace (not committed)",
        "neutral_pitch": None if neutral is None else round(neutral, 2),
        "compensation_fit": None if fit is None else {"a": round(fit[0], 4), "b": round(fit[1], 5)},
        "segments": {},
    }
    for name, samples in segments.items():
        seg = trace["segments"][name]
        entry: Row = {
            "eyes": seg["eyes"],
            "cued_words": dict(Counter(w for _, w in seg["cues"])),
            "frames": len(samples),
            "valid_frames": sum(1 for _, f in samples if f is not None),
            "distribution": percentiles(samples),
            "methods": {m: score(samples, cfg, make()) for m, (cfg, make) in methods.items()},
        }
        if name == "covered":
            entry["obstruction"] = obstruction(seg, columns)
        entry["obstruction_rules"] = obstruction_sweep(seg, columns)
        if name in ("dark", "normal"):
            data = list(rows(seg, columns))
            entry["status_counts"] = dict(Counter(r["status"] for r in data))
            entry["brightness_median"] = (
                float(np.median([r["brightness"] for r in data if r["brightness"] is not None]))
                if data
                else None
            )
        result["segments"][name] = entry
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"phase21-eye-methods-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    print(f"\nSaved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
