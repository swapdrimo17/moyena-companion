"""The system's Reduce Motion setting: read through a fake Objective-C
runtime, watched for changes, and exposed by the app."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena import app as app_module
from moyena.app import MoyenaApp, create_qt_app
from moyena.character.reactions import Motion
from moyena.core.events import ReduceMotionChanged
from moyena.ui import macos
from tests.conftest import Recorder

WORKSPACE = 0x3000


class FakeObjC:
    """Answers NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion."""

    def __init__(self, reduce: bool = True, *, workspace: int | None = WORKSPACE) -> None:
        self.reduce = reduce
        self.workspace = workspace
        self.sent: list[tuple[object, bytes]] = []

    def cls(self, name: bytes) -> bytes:
        return name

    def sel(self, name: bytes) -> bytes:
        return name

    def send0(self, receiver: object, sel: bytes) -> int | None:
        self.sent.append((receiver, sel))
        return self.workspace if sel == b"sharedWorkspace" else None

    def get_bool(self, receiver: object, sel: bytes) -> bool:
        self.sent.append((receiver, sel))
        return self.reduce


def use(monkeypatch: pytest.MonkeyPatch, fake: object) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", True)
    monkeypatch.setattr(macos, "_objc", lambda: fake)


@pytest.mark.parametrize("reduce", [True, False])
def test_reads_the_workspace_setting(monkeypatch: pytest.MonkeyPatch, reduce: bool) -> None:
    fake = FakeObjC(reduce)
    use(monkeypatch, fake)
    assert macos.reduce_motion_enabled(environ={}) is reduce
    # One plain read: the shared workspace, then its BOOL property. Nothing else.
    assert fake.sent == [
        (b"NSWorkspace", b"sharedWorkspace"),
        (WORKSPACE, b"accessibilityDisplayShouldReduceMotion"),
    ]


def test_off_macos_it_is_off_and_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeObjC(True)
    monkeypatch.setattr(macos, "IS_MACOS", False)
    monkeypatch.setattr(macos, "_objc", lambda: fake)
    assert macos.reduce_motion_enabled(environ={}) is False
    assert fake.sent == []


def test_failures_mean_full_motion(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    use(monkeypatch, None)
    assert macos.reduce_motion_enabled(environ={}) is False
    use(monkeypatch, FakeObjC(True, workspace=None))
    assert macos.reduce_motion_enabled(environ={}) is False

    class Broken(FakeObjC):
        def get_bool(self, receiver: object, sel: bytes) -> bool:
            raise OSError("boom")

    use(monkeypatch, Broken())
    assert macos.reduce_motion_enabled(environ={}) is False
    assert "Could not read the Reduce Motion setting" in caplog.text


def test_the_environment_overrides_it_on_any_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, FakeObjC(False))
    assert macos.reduce_motion_enabled(environ={macos.REDUCE_MOTION_VAR: "1"}) is True
    monkeypatch.setattr(macos, "IS_MACOS", False)
    assert macos.reduce_motion_enabled(environ={macos.REDUCE_MOTION_VAR: "1"}) is True
    assert macos.reduce_motion_enabled(environ={macos.REDUCE_MOTION_VAR: "0"}) is False
    assert macos.reduce_motion_enabled(environ={macos.REDUCE_MOTION_VAR: "yes"}) is False


def test_the_watcher_does_nothing_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", False)
    calls: list[int] = []
    watcher = macos.DisplayOptionsWatcher(lambda: calls.append(1))
    assert watcher.start() is False
    assert not watcher.running
    watcher.stop()
    assert calls == []


def test_a_display_options_notification_reaches_the_callback() -> None:
    calls: list[int] = []
    watcher = macos.DisplayOptionsWatcher(lambda: calls.append(1))
    macos._switch_callbacks[4242] = watcher._notified
    try:
        macos._on_display_options_changed(4242, None, None)
        macos._on_display_options_changed(9999, None, None)  # unknown observer: ignored
    finally:
        macos._switch_callbacks.pop(4242, None)
    assert calls == [1]


def test_each_watcher_has_its_own_class_and_notifications() -> None:
    assert macos.DisplayOptionsWatcher._CLASS != macos.SwitchWatcher._CLASS
    names = [n for n, _, _ in macos.DisplayOptionsWatcher._NOTIFICATIONS]
    assert names == [b"NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification"]
    assert macos.SwitchWatcher._NOTIFICATIONS == macos.SWITCH_NOTIFICATIONS
    assert set(macos._imps()) == {
        macos.SPACE_CHANGED,
        macos.APP_ACTIVATED,
        macos.DISPLAY_OPTIONS_CHANGED,
    }


@pytest.mark.skipif(not macos.IS_MACOS, reason="macOS only")
def test_the_real_setting_reads_and_the_watcher_registers_on_macos() -> None:
    assert isinstance(macos.reduce_motion_enabled(environ={}), bool)
    watcher = macos.DisplayOptionsWatcher(lambda: None)
    assert watcher.start() is True
    watcher.stop()
    assert not watcher.running


# -- the app -------------------------------------------------------------------------


@pytest.fixture
def setting(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """What the fake system says; the app reads it through ``reduce_motion_enabled``."""
    value = {"on": False}
    monkeypatch.setattr(app_module, "reduce_motion_enabled", lambda: value["on"])
    return value


@pytest.fixture
def app(tmp_path: Path, setting: dict[str, bool]) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def test_the_app_exposes_the_setting_and_publishes_changes(
    app: MoyenaApp, setting: dict[str, bool]
) -> None:
    seen = Recorder(app.bus, ReduceMotionChanged)
    assert app.reduce_motion is False
    assert app.refresh_reduce_motion() is False  # unchanged: nothing published
    setting["on"] = True
    assert app.refresh_reduce_motion() is True
    assert app.reduce_motion is True
    assert app.refresh_reduce_motion() is False
    setting["on"] = False
    assert app.refresh_reduce_motion() is True
    assert seen.events == [ReduceMotionChanged(True), ReduceMotionChanged(False)]


def test_the_app_reads_it_at_start(tmp_path: Path, setting: dict[str, bool]) -> None:
    setting["on"] = True
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    try:
        assert a.reduce_motion is True
    finally:
        a.lifecycle.stop()


def test_the_app_passes_calm_quiet_and_reduce_motion_to_the_reactions(
    app: MoyenaApp, setting: dict[str, bool]
) -> None:
    reactions = app.renderer.reactions
    assert reactions.motion is Motion.NORMAL and not reactions.quiet
    app.toggle_calm()
    assert reactions.motion is Motion.CALM
    setting["on"] = True
    app.refresh_reduce_motion()
    assert reactions.motion is Motion.REDUCED
    assert app.renderer.expressions.duration <= 0.12
    setting["on"] = False
    app.refresh_reduce_motion()
    app.toggle_calm()
    assert reactions.motion is Motion.NORMAL
    app.toggle_quiet()
    assert reactions.quiet and reactions.wind_up() == 0.0
    app.toggle_quiet()
    assert not reactions.quiet
