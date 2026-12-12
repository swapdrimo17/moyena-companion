"""Fixtures for the reliability-pass acceptance tests (offscreen Qt only).

Nothing here turns on a real camera, reads a real config or log folder, or
looks at the real desktop: every app gets a temporary config file, a fake
camera that refuses to open, a scripted activity source and no real model.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from moyena.app import create_qt_app
from moyena.perception.camera import OpenOutcome
from moyena.state.activity import ActivitySample
from tests.synthetic import FakeCamera


@pytest.fixture
def qt() -> QApplication:
    return create_qt_app([])


class ScriptedActivity:
    """An activity source the test controls: idle time since ``last_input``
    on ``clock``, and a lock flag. Aggregate numbers only, like the real one."""

    idle_available = True
    lock_available = True

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.last_input = clock()
        self.locked = False

    def type_now(self) -> None:
        self.last_input = self._clock()

    def sample(self) -> ActivitySample:
        now = self._clock()
        return ActivitySample(now, max(0.0, now - self.last_input), self.locked)


def refusing_camera() -> FakeCamera:
    """For apps whose camera must stay off: it could never open anyway."""
    return FakeCamera(opens=(OpenOutcome.UNAVAILABLE,))


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    """Run the Qt event loop until ``cond`` holds (the timeout only bounds a failure)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def perception_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("moyena-")]


@pytest.fixture(autouse=True)
def no_leaked_perception_threads() -> Iterator[None]:
    yield
    for t in threading.enumerate():
        if t.name.startswith("moyena-"):
            t.join(5.0)
    assert perception_threads() == []


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    return tmp_path / "config.toml"
