from __future__ import annotations

import numpy as np
import pytest

from moyena.perception import features as feat
from moyena.perception.schema import FaceDetection
from tests.synthetic import HEIGHT, WIDTH, make_face, rotation


def test_eye_and_mouth_measurements_match_geometry() -> None:
    f = feat.extract_features(make_face(ear=0.31, left_ear=0.12, mouth=0.4), WIDTH, HEIGHT)
    assert f.right_eye_openness == pytest.approx(0.31, abs=1e-3)
    assert f.left_eye_openness == pytest.approx(0.12, abs=1e-3)
    assert f.eye_openness == pytest.approx((0.31 + 0.12) / 2, abs=1e-3)
    assert f.mouth_openness == pytest.approx(0.4, abs=1e-3)
    assert f.face_width == pytest.approx(0.30, abs=1e-3)


@pytest.mark.parametrize(("yaw", "pitch", "roll"), [(0, 0, 0), (20, -10, 5), (-35, 15, -12)])
def test_head_pose_round_trip(yaw: float, pitch: float, roll: float) -> None:
    pose = feat.head_pose_from_transform(rotation(yaw, pitch, roll))
    assert (pose.yaw, pose.pitch, pose.roll) == pytest.approx((yaw, pitch, roll), abs=1e-3)


def test_head_pose_ignores_uniform_scale() -> None:
    m = rotation(10, 5, 0)
    m[:3, :3] *= 3.0
    assert feat.head_pose_from_transform(m).yaw == pytest.approx(10, abs=1e-3)


def test_quality_is_high_for_a_frontal_centred_face() -> None:
    assert feat.extract_features(make_face(), WIDTH, HEIGHT).tracking_quality == 1.0


@pytest.mark.parametrize(
    "face",
    [
        make_face(width=0.06),  # too far from the camera
        make_face(cx=0.95),  # half outside the frame
        make_face(yaw=55),  # turned away
        make_face(pitch=-45),  # steep head tilt (quality uses |pitch|)
    ],
)
def test_quality_drops_for_unreliable_faces(face: FaceDetection) -> None:
    assert feat.extract_features(face, WIDTH, HEIGHT).tracking_quality < 0.5


def test_missing_transform_gives_no_pose_but_still_measures() -> None:
    f = feat.extract_features(make_face(with_transform=False), WIDTH, HEIGHT)
    assert f.head_pose is None
    assert f.tracking_quality == 1.0


def test_too_few_landmarks_is_rejected() -> None:
    face = FaceDetection(landmarks=np.zeros((10, 3), dtype=np.float32))
    with pytest.raises(ValueError, match="landmarks"):
        feat.extract_features(face, WIDTH, HEIGHT)


def test_degenerate_eye_gives_zero_not_division_error() -> None:
    lm = make_face().landmarks.copy()
    lm[feat.RIGHT_EYE[1]] = lm[feat.RIGHT_EYE[0]]  # inner corner on outer corner
    f = feat.extract_features(FaceDetection(landmarks=lm), WIDTH, HEIGHT)
    assert f.right_eye_openness == 0.0
