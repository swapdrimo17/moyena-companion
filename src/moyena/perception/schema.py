"""Value types shared by the perception components. No Qt, no camera code."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np
import numpy.typing as npt

# One BGR frame as delivered by OpenCV: shape (height, width, 3), dtype uint8.
Frame = npt.NDArray[np.uint8]
# Normalised face landmarks: shape (N, 3) with x, y in [0, 1] of the frame and z
# relative depth. MediaPipe Face Landmarker returns N = 478.
Landmarks = npt.NDArray[np.float32]


class CameraState(Enum):
    """What the camera is doing, as seen by the rest of the app."""

    DISABLED = "disabled"  # user has not enabled perception, or app paused/hidden
    AWAITING_PERMISSION = "awaiting_permission"  # macOS prompt not answered yet
    STARTING = "starting"  # opening the device
    ACTIVE = "active"  # delivering frames
    RECONNECTING = "reconnecting"  # device lost; retrying with backoff
    UNAVAILABLE = "unavailable"  # no device, or it could not be opened
    PERMISSION_DENIED = "permission_denied"  # macOS camera access refused
    # The network-isolated perception process could not be set up, verified or
    # kept running. Camera perception stays off until the user turns it off
    # and on again; MediaPipe never runs unisolated instead.
    ISOLATION_UNAVAILABLE = "isolation_unavailable"
    # Stop was requested and the workers are exiting. The camera may still be
    # physically on, so this is never shown as "off".
    STOPPING = "stopping"
    # Stop was requested but a worker did not exit in time, so release of the
    # device cannot be confirmed. Never reported as DISABLED until it is.
    RELEASE_UNCONFIRMED = "release_unconfirmed"


class ObservationStatus(Enum):
    """Whether one perception update can be trusted, and if not, why."""

    VALID = "valid"
    NO_FACE = "no_face"
    MULTIPLE_FACES = "multiple_faces"
    POOR_TRACKING = "poor_tracking"
    LOW_LIGHT = "low_light"  # no face found in a dark frame: not evidence of absence
    UNUSABLE_FRAME = "unusable_frame"  # uniform frame, obstruction not yet confirmed
    CAMERA_OBSTRUCTED = "camera_obstructed"  # uniform frames for long enough
    MISSING_FRAME = "missing_frame"
    STALE = "stale"
    CAMERA_UNAVAILABLE = "camera_unavailable"
    CAMERA_DISABLED = "camera_disabled"


# eq=False: comparing image or landmark arrays element-wise is never what we want.
@dataclass(frozen=True, slots=True, eq=False)
class CapturedFrame:
    """A frame and the monotonic time it was read from the camera."""

    image: Frame
    timestamp: float
    sequence: int


# eq=False: comparing image or landmark arrays element-wise is never what we want.
@dataclass(frozen=True, slots=True, eq=False)
class FaceDetection:
    """Landmarks for one face, plus the optional 4x4 face-to-camera transform."""

    landmarks: Landmarks
    transform: npt.NDArray[np.float32] | None = None


# eq=False: comparing image or landmark arrays element-wise is never what we want.
@dataclass(frozen=True, slots=True, eq=False)
class LandmarkResult:
    """Everything the landmark extractor found in one frame."""

    faces: tuple[FaceDetection, ...]
    frame_width: int
    frame_height: int


@dataclass(frozen=True, slots=True)
class HeadPose:
    """Head orientation in degrees. Yaw: positive when the head turns to the
    camera's right. Pitch: positive when looking up. Roll: positive when the
    head tilts clockwise as seen by the camera."""

    yaw: float
    pitch: float
    roll: float


@dataclass(frozen=True, slots=True)
class FaceFeatures:
    """Geometric measurements from one face in one frame."""

    left_eye_openness: float  # eye aspect ratio (EAR), roughly 0.2-0.35 when open
    right_eye_openness: float
    mouth_openness: float  # inner-lip gap divided by mouth width
    head_pose: HeadPose | None
    face_width: float  # fraction of frame width covered by the face
    tracking_quality: float  # 0 (unusable) to 1 (ideal), heuristic

    @property
    def eye_openness(self) -> float:
        return (self.left_eye_openness + self.right_eye_openness) / 2.0
