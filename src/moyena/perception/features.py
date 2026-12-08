"""Geometric facial measurements from MediaPipe Face Landmarker landmarks.

All functions are pure. Distances are computed in pixel units (normalised x is
scaled by frame width and y by frame height) so that ratios do not depend on
the camera's aspect ratio.

Landmark indices follow the MediaPipe face mesh topology (478 points). The
eye aspect ratio (EAR) is the six-point formulation of Soukupová and Čech
(2016): the mean of two vertical eyelid distances divided by the eye width.
Names say "left" and "right" from the user's point of view, which is the
opposite side of the image in an unmirrored camera frame.
"""

from __future__ import annotations

import math

import numpy as np
import numpy.typing as npt

from moyena.perception.schema import FaceDetection, FaceFeatures, HeadPose, Landmarks

# (outer corner, inner corner, upper-1, lower-1, upper-2, lower-2)
RIGHT_EYE = (33, 133, 160, 144, 158, 153)
LEFT_EYE = (263, 362, 387, 373, 385, 380)
# Inner lips (upper, lower) and outer mouth corners (left, right).
MOUTH_UPPER, MOUTH_LOWER = 13, 14
MOUTH_LEFT, MOUTH_RIGHT = 61, 291
REQUIRED_LANDMARKS = 1 + max((*RIGHT_EYE, *LEFT_EYE, MOUTH_UPPER, MOUTH_LOWER, MOUTH_RIGHT))

# Tracking-quality thresholds. These are engineering defaults, not tuned values.
MIN_FACE_WIDTH = 0.08  # below this the face is too small for reliable eyelids
GOOD_FACE_WIDTH = 0.15
MIN_INSIDE_FRACTION = 0.85  # share of landmarks that must lie inside the frame
GOOD_YAW, MAX_YAW = 30.0, 50.0
GOOD_PITCH, MAX_PITCH = 25.0, 40.0


def _pixels(landmarks: Landmarks, width: int, height: int) -> npt.NDArray[np.float64]:
    return landmarks[:, :2].astype(np.float64) * np.array([width, height], dtype=np.float64)


def _dist(points: npt.NDArray[np.float64], a: int, b: int) -> float:
    return float(np.hypot(*(points[a] - points[b])))


def eye_aspect_ratio(points: npt.NDArray[np.float64], eye: tuple[int, ...]) -> float:
    outer, inner, up1, low1, up2, low2 = eye
    width = _dist(points, outer, inner)
    if width <= 1e-6:
        return 0.0
    return (_dist(points, up1, low1) + _dist(points, up2, low2)) / (2.0 * width)


def mouth_openness(points: npt.NDArray[np.float64]) -> float:
    width = _dist(points, MOUTH_LEFT, MOUTH_RIGHT)
    if width <= 1e-6:
        return 0.0
    return _dist(points, MOUTH_UPPER, MOUTH_LOWER) / width


def head_pose_from_transform(matrix: npt.NDArray[np.float32]) -> HeadPose:
    """Euler angles (degrees) from MediaPipe's 4x4 facial transformation matrix.

    The rotation block is normalised column-wise first because the matrix can
    carry a uniform scale.
    """
    r = np.asarray(matrix, dtype=np.float64)[:3, :3]
    norms = np.linalg.norm(r, axis=0)
    r = r / np.where(norms > 1e-9, norms, 1.0)
    pitch = math.degrees(math.atan2(r[2, 1], r[2, 2]))
    yaw = math.degrees(math.atan2(-r[2, 0], math.hypot(r[2, 1], r[2, 2])))
    roll = math.degrees(math.atan2(r[1, 0], r[0, 0]))
    return HeadPose(yaw=yaw, pitch=pitch, roll=roll)


def _ramp(value: float, bad: float, good: float) -> float:
    """0 at ``bad``, 1 at ``good``, linear in between (works in either direction)."""
    if good == bad:
        return 1.0 if value >= good else 0.0
    return min(max((value - bad) / (good - bad), 0.0), 1.0)


def tracking_quality(landmarks: Landmarks, face_width: float, pose: HeadPose | None) -> float:
    """Heuristic 0-1 score: is this face big enough, inside the frame and frontal
    enough for eyelid and lip measurements to mean anything?"""
    xy = landmarks[:, :2]
    inside = float(np.mean(np.all((xy >= 0.0) & (xy <= 1.0), axis=1)))
    scores = [
        _ramp(face_width, MIN_FACE_WIDTH, GOOD_FACE_WIDTH),
        _ramp(inside, MIN_INSIDE_FRACTION, 1.0),
    ]
    if pose is not None:
        scores.append(_ramp(abs(pose.yaw), MAX_YAW, GOOD_YAW))
        scores.append(_ramp(abs(pose.pitch), MAX_PITCH, GOOD_PITCH))
    return min(scores)


def extract_features(face: FaceDetection, width: int, height: int) -> FaceFeatures:
    """Measure one face. Raises ``ValueError`` if the landmark set is too small."""
    lm = face.landmarks
    if lm.ndim != 2 or lm.shape[0] < REQUIRED_LANDMARKS or lm.shape[1] < 2:
        raise ValueError(f"expected at least {REQUIRED_LANDMARKS} landmarks, got {lm.shape}")
    if width <= 0 or height <= 0:
        raise ValueError("frame size must be positive")
    points = _pixels(lm, width, height)
    xs = lm[:, 0]
    face_width = float(np.max(xs) - np.min(xs))
    pose = head_pose_from_transform(face.transform) if face.transform is not None else None
    return FaceFeatures(
        left_eye_openness=eye_aspect_ratio(points, LEFT_EYE),
        right_eye_openness=eye_aspect_ratio(points, RIGHT_EYE),
        mouth_openness=mouth_openness(points),
        head_pose=pose,
        face_width=face_width,
        tracking_quality=tracking_quality(lm, face_width, pose),
    )
