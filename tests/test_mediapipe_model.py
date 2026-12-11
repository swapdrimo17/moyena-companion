"""Smoke test of the real MediaPipe adapter, run where it always runs: in the
network-isolated worker. Runs only when the model file is installed
(scripts/fetch_model.py) or MOYENA_TEST_MODEL points to it, and the platform
has an isolation launcher that works here."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import numpy as np
import pytest

from moyena.config import default_model_path
from moyena.perception.isolation.client import IsolatedFaceLandmarker
from moyena.perception.landmarks import (
    MediaPipeFaceLandmarker,
    MediaPipeOutsideWorkerError,
    ModelMissingError,
)
from tests.isolation_helpers import netns_launcher, netns_works, process_gone

MODEL = Path(os.environ.get("MOYENA_TEST_MODEL", str(default_model_path())))


def test_mediapipe_refuses_to_run_in_the_app_process(tmp_path: Path) -> None:
    model = tmp_path / "face_landmarker.task"
    model.write_bytes(b"not a model")
    with pytest.raises(MediaPipeOutsideWorkerError):
        MediaPipeFaceLandmarker(model)
    assert "mediapipe" not in sys.modules


def test_missing_model_is_reported_before_any_process_starts(tmp_path: Path) -> None:
    with pytest.raises(ModelMissingError):
        IsolatedFaceLandmarker(tmp_path / "nope.task")


@pytest.mark.skipif(not MODEL.is_file(), reason="face landmarker model not installed")
@pytest.mark.skipif(not netns_works(), reason="no network namespace isolation here")
def test_blank_frames_have_no_face_and_timestamps_may_repeat() -> None:
    lm = IsolatedFaceLandmarker(MODEL, launcher=netns_launcher())
    pid = lm.worker_pid
    assert pid is not None
    try:
        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        for ts in (0, 0, 33, 33, 66):  # repeated stamps are bumped, never rejected
            res = lm.detect(blank, ts)
            assert res.faces == ()
            assert (res.frame_width, res.frame_height) == (640, 480)
    finally:
        lm.close()
    assert process_gone(pid)
    assert "mediapipe" not in sys.modules  # it ran only in the worker


def test_only_the_isolated_worker_constructs_mediapipe() -> None:
    """No code path in the app (or the dev scripts) runs MediaPipe unisolated."""
    root = Path(__file__).parents[1]
    files = [*(root / "src" / "moyena").rglob("*.py"), *(root / "scripts").glob("*.py")]
    constructs = re.compile(r"MediaPipeFaceLandmarker\(")
    imports = re.compile(r"^\s*(import|from)\s+mediapipe\b", re.M)
    built = sorted(
        str(p.relative_to(root)) for p in files if constructs.search(p.read_text("utf-8"))
    )
    loaded = sorted(str(p.relative_to(root)) for p in files if imports.search(p.read_text("utf-8")))
    assert built == ["src/moyena/perception/isolation/worker.py"]
    assert loaded == ["src/moyena/perception/landmarks.py"]
