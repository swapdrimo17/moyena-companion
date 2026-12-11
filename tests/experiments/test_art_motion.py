"""The motion exploration (experiments/art/motion): every animation stops by
itself, interruptions leave a clean state, Reduce Motion and calm mode keep
to their limits, and nothing repaints once settled."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from experiments.art.motion import timelines as tl
from experiments.art.motion.bubble import MotionSpeechBubble
from experiments.art.motion.reduce_motion import system_reduce_motion
from experiments.art.motion.timing import (
    CALM_AMPLITUDE,
    REDUCED_FADE_MS,
    SETTLED,
    BubbleFrame,
    BubbleKind,
    ChipFrame,
    Frame,
    MotionPrefs,
    Variant,
    anticipation_allowed,
    bubble_allowed,
)
from PySide6.QtCore import QAbstractAnimation, QTimer
from PySide6.QtWidgets import QApplication

from moyena.character.movement import Rect
from moyena.dialogue.feedback import Reply

STEP = 4.0  # ms between samples


def frames(name: str, variant: Variant) -> list[tuple[float, Frame]]:
    return tl.build(name, variant).sample(STEP)


def bubbles(f: Frame) -> Iterator[BubbleFrame]:
    yield f.bubble
    yield f.ack


# -- the maths ------------------------------------------------------------------------


def test_springs_keep_their_overshoot_limits() -> None:
    assert 0.03 < tl.ENTER_SPRING.overshoot <= 0.06
    assert tl.ENTER_SPRING.peak() <= 1.06
    assert tl.RELEASE_SPRING.overshoot <= 0.06
    assert tl.CALM_SPRING.overshoot == 0.0
    assert tl.CALM_SPRING.peak() <= 1.0 + 1e-9
    for s in (tl.ENTER_SPRING, tl.CALM_SPRING, tl.RELEASE_SPRING):
        assert s.value(s.duration_ms) == 1.0  # lands exactly: nothing left to run
        assert s.value(0.0) == 0.0


@pytest.mark.parametrize("name", tl.PROTOTYPES)
@pytest.mark.parametrize("variant", list(Variant))
def test_every_timeline_is_finite_and_ends_settled(name: str, variant: Variant) -> None:
    timeline = tl.build(name, variant)
    assert 0 < timeline.duration_ms < 5000
    end = timeline.end()
    for b in bubbles(end):
        assert b == SETTLED or not b.visible  # shown and still, or gone
    c = end.character
    assert (c.squash, c.stretch, c.lift, c.eye_widen) == (1.0, 1.0, 0.0, 0.0)


@pytest.mark.parametrize("name", tl.PROTOTYPES)
def test_reduced_motion_is_opacity_only_and_short(name: str) -> None:
    samples = frames(name, Variant.REDUCED)
    for _, f in samples:
        for b in bubbles(f):
            assert (b.grow, b.squash, b.dx, b.dy, b.spread, b.tail) == (1, 1, 0, 0, 1, 1)
            assert b.lobes is None and b.words is None and b.text_scale == 1.0
            for chip in b.chips:
                assert chip.lift == 0.0 and chip.scale == 1.0
        c = f.character
        assert (c.squash, c.stretch, c.lift, c.eye_widen, c.brow_raise, c.gaze_y) == (
            1,
            1,
            0,
            0,
            0,
            0,
        )

    # Each fade (a value strictly between 0 and 1) lasts at most 120 ms:
    # the bubbles' opacity, each pill's opacity, glow and press.
    def channels(f: Frame) -> list[float]:
        out = [f.bubble.opacity, f.ack.opacity]
        for chip in (*f.bubble.chips, *f.ack.chips):
            out += [chip.opacity, chip.glow, chip.press]
        return out

    width = max(len(channels(f)) for _, f in samples)
    runs = [0.0] * width
    for _, f in samples:
        values = channels(f) + [0.0] * (width - len(channels(f)))
        for i, v in enumerate(values):
            runs[i] = runs[i] + STEP if 0.0 < v < 1.0 else 0.0
            assert runs[i] <= REDUCED_FADE_MS + STEP


@pytest.mark.parametrize("name", tl.PROTOTYPES)
def test_calm_mode_has_smaller_amplitudes_and_no_overshoot(name: str) -> None:
    a = CALM_AMPLITUDE
    for _, f in frames(name, Variant.CALM):
        for b in bubbles(f):
            if not b.visible:
                continue
            assert b.grow <= 1.0 + 1e-9  # no overshoot
            assert abs(b.squash - 1.0) <= max(tl.SQUASH, tl.EXIT_SQUASH) * a + 1e-9
            assert b.text_scale <= 1.0 + tl.PULSE * a + 1e-9
            for chip in b.chips:
                assert chip.lift <= tl.HOVER_LIFT * a + 1e-9
                assert -1e-9 <= chip.press <= a + 1e-9  # no pop past rest
                assert chip.scale <= 1.0 + tl.GLOW_SCALE * a + 1e-9
            if b.opacity > 0 and b.grow < 1.0:
                # Entrances start at 60 % size (1 - 0.4), exits end at 72 %.
                assert b.grow >= 1.0 - a - 1e-6
        c = f.character
        assert abs(c.squash - 1.0) <= 0.07 * a + 1e-9
        assert c.lift <= 0.05 * a + 1e-9
        assert c.eye_widen <= tl.WIND_EYES * a + 1e-9


@pytest.mark.parametrize("name", ["5a-word-fade", "hero"])
def test_words_fade_in_one_after_another_without_a_jump(name: str) -> None:
    def shown(b: BubbleFrame, words: int = 7) -> float:
        if not b.visible or b.content == 0.0:
            return 0.0
        if b.words is None:
            return float(words)
        return sum(b.words.alpha(i) for i in range(words))

    previous = 0.0
    for _, f in frames(name, Variant.NORMAL):
        now = shown(f.bubble)
        if now >= previous:  # (the hero's bubble leaves later)
            assert now - previous <= 0.5
        previous = now


def test_normal_entrance_overshoot_is_gentle() -> None:
    grows = [f.bubble.grow for _, f in frames("hero", Variant.NORMAL)]
    assert 1.03 < max(grows) <= 1.06


def test_quiet_mode_shows_no_proactive_bubble() -> None:
    quiet = MotionPrefs(quiet=True)
    assert not bubble_allowed(BubbleKind.CHECK_IN, quiet)
    assert not bubble_allowed(BubbleKind.GREETING, quiet)
    assert bubble_allowed(BubbleKind.ACK, quiet)
    assert not anticipation_allowed(BubbleKind.ACK, MotionPrefs())
    assert not anticipation_allowed(BubbleKind.CHECK_IN, MotionPrefs(reduced=True))
    assert MotionPrefs(reduced=True, calm=True).variant is Variant.REDUCED


class _FakeBridge:
    def __init__(self, value: bool, workspace: int | None = 42) -> None:
        self.value, self.workspace, self.asked = value, workspace, 0

    def shared_workspace(self) -> int | None:
        return self.workspace

    def should_reduce_motion(self, workspace: int) -> bool:
        assert workspace == 42
        self.asked += 1
        return self.value


def test_reduce_motion_is_read_from_nsworkspace_on_macos_only() -> None:
    on = _FakeBridge(True)
    assert system_reduce_motion(platform="darwin", bridge=lambda: on, environ={})
    assert on.asked == 1
    assert not system_reduce_motion(
        platform="darwin", bridge=lambda: _FakeBridge(False), environ={}
    )
    assert not system_reduce_motion(platform="linux", bridge=lambda: on, environ={})
    assert on.asked == 1  # never asked elsewhere
    assert not system_reduce_motion(
        platform="darwin", bridge=lambda: _FakeBridge(True, None), environ={}
    )

    def broken() -> _FakeBridge:
        raise OSError("no runtime")

    assert not system_reduce_motion(platform="darwin", bridge=broken, environ={})
    assert system_reduce_motion(platform="linux", environ={"MOYENA_REDUCE_MOTION": "1"})


# -- the widget ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


AREA = Rect(0, 0, 900, 500)
ANCHOR = Rect(700, 330, 86, 77)
REPLIES = [(Reply.STILL_WORKING, "Still working"), (Reply.JUST_BROWSING, "Just browsing")]


def _bubble(qapp: QApplication, prefs: MotionPrefs | None = None) -> MotionSpeechBubble:
    return MotionSpeechBubble(prefs)


def _present(b: MotionSpeechBubble) -> None:
    b.present("Psst… still at it?", REPLIES, anchor=ANCHOR, areas=[AREA])


def _wait(qapp: QApplication, ms: float) -> None:
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.002)


def _wait_still(qapp: QApplication, b: MotionSpeechBubble, limit_ms: float = 2000) -> None:
    end = time.monotonic() + limit_ms / 1000
    while b.animating and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.002)


def _nothing_running(b: MotionSpeechBubble) -> bool:
    anims = b.findChildren(QAbstractAnimation)
    timers = [t for t in b.findChildren(QTimer) if t.isActive()]
    return all(a.state() is QAbstractAnimation.State.Stopped for a in anims) and not timers


def test_entrance_stops_by_itself_and_nothing_repaints_when_settled(qapp: QApplication) -> None:
    b = _bubble(qapp)
    _present(b)
    assert b.animating
    _wait_still(qapp, b)
    assert not b.animating and _nothing_running(b)
    assert b.frame == SETTLED and b.shown
    _wait(qapp, 50)  # the last update lands
    paints = b.paints
    _wait(qapp, 1000)  # an idle second
    assert b.paints == paints
    b.close()


def test_dismiss_mid_entrance_and_present_mid_exit_leave_a_clean_state(qapp: QApplication) -> None:
    b = _bubble(qapp)
    _present(b)
    _wait(qapp, 80)
    b.dismiss()  # mid-entrance: deflates from where it is
    assert not b.shown
    _wait_still(qapp, b)
    assert not b.isVisible() and _nothing_running(b)
    _present(b)
    _wait(qapp, 400)
    b.dismiss()
    _wait(qapp, 40)
    _present(b)  # mid-exit: comes back from the frame on screen
    assert b.shown
    _wait_still(qapp, b)
    assert b.isVisible() and b.frame == SETTLED and _nothing_running(b)
    _present(b)  # already up: a new line, no new entrance
    assert not b.animating
    b.close()
    assert _nothing_running(b)


def test_pill_press_and_release_stop_by_themselves(qapp: QApplication) -> None:
    b = _bubble(qapp)
    _present(b)
    _wait_still(qapp, b)
    b._animate_chip(0, ChipFrame(press=1.0), tl.PRESS_MS, None)
    _wait_still(qapp, b)
    assert b.frame.chips[0].press == pytest.approx(1.0)
    b.release_chip(0)
    _wait_still(qapp, b)
    assert b.frame.chips[0].press == pytest.approx(0.0, abs=1e-9)
    assert _nothing_running(b)
    b.close()


def test_reduced_motion_entrance_is_a_short_fade(qapp: QApplication) -> None:
    b = _bubble(qapp, MotionPrefs(reduced=True))
    _present(b)
    timeline = b.motion.timeline
    assert timeline is not None and timeline.duration_ms <= REDUCED_FADE_MS
    for _, f in timeline.sample(5):
        assert f.bubble.grow == 1.0 and f.bubble.squash == 1.0
    _wait_still(qapp, b)
    b.dismiss()
    assert b.motion.timeline is not None and b.motion.timeline.duration_ms <= REDUCED_FADE_MS
    _wait_still(qapp, b)
    assert not b.isVisible() and _nothing_running(b)
    b.close()
