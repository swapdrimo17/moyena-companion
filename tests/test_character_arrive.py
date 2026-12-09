"""The arrival: one jump, at once, when the user switches app or desktop."""

from __future__ import annotations

import itertools
import os
import time
from pathlib import Path

import pytest

from moyena.character.behaviours import BY_ID
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.state.schema import ComputerState
from moyena.ui import macos
from tests.conftest import FakeClock

ARRIVE = BY_ID["arrive"]


@pytest.fixture
def model(bus: EventBus, clock: FakeClock) -> CharacterModel:
    m = CharacterModel(bus, clock=clock, ambient=True, seed=7)
    clock.advance(30.0)  # past any re-entry settle
    m.update()
    return m


def playing(model: CharacterModel) -> str | None:
    view = model.ambient
    return None if view is None else view.id


def finish_clip(model: CharacterModel, clock: FakeClock) -> None:
    deadline = model.next_deadline()
    assert deadline is not None
    clock.advance(deadline - clock.now + 0.001)
    model.update()


def test_utility_never_chooses_the_arrival(model: CharacterModel, clock: FakeClock) -> None:
    for _ in range(3000):
        assert playing(model) != "arrive"
        finish_clip(model, clock)


def test_arrival_plays_in_plain_idle(model: CharacterModel, clock: FakeClock) -> None:
    while playing(model) not in ("breathe", "blink"):
        finish_clip(model, clock)
    revision = model.revision
    assert model.arrive() is None
    assert playing(model) == "arrive"
    assert model.revision == revision + 1
    snap = model.snapshot().ambient
    assert snap is not None and snap.source == "event"
    finish_clip(model, clock)
    assert playing(model) != "arrive"


def test_arrival_never_overrides_a_higher_mode(model: CharacterModel) -> None:
    model.click()
    assert model.state is S.REACTING
    assert model.arrive() == "character is reacting"
    model.begin_drag()
    assert model.arrive() == "character is dragging"
    model.end_drag()
    model.set_paused(True)
    assert model.arrive() == "character is sleeping"


def test_arrival_respects_quiet_calm_and_a_locked_screen(model: CharacterModel) -> None:
    model.set_context(quiet=True)
    assert model.arrive() == "quiet mode"
    model.set_context(quiet=False, calm=True)
    assert model.arrive() is not None and "calm" in str(model.arrive())
    model.set_context(calm=False, computer=ComputerState.LOCKED)
    assert "needs the screen" in str(model.arrive())


def test_a_burst_of_switches_plays_it_once(model: CharacterModel, clock: FakeClock) -> None:
    while playing(model) not in ("breathe", "blink"):
        finish_clip(model, clock)
    assert model.arrive() is None
    finish_clip(model, clock)
    assert model.arrive() == "cooldown"
    clock.advance(ARRIVE.cooldown)
    while playing(model) not in ("breathe", "blink"):
        finish_clip(model, clock)
    assert model.arrive() is None


def test_arrival_starts_at_once_even_during_a_flourish(model: CharacterModel) -> None:
    assert model.preview("hop")
    assert model.arrive() is None
    assert playing(model) == "arrive"
    snap = model.snapshot().ambient
    assert snap is not None and snap.last_interruption.startswith("hop cut at")


def test_switching_often_does_not_starve_the_other_flourishes(
    model: CharacterModel, clock: FakeClock
) -> None:
    """A switch every 10 s for ten minutes: hops, looks and the rest go on."""
    seen: set[str] = set()
    end = clock.now + 600.0
    next_switch = clock.now
    while clock.now < end:
        if clock.now >= next_switch:
            model.arrive()
            next_switch += 10.0
        view = model.ambient
        if view is not None:
            seen.add(view.id)
        deadline = model.next_deadline()
        assert deadline is not None
        clock.advance(max(min(deadline, next_switch) - clock.now, 0.0) + 0.001)
        model.update()
    assert "arrive" in seen
    assert len(seen - {"arrive", "breathe", "blink"}) >= 3


def test_arrival_never_overrides_a_greeting_or_break_offer(model: CharacterModel) -> None:
    assert model.greet()
    assert model.arrive() == "character is greeting"
    model.click()  # interrupts the greeting with a reaction
    assert model.arrive() == "character is reacting"


def test_arrival_never_overrides_a_break_offer(model: CharacterModel) -> None:
    assert model.suggest_break()
    assert model.arrive() == "character is suggesting_break"


def test_arrival_jumps_and_lands_at_rest() -> None:
    poses = [ARRIVE.curve(i / 400, 0.0, False) for i in range(401)]
    assert 0.1 < max(p.lift for p in poses) <= 0.15  # inside BOUNCE_FRACTION
    assert poses[0].lift == 0.0 and poses[-1].lift == 0.0
    assert abs(poses[-1].squash - 1.0) < 0.01 and all(p.look == 0.0 for p in poses)
    # One jump, starting at once: no crouch before take-off, a single air phase.
    assert poses[4].lift > 0.0
    pairs = list(itertools.pairwise(poses))
    assert sum(1 for a, b in pairs if a.lift == 0 < b.lift) == 1
    assert max(p.squash for p in poses) > 1.05  # landing squash
    assert max(abs(b.lift - a.lift) + abs(b.squash - a.squash) for a, b in pairs) < 0.01
    assert 0.5 <= ARRIVE.duration[0] <= ARRIVE.duration[1] <= 0.7


# -- the macOS switch watcher -----------------------------------------------------


def test_switch_watcher_does_nothing_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", False)
    calls: list[int] = []
    watcher = macos.SwitchWatcher(lambda: calls.append(1))
    assert watcher.start() is False
    assert not watcher.running
    watcher.stop()
    assert calls == []


class FrontApp:
    """Fake runtime: answers frontmostApplication.processIdentifier."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def cls(self, name: bytes) -> int:
        return 1

    def sel(self, name: bytes) -> bytes:
        return name

    def send0(self, receiver: int, sel: bytes) -> int:
        return 2

    def send_int(self, receiver: int, sel: bytes) -> int:
        return self.pid


@pytest.mark.parametrize(
    ("kind", "pid", "expected"),
    [
        (macos.APP_ACTIVATED, os.getpid(), []),  # Moyena itself came to the front
        (macos.APP_ACTIVATED, 1, [1]),
        # A Space change counts even while Moyena is frontmost: its window is on
        # every Space, so macOS can keep it active after a swipe.
        (macos.SPACE_CHANGED, os.getpid(), [1]),
        (macos.SPACE_CHANGED, 1, [1]),
    ],
)
def test_only_an_app_activation_is_checked_for_moyena_itself(
    kind: str, pid: int, expected: list[int]
) -> None:
    calls: list[int] = []
    watcher = macos.SwitchWatcher(lambda: calls.append(1))
    watcher._objc = FrontApp(pid)  # type: ignore[assignment]
    watcher._notified(kind)
    assert calls == expected


def test_a_failing_callback_never_reaches_objective_c(caplog: pytest.LogCaptureFixture) -> None:
    def boom(_kind: str) -> None:
        raise RuntimeError("boom")

    macos._switch_callbacks[12345] = boom
    try:
        macos._on_space_changed(12345, None, None)  # must not raise
        macos._on_app_activated(99999, None, None)  # unknown observer: ignored
    finally:
        macos._switch_callbacks.pop(12345, None)
    assert "Switch callback failed" in caplog.text


@pytest.mark.skipif(not macos.IS_MACOS, reason="macOS only")
def test_switch_watcher_registers_and_unregisters_on_macos() -> None:
    watcher = macos.SwitchWatcher(lambda: None)
    assert watcher.start() is True
    assert watcher.running
    watcher.stop()
    assert not watcher.running
    # A second watcher reuses the registered Objective-C class.
    again = macos.SwitchWatcher(lambda: None)
    assert again.start() is True
    again.stop()


@pytest.mark.skipif(not macos.IS_MACOS, reason="macOS only")
def test_a_posted_space_change_reaches_the_callback_on_macos() -> None:
    """End to end through the runtime-made class: post the real notification."""
    import ctypes  # noqa: PLC0415

    calls: list[int] = []
    watcher = macos.SwitchWatcher(lambda: calls.append(1))
    assert watcher.start() is True
    objc = macos._objc()
    assert objc is not None
    vp = ctypes.c_void_p
    ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
    center = objc.send0(ws, objc.sel(b"notificationCenter"))
    appkit = ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    name = vp.in_dll(appkit, "NSWorkspaceActiveSpaceDidChangeNotification").value
    addr = ctypes.cast(objc.lib.objc_msgSend, vp).value
    assert addr is not None
    post = ctypes.CFUNCTYPE(None, vp, vp, vp, vp)(addr)
    try:
        post(center, objc.sel(b"postNotificationName:object:"), name, None)
        assert calls == [1]  # delivered synchronously on this thread
    finally:
        watcher.stop()
    post(center, objc.sel(b"postNotificationName:object:"), name, None)
    assert calls == [1]  # nothing after stop()


# -- app wiring -----------------------------------------------------------------------


def test_app_plays_the_arrival_after_a_switch(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets")
    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415

    app = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    try:
        app.start()
        assert not app.switches.running  # offscreen: the watcher is not started
        played: list[str | None] = []
        real = app.model.arrive

        def counted() -> str | None:
            played.append(real())
            return played[-1]

        app.model.arrive = counted  # type: ignore[method-assign]
        app._on_switched()
        assert played == []  # right after launch: focus handed back, not the user's switch

        def new_burst() -> None:
            app._switch_quiet_until = 0.0
            app._last_switch_note = float("-inf")

        new_burst()
        app.overlay.hide()
        app._on_switched()
        assert played == []  # nothing to show while hidden
        new_burst()
        app.overlay.show()
        app._on_switched()
        app._on_switched()  # the second notification of the same swipe
        assert len(played) == 1
    finally:
        app.lifecycle.stop()


def test_arrival_waits_for_the_window_to_be_seen_after_a_swipe(tmp_path: Path) -> None:
    """Mid-swipe macOS reports the window as not exposed, so the director is
    suspended and the first try is refused; the app retries until it is seen."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication  # noqa: PLC0415

    from moyena import app as app_module  # noqa: PLC0415
    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415

    app = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    try:
        app.start()
        answers = [app_module.ARRIVAL_NOT_SEEN, app_module.ARRIVAL_NOT_SEEN, None]
        calls: list[str | None] = []

        def fake_arrive() -> str | None:
            calls.append(answers[len(calls)] if len(calls) < len(answers) else "cooldown")
            return calls[-1]

        app.model.arrive = fake_arrive  # type: ignore[method-assign]
        app._switch_quiet_until = 0.0
        app._on_switched()
        assert calls == [app_module.ARRIVAL_NOT_SEEN]
        assert app._arrival_retry.isActive()
        deadline = time.monotonic() + 2.0
        while len(calls) < 3 and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.005)
        assert calls == answers  # played on the third try
        assert not app._arrival_retry.isActive()
    finally:
        app.lifecycle.stop()
