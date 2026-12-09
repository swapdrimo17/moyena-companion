"""Synthetic camera, landmark and face helpers for perception tests.

No webcam, model file or network is needed. ``make_face`` builds a 478-point
landmark set whose eye aspect ratio, mouth opening, size, position and head
pose are exactly what the test asks for.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence

import numpy as np
import numpy.typing as npt

from moyena.perception import features as feat
from moyena.perception.camera import OpenOutcome
from moyena.perception.schema import FaceDetection, Frame, LandmarkResult

WIDTH, HEIGHT = 640, 480


def rotation(yaw: float, pitch: float, roll: float) -> npt.NDArray[np.float32]:
    a, b, g = (math.radians(v) for v in (pitch, yaw, roll))
    rx = np.array([[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]])
    ry = np.array([[math.cos(b), 0, math.sin(b)], [0, 1, 0], [-math.sin(b), 0, math.cos(b)]])
    rz = np.array([[math.cos(g), -math.sin(g), 0], [math.sin(g), math.cos(g), 0], [0, 0, 1]])
    m = np.eye(4)
    m[:3, :3] = rz @ ry @ rx
    return m.astype(np.float32)


def make_face(
    *,
    ear: float = 0.30,
    left_ear: float | None = None,
    mouth: float = 0.02,
    width: float = 0.30,  # face width as a fraction of the frame
    cx: float = 0.5,
    cy: float = 0.5,
    yaw: float = 0.0,
    pitch: float = 0.0,
    roll: float = 0.0,
    with_transform: bool = True,
) -> FaceDetection:
    fw = width * WIDTH
    fh = fw * 1.3
    ccx, ccy = cx * WIDTH, cy * HEIGHT
    pts = np.zeros((478, 3), dtype=np.float64)
    angles = np.linspace(0.0, 2.0 * math.pi, 478, endpoint=False)
    pts[:, 0] = ccx + np.cos(angles) * fw / 2.0
    pts[:, 1] = ccy + np.sin(angles) * fh / 2.0

    def eye(idx: tuple[int, ...], ex: float, value: float) -> None:
        outer, inner, up1, low1, up2, low2 = idx
        ew = fw * 0.18
        ey = ccy - fh * 0.1
        sign = -1.0 if ex < ccx else 1.0  # outer corner is away from the face centre
        pts[outer, :2] = (ex + sign * ew / 2, ey)
        pts[inner, :2] = (ex - sign * ew / 2, ey)
        for up, low, dx in ((up1, low1, -ew / 6), (up2, low2, ew / 6)):
            pts[up, :2] = (ex + dx, ey - value * ew / 2)
            pts[low, :2] = (ex + dx, ey + value * ew / 2)

    eye(feat.RIGHT_EYE, ccx - fw * 0.2, ear)
    eye(feat.LEFT_EYE, ccx + fw * 0.2, ear if left_ear is None else left_ear)
    mw = fw * 0.35
    my = ccy + fh * 0.25
    pts[feat.MOUTH_LEFT, :2] = (ccx - mw / 2, my)
    pts[feat.MOUTH_RIGHT, :2] = (ccx + mw / 2, my)
    pts[feat.MOUTH_UPPER, :2] = (ccx, my - mouth * mw / 2)
    pts[feat.MOUTH_LOWER, :2] = (ccx, my + mouth * mw / 2)

    pts[:, 0] /= WIDTH
    pts[:, 1] /= HEIGHT
    transform = rotation(yaw, pitch, roll) if with_transform else None
    return FaceDetection(landmarks=pts.astype(np.float32), transform=transform)


def result(*faces: FaceDetection) -> LandmarkResult:
    return LandmarkResult(faces=tuple(faces), frame_width=WIDTH, frame_height=HEIGHT)


_TEXTURE = np.random.default_rng(7).integers(30, 220, size=(48, 64, 3), dtype=np.uint8)


def frame(value: int = 0) -> Frame:
    """A small textured frame (a uniform one would read as a covered camera)."""
    image: Frame = np.roll(_TEXTURE, value % 64, axis=1)
    return image


def uniform_frame(level: int = 5, noise: float = 0.0, seed: int = 0) -> Frame:
    """A featureless frame, like a covered lens, with optional sensor noise."""
    rng = np.random.default_rng(seed)
    img = np.full((480, 640, 3), float(level)) + rng.normal(0.0, noise, (480, 640, 3))
    out: Frame = np.clip(img, 0, 255).astype(np.uint8)
    return out


class FakeCamera:
    """Scripted camera. ``opens`` is consumed one outcome per open() call (the
    last one repeats). ``reads`` decides per read whether a frame arrives."""

    def __init__(
        self,
        opens: Sequence[OpenOutcome] = (OpenOutcome.OK,),
        reads: Callable[[int], bool] | None = None,
        read_delay: float = 0.005,
    ) -> None:
        self._opens = list(opens)
        self._reads = reads or (lambda _n: True)
        self._delay = read_delay
        self.open_calls = 0
        self.read_calls = 0
        self.release_calls = 0
        self.is_open = False
        self.threads: set[str] = set()
        self._wake = threading.Event()
        # Set ``stuck`` to make the next read block (like a wedged driver) until
        # ``unstick`` is set. ``fail_release`` makes release() raise.
        self.stuck = threading.Event()
        self.unstick = threading.Event()
        self.blocked = threading.Event()  # set once a read is actually stuck
        self.fail_release = False

    def open(self) -> OpenOutcome:
        self.threads.add(threading.current_thread().name)
        outcome = self._opens[min(self.open_calls, len(self._opens) - 1)]
        self.open_calls += 1
        self.is_open = outcome is OpenOutcome.OK
        return outcome

    def read(self) -> Frame | None:
        self.threads.add(threading.current_thread().name)
        self._wake.wait(self._delay)  # stands in for waiting on the next frame
        if self.stuck.is_set():
            self.blocked.set()
            self.unstick.wait()
        n = self.read_calls
        self.read_calls += 1
        return frame(n) if self._reads(n) else None

    def release(self) -> None:
        self.threads.add(threading.current_thread().name)
        if self.fail_release:
            raise RuntimeError("driver refused to release")
        if self.is_open:
            self.release_calls += 1
        self.is_open = False

    def describe(self) -> str:
        return "fake camera"


class FakeExtractor:
    """Returns ``script(call_number)`` and checks that calls never overlap."""

    def __init__(
        self,
        script: Callable[[int], LandmarkResult] | None = None,
        delay: float = 0.0,
        fail_on_create: bool = False,
    ) -> None:
        if fail_on_create:
            raise RuntimeError("model failed to load")
        self._script = script or (lambda _n: result(make_face()))
        self._delay = delay
        self._active = 0
        self._lock = threading.Lock()
        self.calls = 0
        self.max_concurrent = 0
        self.closed = False
        self.timestamps: list[int] = []

    def detect(self, image_bgr: Frame, timestamp_ms: int) -> LandmarkResult:
        with self._lock:
            self._active += 1
            self.max_concurrent = max(self.max_concurrent, self._active)
        try:
            if self._delay:
                threading.Event().wait(self._delay)
            n = self.calls
            self.calls += 1
            self.timestamps.append(timestamp_ms)
            return self._script(n)
        finally:
            with self._lock:
                self._active -= 1

    def close(self) -> None:
        self.closed = True
