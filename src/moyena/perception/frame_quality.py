"""Is the camera image usable at all, before any face logic?

Three cheap whole-frame statistics, computed on a small grey thumbnail (area
averaging also removes most sensor noise, which is strong in the dark):

* brightness: mean grey level, 0-255.
* contrast: standard deviation of grey levels.
* detail: mean absolute Laplacian on a 32x24 grid: how much local structure.

A *uniform* frame (low contrast and low detail) is an obstruction candidate: a
finger, a lens cover or tape. Darkness alone is not: a dim room still has
structure, so a dark but detailed frame is only LOW-LIGHT, which means "a face
may be there and not be found", never "nobody is there".

``ObstructionDetector`` adds temporal confirmation, so one odd frame (a hand
passing close to the lens) does not flip the status back and forth.
Only these numbers are kept; the image itself is never stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np

from moyena.perception.schema import Frame

THUMB_WIDTH, THUMB_HEIGHT = 64, 48


@dataclass(frozen=True, slots=True)
class FrameStats:
    brightness: float
    contrast: float
    detail: float


class FrameCondition(Enum):
    USABLE = "usable"
    DARK = "dark"  # usable but dim: a missing face is not evidence of absence
    UNIFORM = "uniform"  # obstruction candidate


@dataclass(frozen=True, slots=True)
class FrameQualityConfig:
    # Engineering defaults, checked against covered-camera and dark-room frames
    # on the development Mac (PHASE_02_1_REPORT.md). Not universal constants.
    max_uniform_contrast: float = 6.0
    max_uniform_detail: float = 3.0
    dark_brightness: float = 40.0
    confirm_obstructed: float = 1.0  # seconds of continuous uniform frames
    confirm_clear: float = 0.5  # seconds of continuous non-uniform frames


def _thumbnail(image: Frame) -> np.ndarray:
    """Grey, area-averaged thumbnail as float64."""
    import cv2  # noqa: PLC0415  (heavy import kept out of module load)

    grey = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = grey.shape[:2]
    if w > THUMB_WIDTH and h > THUMB_HEIGHT:
        grey = cv2.resize(grey, (THUMB_WIDTH, THUMB_HEIGHT), interpolation=cv2.INTER_AREA)
    return np.asarray(grey, dtype=np.float64)


def frame_stats(image: Frame) -> FrameStats:
    g = _thumbnail(image)
    if g.shape[0] >= 6 and g.shape[1] >= 6 and g.shape[0] % 2 == 0 and g.shape[1] % 2 == 0:
        # Detail on a 2x coarser grid: sensor noise averages out further, edges stay.
        coarse = g.reshape(g.shape[0] // 2, 2, g.shape[1] // 2, 2).mean(axis=(1, 3))
    else:
        coarse = g
    if coarse.shape[0] < 3 or coarse.shape[1] < 3:
        return FrameStats(float(g.mean()), float(g.std()), 0.0)
    c = coarse
    lap = c[:-2, 1:-1] + c[2:, 1:-1] + c[1:-1, :-2] + c[1:-1, 2:] - 4.0 * c[1:-1, 1:-1]
    return FrameStats(float(g.mean()), float(g.std()), float(np.mean(np.abs(lap))))


def classify(stats: FrameStats, config: FrameQualityConfig) -> FrameCondition:
    if stats.contrast <= config.max_uniform_contrast and stats.detail <= config.max_uniform_detail:
        return FrameCondition.UNIFORM
    if stats.brightness < config.dark_brightness:
        return FrameCondition.DARK
    return FrameCondition.USABLE


class ObstructionDetector:
    """Debounces per-frame UNIFORM verdicts into a confirmed obstruction."""

    def __init__(self, config: FrameQualityConfig | None = None) -> None:
        self.config = config or FrameQualityConfig()
        self.reset()

    def reset(self) -> None:
        self.obstructed = False
        self._run_start: float | None = None  # start of the current contrary run

    def update(self, t: float, condition: FrameCondition) -> bool:
        """Feed one frame's condition at monotonic time ``t``; returns whether the
        camera counts as obstructed now."""
        uniform = condition is FrameCondition.UNIFORM
        if uniform == self.obstructed:
            self._run_start = None  # agrees with the current verdict
            return self.obstructed
        if self._run_start is None or t < self._run_start:
            self._run_start = t
        needed = self.config.confirm_clear if self.obstructed else self.config.confirm_obstructed
        if t - self._run_start >= needed:
            self.obstructed = uniform
            self._run_start = None
        return self.obstructed
