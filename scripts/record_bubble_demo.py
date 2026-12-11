"""Record a demo of Phase 5C.1 proactive dialogue on a mock desktop.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/record_bubble_demo.py OUT.mp4
            [--fps 30] [--seed 3] [--stills DIR] [--h264] [--skin jelly_mochi]

Runs the real pieces (behaviour policy, character model, state reactions,
overlay, speech controller and speech bubble) on one virtual clock, feeds the
policy a scripted computer-activity timeline (human states as the engine
would report them, camera off), and renders ONLY Moyena's own two windows
(``QWidget.grab()`` of the overlay and of the bubble, which paints the widgets;
never the screen) onto a drawn mock desktop. Long stretches of activity are
skipped between scenes and labelled with the virtual time; the policy is still
asked every 10 s through them, exactly as it would be every second.

Clicks are real mouse events sent to the bubble at a button's position, so
the bubble's own hit-testing, the answer, the feedback and the
acknowledgement all run as in the app. A small ring marks each click.

Scenes: the 25-minute check-in and a click on "Still working"; the 60-minute
break offer and "Remind me later"; the reminder ten minutes later and "Take a
break"; input again after a quiet stretch (a hello, no options); quiet mode
holding a check-in back; an ignored check-in that disappears by itself (sped
up) and ends COMPLETED, not as a "no".
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QApplication
from record_demo import VirtualClock, to_bgr, to_h264

import moyena.ui.overlay as overlay_module
from moyena.appearance.skins import skin_named
from moyena.character.movement import Point, Rect
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.dialogue.catalogue import LineChooser
from moyena.dialogue.feedback import Reply
from moyena.state.events import BehaviourDecided
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import (
    BehaviourDecision,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
)
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech import SpeechController
from moyena.ui.speech_bubble import SpeechBubble

SIZE = (960, 540)
MENU_BAR = 24
DOCK = 62
AREA = Rect(0, MENU_BAR, SIZE[0], SIZE[1] - MENU_BAR - DOCK)
HEIGHT = 150
HOME = Point(700, AREA.bottom - HEIGHT - 6)
SKIN_ID = "jelly_mochi"
T0 = 10_000.0  # virtual clock start
MIN = 60.0

DESKTOP = QColor(214, 222, 232)
BAR = QColor(244, 245, 247)
DOCK_FILL = QColor(250, 250, 252, 200)
CAPTION = QColor(46, 52, 64)
NOTE = QColor(96, 104, 120)
CLICK = QColor(230, 120, 60)


class DemoBubble(SpeechBubble):
    """The real bubble, with its one timeout counted in virtual time (the demo
    never waits in real time)."""

    def __init__(self, clock: VirtualClock) -> None:
        super().__init__(animate=False)  # the fades run in real time; the demo does not
        self._clock = clock
        self.due: float | None = None

    def present(self, *args: Any, **kwargs: Any) -> None:
        super().present(*args, **kwargs)
        timeout = kwargs.get("timeout")
        self._timer.stop()
        self.due = None if timeout is None else self._clock.now + timeout

    def dismiss(self) -> None:
        self.due = None
        super().dismiss()

    def tick(self) -> None:
        if self.due is not None and self._clock.now >= self.due:
            self.due = None
            self._on_timeout()


def human(now: float, *, active: bool = True) -> HumanState:
    def est(dim: str, state: str) -> Estimate:
        return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, now)

    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        est("presence", "present" if active else "unknown"),
        est("activity", "active" if active else "idle"),
        est("fatigue", "insufficient"),
        sensors,
        now,
        est("computer", "available"),
    )


@dataclass
class Rig:
    clock: VirtualClock
    bus: EventBus
    policy: BehaviourPolicy
    model: CharacterModel
    overlay: OverlayWindow
    bubble: DemoBubble
    speech: SpeechController
    active: bool = True
    last: BehaviourDecision | None = None
    next_tick: float = T0
    clicks: list[tuple[QPointF, float]] = field(default_factory=list)

    def decide(self) -> None:
        d = self.policy.decide(human(self.clock.now, active=self.active))
        self.last = d
        if d.proactive:
            self.bus.publish(BehaviourDecided(d))

    def step(self, dt: float) -> None:
        """One video frame: the policy ticks once a second, the overlay's
        timers and the bubble's timeout do what the event loop would."""
        self.clock.now += dt
        while self.next_tick <= self.clock.now:
            self.decide()
            self.next_tick += 1.0
        self.overlay.sync()
        if self.overlay.frame_timer_active:
            self.overlay._on_frame()
        self.bubble.tick()

    def skip_to(self, when: float) -> None:
        """Unrecorded: time passes; the policy is asked every 10 s."""
        while self.clock.now + 10.0 < when:
            self.clock.now += 10.0
            self.decide()
            self.overlay.sync()
            self.bubble.tick()
        self.clock.now = when
        self.next_tick = when
        self.overlay.sync()

    @property
    def elapsed(self) -> float:
        return self.clock.now - T0


Action = Callable[[Rig], None]


def click(reply: Reply | None) -> Action:
    """A real mouse press and release on the bubble: on a button, or (None) on its text."""

    def action(rig: Rig) -> None:
        bubble = rig.bubble
        at = bubble.text_center() if reply is None else bubble.chip_center(reply)
        if at is None or not bubble.isVisible():
            raise RuntimeError(f"nothing to click for {reply}")
        rig.clicks.append((QPointF(bubble.x() + at.x(), bubble.y() + at.y()), rig.clock.now))
        for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
            pressed = kind is QMouseEvent.Type.MouseButtonPress
            event = QMouseEvent(
                kind,
                at,
                QPointF(bubble.mapToGlobal(at.toPoint())),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton if pressed else Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(bubble, event)

    return action


def set_quiet(on: bool) -> Action:
    def action(rig: Rig) -> None:
        rig.policy.set_quiet(on)
        rig.model.set_context(quiet=on)
        if on:
            rig.model.withdraw_suggestion()
            rig.speech.hide("quiet mode")

    return action


def set_active(on: bool) -> Action:
    def action(rig: Rig) -> None:
        rig.active = on

    return action


@dataclass(frozen=True, slots=True)
class Scene:
    caption: str
    seconds: float
    skip_to: float | None = None  # virtual time to reach first (active), unrecorded
    before: tuple[Action, ...] = ()  # applied before skipping
    idle_until: float | None = None  # first, no input until this virtual time
    events: tuple[tuple[float, Action], ...] = ()
    stills: tuple[tuple[float, str], ...] = ()
    speed: float = 1.0  # virtual seconds per video second


SCENARIO: list[Scene] = [
    Scene(
        "25 minutes of computer activity: a short check-in",
        6.5,
        skip_to=25 * MIN - 1.0,
        events=((3.2, click(Reply.STILL_WORKING)),),
        stills=((2.4, "b1-check-in"), (3.8, "b2-still-working")),
    ),
    Scene(
        "60 minutes: a break offer. The user picks Remind me later",
        6.0,
        skip_to=60 * MIN - 1.0,
        events=((3.0, click(Reply.REMIND_LATER)),),
        stills=((2.4, "b3-break-offer"), (3.6, "b4-remind-later")),
    ),
    Scene(
        "Ten minutes later: the reminder. Take a break",
        5.5,
        skip_to=70 * MIN + 1.0,
        events=((2.8, click(Reply.TAKE_BREAK)),),
        stills=((2.0, "b5-reminder"), (3.4, "b6-take-a-break")),
    ),
    Scene(
        "Input again after 16 quiet minutes: a hello, no questions",
        6.5,
        idle_until=87 * MIN - 0.5,
        stills=((2.0, "b7-hello-again"),),
    ),
    Scene(
        "Quiet Mode on: 25 more active minutes, and the check-in is held back",
        4.0,
        skip_to=112 * MIN + 5.0,
        before=(set_quiet(True),),
        stills=((2.0, "b8-quiet-mode"),),
    ),
    # Six minutes without input first: a real break, so a new session starts,
    # but too short for a hello.
    Scene(
        "Ignored: the check-in goes away by itself (8x speed). Not a 'no'",
        6.0,
        before=(set_quiet(False),),
        idle_until=118 * MIN,
        skip_to=143 * MIN - 1.0,
        stills=((2.0, "b9-ignored"), (5.6, "b10-gone")),
        speed=8.0,
    ),
]


def make_rig(clock: VirtualClock, seed: int) -> Rig:
    bus = EventBus()
    policy = BehaviourPolicy()
    model = CharacterModel(bus, clock=clock, ambient=True, seed=seed)
    renderer = CharacterRenderer()
    renderer.set_skin(skin_named(SKIN_ID))
    overlay = OverlayWindow(model, renderer, height=HEIGHT, idle_fps=24, active_fps=60)
    overlay.place(HOME)
    overlay.show()  # offscreen platform: nothing appears on any real screen
    overlay.set_animating(True)
    bubble = DemoBubble(clock)
    speech = SpeechController(
        bus,
        model,
        policy,
        overlay,
        renderer,
        chooser=LineChooser(seed),
        bubble=bubble,
        clock=clock,
    )
    speech.attach()
    reactions = StateReactions(bus, model, policy=policy, clock=clock, on_change=overlay.sync)
    reactions.on_presented = speech.present
    reactions.attach()
    for _ in range(3):
        QApplication.processEvents()
    return Rig(clock, bus, policy, model, overlay, bubble, speech)


def _clock_text(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60}:{m % 60:02d}:{int(seconds % 60):02d}"


def note(rig: Rig) -> str:
    rid = rig.speech.spoken.request_id if rig.speech.spoken is not None else None
    log = rig.policy.interactions.log
    latest = log[-1] if log else None
    ledger = (
        f"#{latest.request_id} {latest.kind.value}: {latest.outcome.value}"
        if latest is not None
        else "no requests yet"
    )
    held = ""
    if rig.last is not None:
        held_back = [s for s in rig.last.suppressed if s.startswith("check-in")]
        if held_back:
            held = f"   |   held back: {held_back[0]}"
    showing = f"bubble #{rid}" if rid is not None else "no bubble"
    activity = "active" if rig.active else "no input"
    return (
        f"virtual time {_clock_text(rig.elapsed)}  ({activity})   |   {showing}   |   "
        f"ledger {ledger}{held}"
    )


def compose(rig: Rig, caption: str, fonts: tuple[QFont, QFont]) -> QImage:
    w, h = SIZE
    canvas = QImage(w, h, QImage.Format.Format_RGB888)
    canvas.fill(DESKTOP)
    p = QPainter(canvas)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(QRect(0, 0, w, MENU_BAR), BAR)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(DOCK_FILL)
        p.drawRoundedRect(QRectF(w * 0.2, h - DOCK + 8, w * 0.6, DOCK - 14), 14, 14)
        p.drawPixmap(QPoint(rig.overlay.x(), rig.overlay.y()), rig.overlay.grab())
        if rig.bubble.isVisible():
            p.drawPixmap(QPoint(rig.bubble.x(), rig.bubble.y()), rig.bubble.grab())
        for at, when in rig.clicks:
            age = rig.clock.now - when
            if 0 <= age < 0.6:
                p.setPen(QPen(CLICK, 3))
                p.setBrush(Qt.BrushStyle.NoBrush)
                r = 8 + age * 30
                p.drawEllipse(at, r, r)
        p.setPen(CAPTION)
        p.setFont(fonts[0])
        p.drawText(QRect(0, MENU_BAR + 16, w, 32), int(Qt.AlignmentFlag.AlignHCenter), caption)
        p.setPen(NOTE)
        p.setFont(fonts[1])
        p.drawText(QRect(0, MENU_BAR + 52, w, 22), int(Qt.AlignmentFlag.AlignHCenter), note(rig))
    finally:
        p.end()
    return canvas


@contextmanager
def mock_screen(clock: VirtualClock) -> Iterator[None]:
    real_time: Any = overlay_module.time  # type: ignore[attr-defined]
    areas, primary = overlay_module.available_areas, overlay_module.primary_area
    overlay_module.time = clock  # type: ignore[attr-defined, assignment]
    overlay_module.available_areas = lambda: [AREA]
    overlay_module.primary_area = lambda: AREA
    try:
        yield
    finally:
        overlay_module.time = real_time  # type: ignore[attr-defined]
        overlay_module.available_areas, overlay_module.primary_area = areas, primary


def play(
    rig: Rig, writer: cv2.VideoWriter, fps: int, stills: Path | None
) -> tuple[int, list[str], list[str]]:
    font, small = QFont(), QFont()
    font.setPixelSize(20)
    small.setPixelSize(12)
    frames, saved, outcomes = 0, [], []
    rig.decide()  # the session starts now
    for scene in SCENARIO:
        for action in scene.before:
            action(rig)
        if scene.idle_until is not None:
            rig.active = False
            rig.skip_to(T0 + scene.idle_until)
            rig.active = True
        if scene.skip_to is not None:
            rig.skip_to(T0 + scene.skip_to)
        events = sorted(scene.events, key=lambda e: e[0])
        shots = {round(at * fps): stem for at, stem in scene.stills}
        dt = scene.speed / fps
        for i in range(round(scene.seconds * fps)):
            while events and events[0][0] * fps <= i:
                events.pop(0)[1](rig)
            image = compose(rig, scene.caption, (font, small))
            writer.write(to_bgr(image))
            if stills is not None and i in shots:
                path = stills / f"{shots[i]}.png"
                image.save(str(path))
                saved.append(str(path))
            frames += 1
            rig.step(dt)
        outcomes.append(note(rig))
    return frames, saved, outcomes


def record(out: Path, *, fps: int, seed: int, stills: Path | None) -> dict[str, Any]:
    QApplication.instance() or QApplication(sys.argv[:1])
    clock = VirtualClock(T0)
    out.parent.mkdir(parents=True, exist_ok=True)
    if stills is not None:
        stills.mkdir(parents=True, exist_ok=True)
    with mock_screen(clock):
        rig = make_rig(clock, seed)
        writer = cv2.VideoWriter(str(out), cv2.VideoWriter.fourcc(*"mp4v"), float(fps), SIZE)
        if not writer.isOpened():
            raise RuntimeError(f"OpenCV cannot write {out}")
        try:
            frames, saved, outcomes = play(rig, writer, fps, stills)
        finally:
            writer.release()
            rig.speech.shutdown()
            rig.overlay.shutdown()
    ledger: Sequence[str] = [
        f"#{e.request_id} {e.kind.value} {e.outcome.value} {e.detail}".rstrip()
        for e in rig.policy.interactions.log
    ]
    return {
        "path": str(out),
        "frames": frames,
        "fps": fps,
        "seconds": round(frames / fps, 2),
        "seed": seed,
        "bytes": out.stat().st_size if out.exists() else 0,
        "lines said": rig.speech.said,
        "scene ends": outcomes,
        "ledger": list(ledger),
        "stills": saved,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path, help="output .mp4 path")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--seed", type=int, default=3, help="character and line-choice seed")
    ap.add_argument("--stills", type=Path, help="also save PNG stills here")
    ap.add_argument("--h264", action="store_true", help="re-encode with ffmpeg (H.264)")
    ap.add_argument("--skin", default="jelly_mochi", help="skin id (default jelly_mochi)")
    args = ap.parse_args()
    global SKIN_ID  # noqa: PLW0603 (a script-wide choice, set once)
    SKIN_ID = args.skin
    result = record(args.out, fps=args.fps, seed=args.seed, stills=args.stills)
    if args.h264 and to_h264(args.out):
        result["bytes"] = args.out.stat().st_size
        result["codec"] = "h264"
    for key, value in result.items():
        if isinstance(value, list):
            print(f"{key}:")
            for item in value:
                print(f"  {item}")
        else:
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
