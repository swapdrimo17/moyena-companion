"""Camera access behind a small interface, with an OpenCV implementation.

Only the capture worker thread calls these methods, so implementations do not
need locking. Frames are never written to disk.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from moyena.perception.macos_camera import CameraAuthorization, camera_authorization
from moyena.perception.schema import Frame

log = logging.getLogger(__name__)


class OpenOutcome(Enum):
    OK = "ok"
    PERMISSION_DENIED = "permission_denied"
    PERMISSION_PENDING = "permission_pending"  # macOS prompt not answered yet
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class CameraSettings:
    index: int = 0
    width: int = 640
    height: int = 480
    fps: int = 30


class CameraSource(Protocol):
    def open(self) -> OpenOutcome: ...

    def read(self) -> Frame | None:
        """Block until the next frame. Returns None if the read failed."""
        ...

    def release(self) -> None: ...

    def describe(self) -> str: ...


class OpenCVCamera:
    """A webcam through OpenCV (AVFoundation on macOS).

    OpenCV keeps a small internal queue of frames. Reading continuously on a
    dedicated thread keeps that queue drained, so each read returns a fresh
    frame and latency does not build up.
    """

    def __init__(self, settings: CameraSettings) -> None:
        self.settings = settings
        self._cap: Any = None
        self._actual = ""

    def open(self) -> OpenOutcome:
        auth = camera_authorization()
        if auth in (CameraAuthorization.DENIED, CameraAuthorization.RESTRICTED):
            return OpenOutcome.PERMISSION_DENIED
        # Moyena asks for permission itself on the UI thread (see macos_camera);
        # OpenCV's own request cannot show a prompt from this worker thread.
        os.environ.setdefault("OPENCV_AVFOUNDATION_SKIP_AUTH", "1")
        import cv2  # noqa: PLC0415

        backend = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_ANY
        s = self.settings
        cap = cv2.VideoCapture(s.index, backend)
        if not cap.isOpened():
            cap.release()
            # On first use macOS shows a prompt and OpenCV's open fails meanwhile.
            after = camera_authorization()
            if after is CameraAuthorization.NOT_DETERMINED:
                return OpenOutcome.PERMISSION_PENDING
            if after in (CameraAuthorization.DENIED, CameraAuthorization.RESTRICTED):
                return OpenOutcome.PERMISSION_DENIED
            return OpenOutcome.UNAVAILABLE
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, s.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, s.height)
        cap.set(cv2.CAP_PROP_FPS, s.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # honoured by some backends only
        self._cap = cap
        self._actual = (
            f"camera {s.index}: {int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))}x"
            f"{int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))} @ {cap.get(cv2.CAP_PROP_FPS):.0f} fps"
        )
        log.info("Opened %s", self._actual)
        return OpenOutcome.OK

    def read(self) -> Frame | None:
        if self._cap is None:
            return None
        ok, frame = self._cap.read()
        if not ok or frame is None:
            return None
        result: Frame = frame
        return result

    def release(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
            log.info("Released camera %d", self.settings.index)

    def describe(self) -> str:
        return self._actual or f"camera {self.settings.index}"
