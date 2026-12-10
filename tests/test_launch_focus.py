"""Launch focus on macOS, checked on any OS with the Objective-C runtime faked.

Qt is told not to activate Moyena at launch (an environment variable set in
``create_qt_app``, before QApplication exists, on macOS only). Should it
happen anyway, ``LaunchFocusGuard`` hands focus back, re-checks on timers and
hands back again a bounded number of times, and never after a user action.
"""

from __future__ import annotations

import heapq
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import ClassVar

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from moyena import app as app_mod
from moyena.app import MoyenaApp, create_qt_app
from moyena.ui import macos
from moyena.ui.macos import (
    FOREGROUND_TRANSFORM_VAR,
    LAUNCH_FOCUS_MAX_HANDBACKS,
    LAUNCH_FOCUS_RECHECKS_MS,
    LAUNCH_FOCUS_WINDOW_MS,
    LaunchFocusGuard,
    prepare_qt_environment,
)

LAUNCHER = 0x5000  # the app that was frontmost at launch (a terminal, say)
MOYENA = 0x6000
LAUNCHER_PID = 4242

# -- the environment variable ---------------------------------------------------------


def test_variable_is_set_on_macos_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", False)
    env: dict[str, str] = {}
    assert prepare_qt_environment(env) is False
    assert env == {}
    monkeypatch.setattr(macos, "IS_MACOS", True)
    assert prepare_qt_environment(env) is True
    assert env == {FOREGROUND_TRANSFORM_VAR: "1"}


@pytest.mark.parametrize("value", ["0", "", "yes"])
def test_variable_the_user_set_is_kept(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", True)
    env = {FOREGROUND_TRANSFORM_VAR: value}
    assert prepare_qt_environment(env) is False
    assert env == {FOREGROUND_TRANSFORM_VAR: value}


class RecordingQApplication:
    """Stands in for QApplication: records the variable when it is created."""

    seen: ClassVar[list[str | None]] = []

    def __init__(self, argv: list[str]) -> None:
        RecordingQApplication.seen.append(os.environ.get(FOREGROUND_TRANSFORM_VAR))

    @staticmethod
    def instance() -> None:
        return None


@pytest.fixture
def recording_qapp(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    monkeypatch.delenv(FOREGROUND_TRANSFORM_VAR, raising=False)
    monkeypatch.setattr(app_mod, "QApplication", RecordingQApplication)
    RecordingQApplication.seen = []
    return RecordingQApplication.seen


def test_create_qt_app_sets_variable_before_qapplication_on_macos(
    monkeypatch: pytest.MonkeyPatch, recording_qapp: list[str | None]
) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", True)
    create_qt_app([])
    assert recording_qapp == ["1"]


def test_create_qt_app_leaves_variable_alone_elsewhere(
    monkeypatch: pytest.MonkeyPatch, recording_qapp: list[str | None]
) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", False)
    create_qt_app([])
    assert recording_qapp == [None]
    assert FOREGROUND_TRANSFORM_VAR not in os.environ


def test_create_qt_app_keeps_the_users_value(
    monkeypatch: pytest.MonkeyPatch, recording_qapp: list[str | None]
) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", True)
    monkeypatch.setenv(FOREGROUND_TRANSFORM_VAR, "0")
    create_qt_app([])
    assert recording_qapp == ["0"]


def test_entry_points_go_through_create_qt_app() -> None:
    """The app (and so the packaged .app, whose launcher calls it) and both
    Mac check scripts make their QApplication in create_qt_app."""
    root = Path(__file__).parents[1]
    main = (root / "src" / "moyena" / "__main__.py").read_text(encoding="utf-8")
    assert "create_qt_app()" in main
    launcher = (root / "packaging" / "macos" / "launch.py").read_text(encoding="utf-8")
    assert "from moyena.__main__ import main" in launcher
    for script in ("check_overlay_macos.py", "check_movement_macos.py"):
        text = (root / "scripts" / script).read_text(encoding="utf-8")
        assert "create_qt_app(" in text
        assert "QApplication(" not in text


# -- the guard --------------------------------------------------------------------------


class FakeObjC:
    """NSWorkspace's frontmost app and NSRunningApplication, by process id only.

    ``refusals`` hand-backs are ignored (Moyena stays frontmost) before one works.
    """

    def __init__(self, refusals: int = 0) -> None:
        self.front = LAUNCHER
        self.refusals = refusals
        self.handbacks = 0
        self.retained = 0

    def cls(self, name: bytes) -> int:
        return 0x9000

    def sel(self, name: bytes) -> bytes:
        return name

    def send0(self, receiver: int, sel: bytes) -> int | None:
        if sel == b"frontmostApplication":
            return self.front
        if sel == b"retain":
            self.retained += 1
        elif sel == b"release":
            self.retained -= 1
        return 0x7000 if sel == b"sharedWorkspace" else None

    def send_int(self, receiver: int, sel: bytes) -> int:
        assert sel == b"processIdentifier"
        return os.getpid() if receiver == MOYENA else LAUNCHER_PID

    def send_long(self, receiver: int, sel: bytes, value: int) -> bool:
        if sel == b"activateWithOptions:":
            assert receiver == LAUNCHER
            self.handbacks += 1
            if self.handbacks > self.refusals:
                self.front = LAUNCHER
        return True

    def set_ulong(self, receiver: int, sel: bytes, value: int) -> None: ...
    def set_long(self, receiver: int, sel: bytes, value: int) -> None: ...
    def set_bool(self, receiver: int, sel: bytes, value: bool) -> None: ...


class Timers:
    """Single-shot timers on a virtual clock (milliseconds)."""

    def __init__(self) -> None:
        self.now = 0
        self._due: list[tuple[int, int, Callable[[], None]]] = []
        self._seq = 0

    def __call__(self, ms: int, callback: Callable[[], None]) -> None:
        self._seq += 1
        heapq.heappush(self._due, (self.now + ms, self._seq, callback))

    def advance(self, ms: int) -> None:
        end = self.now + ms
        while self._due and self._due[0][0] <= end:
            due, _seq, callback = heapq.heappop(self._due)
            self.now = due
            callback()
        self.now = end

    @property
    def pending(self) -> int:
        return len(self._due)


@pytest.fixture
def qt() -> QApplication:
    return create_qt_app([])


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeObjC:
    objc = FakeObjC()
    monkeypatch.setattr(macos, "IS_MACOS", True)
    monkeypatch.setattr(macos, "_objc", lambda: objc)
    return objc


@pytest.fixture
def timers() -> Timers:
    return Timers()


@pytest.fixture
def guard(qt: QApplication, fake: FakeObjC, timers: Timers) -> Iterator[LaunchFocusGuard]:
    g = LaunchFocusGuard(schedule=timers)
    assert g.start(qt)
    assert fake.retained == 1
    timers.advance(0)  # the event loop starts
    yield g
    g.user_acted()  # disconnect, whatever the test left


def activate(qt: QApplication, fake: FakeObjC) -> None:
    """Moyena becomes the active app, as Qt does at launch."""
    fake.front = MOYENA
    qt.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)


def test_hands_back_once_and_verifies(
    qt: QApplication, fake: FakeObjC, timers: Timers, guard: LaunchFocusGuard
) -> None:
    activate(qt, fake)
    assert fake.handbacks == 1 and fake.front == LAUNCHER
    timers.advance(max(LAUNCH_FOCUS_RECHECKS_MS))
    assert fake.handbacks == 1
    assert guard.outcome == "focus returned to the launching app (1 hand-back(s))"
    assert not guard.armed and fake.retained == 0


def test_retries_while_moyena_is_still_frontmost(
    qt: QApplication, fake: FakeObjC, timers: Timers, guard: LaunchFocusGuard
) -> None:
    fake.refusals = 1  # the first hand-back does not stick (Qt activates twice on 14+)
    activate(qt, fake)
    assert fake.front == MOYENA
    timers.advance(max(LAUNCH_FOCUS_RECHECKS_MS))
    assert fake.handbacks == 2 and fake.front == LAUNCHER
    assert guard.outcome == "focus returned to the launching app (2 hand-back(s))"


def test_gives_up_after_a_bounded_number_of_tries(
    qt: QApplication,
    fake: FakeObjC,
    timers: Timers,
    guard: LaunchFocusGuard,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger=macos.__name__)
    fake.refusals = 99
    activate(qt, fake)
    timers.advance(max(LAUNCH_FOCUS_RECHECKS_MS))
    assert fake.handbacks == LAUNCH_FOCUS_MAX_HANDBACKS
    assert guard.outcome == (
        f"Moyena still active after {LAUNCH_FOCUS_MAX_HANDBACKS} hand-back(s); gave up"
    )
    assert not guard.armed and fake.retained == 0
    # Stopped for good: no more timers, and a later activation is left alone.
    assert timers.pending <= 1  # only the launch window's own expiry, a no-op
    timers.advance(10 * LAUNCH_FOCUS_WINDOW_MS)
    activate(qt, fake)
    timers.advance(10 * LAUNCH_FOCUS_WINDOW_MS)
    assert fake.handbacks == LAUNCH_FOCUS_MAX_HANDBACKS
    assert [r.message for r in caplog.records if "Launch focus" in r.message] == [
        f"Launch focus: {guard.outcome}"
    ]  # the outcome is logged once


def test_no_activation_ends_with_the_launch_window(
    qt: QApplication, fake: FakeObjC, timers: Timers, guard: LaunchFocusGuard
) -> None:
    timers.advance(LAUNCH_FOCUS_WINDOW_MS)
    assert guard.outcome == "Moyena did not become active at launch; nothing to hand back"
    assert fake.retained == 0
    activate(qt, fake)  # the user clicks Moyena much later
    timers.advance(LAUNCH_FOCUS_WINDOW_MS)
    assert fake.handbacks == 0 and fake.front == MOYENA


def test_does_nothing_after_a_user_action(
    qt: QApplication, fake: FakeObjC, timers: Timers, guard: LaunchFocusGuard
) -> None:
    fake.refusals = 99
    activate(qt, fake)
    assert fake.handbacks == 1
    guard.user_acted()  # e.g. the menu bar menu opens
    assert guard.outcome == "stopped by a user action after 1 hand-back(s)"
    timers.advance(10 * LAUNCH_FOCUS_WINDOW_MS)
    activate(qt, fake)
    timers.advance(10 * LAUNCH_FOCUS_WINDOW_MS)
    assert fake.handbacks == 1 and fake.front == MOYENA
    assert fake.retained == 0


def test_a_mouse_press_is_a_user_action(
    qt: QApplication, fake: FakeObjC, timers: Timers, guard: LaunchFocusGuard
) -> None:
    widget = QWidget()
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(1, 1),
        QPointF(1, 1),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, press)
    assert guard.outcome is not None and guard.outcome.startswith("stopped by a user action")
    activate(qt, fake)
    timers.advance(LAUNCH_FOCUS_WINDOW_MS)
    assert fake.handbacks == 0


def test_moyena_frontmost_at_launch_is_not_guarded(
    qt: QApplication, fake: FakeObjC, timers: Timers
) -> None:
    fake.front = MOYENA  # e.g. launched from Finder, already activated by the system
    g = LaunchFocusGuard(schedule=timers)
    assert g.start(qt) is False
    qt.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    assert fake.handbacks == 0 and timers.pending == 0


# -- in the app: the user's menu and windows end the guard ------------------------------


@pytest.fixture
def mac_app(
    qt: QApplication, fake: FakeObjC, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[MoyenaApp, Timers]]:
    timers = Timers()
    monkeypatch.setattr(app_mod, "LaunchFocusGuard", lambda: LaunchFocusGuard(schedule=timers))
    a = MoyenaApp(qt, tmp_path / "config.toml", diagnostics=True)
    assert a.focus_guard.armed
    timers.advance(0)
    yield a, timers
    a.focus_guard.user_acted()
    a.lifecycle.stop()


def test_menu_opening_ends_the_guard(
    qt: QApplication, fake: FakeObjC, mac_app: tuple[MoyenaApp, Timers]
) -> None:
    app, timers = mac_app
    app.menu.menu.aboutToShow.emit()
    activate(qt, fake)  # e.g. a menu item that shows a window
    timers.advance(LAUNCH_FOCUS_WINDOW_MS)
    assert fake.handbacks == 0 and fake.front == MOYENA
    assert app.focus_guard.outcome == "stopped by a user action after 0 hand-back(s)"


def test_opening_diagnostics_keeps_focus(
    qt: QApplication, fake: FakeObjC, mac_app: tuple[MoyenaApp, Timers]
) -> None:
    app, timers = mac_app
    fake.refusals = 99
    activate(qt, fake)  # launch activation: the guard is handing back...
    assert fake.handbacks == 1
    app.show_diagnostics()  # ...when the user opens the panel
    assert app.diagnostics is not None and app.diagnostics.isVisible()
    timers.advance(LAUNCH_FOCUS_WINDOW_MS)
    assert fake.handbacks == 1  # nothing taken back from the panel
    assert app.focus_guard.outcome == "stopped by a user action after 1 hand-back(s)"
