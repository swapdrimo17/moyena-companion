"""``MotionSpeechBubble``: the production bubble with the new motion.

A subclass of ``moyena.ui.speech_bubble.SpeechBubble`` (imported, not
changed) that keeps its layout, placement, cache, focus handling and input,
and replaces only its entrance, exit and paint. Two ``MotionDriver``s: one
for the bubble (entrance, exit), one for the pills (hover, press, release).
Both are ``QVariantAnimation``s that stop by themselves; nothing runs once
settled. A new ``present`` during the exit resumes from the frame on screen;
``dismiss`` during the entrance deflates from the frame on screen.

It also keeps a little more room on the side away from the tail
(``MOTION_ROOM``), so the overshoot and the stretch are not cut off by the
window's edge.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QMouseEvent, QPainter, QPaintEvent

from experiments.art.motion import timelines as tl
from experiments.art.motion.driver import MotionDriver
from experiments.art.motion.paint import paint_bubble
from experiments.art.motion.timing import (
    HIDDEN,
    SETTLED,
    BubbleFrame,
    ChipFrame,
    Frame,
    MotionPrefs,
    Spring,
    Timeline,
    Variant,
    amplitude,
    out_cubic,
    out_quad,
    progress,
)
from moyena.character.movement import Rect, Size
from moyena.dialogue.feedback import Reply
from moyena.dialogue.placement import Side
from moyena.ui.speech_bubble import GLOW, TAIL_OUT, BubbleTone, SpeechBubble

MOTION_ROOM = 16  # extra room on the far side for the 4.6 % overshoot and the stretch


class MotionSpeechBubble(SpeechBubble):
    def __init__(
        self, prefs: MotionPrefs | None = None, window_mode: str = "always_visible"
    ) -> None:
        super().__init__(window_mode, animate=False)
        self.prefs = prefs or MotionPrefs()
        self.motion = MotionDriver(self, self._on_frame, self._on_motion_done)
        self.pill_motion = MotionDriver(self, self._on_frame)
        self.paints = 0
        self.paint_seconds = 0.0
        self._chip_state: tuple[ChipFrame, ...] = ()

    # -- geometry: a little more room on the far side ----------------------------

    def body_size(self) -> Size:
        s = super().body_size()
        return Size(s.width + MOTION_ROOM, s.height + MOTION_ROOM)

    def _body_rect(self) -> QRectF:
        side = self._side()
        half = MOTION_ROOM / 2
        dx = float(GLOW + (TAIL_OUT if side is Side.RIGHT else 0))
        dy = float(GLOW + (TAIL_OUT if side is Side.BELOW else 0))
        if side.beside:
            dx += MOTION_ROOM if side is Side.LEFT else 0
            dy += half
        else:
            dy += MOTION_ROOM if side is Side.ABOVE else 0
            dx += half
        return self._body.translated(dx, dy)

    # -- state -------------------------------------------------------------------

    @property
    def variant(self) -> Variant:
        return self.prefs.variant

    @property
    def frame(self) -> BubbleFrame:
        b = self.motion.frame.bubble
        chips = self.pill_motion.frame.bubble.chips
        return replace(b, chips=chips) if chips else b

    @property
    def animating(self) -> bool:
        return self.motion.running or self.pill_motion.running

    def present(
        self,
        text: str,
        replies: Sequence[tuple[Reply, str]] = (),
        *,
        anchor: Rect,
        areas: Sequence[Rect],
        timeout: float | None = None,
        tone: BubbleTone = BubbleTone.CHECK_IN,
    ) -> None:
        resume = self.frame if self._exiting else None
        entering = not self.isVisible() or self._exiting
        self.pill_motion.stop()
        self.pill_motion.frame = Frame()
        super().present(text, replies, anchor=anchor, areas=areas, timeout=timeout, tone=tone)
        if entering:
            self._enter(resume)

    def _enter(self, resume: BubbleFrame | None) -> None:
        recipe = replace(tl.RECIPES["combined"], words=False)
        _, dur = tl.enter_bubble(0.0, self.variant, recipe, start=resume)
        variant = self.variant

        def at(t: float) -> Frame:
            b, _ = tl.enter_bubble(t, variant, recipe, start=resume)
            return Frame(bubble=SETTLED if t >= dur else b)

        self.motion.play(Timeline("enter", dur, at))

    def _leave(self) -> None:
        if not self.isVisible() or self._exiting:
            return
        self._hover = None
        self._exiting = True
        start = self.frame
        self.pill_motion.stop()
        variant = self.variant
        _, dur = tl.exit_bubble(0.0, variant, start=start)

        def at(t: float) -> Frame:
            b, _ = tl.exit_bubble(t, variant, start=start)
            return Frame(bubble=HIDDEN if t >= dur else b)

        self.motion.play(Timeline("exit", dur, at))

    def _on_motion_done(self, timeline: Timeline) -> None:
        if timeline.name == "exit" and self._exiting:
            self.hide()  # hideEvent resets the rest

    def hideEvent(self, event: object) -> None:  # noqa: N802
        self.motion.stop()
        self.pill_motion.stop()
        self.motion.frame = Frame()
        self.pill_motion.frame = Frame()
        super().hideEvent(event)  # type: ignore[arg-type]

    def finish_motion(self) -> None:
        self.motion.finish()
        self.pill_motion.finish()

    def _on_frame(self, _frame: Frame) -> None:
        self.update()

    # -- the pills: hover, press, release -------------------------------------------

    def _chips_now(self) -> tuple[ChipFrame, ...]:
        chips = self.pill_motion.frame.bubble.chips
        return chips if len(chips) == len(self.chips) else tuple(ChipFrame() for _ in self.chips)

    def _animate_chip(
        self, index: int, target: ChipFrame, ms: float, spring: Spring | None
    ) -> None:
        start = self._chips_now()
        if not start:
            return
        reduced = self.variant is Variant.REDUCED
        a = amplitude(self.variant) if not reduced else 0.0
        goal = replace(target, lift=target.lift * a)
        if reduced:
            goal = replace(goal, press=min(goal.press, 1.0), scale=1.0)
            spring = None
            ms = min(ms, 120.0)
        elif self.variant is Variant.CALM and spring is not None:
            spring = replace(spring, damping=1.0)
            goal = replace(goal, press=goal.press * a if goal.press > 0 else 0.0)

        def at(t: float) -> Frame:
            w = spring.value(t) if spring is not None else out_cubic(progress(t, 0.0, ms))
            chips = list(start)
            s = start[index]
            chips[index] = ChipFrame(
                lift=s.lift + (goal.lift - s.lift) * w,
                press=s.press + (goal.press - s.press) * w,
                glow=s.glow + (goal.glow - s.glow) * out_quad(progress(t, 0.0, ms)),
                scale=s.scale + (goal.scale - s.scale) * w,
                opacity=1.0,
            )
            return Frame(bubble=replace(SETTLED, chips=tuple(chips)))

        dur = spring.duration_ms if spring is not None else ms
        self.pill_motion.play(Timeline("pill", dur, at))

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        before = self._hover
        super().mouseMoveEvent(event)
        if self._hover != before and self.chips:
            if before is not None:
                self._animate_chip(before, ChipFrame(), tl.HOVER_MS, None)
            if self._hover is not None:
                self._animate_chip(self._hover, ChipFrame(lift=tl.HOVER_LIFT), tl.HOVER_MS, None)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        p = event.position()
        index = self._chip_at(p.x(), p.y())
        if index is not None and not self._exiting and event.button() is Qt.MouseButton.LeftButton:
            self._animate_chip(index, ChipFrame(press=1.0), tl.PRESS_MS, None)
        super().mousePressEvent(event)

    def release_chip(self, index: int) -> None:
        """The press is over: spring back and glow (the chosen answer)."""
        self._animate_chip(
            index, ChipFrame(glow=1.0, scale=1.0 + tl.GLOW_SCALE), 240.0, tl.RELEASE_SPRING
        )

    # -- paint ------------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        start = time.perf_counter()
        painter = QPainter(self)
        try:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            paint_bubble(painter, self, self.frame)
        finally:
            painter.end()
        self.paints += 1
        self.paint_seconds += time.perf_counter() - start

    def text_center(self) -> QPointF:
        return super().text_center()
