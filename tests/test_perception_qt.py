"""Perception wired into the real app on Qt's offscreen platform, with a fake
camera and fake landmarks. No webcam or model file is needed."""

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
from moyena.core.events import Awareness, CharacterState
from moyena.core.lifecycle import Lifecycle
from moyena.interpretation.presence import Presence, PresenceTracker
from moyena.perception.camera import OpenOutcome
from moyena.perception.engine import EngineStats
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.macos_camera import CameraAuthorization
from moyena.perception.schema import CameraState, LandmarkResult, ObservationStatus
from moyena.state.activity import NullActivitySource
from moyena.state.policy import PolicyConfig
from moyena.ui.perception_controller import PerceptionController
from tests.conftest import per_kind_rules
from tests.synthetic import FakeCamera, FakeExtractor, make_face, result


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    """Run the Qt event loop until ``cond`` holds. The timeout only bounds a
    failure; a passing test returns as soon as the condition is met."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def perception_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("moyena-")]


class Rig:
    def __init__(self, tmp_path: Path, **kwargs: object) -> None:
        self.camera = FakeCamera(**kwargs)  # type: ignore[arg-type]
        self.camera_factory_calls = 0
        self.script: Callable[[int], LandmarkResult] = lambda _n: result(make_face())
        self.observations: list[PerceptionObservation] = []
        self.handler_threads: set[str] = set()

        def camera_factory() -> FakeCamera:
            self.camera_factory_calls += 1
            return self.camera

        self.app = MoyenaApp(
            create_qt_app([]),
            tmp_path / "config.toml",
            diagnostics=True,
            camera_factory=camera_factory,
            extractor_factory=lambda: FakeExtractor(self.script),
            # Deterministic: no real idle time, and a short "confirmed absence".
            activity_source=NullActivitySource(),
            policy_config=PolicyConfig(min_absence=0.5),
        )
        self.app.bus.subscribe(PerceptionObservation, self._record)
        self.app.start()

    def _record(self, obs: PerceptionObservation) -> None:
        self.handler_threads.add(threading.current_thread().name)
        self.observations.append(obs)

    @property
    def controller(self) -> PerceptionController:
        return self.app.perception

    def enable_and_wait_present(self) -> None:
        self.controller.set_enabled(True)
        pump(lambda: self.app.presence.state is Presence.PRESENT)

    def wait_released(self) -> None:
        """Stopping is asynchronous: wait for the confirmed release."""
        wait_released(self.controller)


def wait_released(controller: PerceptionController) -> None:
    pump(
        lambda: (
            controller.camera_state is CameraState.DISABLED
            and controller.release_confirmed
            and perception_threads() == []
        )
    )


@pytest.fixture(autouse=True)
def no_leaked_threads() -> Iterator[None]:
    """A failed test must not leave workers that break the following tests."""
    yield
    for t in threading.enumerate():
        if t.name.startswith("moyena-"):
            t.join(5.0)
    assert perception_threads() == []


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(tmp_path)
    try:
        yield r
    finally:
        r.camera.unstick.set()
        r.app.lifecycle.stop()


def test_camera_is_off_by_default(rig: Rig) -> None:
    pump(lambda: True, 0.1)
    time.sleep(0.1)
    QCoreApplication.processEvents()
    assert rig.camera_factory_calls == 0
    assert not rig.controller.enabled and not rig.controller.running
    assert rig.app.model.awareness is Awareness.OFF
    assert perception_threads() == []
    assert rig.app.menu.camera_action is not None
    assert rig.app.menu.camera_action.text() == "Turn Camera On"


def test_enabling_delivers_events_on_the_ui_thread(rig: Rig) -> None:
    rig.enable_and_wait_present()
    assert rig.handler_threads == {threading.main_thread().name}
    assert any(o.is_valid for o in rig.observations)
    # Phase 3: appearing when the camera starts is not a return, so no greeting.
    assert rig.app.model.state is CharacterState.IDLE
    assert rig.app.model.awareness is Awareness.WATCHING
    assert rig.app.menu.camera_action is not None
    assert rig.app.menu.camera_action.text() == "Turn Camera Off"


def test_camera_indicator_is_drawn_while_camera_is_on(rig: Rig) -> None:
    def badge_pixel() -> tuple[int, int, int, int]:
        w = rig.app.overlay
        image = w.grab().toImage()
        r = max(3.5, w.height() * 0.045)
        scale = image.devicePixelRatio()
        c = image.pixelColor(int((w.width() - r - 2) * scale), int((r + 2) * scale))
        return c.red(), c.green(), c.blue(), c.alpha()

    assert badge_pixel()[3] == 0  # camera off: nothing there
    rig.enable_and_wait_present()
    red, green, _blue, alpha = badge_pixel()
    assert alpha == 255 and green > 150 and red < 120


def test_pause_and_hide_release_the_camera_and_resume_restarts(rig: Rig) -> None:
    rig.enable_and_wait_present()
    rig.app.toggle_paused()
    assert not rig.controller.running
    rig.wait_released()
    assert not rig.camera.is_open
    assert rig.app.model.awareness is Awareness.OFF
    rig.app.toggle_paused()
    pump(lambda: rig.controller.camera_state is CameraState.ACTIVE)
    assert rig.camera.open_calls == 2
    rig.app.lifecycle.set_visible(False)
    rig.wait_released()
    assert not rig.camera.is_open
    rig.app.lifecycle.set_visible(True)
    pump(lambda: rig.controller.camera_state is CameraState.ACTIVE)
    assert rig.controller.enabled  # the user's choice survived pause and hide


def test_disabling_publishes_disabled_and_stops_everything(rig: Rig) -> None:
    rig.enable_and_wait_present()
    rig.controller.set_enabled(False)
    rig.wait_released()
    assert rig.observations[-1].status is ObservationStatus.CAMERA_DISABLED
    assert rig.controller.camera_state is CameraState.DISABLED
    assert rig.app.presence.state is Presence.DISABLED
    assert rig.app.model.awareness is Awareness.OFF
    assert not rig.camera.is_open and perception_threads() == []
    count = len(rig.observations)
    pump(lambda: True, 0.2)
    time.sleep(0.2)
    QCoreApplication.processEvents()
    assert len(rig.observations) == count  # nothing arrives after disabling


def test_late_results_from_an_old_session_are_dropped(rig: Rig) -> None:
    rig.enable_and_wait_present()
    old_generation = rig.controller._generation
    rig.controller.set_enabled(False)
    rig.wait_released()
    count = len(rig.observations)
    late = PerceptionObservation(ObservationStatus.NO_FACE, time.monotonic())
    rig.controller._post_observation(old_generation, late)
    rig.controller._camera_signal.emit(
        (old_generation, CameraStateChanged(CameraState.ACTIVE, CameraState.ACTIVE))
    )
    pump(lambda: True, 0.1)
    assert len(rig.observations) == count
    assert rig.controller.camera_state is CameraState.DISABLED


def test_tracking_loss_publishes_unknown_states_not_old_values(rig: Rig) -> None:
    rig.script = lambda n: result(make_face(ear=0.05)) if n < 40 else result()
    rig.controller.set_enabled(True)
    pump(lambda: any(o.status is ObservationStatus.NO_FACE for o in rig.observations))
    after = rig.observations[
        next(i for i, o in enumerate(rig.observations) if o.status is ObservationStatus.NO_FACE) :
    ]
    assert all(o.features is None and o.temporal is None for o in after)
    pump(lambda: rig.app.presence.state is Presence.ABSENT, 5.0)
    assert rig.app.model.awareness is Awareness.USER_AWAY


def test_confirmed_absence_slows_the_model_and_a_face_restores_it(tmp_path: Path) -> None:
    rig = Rig(tmp_path, read_delay=0.04)  # 25 fps: below process_fps, so that skips nothing
    try:
        face = True
        rig.script = lambda _n: result(make_face()) if face else result()
        rig.app.presence.absent_after = 1.0

        def skipped() -> int:
            stats = rig.controller.stats()
            assert stats is not None
            return stats.frames_skipped

        rig.enable_and_wait_present()
        face = False
        pump(lambda: rig.observations[-1].status is ObservationStatus.NO_FACE)
        # Nothing is skipped before absence is confirmed.
        seen: list[tuple[Presence, int]] = []
        rig.app.bus.subscribe(
            PerceptionObservation, lambda _o: seen.append((rig.app.presence.state, skipped()))
        )
        pump(lambda: rig.app.presence.state is Presence.ABSENT)
        assert {n for p, n in seen if p is not Presence.ABSENT} == {0}
        pump(lambda: skipped() >= 30)  # more than 1 s at the low rate
        assert rig.app.presence.state is Presence.ABSENT
        assert ObservationStatus.STALE not in {o.status for o in rig.observations}
        face = True
        pump(lambda: rig.observations[-1].is_valid)
        before = skipped()
        pump(lambda: rig.app.presence.state is Presence.PRESENT)
        assert skipped() == before
    finally:
        rig.app.lifecycle.stop()


def test_the_away_rate_and_the_policy_hold_follow_the_same_confirmed_absence(
    tmp_path: Path,
) -> None:
    """Item 7 on the Fix A path: the confirmation that slows the model is the
    one that holds proactive offers, and the first face result lifts both."""
    rig = Rig(tmp_path, read_delay=0.04)
    try:
        face = True
        rig.script = lambda _n: result(make_face()) if face else result()
        rig.app.presence.absent_after = 1.0
        policy = rig.app.state.engine.policy
        rig.enable_and_wait_present()
        face = False
        pump(lambda: rig.app.presence.absence_confirmed)
        rig.app.state.tick()  # no idle time here: the camera alone decides
        assert policy._camera_away
        assert rig.app.state.last is not None
        assert rig.app.state.last.decision.reason == "user away (camera)"
        face = True
        pump(lambda: rig.observations[-1].status is ObservationStatus.VALID)
        assert not rig.app.presence.absence_confirmed
        assert not policy._camera_away  # lifted with that result, before any tick
    finally:
        rig.app.lifecycle.stop()


class FakeEngine:
    """Stands in for ``PerceptionEngine``: records what the controller tells it."""

    isolation_failure: str | None = None
    workers_finished = True
    camera_released = True

    def __init__(self) -> None:
        self.absence: list[float | None] = []
        self.stopped = False

    def set_absence(self, confirmed_at: float | None) -> None:
        self.absence.append(confirmed_at)

    def stats(self) -> EngineStats:
        return EngineStats(0, 0, 0, 0, 0)

    def request_stop(self, on_finished: Callable[[], None] | None = None) -> None:
        self.stopped = True
        if on_finished is not None:
            on_finished()

    def finish_stop(self) -> bool:
        return True


class FakeSession:
    """A controller with a fake engine, the real presence logic, and results
    delivered by hand with their own timestamps (a fake clock)."""

    def __init__(self, tmp_path: Path) -> None:
        create_qt_app([])
        self.bus = EventBus()
        self.lifecycle = Lifecycle(self.bus)
        self.lifecycle.start()
        self.presence = PresenceTracker(self.bus)
        self.presence.attach()
        self.controller = PerceptionController(
            self.bus,
            self.lifecycle,
            PerceptionSettings(),
            tmp_path / "unused.task",
            camera_factory=FakeCamera,
            extractor_factory=FakeExtractor,
            absence_confirmed=lambda: self.presence.absence_confirmed,
        )
        self.engine = FakeEngine()
        self.controller._engine = self.engine  # type: ignore[assignment]
        self.controller._generation = 1
        self.controller._set_camera_state(
            CameraStateChanged(CameraState.DISABLED, CameraState.ACTIVE)
        )
        self.t = 100.0

    def deliver(self, status: ObservationStatus, seconds: float = 0.1) -> None:
        self.t += seconds
        self.controller._post_observation(1, PerceptionObservation(status, self.t))
        self.controller._deliver_observation()

    def close(self) -> None:
        self.controller._watchdog.stop()
        self.presence.detach()
        self.controller.shutdown()
        self.lifecycle.stop()


@pytest.fixture
def session(tmp_path: Path) -> Iterator[FakeSession]:
    s = FakeSession(tmp_path)
    try:
        yield s
    finally:
        s.close()


def test_slow_down_engages_on_confirmed_absence_only(session: FakeSession) -> None:
    session.deliver(ObservationStatus.POOR_TRACKING)  # someone there
    for _ in range(29):  # 2.9 s without a face: not yet confirmed
        session.deliver(ObservationStatus.NO_FACE)
    assert set(session.engine.absence) == {None}
    for _ in range(3):  # 3.1 s
        session.deliver(ObservationStatus.NO_FACE)
    assert session.engine.absence[-1] == pytest.approx(session.t)  # confirmed: slow down


@pytest.mark.parametrize(
    "status",
    [
        ObservationStatus.POOR_TRACKING,  # the first face result, of any quality
        ObservationStatus.UNUSABLE_FRAME,  # no evidence: no confirmed absence either
        ObservationStatus.CAMERA_OBSTRUCTED,
    ],
)
def test_full_rate_returns_with_the_first_result_that_is_not_an_absence(
    session: FakeSession, status: ObservationStatus
) -> None:
    for _ in range(40):
        session.deliver(ObservationStatus.NO_FACE)
    assert session.engine.absence[-1] is not None
    session.deliver(status)
    assert session.engine.absence[-1] is None


@pytest.mark.parametrize(
    "state", [CameraState.ISOLATION_UNAVAILABLE, CameraState.RECONNECTING, CameraState.UNAVAILABLE]
)
def test_slow_down_is_off_once_the_camera_stops_delivering(
    session: FakeSession, state: CameraState
) -> None:
    for _ in range(40):
        session.deliver(ObservationStatus.NO_FACE)
    session.controller._post_observation(1, PerceptionObservation(ObservationStatus.NO_FACE, 999.0))
    session.controller._deliver_camera_state((1, CameraStateChanged(CameraState.ACTIVE, state)))
    assert session.engine.absence[-1] is None
    assert not session.presence.absence_confirmed
    assert session.controller._pending is None  # the result from before is dropped


def test_slow_down_is_off_when_the_camera_is_turned_off(session: FakeSession) -> None:
    for _ in range(40):
        session.deliver(ObservationStatus.NO_FACE)
    session.controller.set_enabled(True)
    session.controller.set_enabled(False)  # the user turns the camera off
    assert session.engine.stopped and not session.controller.running
    assert not session.presence.absence_confirmed
    calls = len(session.engine.absence)
    session.deliver(ObservationStatus.NO_FACE)  # a late result from that session
    assert len(session.engine.absence) == calls  # dropped: nothing is slowed any more


def test_quit_releases_camera_and_joins_workers(rig: Rig) -> None:
    rig.enable_and_wait_present()
    rig.app.lifecycle.stop()
    assert not rig.camera.is_open
    assert rig.camera.release_calls == 1
    assert perception_threads() == []


def test_repeated_toggling_is_clean(rig: Rig) -> None:
    for _ in range(10):
        rig.controller.set_enabled(True)
        pump(lambda: rig.controller.camera_state is CameraState.ACTIVE)
        rig.controller.set_enabled(False)
        rig.wait_released()
    assert rig.camera.open_calls == rig.camera.release_calls == 10


def test_turning_off_does_not_block_and_never_claims_off_early(rig: Rig) -> None:
    """Phase 3.1: disabling returns at once even if the driver is stuck in a
    read, and the camera is not reported off until it is really released."""
    rig.enable_and_wait_present()
    rig.camera.stuck.set()
    assert rig.camera.blocked.wait(5.0)
    started = time.monotonic()
    rig.controller.set_enabled(False)
    took = time.monotonic() - started
    assert took < 0.5  # the old blocking stop would wait for the 3 s join
    assert rig.controller.camera_state is CameraState.STOPPING
    assert rig.camera.is_open and not rig.controller.release_confirmed
    QCoreApplication.processEvents()
    assert rig.app.model.awareness is not Awareness.OFF  # badge still shown
    assert rig.app.menu.camera_status_action is not None
    assert rig.app.menu.camera_status_action.text() == "Camera: turning off"
    rig.camera.unstick.set()
    rig.wait_released()
    assert not rig.camera.is_open
    assert rig.app.model.awareness is Awareness.OFF
    assert rig.controller.last_stop_ms is not None


def test_rapid_toggle_waits_for_release_before_reopening(rig: Rig) -> None:
    rig.enable_and_wait_present()
    rig.camera.stuck.set()
    assert rig.camera.blocked.wait(5.0)
    rig.controller.set_enabled(False)
    rig.controller.set_enabled(True)  # while the old session still holds the device
    assert rig.camera.open_calls == 1 and not rig.controller.running
    rig.camera.stuck.clear()
    rig.camera.unstick.set()
    pump(lambda: rig.controller.camera_state is CameraState.ACTIVE)
    assert rig.camera.open_calls == 2 and rig.camera.release_calls == 1
    assert rig.controller.enabled


def test_permission_denied_is_shown_and_camera_not_retried(tmp_path: Path) -> None:
    r = Rig(tmp_path, opens=[OpenOutcome.PERMISSION_DENIED])
    try:
        r.controller.set_enabled(True)
        pump(lambda: r.controller.camera_state is CameraState.PERMISSION_DENIED)
        pump(lambda: r.app.model.awareness is Awareness.UNAVAILABLE)
        assert "System Settings" in r.controller.camera_detail
        assert r.app.menu.camera_status_action is not None
        assert r.app.menu.camera_status_action.text() == "Camera: access denied"
        pump(lambda: perception_threads() == [])
        assert r.camera.open_calls == 1
    finally:
        r.app.lifecycle.stop()


def test_disconnection_shows_unavailable_then_recovers(tmp_path: Path) -> None:
    r = Rig(tmp_path, reads=lambda n: not 30 <= n < 45)
    try:
        r.controller.set_enabled(True)
        pump(lambda: r.app.model.awareness is Awareness.UNAVAILABLE, 5.0)
        pump(lambda: r.controller.camera_state is CameraState.ACTIVE, 5.0)
        pump(lambda: r.app.presence.state is Presence.PRESENT, 5.0)
        assert r.app.model.awareness is Awareness.WATCHING
    finally:
        r.app.lifecycle.stop()


def test_missing_model_never_opens_the_camera(tmp_path: Path) -> None:
    from moyena.core.event_bus import EventBus  # noqa: PLC0415
    from moyena.core.lifecycle import Lifecycle  # noqa: PLC0415

    create_qt_app([])
    bus = EventBus()
    lifecycle = Lifecycle(bus)
    lifecycle.start()
    opened: list[int] = []
    controller = PerceptionController(
        bus,
        lifecycle,
        PerceptionSettings(),
        tmp_path / "missing.task",
        camera_factory=lambda: opened.append(1) or FakeCamera(),  # type: ignore[func-returns-value]
    )
    controller.set_enabled(True)
    assert controller.camera_state is CameraState.UNAVAILABLE
    assert "fetch_model" in controller.camera_detail
    assert not controller.running and opened == []
    controller.shutdown()


def test_watchdog_reports_stale_when_results_stop(tmp_path: Path) -> None:
    from moyena.core.event_bus import EventBus  # noqa: PLC0415
    from moyena.core.lifecycle import Lifecycle  # noqa: PLC0415

    create_qt_app([])
    bus = EventBus()
    lifecycle = Lifecycle(bus)
    lifecycle.start()
    seen: list[ObservationStatus] = []
    bus.subscribe(PerceptionObservation, lambda o: seen.append(o.status))
    gate = threading.Event()

    def script(n: int) -> LandmarkResult:
        if n >= 3:
            gate.wait(2.0)  # inference "hangs"
        return result(make_face())

    controller = PerceptionController(
        bus,
        lifecycle,
        PerceptionSettings(),
        tmp_path / "unused.task",
        camera_factory=FakeCamera,
        extractor_factory=lambda: FakeExtractor(script),
        stale_after=0.1,
    )
    try:
        controller.set_enabled(True)
        pump(lambda: ObservationStatus.STALE in seen)
        assert seen.index(ObservationStatus.STALE) > seen.index(ObservationStatus.VALID)
    finally:
        gate.set()
        controller.shutdown()
    assert perception_threads() == []


def test_diagnostics_panel_subscribes_once_and_detaches_on_close(rig: Rig) -> None:
    bus = rig.app.bus
    base = bus.handler_count(PerceptionObservation)
    assert rig.app.menu.diagnostics_action is not None
    rig.app.show_diagnostics()
    rig.app.show_diagnostics()
    panel = rig.app.diagnostics
    assert panel is not None
    assert bus.handler_count(PerceptionObservation) == base + 1
    rig.enable_and_wait_present()
    pump(lambda: True, 0.1)
    panel.refresh()
    assert panel.labels["camera"].text().startswith("active")
    assert panel.labels["status"].text() == "valid"
    assert panel.labels["presence"].text() == "present"
    assert "/" in panel.labels["latency"].text()
    panel.close()
    assert bus.handler_count(PerceptionObservation) == base
    assert not panel.subscribed


def test_diagnostics_is_not_offered_by_default(tmp_path: Path) -> None:
    app = MoyenaApp(create_qt_app([]), tmp_path / "c.toml")
    try:
        assert app.menu.diagnostics_action is None
        assert app.diagnostics is None
    finally:
        app.lifecycle.stop()


class PermissionRig:
    """A controller with a fake camera and a scripted macOS permission state."""

    def __init__(self, tmp_path: Path, status: CameraAuthorization) -> None:
        from moyena.core.event_bus import EventBus  # noqa: PLC0415
        from moyena.core.lifecycle import Lifecycle  # noqa: PLC0415

        create_qt_app([])
        self.status = status
        self.requests: list[Callable[[bool], None]] = []
        self.camera = FakeCamera()
        bus = EventBus()
        lifecycle = Lifecycle(bus)
        lifecycle.start()
        self.controller = PerceptionController(
            bus,
            lifecycle,
            PerceptionSettings(),
            tmp_path / "unused.task",
            camera_factory=lambda: self.camera,
            extractor_factory=FakeExtractor,
            authorization=lambda: self.status,
            request_access=self._request,
        )

    def _request(self, answer: Callable[[bool], None]) -> bool:
        self.requests.append(answer)
        return True

    def answer_from_background_thread(self, granted: bool) -> None:
        t = threading.Thread(target=self.requests[-1], args=(granted,))
        t.start()
        t.join()


def test_denied_permission_never_opens_the_camera(tmp_path: Path) -> None:
    r = PermissionRig(tmp_path, CameraAuthorization.DENIED)
    r.controller.set_enabled(True)
    assert r.controller.camera_state is CameraState.PERMISSION_DENIED
    assert r.requests == [] and r.camera.open_calls == 0
    assert perception_threads() == []
    r.controller.shutdown()


def test_permission_is_requested_once_then_camera_opens_when_granted(tmp_path: Path) -> None:
    r = PermissionRig(tmp_path, CameraAuthorization.NOT_DETERMINED)
    r.controller.set_enabled(True)
    r.controller._reconcile()  # e.g. a resume while the prompt is still open
    assert r.controller.camera_state is CameraState.AWAITING_PERMISSION
    assert len(r.requests) == 1 and r.camera.open_calls == 0
    r.status = CameraAuthorization.AUTHORIZED
    r.answer_from_background_thread(True)
    pump(lambda: r.controller.camera_state is CameraState.ACTIVE)
    r.controller.shutdown()
    assert perception_threads() == []


def test_refusing_the_prompt_reports_denied(tmp_path: Path) -> None:
    r = PermissionRig(tmp_path, CameraAuthorization.NOT_DETERMINED)
    r.controller.set_enabled(True)
    r.status = CameraAuthorization.DENIED
    r.answer_from_background_thread(False)
    pump(lambda: r.controller.camera_state is CameraState.PERMISSION_DENIED)
    assert r.camera.open_calls == 0
    r.controller.shutdown()


def test_answer_after_user_turned_camera_off_is_ignored(tmp_path: Path) -> None:
    r = PermissionRig(tmp_path, CameraAuthorization.NOT_DETERMINED)
    r.controller.set_enabled(True)
    r.controller.set_enabled(False)
    r.status = CameraAuthorization.AUTHORIZED
    r.answer_from_background_thread(True)
    pump(lambda: True, 0.2)
    assert r.controller.camera_state is CameraState.DISABLED
    assert r.camera.open_calls == 0
    r.controller.shutdown()


def test_stuck_camera_shows_release_unconfirmed_until_it_exits(tmp_path: Path) -> None:
    """Phase 2.1 A4: the app must not claim the camera is off while a worker
    may still hold it, and must not start a second session meanwhile."""
    from moyena.core.event_bus import EventBus  # noqa: PLC0415
    from moyena.core.lifecycle import Lifecycle  # noqa: PLC0415
    from moyena.perception.engine import EngineConfig  # noqa: PLC0415

    create_qt_app([])
    bus = EventBus()
    lifecycle = Lifecycle(bus)
    lifecycle.start()
    states: list[CameraState] = []
    bus.subscribe(CameraStateChanged, lambda e: states.append(e.current))
    cam = FakeCamera()
    factory_calls: list[int] = []

    def camera_factory() -> FakeCamera:
        factory_calls.append(1)
        return cam

    controller = PerceptionController(
        bus,
        lifecycle,
        PerceptionSettings(),
        tmp_path / "unused.task",
        camera_factory=camera_factory,
        extractor_factory=FakeExtractor,
        engine_config=EngineConfig(join_timeout=0.2, take_timeout=0.05),
    )
    try:
        controller.set_enabled(True)
        pump(lambda: controller.camera_state is CameraState.ACTIVE)
        cam.stuck.set()
        assert cam.blocked.wait(5.0)
        controller.set_enabled(False)
        assert controller.camera_state is CameraState.STOPPING  # returned at once
        pump(lambda: controller.camera_state is CameraState.RELEASE_UNCONFIRMED)
        assert states[-1] is CameraState.RELEASE_UNCONFIRMED
        assert not controller.release_confirmed
        controller.set_enabled(True)  # user tries again at once
        assert len(factory_calls) == 1 and not controller.running
        cam.stuck.clear()
        cam.unstick.set()
        # Reaper sees the exit, reports DISABLED, then honours the pending enable.
        pump(lambda: controller.camera_state is CameraState.ACTIVE)
        assert CameraState.DISABLED in states[states.index(CameraState.RELEASE_UNCONFIRMED) :]
        assert len(factory_calls) == 2
    finally:
        cam.unstick.set()
        assert controller.shutdown() is True
    assert perception_threads() == []


def test_greets_after_a_confirmed_return(rig: Rig) -> None:
    """Phase 3: the behaviour policy greets once the user was away and is back."""
    from moyena.state.events import BehaviourDecided  # noqa: PLC0415

    decisions: list[str] = []
    rig.app.bus.subscribe(BehaviourDecided, lambda e: decisions.append(e.decision.kind.value))
    away = threading.Event()
    rig.script = lambda _n: result() if away.is_set() else result(make_face())
    rig.enable_and_wait_present()
    away.set()  # user leaves
    pump(lambda: rig.app.presence.state is Presence.ABSENT, 6.0)
    pump(lambda: rig.app.state.engine.presence.state.value == "absent", 9.0)  # 5 s dwell
    away.clear()  # and comes back
    pump(lambda: rig.app.model.state is CharacterState.GREETING, 6.0)
    assert decisions == ["greet"]


def test_break_offer_is_dismissed_by_a_click_on_its_words(rig: Rig) -> None:
    rig.app.model.suggest_break()
    assert rig.app.model.state is CharacterState.SUGGESTING_BREAK
    assert rig.app.dismiss_offer()
    assert rig.app.model.state is CharacterState.IDLE
    assert "dismissed" in rig.app.state.engine.policy.cooldowns(time.monotonic())


def test_a_click_on_a_break_offer_opens_the_conversation_without_a_snooze(rig: Rig) -> None:
    """Milestone 1 (scenario 14): no accidental hour without break offers."""
    rig.app.model.suggest_break()
    rig.app._on_click()
    assert rig.app.model.state is CharacterState.CONVERSING
    assert "dismissed" not in rig.app.state.engine.policy.cooldowns(time.monotonic())


def test_quiet_mode_from_the_menu(rig: Rig) -> None:
    assert rig.app.menu.quiet_action is not None
    rig.app.menu.quiet_action.trigger()
    assert rig.app.state.quiet and rig.app.menu.quiet_action.isChecked()
    rig.app.menu.quiet_action.trigger()
    assert not rig.app.state.quiet


def test_camera_off_human_state_still_ticks(rig: Rig) -> None:
    from moyena.state.events import HumanStateUpdated  # noqa: PLC0415

    seen: list[HumanStateUpdated] = []
    rig.app.bus.subscribe(HumanStateUpdated, seen.append)
    pump(lambda: len(seen) >= 2, 3.0)
    last = seen[-1].output.state
    assert last.sensors.camera.value == "disabled"
    assert last.fatigue.state == "insufficient"
    assert last.activity.state == "unknown"  # no activity sensor in this test


def test_preferences_persist_and_camera_still_starts_off(tmp_path: Path) -> None:
    """Phase 3.1: quiet mode and the break reminder survive a restart; the
    camera never does."""
    from moyena import config as cfg  # noqa: PLC0415

    r = Rig(tmp_path)
    try:
        assert r.app.menu.quiet_action is not None
        assert r.app.menu.break_reminder_action is not None
        assert r.app.menu.break_reminder_action.isChecked()
        r.app.menu.quiet_action.trigger()
        r.app.menu.break_reminder_action.trigger()
        r.enable_and_wait_present()
    finally:
        r.app.lifecycle.stop()
    saved = cfg.load(tmp_path / "config.toml").companion
    assert saved.quiet_mode and not saved.break_reminder
    r2 = Rig(tmp_path)
    try:
        assert r2.app.state.quiet
        assert r2.app.menu.quiet_action is not None and r2.app.menu.quiet_action.isChecked()
        assert not r2.app.state.engine.policy.config.session_reminder
        assert not r2.app.perception.enabled and r2.camera_factory_calls == 0
    finally:
        r2.app.lifecycle.stop()


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
