"""Landmark extraction behind a small interface, with a MediaPipe implementation.

MediaPipe uploads usage metrics and cannot be told not to, so it never runs in
the app process. The app uses ``isolation.client.IsolatedFaceLandmarker``,
which runs ``MediaPipeFaceLandmarker`` in a network-isolated worker process.
``MediaPipeFaceLandmarker`` refuses to start unless that worker has passed its
network self-check and called ``allow_in_isolated_worker()``; MediaPipe is
imported only after that, inside the constructor.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar, Protocol

import numpy as np

from moyena.perception.schema import FaceDetection, Frame, LandmarkResult

log = logging.getLogger(__name__)


class LandmarkExtractor(Protocol):
    def detect(self, image_bgr: Frame, timestamp_ms: int) -> LandmarkResult:
        """Find faces in one frame. ``timestamp_ms`` must strictly increase."""
        ...

    def close(self) -> None: ...


class ModelMissingError(FileNotFoundError):
    pass


class MediaPipeOutsideWorkerError(RuntimeError):
    pass


def to_rgb(image_bgr: Frame) -> Frame:
    """A contiguous copy with the channels reversed. OpenCV does it in a tenth of
    the CPU time of NumPy's ``[:, :, ::-1]``. MediaPipe itself imports cv2, so in
    the worker it is always there and loaded by the time this runs."""
    import cv2  # noqa: PLC0415  (never at module load: the worker imports it after its self-check)

    rgb: Frame = np.asarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB), dtype=np.uint8)
    return rgb


class MediaPipeFaceLandmarker:
    """MediaPipe Face Landmarker in VIDEO mode, on the CPU. Only for use inside
    the isolated perception worker (``moyena.perception.isolation.worker``).

    VIDEO mode is synchronous and uses tracking between frames, so a call
    returns the result for that exact frame and jobs can never overlap.
    Blendshapes are not requested: they are expression scores, which Phase 2
    must not use, and skipping them saves a model run per frame.
    """

    _allowed: ClassVar[bool] = False

    @classmethod
    def allow_in_isolated_worker(cls) -> None:
        """Called by the worker once its network self-check has passed and the
        app has confirmed it. Nothing else may call this."""
        cls._allowed = True

    def __init__(self, model: bytes, *, max_faces: int = 2) -> None:
        if not MediaPipeFaceLandmarker._allowed:
            raise MediaPipeOutsideWorkerError(
                "MediaPipe runs only inside the network-isolated perception worker"
            )
        import mediapipe as mp  # noqa: PLC0415
        from mediapipe.tasks.python.core.base_options import BaseOptions  # noqa: PLC0415
        from mediapipe.tasks.python.vision import face_landmarker as fl  # noqa: PLC0415
        from mediapipe.tasks.python.vision.core.vision_task_running_mode import (  # noqa: PLC0415
            VisionTaskRunningMode,
        )

        self._mp: Any = mp
        options = fl.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_buffer=model, delegate=BaseOptions.Delegate.CPU),
            running_mode=VisionTaskRunningMode.VIDEO,
            # Two, not one: we must notice a second person to report MULTIPLE_FACES.
            num_faces=max_faces,
            output_face_blendshapes=False,
            output_facial_transformation_matrixes=True,
        )
        self._landmarker: Any = fl.FaceLandmarker.create_from_options(options)
        self._last_ts = -1

    def detect(self, image_bgr: Frame, timestamp_ms: int) -> LandmarkResult:
        ts = max(timestamp_ms, self._last_ts + 1)
        self._last_ts = ts
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=to_rgb(image_bgr))
        result = self._landmarker.detect_for_video(image, ts)
        matrices = list(result.facial_transformation_matrixes or [])
        faces = []
        for i, face in enumerate(result.face_landmarks or []):
            lm = np.array([(p.x, p.y, p.z) for p in face], dtype=np.float32)
            transform = np.asarray(matrices[i], dtype=np.float32) if i < len(matrices) else None
            faces.append(FaceDetection(landmarks=lm, transform=transform))
        height, width = image_bgr.shape[:2]
        return LandmarkResult(faces=tuple(faces), frame_width=width, frame_height=height)

    def close(self) -> None:
        if self._landmarker is not None:
            self._landmarker.close()
            self._landmarker = None
