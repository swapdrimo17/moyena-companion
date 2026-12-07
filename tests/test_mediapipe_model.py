"""Smoke test of the real MediaPipe adapter. Runs only when the model file is
installed (scripts/fetch_model.py) or MOYENA_TEST_MODEL points to it."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from moyena.config import default_model_path
from moyena.perception.landmarks import MediaPipeFaceLandmarker, ModelMissingError

MODEL = Path(os.environ.get("MOYENA_TEST_MODEL", str(default_model_path())))


def test_missing_model_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError):
        MediaPipeFaceLandmarker(tmp_path / "nope.task")


@pytest.mark.skipif(not MODEL.is_file(), reason="face landmarker model not installed")
def test_blank_frames_have_no_face_and_timestamps_may_repeat() -> None:
    lm = MediaPipeFaceLandmarker(MODEL)
    try:
        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        for ts in (0, 0, 33, 33, 66):  # repeated stamps are bumped, never rejected
            res = lm.detect(blank, ts)
            assert res.faces == ()
            assert (res.frame_width, res.frame_height) == (640, 480)
    finally:
        lm.close()
