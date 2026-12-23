"""Pose functions, pose blending and the overlay's timers with ambient behaviour."""

from __future__ import annotations

import itertools
import os
from collections.abc import Iterator

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication, QElapsedTimer, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter

from moyena.app import create_qt_app
from moyena.character.ambient import AmbientView
from moyena.character.behaviours import CATALOGUE, AmbientBehaviour
from moyena.character.pose import breath
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import (
    BLEND_SECONDS,
    BOUNCE_FRACTION,
    CharacterRenderer,
    Pose,
    PoseBlender,
    blend_poses,
    pose_for,
)

FRAME = 1 / 60


def distance(a: Pose, b: Pose) -> float:
    return max(
        abs(a.lift - b.lift),
        abs(a.squash - b.squash),
        abs(a.look - b.look),
        abs(a.stretch - b.stretch),
    )


# -- pure pose functions ----------------------------------------------------------------


def test_idle_without_ambient_keeps_the_phase_3_pose() -> None:
    assert pose_for(S.IDLE, 0.0, 0.0) == Pose(0.0, 1.0, "closed")  # blink at t=0
    assert pose_for(S.IDLE, 1.0, 0.0) == Pose(0.0, 1.0 + breath(1.0), "open")


def test_idle_with_ambient_uses_the_behaviour_curve() -> None:
    look = pose_for(S.IDLE, 1.0, 0.0, AmbientView("look_around", 0.25, False))
    mirrored = pose_for(S.IDLE, 1.0, 0.0, AmbientView("look_around", 0.25, True))
    assert look.look > 0.5 and mirrored.look == pytest.approx(-look.look)
    assert pose_for(S.IDLE, 1.0, 0.0, AmbientView("stretch", 0.5, False)).stretch > 1.05
    assert pose_for(S.IDLE, 1.0, 0.0, AmbientView("blink", 0.5, False)).eyes == "closed"
    # Other states ignore the ambient clip: a reaction is a reaction.
    view = AmbientView("stretch", 0.5, False)
    assert pose_for(S.REACTING, 1.0, 0.3, view) == pose_for(S.REACTING, 1.0, 0.3)


def test_blend_endpoints_and_eyes() -> None:
    a = Pose(0.0, 1.0, "open", look=-1.0, stretch=1.0)
    b = Pose(0.1, 1.1, "sleep", look=1.0, stretch=1.1)
    start, end = blend_poses(a, b, 0.0), blend_poses(a, b, 1.0)
    assert distance(start, a) == pytest.approx(0.0)
    assert start.eyes == "sleep"  # the expression switches at once
    assert end == b
    mid = blend_poses(a, b, 0.5)
    assert mid.look == pytest.approx(0.0) and mid.squash == pytest.approx(1.05)
    values = [blend_poses(a, b, i / 20).squash for i in range(21)]
    assert values == sorted(values)  # monotonic, no overshoot


def test_blend_duration_is_within_bounds() -> None:
    assert 0.12 <= BLEND_SECONDS <= 0.2
    with pytest.raises(ValueError):
        PoseBlender(0.0)


def test_blender_reaches_the_target_after_the_blend() -> None:
    blender = PoseBlender()
    rest, hop = Pose(0.0, 1.0, "open"), Pose(0.15, 0.94, "happy")
    assert blender.pose(1, rest, 10.0) == rest  # nothing shown before: no blend
    assert blender.remaining(10.0) == 0.0
    first = blender.pose(2, hop, 10.0)
    assert distance(first, rest) == pytest.approx(0.0)
    assert blender.remaining(10.05) == pytest.approx(BLEND_SECONDS - 0.05)
    assert blender.pose(2, hop, 10.0 + BLEND_SECONDS) == hop
    assert blender.remaining(10.0 + BLEND_SECONDS) == 0.0


def test_interruption_mid_movement_is_continuous() -> None:
    """A drag cuts a stretch half-way: frames before and after the switch differ
    by a frame's worth of motion, not by the whole pose difference."""
    blender = PoseBlender()
    t, revision = 0.0, 1
    frames: list[Pose] = []
    while t < 1.5:  # stretch rising
        view = AmbientView("stretch", t / 3.0, False)
        frames.append(blender.pose(revision, pose_for(S.IDLE, t, 0.0, view), t))
        t += FRAME
    revision += 1
    jump = distance(pose_for(S.IDLE, t, 0.0, view), pose_for(S.DRAGGING, t, 0.0))
    while t < 1.5 + 2 * BLEND_SECONDS:
        frames.append(blender.pose(revision, pose_for(S.DRAGGING, t, 0.0), t))
        t += FRAME
    steps = [distance(a, b) for a, b in itertools.pairwise(frames)]
    assert jump > 0.05
    assert max(steps) < jump / 3
    assert frames[-1] == pose_for(S.DRAGGING, t, 0.0)


def test_switch_during_a_blend_starts_from_the_shown_pose() -> None:
    blender = PoseBlender()
    a, b, c = Pose(0.0, 1.0, "open"), Pose(0.15, 0.9, "happy"), Pose(0.0, 1.04, "sleep")
    blender.pose(1, a, 0.0)
    shown = blender.pose(2, b, 0.0)
    shown = blender.pose(2, b, BLEND_SECONDS / 2)  # half-way to b
    after = blender.pose(3, c, BLEND_SECONDS / 2)
    assert distance(after, shown) == pytest.approx(0.0)


# -- drawing ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qt() -> Iterator[None]:
    create_qt_app([])
    yield


def render(renderer: CharacterRenderer, **kw: object) -> QImage:
    image = QImage(102, 120, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    try:
        renderer.paint(painter, 102, 120, S.IDLE, t=1.0, **kw)  # type: ignore[arg-type]
    finally:
        painter.end()
    return image


@pytest.mark.parametrize("behaviour", CATALOGUE, ids=lambda b: b.id)
def test_every_behaviour_draws(qt: None, behaviour: AmbientBehaviour) -> None:
    renderer = CharacterRenderer()
    for p in (0.0, 0.3, 0.6, 1.0):
        image = render(renderer, ambient=AmbientView(behaviour.id, p, False))
        assert image.pixelColor(51, 90).alpha() == 255  # the body is there


def test_gaze_and_stretch_change_the_drawing(qt: None) -> None:
    renderer = CharacterRenderer()
    plain = render(renderer)
    assert render(renderer, ambient=AmbientView("look_around", 0.25, False)) != plain
    assert render(renderer, ambient=AmbientView("stretch", 0.5, False)) != plain


def test_ambient_lift_stays_inside_the_hop_headroom() -> None:
    """Only the hops and the small bounces after a won game leave the ground,
    and never higher than the click hop:
    the window keeps BOUNCE_FRACTION of headroom for exactly that."""
    for b in CATALOGUE:
        lifts = [
            pose_for(S.IDLE, 1.0, 0.0, AmbientView(b.id, i / 500, False)).lift for i in range(501)
        ]
        assert min(lifts) >= 0.0 and max(lifts) <= BOUNCE_FRACTION, b.id
        assert (max(lifts) > 0.0) == (b.id in ("hop", "arrive", "handheld")), b.id


def test_a_hop_lifts_the_body_in_the_drawing(qt: None) -> None:
    renderer = CharacterRenderer()
    rest = render(renderer, ambient=AmbientView("hop", 0.0, False))
    top = max(
        range(120),
        key=lambda y: pose_for(S.IDLE, 1.0, 0.0, AmbientView("hop", y / 119, False)).lift,
    )
    peak = render(renderer, ambient=AmbientView("hop", top / 119, False))

    def highest_body_row(image: QImage) -> int:
        return next(y for y in range(120) if image.pixelColor(51, y).alpha() == 255)

    assert highest_body_row(peak) < highest_body_row(rest) - 8  # about 0.11 of 120 px


def test_icons_do_not_disturb_the_overlay_blend(qt: None) -> None:
    renderer = CharacterRenderer()
    render(renderer, key=1)
    before = renderer.blender.shown
    render(renderer)  # no key: an icon or a screenshot
    assert renderer.blender.shown == before


# -- overlay timers ---------------------------------------------------------------------


@pytest.fixture
def overlay(qt: None) -> Iterator[OverlayWindow]:
    model = CharacterModel(EventBus(), ambient=True, seed=3)
    window = OverlayWindow(model, CharacterRenderer(), height=120, idle_fps=24, active_fps=60)
    window.show()
    window.set_animating(True)
    for _ in range(5):
        QCoreApplication.processEvents()
    yield window
    window.shutdown()


def spin(ms: int) -> None:
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < ms:
        QCoreApplication.processEvents()


def test_ambient_runs_on_one_deadline_timer(overlay: OverlayWindow) -> None:
    model = overlay._model
    assert overlay.is_exposed()
    assert model.ambient is not None
    assert overlay.frame_timer_active and overlay.deadline_timer_active


def test_pause_stops_frames_after_a_short_settle(overlay: OverlayWindow) -> None:
    model = overlay._model
    model.set_paused(True)
    overlay.set_animating(False)
    assert not overlay.frame_timer_active
    assert not overlay.deadline_timer_active  # asleep: nothing scheduled
    assert overlay.settle_timer_active  # finishes the blend into the sleeping pose
    spin(int(BLEND_SECONDS * 1000) + 150)
    assert not overlay.settle_timer_active
    assert model.ambient is None


def test_hidden_character_has_no_timers(overlay: OverlayWindow) -> None:
    model = overlay._model
    overlay.hide()
    overlay.set_animating(False)
    assert model.ambient is None and model.next_deadline() is None
    assert not (overlay.frame_timer_active or overlay.deadline_timer_active)
    assert not overlay.settle_timer_active
    overlay.show()
    overlay.set_animating(True)
    for _ in range(5):
        QCoreApplication.processEvents()
    assert model.ambient is not None and overlay.deadline_timer_active


def test_preview_and_clicks_keep_the_window_in_place(overlay: OverlayWindow) -> None:
    pos = overlay.pos()
    model = overlay._model
    for behaviour in CATALOGUE:
        assert model.preview(behaviour.id)
        overlay.sync()
        spin(30)
    model.click()
    overlay.sync()
    spin(50)
    assert overlay.pos() == pos


def test_hop_draws_at_the_active_frame_rate(overlay: OverlayWindow) -> None:
    """A hop moves as much as a click reaction; 24 fps would look choppy."""
    model = overlay._model
    assert model.preview("breathe")
    overlay.sync()
    assert overlay._frame_timer.interval() == overlay._idle_interval
    assert model.preview("hop")
    overlay.sync()
    assert overlay._frame_timer.interval() == overlay._active_interval
    assert [b.id for b in CATALOGUE if b.fast_frames] == ["hop", "arrive"]


def test_deadline_timer_is_precise(overlay: OverlayWindow) -> None:
    """A coarse timer can fire early and wake the overlay twice per clip."""
    from PySide6.QtCore import Qt  # noqa: PLC0415

    assert overlay._deadline_timer.timerType() is Qt.TimerType.PreciseTimer


def test_shown_overlay_floats_above_all_spaces_on_macos(
    qt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moyena.ui import overlay as overlay_module  # noqa: PLC0415

    calls: list[int] = []

    def record(win_id: int, mode: str = "always_visible") -> bool:
        assert mode == "always_visible"
        calls.append(win_id)
        return True

    monkeypatch.setattr(overlay_module, "_native_macos_window", lambda: True)
    monkeypatch.setattr(overlay_module, "float_above_all_spaces", record)
    model = CharacterModel(EventBus(), ambient=False, seed=3)
    window = OverlayWindow(model, CharacterRenderer(), height=120, idle_fps=24, active_fps=60)
    try:
        assert calls == []
        window.show()
        assert calls == [int(window.winId())]  # at once: the native window exists
        for _ in range(5):
            QCoreApplication.processEvents()
        assert calls == [int(window.winId())] * 2  # again after Qt finished showing it
        window.hide()
        window.show()
        for _ in range(5):
            QCoreApplication.processEvents()
        assert calls == [int(window.winId())] * 4  # every show
    finally:
        window.shutdown()


def test_window_level_is_applied_again_after_the_app_state_changes(
    qt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Qt resets a tool window's level when the app is activated or
    deactivated (found on the Mac: floating mode fell to level 0)."""
    import time as _time  # noqa: PLC0415

    from moyena.ui import overlay as overlay_module  # noqa: PLC0415

    modes: list[str] = []

    def record(_win_id: int, mode: str = "always_visible") -> bool:
        modes.append(mode)
        return True

    monkeypatch.setattr(overlay_module, "_native_macos_window", lambda: True)
    monkeypatch.setattr(overlay_module, "float_above_all_spaces", record)
    model = CharacterModel(EventBus(), ambient=False, seed=3)
    window = OverlayWindow(
        model, CharacterRenderer(), height=120, idle_fps=24, active_fps=60, window_mode="floating"
    )
    try:
        window.show()
        for _ in range(5):
            QCoreApplication.processEvents()
        shown = len(modes)
        app = QGuiApplication.instance()
        assert isinstance(app, QGuiApplication)
        app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
        end = _time.monotonic() + 1.0
        while _time.monotonic() < end and len(modes) < shown + 2:
            QCoreApplication.processEvents()
            _time.sleep(0.01)
        assert modes[shown:] == ["floating", "floating"]  # at once, and 250 ms later
    finally:
        window.shutdown()


def test_native_window_check_rejects_the_offscreen_platform(
    qt: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a Mac, tests run on the offscreen platform: winId() is not an NSView
    there, and messaging it crashed the test run."""
    from moyena.ui import overlay as overlay_module  # noqa: PLC0415

    monkeypatch.setattr(overlay_module, "IS_MACOS", True)
    assert QGuiApplication.platformName() != "cocoa"
    assert not overlay_module._native_macos_window()


def test_overlay_skips_the_spaces_call_off_macos(qt: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from moyena.ui import overlay as overlay_module  # noqa: PLC0415

    calls: list[int] = []
    monkeypatch.setattr(overlay_module, "IS_MACOS", False)
    monkeypatch.setattr(overlay_module, "float_above_all_spaces", calls.append)
    model = CharacterModel(EventBus(), ambient=False, seed=3)
    window = OverlayWindow(model, CharacterRenderer(), height=120, idle_fps=24, active_fps=60)
    try:
        window.show()
        for _ in range(5):
            QCoreApplication.processEvents()
        assert calls == []
    finally:
        window.shutdown()
