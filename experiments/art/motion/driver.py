"""Plays a ``Timeline`` on one short-lived ``QVariantAnimation``.

No QTimer, no frame loop of our own: the animation runs from 0 to the
timeline's duration (linear time; the easing is in the timeline) and stops
by itself. Each tick evaluates the timeline and hands the frame to
``on_frame`` (a widget's ``update``). ``play`` while running replaces the
running timeline at once (interruptible); ``stop`` leaves the last frame.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, QVariantAnimation

from experiments.art.motion.timing import Frame, Timeline


class MotionDriver(QObject):
    def __init__(
        self,
        parent: QObject | None,
        on_frame: Callable[[Frame], None],
        on_finished: Callable[[Timeline], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_frame = on_frame
        self._on_finished = on_finished
        self._timeline: Timeline | None = None
        self.frame = Frame()
        self.ticks = 0  # frames evaluated (tests, cost)
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._tick)
        self._anim.finished.connect(self._done)

    @property
    def running(self) -> bool:
        return self._anim.state() is QAbstractAnimation.State.Running

    @property
    def timeline(self) -> Timeline | None:
        return self._timeline

    def play(self, timeline: Timeline) -> None:
        """Start ``timeline`` now, replacing whatever is running."""
        self._anim.stop()
        self._timeline = timeline
        if timeline.duration_ms <= 0:
            self._show(timeline.end())
            self._done()
            return
        self._anim.setDuration(max(1, round(timeline.duration_ms)))
        self._show(timeline.at(0.0))
        self._anim.start()

    def stop(self) -> None:
        self._anim.stop()

    def seek(self, t_ms: float) -> Frame:
        """Show the running timeline's frame at ``t_ms`` (clip rendering)."""
        if self._timeline is None:
            return self.frame
        self._show(self._timeline.at(min(max(t_ms, 0.0), self._timeline.duration_ms)))
        return self.frame

    def finish(self) -> None:
        """Jump to the end (tests)."""
        if self.running:
            self._anim.setCurrentTime(self._anim.duration())

    def _tick(self, value: object) -> None:
        if self._timeline is None or not isinstance(value, float):
            return
        self._show(self._timeline.at(value * self._timeline.duration_ms))

    def _show(self, frame: Frame) -> None:
        self.ticks += 1
        if frame == self.frame:
            return  # a hold within a timeline: nothing to repaint
        self.frame = frame
        self._on_frame(frame)

    def _done(self) -> None:
        timeline = self._timeline
        if timeline is None:
            return
        self._show(timeline.end())
        if self._on_finished is not None:
            self._on_finished(timeline)
