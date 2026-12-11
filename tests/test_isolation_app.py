"""When the isolated perception process cannot be set up, camera perception
is off with a visible reason, the camera is never opened, nothing retries in a
loop, and the rest of the companion keeps working."""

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

from moyena.app import MoyenaApp, create_qt_app
from moyena.config import PerceptionSettings
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.core.lifecycle import Lifecycle
from moyena.interpretation.presence import Presence
from moyena.perception.isolation import IsolationUnavailable
from moyena.perception.isolation import client as isolation_client
from moyena.perception.isolation.errors import ISOLATION_HELP
from moyena.perception.isolation.launcher import NoIsolationAvailable
from moyena.perception.landmarks import LandmarkExtractor
from moyena.perception.schema import CameraState, LandmarkResult
from moyena.state.activity import NullActivitySource
from moyena.ui.perception_controller import PerceptionController
from tests.synthetic import FakeCamera


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def settle(seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.005)


def perception_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("moyena-")]


@pytest.fixture(autouse=True)
def no_leaked_threads() -> Iterator[None]:
    yield
    for t in threading.enumerate():
        if t.name.startswith("moyena-"):
            t.join(5.0)
    assert perception_threads() == []


class Counting:
    def __init__(self) -> None:
        self.extractor_calls = 0
        self.camera = FakeCamera()

    def extractor(self) -> LandmarkExtractor:
        self.extractor_calls += 1
        raise IsolationUnavailable("test: no sandbox")

    def camera_factory(self) -> FakeCamera:
        return self.camera


def make_controller(tmp_path: Path, counting: Counting) -> PerceptionController:
    create_qt_app([])
    bus = EventBus()
    lifecycle = Lifecycle(bus)
    lifecycle.start()
    return PerceptionController(
        bus,
        lifecycle,
        PerceptionSettings(),
        tmp_path / "unused.task",
        camera_factory=counting.camera_factory,
        extractor_factory=counting.extractor,
    )


def test_isolation_failure_turns_camera_perception_off_without_opening_it(
    tmp_path: Path,
) -> None:
    c = Counting()
    controller = make_controller(tmp_path, c)
    controller.set_enabled(True)
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    assert controller.camera_detail == ISOLATION_HELP
    pump(lambda: perception_threads() == [])
    assert c.camera.open_calls == 0 and c.extractor_calls == 1
    settle(0.5)
    assert c.extractor_calls == 1  # no retry loop
    controller.shutdown()


def test_isolation_failure_is_not_retried_on_resume_only_on_user_toggle(tmp_path: Path) -> None:
    c = Counting()
    controller = make_controller(tmp_path, c)
    lifecycle = controller._lifecycle
    controller.set_enabled(True)
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    lifecycle.set_paused(True)
    pump(lambda: controller.camera_state is CameraState.DISABLED and controller.release_confirmed)
    lifecycle.set_paused(False)
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    settle()
    assert c.extractor_calls == 1 and c.camera.open_calls == 0
    controller.set_enabled(False)
    pump(lambda: controller.camera_state is CameraState.DISABLED and controller.release_confirmed)
    controller.set_enabled(True)  # an explicit new choice may try once more
    pump(lambda: c.extractor_calls == 2)
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    assert c.camera.open_calls == 0
    controller.shutdown()


def test_default_extractor_is_the_isolated_one_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No extractor factory given: the controller must use the isolated client.
    With no launcher available, the camera stays closed."""
    monkeypatch.setattr(
        isolation_client, "select_launcher", lambda: NoIsolationAvailable("test: none")
    )
    model = tmp_path / "face_landmarker.task"
    model.write_bytes(b"model")
    create_qt_app([])
    bus = EventBus()
    lifecycle = Lifecycle(bus)
    lifecycle.start()
    camera = FakeCamera()
    controller = PerceptionController(
        bus, lifecycle, PerceptionSettings(), model, camera_factory=lambda: camera
    )
    controller.set_enabled(True)
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    pump(lambda: perception_threads() == [])
    assert camera.open_calls == 0
    controller.shutdown()


def test_the_companion_keeps_working_without_camera_perception(tmp_path: Path) -> None:
    c = Counting()
    app = MoyenaApp(
        create_qt_app([]),
        tmp_path / "config.toml",
        camera_factory=c.camera_factory,
        extractor_factory=c.extractor,
        activity_source=NullActivitySource(),
    )
    app.start()
    try:
        assert not app.perception.enabled  # off at launch
        app.perception.set_enabled(True)
        pump(lambda: app.perception.camera_state is CameraState.ISOLATION_UNAVAILABLE)
        assert app.menu.camera_status_action is not None
        status = app.menu.camera_status_action.text()
        assert status == "Camera: off (privacy isolation could not be set up)"
        assert app.presence.state is Presence.UNAVAILABLE
        # Break offers, clicks and menus still work.
        app.model.suggest_break()
        assert app.model.state is CharacterState.SUGGESTING_BREAK
        app._on_click()
        assert app.model.state is CharacterState.IDLE
        assert app.menu.quiet_action is not None
        app.menu.quiet_action.trigger()
        assert app.state.quiet
        assert c.camera.open_calls == 0
    finally:
        app.lifecycle.stop()


def test_worker_lost_mid_session_turns_perception_off_and_releases_the_camera(
    tmp_path: Path,
) -> None:
    from moyena.perception.isolation import IsolatedWorkerLost  # noqa: PLC0415
    from moyena.perception.isolation.errors import WORKER_LOST_HELP  # noqa: PLC0415
    from tests.synthetic import FakeExtractor, make_face, result  # noqa: PLC0415

    def script(n: int) -> LandmarkResult:
        if n >= 5:
            raise IsolatedWorkerLost("test: worker exited")
        return result(make_face())

    c = Counting()
    extractors: list[FakeExtractor] = []

    def factory() -> LandmarkExtractor:
        extractors.append(FakeExtractor(script))
        return extractors[-1]

    controller = make_controller(tmp_path, c)
    controller._extractor_factory = factory
    controller.set_enabled(True)
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    assert controller.camera_detail == WORKER_LOST_HELP
    pump(lambda: perception_threads() == [])
    assert c.camera.open_calls == 1 and c.camera.release_calls >= 1 and not c.camera.is_open
    assert extractors[0].closed
    settle(0.3)
    assert len(extractors) == 1  # not restarted
    controller.shutdown()


def test_off_during_a_slow_start_gives_no_false_camera_warning(tmp_path: Path) -> None:
    c = Counting()
    controller = make_controller(tmp_path, c)
    seen: list[CameraState] = []
    controller.state_changed.connect(lambda: seen.append(controller.camera_state))
    controller._retire_deadline.setInterval(100)

    def slow() -> LandmarkExtractor:
        time.sleep(0.6)
        raise IsolationUnavailable("test: slow failure")

    controller._extractor_factory = slow
    controller.set_enabled(True)
    settle(0.1)
    controller.set_enabled(False)
    pump(lambda: controller.camera_state is CameraState.DISABLED)
    assert CameraState.RELEASE_UNCONFIRMED not in seen
    assert c.camera.open_calls == 0
    controller.shutdown()


def test_setting_up_isolation_never_blocks_the_ui_thread(tmp_path: Path) -> None:
    c = Counting()

    def slow() -> LandmarkExtractor:
        time.sleep(0.6)  # spawning, self-check and model load happen off the UI thread
        raise IsolationUnavailable("test: slow failure")

    controller = make_controller(tmp_path, c)
    controller._extractor_factory = slow
    start = time.monotonic()
    controller.set_enabled(True)
    assert time.monotonic() - start < 0.1
    assert controller.running  # the engine started; its threads do the slow part
    ticks = 0
    end = time.monotonic() + 0.4
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        ticks += 1
        time.sleep(0.01)
    assert ticks > 20  # the event loop kept running meanwhile
    pump(lambda: controller.camera_state is CameraState.ISOLATION_UNAVAILABLE)
    assert c.camera.open_calls == 0
    controller.shutdown()
