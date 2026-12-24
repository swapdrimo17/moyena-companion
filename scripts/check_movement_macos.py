"""Check Phase 5A/5B on a real Mac: movement bounds, drag, suppression, focus,
expressions, cleanup and camera privacy, in the real app.

Usage, on the Mac, from the repository (about 1 to 1.5 minutes; do not click,
type or switch apps while it runs, because the focus check compares the
frontmost app before and after):

    uv run python scripts/check_movement_macos.py

Reduced run for development and the test suite (any platform):

    QT_QPA_PLATFORM=offscreen uv run python scripts/check_movement_macos.py --quick

Starts the real ``MoyenaApp`` with a throwaway config in a temporary folder
(movement "Explore a Little", range at its maximum, arrival jump off, the
default skin), a camera factory that raises if it is ever called, and no
activity sensor (activity "unknown", so typing during the run cannot stop a
trip). Then it checks, printing one line ``PASS|FAIL|SKIP <name>: <detail>``
per check and ``RESULT: PASS|FAIL`` at the end (exit code 0 or 1):

  boundaries   On the screen the character starts on (and on a second screen,
               if there is one), starts the window at the left edge, the right
               edge and the bottom of the available area, forces explorations
               (the developer preview path), and samples the window frame on
               every frame: Qt's geometry and, on macOS (Apple silicon), the
               NSWindow's own frame. Every sample must lie inside that screen's
               available geometry, on that screen.
  drag         A press on the character mid-roll (a Qt mouse event sent to the
               overlay widget only) cancels the trip at once; a drag makes the
               character DRAGGING; the drop is the new resting place and it
               goes back to rest.
  suppression  Pause, hide, quiet mode and calm mode each stop a running trip;
               pause and hide also stop the frame timer and refuse new trips;
               quiet and calm rule ``explore`` out for the selector.
  focus        macOS only: the frontmost app (process id only) is the same
               before and after, and sampled during the trips; Moyena is never
               the active app and its window never the key window. Reports
               the launch focus guard's outcome (it starts as the app does,
               through create_qt_app and MoyenaApp).
  expressions  With jelly_mochi (FOLD has no ``Face``: her looks have tests of
               their own), each of the 12 expressions is painted by the real
               renderer into an offscreen QImage at the screen's pixel ratio;
               each differs from neutral.
  cleanup      RSS growth over 3 hide/show/pause cycles is under 2 MB; after
               shutdown the overlay's QTimers are stopped and no extra Python
               threads remain.
  camera       The refusing camera (and landmark model) factory was never
               called during the whole run, and the camera is off.

Under the offscreen platform the focus check is skipped and the window frame is
Qt's own. --quick makes one trip per edge, cut short once the outward roll is
over (the farthest point a trip reaches), to keep the run short.

Never starts the camera, never reads app names, bundle ids or window titles,
needs no Accessibility or Input Monitoring permission, sends no OS input
events and takes no screenshots. Rendering paints into an in-memory image.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QCoreApplication, QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QImage, QMouseEvent, QPainter, QScreen
from PySide6.QtWidgets import QApplication

from moyena import config as config_mod
from moyena.app import MoyenaApp, create_qt_app
from moyena.appearance.expressions import FACES, Expression
from moyena.appearance.skins import PREFERRED_SKIN
from moyena.character.behaviours import BY_ID, EXPLORE
from moyena.character.fold.stroll import Stroll
from moyena.character.locomotion import RANGE_LIMITS, TRIP_EXPLORE, TRIP_SETTLE
from moyena.character.movement import Point, Rect
from moyena.character.pose import Pose
from moyena.character.utility import suppression
from moyena.core.events import CharacterState
from moyena.perception.schema import CameraState
from moyena.state.activity import NullActivitySource
from moyena.ui.macos import FOREGROUND_TRANSFORM_VAR, IS_MACOS, _objc
from moyena.ui.overlay import OverlayWindow

TRIP_TIMEOUT = 60.0  # s: the longest roll is about 9 s, the longest walk about 52 s
RSS_LIMIT_MB = 2.0
REST = Pose(0.0, 1.0, "open")
MIN_EXPRESSION_DIFF = 100  # pixels at 1x (Phase 5A measured >= 300 between any pair)
Frame = tuple[float, float, float, float]  # x, y, width, height


# -- results -------------------------------------------------------------------------


@dataclass
class Results:
    lines: list[tuple[str, str, str]] = field(default_factory=list)

    def add(self, status: str, name: str, detail: str) -> None:
        self.lines.append((status, name, detail))
        print(f"{status} {name}: {detail}", flush=True)

    @property
    def ok(self) -> bool:
        return bool(self.lines) and all(s != "FAIL" for s, _, _ in self.lines)


def info(text: str) -> None:
    print(f"  - {text}", flush=True)


# -- the event loop ------------------------------------------------------------------


def run_for(seconds: float) -> None:
    """Run the real Qt event loop (timers, frames, paints) for ``seconds``."""
    loop = QEventLoop()
    QTimer.singleShot(max(0, round(seconds * 1000)), loop.quit)
    loop.exec()


def run_until(cond: Callable[[], bool], timeout: float, step: float = 0.01) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        run_for(step)
    return cond()


def rss_mb() -> float:
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, check=False
    ).stdout
    return int(out.strip() or 0) / 1024.0


# -- macOS: focus and the native frame (our own window only) --------------------------


def cocoa() -> bool:
    return IS_MACOS and QGuiApplication.platformName() == "cocoa"


def frontmost_pid() -> int | None:
    """The frontmost app's process id (never its name), as check_overlay_macos."""
    if not IS_MACOS:
        return None
    from check_overlay_macos import frontmost_pid as pid  # noqa: PLC0415 (macOS only)

    return pid()


class _NSRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("w", ctypes.c_double),
        ("h", ctypes.c_double),
    ]


def native_frame_reader(win_id: int) -> Callable[[], Frame] | None:
    """Reads our own NSWindow's frame, in Qt's coordinates (top-left origin,
    points = logical pixels). Apple silicon only: there ``objc_msgSend``
    returns the NSRect directly (Intel would need ``objc_msgSend_stret``)."""
    if not cocoa() or platform.machine() != "arm64":
        return None
    objc = _objc()
    if objc is None:
        return None
    addr = ctypes.cast(objc.lib.objc_msgSend, ctypes.c_void_p).value
    if addr is None:
        return None
    get_rect = ctypes.CFUNCTYPE(_NSRect, ctypes.c_void_p, ctypes.c_void_p)(addr)
    sel_window, sel_frame = objc.sel(b"window"), objc.sel(b"frame")

    def read() -> Frame:
        window = objc.send0(win_id, sel_window)
        r = get_rect(window, sel_frame)
        primary = QGuiApplication.primaryScreen()
        flip = primary.geometry().y() + primary.geometry().height()
        return r.x, flip - (r.y + r.h), r.w, r.h

    return read


class FocusWatch:
    """Samples, every 250 ms, the frontmost app's pid and whether Moyena is
    active or its window key. macOS (cocoa) only; otherwise records nothing."""

    def __init__(self, overlay: OverlayWindow, before: int | None) -> None:
        self.overlay = overlay
        self.before = before
        self.samples = 0
        self.changed = 0
        self.active = 0
        self.key = 0
        self.enabled = cocoa() and before is not None
        self._timer = QTimer()
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.sample)

    def start(self) -> None:
        if self.enabled:
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def sample(self) -> None:
        from check_overlay_macos import focus_state  # noqa: PLC0415 (macOS only)

        state = focus_state(int(self.overlay.winId()))
        self.samples += 1
        self.changed += frontmost_pid() != self.before
        self.active += state["app active"]
        self.key += state["key window"]


# -- sampling the window on every frame ----------------------------------------------


@dataclass(frozen=True, slots=True)
class Sample:
    t: float
    x: int
    y: int
    w: int
    h: int
    screen: QScreen | None
    native: Frame | None


class FrameSampler:
    """A second slot on the overlay's frame timer, connected after the
    overlay's own, so it sees the window where that frame put it."""

    def __init__(self, overlay: OverlayWindow, native: Callable[[], Frame] | None) -> None:
        self.overlay = overlay
        self.native = native
        self.enabled = False
        self.samples: list[Sample] = []
        overlay._frame_timer.timeout.connect(self._on_frame)

    def _on_frame(self) -> None:
        if not self.enabled:
            return
        g = self.overlay.frameGeometry()
        nat = self.native() if self.native is not None else None
        self.samples.append(
            Sample(
                time.monotonic(), g.x(), g.y(), g.width(), g.height(), self.overlay.screen(), nat
            )
        )


def _rect(screen: QScreen) -> Rect:
    g = screen.availableGeometry()
    return Rect(g.x(), g.y(), g.width(), g.height())


def inside(frame: Frame, area: Rect, slack: float = 0.0) -> bool:
    x, y, w, h = frame
    return (
        x >= area.x - slack
        and y >= area.y - slack
        and x + w <= area.right + slack
        and y + h <= area.bottom + slack
    )


# -- driving trips -------------------------------------------------------------------


class Driver:
    def __init__(self, app: MoyenaApp) -> None:
        self.app = app
        self.overlay = app.overlay
        self.loco = app.overlay.locomotion

    def wait_idle(self, timeout: float = 5.0) -> bool:
        return run_until(
            lambda: self.app.model.state is CharacterState.IDLE and not self.loco.moving, timeout
        )

    def start_trip(self) -> bool:
        """Start an exploration now, as the selector would (developer preview)."""
        if not self.app.model.preview(EXPLORE):
            return False
        self.overlay.sync()
        return self.loco.purpose == TRIP_EXPLORE

    def rolling(self) -> bool:
        m = self.loco.pose_motion(time.monotonic())
        return self.loco.purpose == TRIP_EXPLORE and m is not None and m.phase == "roll"

    def start_rolling(self, attempts: int = 4) -> bool:
        """A trip that has started its first roll (planned trips always roll)."""
        for _ in range(attempts):
            if not self.wait_idle():
                continue
            if self.start_trip() and run_until(self.rolling, 2.0):
                run_for(0.25)  # well into the roll
                if self.rolling():
                    return True
            if self.loco.moving:
                self.overlay._cancel_motion("check: retry")
        return False

    def finish_trip(self, quick: bool) -> bool:
        """Run the event loop until the trip ends (False: it never did). Quick:
        cut it short once the outward roll, the farthest it goes, is over."""
        trip = self.loco.trip
        if trip is None:
            return True
        if quick:
            roll_end = (
                trip.parts[0].end  # FOLD walks: there, a pause, and often back
                if isinstance(trip, Stroll)
                else next(s.end for s in trip.segments if s.kind == "roll")
            )

            def rolled_out() -> bool:
                return not self.loco.moving or time.monotonic() > roll_end

            run_until(rolled_out, 8.0)
            run_for(0.05)
            if self.loco.moving:
                self.overlay._cancel_motion("check: quick mode")
            return True
        if run_until(lambda: not self.loco.moving, TRIP_TIMEOUT):
            return True
        self.overlay._cancel_motion("check: timeout")
        return False


@dataclass
class EdgeRun:
    """The trips from one starting point and every frame sampled during them."""

    screen: int
    name: str
    start: Point
    trips: int = 0
    seconds: float = 0.0  # time spent moving
    samples: list[Sample] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def run_edge(
    d: Driver, sampler: FrameSampler, screen: QScreen, run: EdgeRun, *, trips: int, quick: bool
) -> EdgeRun:
    label = f"screen {run.screen} {run.name}"
    d.overlay.place(run.start)
    run_for(0.2)
    if d.overlay.screen() is not screen:
        run.problems.append(f"{label}: placed window is not on the screen under test")
    for i in range(trips):
        if not d.wait_idle():
            run.problems.append(f"{label} trip {i + 1}: character never idle")
            continue
        sampler.samples = []
        sampler.enabled = True
        if d.start_trip():
            run.trips += 1
            if not d.finish_trip(quick):
                run.problems.append(f"{label} trip {i + 1}: still moving after {TRIP_TIMEOUT:g} s")
        else:
            run.problems.append(f"{label} trip {i + 1}: no trip planned")
        sampler.enabled = False
        if len(sampler.samples) > 1:
            run.seconds += sampler.samples[-1].t - sampler.samples[0].t
        run.samples += sampler.samples
    return run


def judge_edge(run: EdgeRun, screen: QScreen) -> tuple[int, int, float]:
    """Adds what is wrong to ``run.problems`` and prints one info line.
    Returns (frames outside or on another screen, native frames outside,
    largest native-vs-Qt deviation in px)."""
    area = _rect(screen)
    label = f"screen {run.screen} {run.name}"
    samples = run.samples
    bad = [s for s in samples if not inside((s.x, s.y, s.w, s.h), area)]
    off = [s for s in samples if s.screen is not screen]
    nat = [(s, s.native) for s in samples if s.native is not None]
    nat_bad = [r for _, r in nat if not inside(r, area, slack=0.5)]
    dev = max((max(abs(r[0] - s.x), abs(r[1] - s.y)) for s, r in nat), default=0.0)
    if bad:
        s = bad[0]
        run.problems.append(
            f"{label}: {len(bad)} frame(s) outside, first at ({s.x},{s.y} {s.w}x{s.h})"
        )
    if off:
        run.problems.append(f"{label}: {len(off)} frame(s) on another screen")
    if nat_bad:
        r = nat_bad[0]
        run.problems.append(
            f"{label}: native frame outside {len(nat_bad)}x, first "
            f"({r[0]:.1f},{r[1]:.1f} {r[2]:.0f}x{r[3]:.0f})"
        )
    if run.trips and not samples:
        run.problems.append(f"{label}: no frames sampled")
    xs = [s.x for s in samples] or [run.start.x]
    if run.trips and max(xs) == min(xs):
        run.problems.append(f"{label}: the window never moved")
    fps = len(samples) / run.seconds if run.seconds > 0 else 0.0
    rows = sorted({s.y for s in samples})
    info(
        f"{label}: start ({run.start.x},{run.start.y}), {run.trips} trip(s), "
        f"{len(samples)} frames at {fps:.0f} fps, x {min(xs)}..{max(xs)}, rows {rows or '-'}, "
        f"outside {len(bad) + len(off)}" + (f", native outside {len(nat_bad)}" if nat else "")
    )
    return len(bad) + len(off), len(nat_bad), dev


def edge_starts(area: Rect, w: int, h: int) -> list[tuple[str, Point]]:
    mid_y = area.y + (area.height - h) // 2
    return [
        ("left", Point(area.x, mid_y)),
        ("right", Point(area.right - w, mid_y)),
        ("bottom", Point(area.x + (area.width - w) // 2, area.bottom - h)),
    ]


def check_boundaries(
    d: Driver, sampler: FrameSampler, res: Results, *, quick: bool, trips: int
) -> None:
    screens = QGuiApplication.screens()
    first = d.overlay.screen()
    order = [first] + [s for s in screens if s is not first]
    runs: list[EdgeRun] = []
    outside = native_outside = 0
    native_dev = 0.0
    for n, screen in enumerate(order[: 1 if quick else 2]):
        idx = screens.index(screen)
        area = _rect(screen)
        per_edge = trips if n == 0 else max(1, trips // 2)
        info(
            f"screen {idx}: available {area.x},{area.y} {area.width}x{area.height}, "
            f"pixel ratio {screen.devicePixelRatio():g}, {per_edge} trip(s) per edge"
        )
        for name, start in edge_starts(area, d.overlay.width(), d.overlay.height()):
            run = run_edge(
                d, sampler, screen, EdgeRun(idx, name, start), trips=per_edge, quick=quick
            )
            out, nat_out, dev = judge_edge(run, screen)
            outside, native_outside = outside + out, native_outside + nat_out
            native_dev = max(native_dev, dev)
            runs.append(run)
    d.overlay.place(None)  # back to the default resting place
    run_for(0.2)
    problems = [p for r in runs for p in r.problems]
    total_trips = sum(r.trips for r in runs)
    used = sorted({r.screen for r in runs})
    native = (
        f"; native NSWindow frame checked too, max deviation from Qt {native_dev:.1f} px"
        if sampler.native is not None
        else "; Qt geometry only (no native frame on this platform)"
    )
    detail = (
        f"{len(screens)} screen(s), used {used}; {total_trips} trip(s), "
        f"{sum(len(r.samples) for r in runs)} frames, {outside} outside or on another "
        f"screen{native}"
    )
    if problems:
        detail += "; " + "; ".join(problems[:4])
    ok = not problems and total_trips > 0 and outside == 0 and native_outside == 0
    res.add("PASS" if ok else "FAIL", "boundaries", detail)


# -- the overlay's own mouse handling, with Qt events sent to the widget only ----------


def send_mouse(overlay: OverlayWindow, kind: QMouseEvent.Type, global_pos: QPoint) -> None:
    """A Qt mouse event delivered to the overlay widget (QApplication.sendEvent).
    Nothing reaches the OS: the real cursor does not move."""
    held = Qt.MouseButton.LeftButton
    button = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseMove else held
    buttons = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseButtonRelease else held
    local = global_pos - overlay.pos()
    event = QMouseEvent(
        kind,
        QPointF(local),
        QPointF(global_pos),
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(overlay, event)


def check_drag(d: Driver, res: Results) -> None:
    ov, model = d.overlay, d.app.model
    if not d.start_rolling():
        res.add("FAIL", "drag", "could not get a trip rolling to interrupt")
        return
    press = ov.pos() + QPoint(ov.width() // 2, int(ov.height() * 0.6))
    problems: list[str] = []
    pressed = released = False
    drop = QPoint()
    try:
        send_mouse(ov, QMouseEvent.Type.MouseButtonPress, press)
        pressed = True
        at_press = ov.pos()
        if d.loco.moving:
            problems.append("trip still running right after the press")
        run_for(0.2)  # held still: frames run, nothing may move it
        if ov.pos() != at_press or d.loco.moving:
            problems.append(f"moved while held: {at_press.toTuple()} -> {ov.pos().toTuple()}")
        # Drag towards the screen's centre, in two steps.
        area = _rect(ov.screen())
        dx = 60 if at_press.x() < area.x + area.width // 2 else -60
        dy = -40 if at_press.y() > area.y + area.height // 2 else 40
        send_mouse(ov, QMouseEvent.Type.MouseMove, press + QPoint(dx // 2, dy // 2))
        send_mouse(ov, QMouseEvent.Type.MouseMove, press + QPoint(dx, dy))
        state = model.state
        moved_to = ov.pos()
        if state is not CharacterState.DRAGGING:
            problems.append(f"state {state.value} while dragging, not dragging")
        want = at_press + QPoint(dx, dy)
        if moved_to != want:
            problems.append(f"dragged to {moved_to.toTuple()}, expected {want.toTuple()}")
        run_for(0.3)
        if d.loco.moving or ov.pos() != moved_to:
            problems.append("a trip moved the window during the drag")
        send_mouse(ov, QMouseEvent.Type.MouseButtonRelease, press + QPoint(dx, dy))
        released = True
        drop = ov.pos()
        home = d.loco.home
        if home != Point(drop.x(), drop.y()) or ov.resting_position != home:
            problems.append(f"resting place {home} is not the drop point {drop.toTuple()}")
        rest = run_until(lambda: model.state is CharacterState.IDLE, 5.0)
        if not rest:
            problems.append(f"not back to rest after the drop (state {model.state.value})")
    finally:
        if pressed and not released:
            send_mouse(ov, QMouseEvent.Type.MouseButtonRelease, press)
    detail = (
        f"press mid-roll cancelled the trip at once ({d.loco.last_outcome}); "
        f"state dragging during the drag; dropped at {drop.toTuple()} and back to idle"
        if not problems
        else "; ".join(problems)
    )
    res.add("PASS" if not problems else "FAIL", "drag", detail)


# -- suppression ---------------------------------------------------------------------


def _stopped_within(d: Driver, limit: float) -> float | None:
    t0 = time.monotonic()
    if run_until(lambda: not d.loco.moving, limit):
        return time.monotonic() - t0
    return None


def _new_trip_refused(d: Driver) -> bool:
    refused = not d.app.model.preview(EXPLORE)
    d.overlay.sync()
    return refused and not d.loco.moving


def _pause(d: Driver) -> tuple[bool, str]:
    """Pause: the trip coasts to a stop, then every frame stops; no new trip."""
    app, ov = d.app, d.overlay
    app.toggle_paused()
    try:
        settling = d.loco.purpose == TRIP_SETTLE or not d.loco.moving
        took = _stopped_within(d, 3.0)
        run_for(app.renderer.settle_seconds + 0.2)  # the repaints that finish the pose
        timers = ov.frame_timer_active or ov.settle_timer_active
        refused = _new_trip_refused(d)
    finally:
        app.toggle_paused()
        run_for(0.3)
    if not settling or took is None or timers or not refused:
        return False, (
            f"pause: settling={settling} stopped={took is not None} "
            f"frame/settle timer running={timers} new trip refused={refused}"
        )
    return True, f"pause settled in {took:.2f} s, frame timer stopped, new trip refused"


def _hide(d: Driver) -> tuple[bool, str]:
    """Hide: cancelled on the spot, the frame timer stops at once; no new trip."""
    app, ov = d.app, d.overlay
    app.lifecycle.set_visible(False)
    try:
        cancelled = not d.loco.moving
        timer = ov.frame_timer_active
        run_for(0.3)
        timer = timer or ov.frame_timer_active
        refused = _new_trip_refused(d)
    finally:
        app.lifecycle.set_visible(True)
        run_for(0.3)
    if not cancelled or timer or not refused:
        return False, (
            f"hide: cancelled={cancelled} frame timer running={timer} new trip refused={refused}"
        )
    return True, "hide cancelled at once, frame timer stopped, new trip refused"


def _mode(d: Driver, name: str, toggle: Callable[[], None]) -> tuple[bool, str]:
    """Quiet or calm mode: the trip settles, and the selector rules explore out."""
    toggle()
    try:
        settling = d.loco.purpose == TRIP_SETTLE or not d.loco.moving
        took = _stopped_within(d, 3.0)
        director: Any = d.app.model._director
        why = suppression(BY_ID[EXPLORE], director.context)
    finally:
        toggle()
        run_for(0.2)
    if not settling or took is None or why is None:
        return False, f"{name}: settling={settling} stopped={took is not None} ruled out={why!r}"
    return True, f"{name} settled in {took:.2f} s and rules explore out ({why})"


def check_suppression(d: Driver, res: Results) -> None:
    controls: list[tuple[str, Callable[[], tuple[bool, str]]]] = [
        ("pause", lambda: _pause(d)),
        ("hide", lambda: _hide(d)),
        ("quiet", lambda: _mode(d, "quiet", d.app.toggle_quiet)),
        ("calm", lambda: _mode(d, "calm", d.app.toggle_calm)),
    ]
    parts: list[str] = []
    failed = False
    for name, control in controls:
        if not d.start_rolling():
            parts.append(f"{name}: could not get a trip rolling")
            failed = True
            continue
        ok, outcome = control()
        failed = failed or not ok
        parts.append(outcome)
    res.add("FAIL" if failed else "PASS", "suppression", "; ".join(parts))


# -- focus ---------------------------------------------------------------------------


def check_focus(app: MoyenaApp, before: int | None, watch: FocusWatch, res: Results) -> None:
    if not cocoa():
        why = "needs macOS with the cocoa platform" if IS_MACOS else "needs macOS"
        res.add("SKIP", "focus", f"{why} (platform {QGuiApplication.platformName()})")
        return
    from check_overlay_macos import focus_state  # noqa: PLC0415 (macOS only)

    after = frontmost_pid()
    state = focus_state(int(app.overlay.winId()))
    kept = before is not None and after == before and after != os.getpid()
    ok = kept and not any(state.values()) and not (watch.changed or watch.active or watch.key)
    detail = (
        f"frontmost pid unchanged={kept}; now: app active={state['app active']}, "
        f"key window={state['key window']}; {watch.samples} samples during the run: "
        f"frontmost changed {watch.changed}x, Moyena active {watch.active}x, key {watch.key}x; "
        f"{FOREGROUND_TRANSFORM_VAR}={os.environ.get(FOREGROUND_TRANSFORM_VAR)!r}; "
        f"launch guard: {app.focus_guard.outcome or 'no outcome yet'}"
    )
    if not ok:
        detail += " (did something else take focus while it ran?)"
    res.add("PASS" if ok else "FAIL", "focus", detail)


# -- expressions ---------------------------------------------------------------------


def check_expressions(app: MoyenaApp, res: Results) -> None:
    renderer = app.renderer
    skin = renderer.skin.id
    if skin != PREFERRED_SKIN:
        res.add("FAIL", "expressions", f"a new config's skin is {skin}, not {PREFERRED_SKIN}")
        return
    skin = "jelly_mochi"
    app.set_skin(skin)  # the menu's path; keeps the live layers
    w, h = app.overlay.width(), app.overlay.height()
    screen = app.overlay.screen()
    dpr = max(1.0, app.overlay.devicePixelRatioF(), screen.devicePixelRatio() if screen else 1.0)
    pw, ph = round(w * dpr), round(h * dpr)

    def paint(expr: Expression) -> np.ndarray:
        image = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(QColor(236, 239, 244))
        painter = QPainter(image)
        try:
            renderer.draw(painter, w, h, REST, FACES[expr])
        finally:
            painter.end()
        bits = image.constBits()
        arr = np.frombuffer(bits, dtype=np.uint8, count=image.sizeInBytes())
        return arr.reshape(ph, image.bytesPerLine())[:, : pw * 4].reshape(ph, pw, 4).copy()

    errors: list[str] = []
    images: dict[Expression, np.ndarray] = {}
    for expr in Expression:
        try:
            images[expr] = paint(expr)
        except Exception as exc:  # report every failing expression
            errors.append(f"{expr.value}: {exc!r}")
    diffs: dict[str, int] = {}
    neutral = images.get(Expression.NEUTRAL)
    if neutral is not None:
        for expr, img in images.items():
            if expr is Expression.NEUTRAL:
                continue
            delta = np.abs(img[..., :3].astype(np.int16) - neutral[..., :3].astype(np.int16))
            diffs[expr.value] = int((delta.sum(axis=2) > 40).sum())
    need = round(MIN_EXPRESSION_DIFF * dpr * dpr)
    same = [k for k, v in diffs.items() if v < need]
    n = len(Expression)
    least = min(diffs, key=lambda k: diffs[k]) if diffs else "-"
    detail = (
        f"skin {skin}; {len(images)}/{n} painted at {w}x{h} @{dpr:g}x; "
        f"fewest pixels differing from neutral: {diffs.get(least, 0)} ({least}), need {need}"
    )
    ok = not errors and len(images) == n and len(diffs) == n - 1 and not same
    if errors:
        detail += "; errors: " + "; ".join(errors)
    if same:
        detail += "; too close to neutral: " + ", ".join(same)
    res.add("PASS" if ok else "FAIL", "expressions", detail)


# -- cleanup -------------------------------------------------------------------------


def cycle_rss(app: MoyenaApp, pause: float) -> tuple[float, float]:
    def cycle() -> None:
        app.lifecycle.set_visible(False)
        run_for(pause)
        app.lifecycle.set_visible(True)
        run_for(pause)
        app.toggle_paused()
        run_for(pause)
        app.toggle_paused()
        run_for(pause)

    cycle()  # warm-up: first-time allocations are not growth
    before = rss_mb()
    for _ in range(3):
        cycle()
    return before, rss_mb()


def check_cleanup(
    app: MoyenaApp, threads_before: set[int], rss: tuple[float, float], res: Results
) -> None:
    overlay = app.overlay
    app.lifecycle.stop()
    for _ in range(5):
        QCoreApplication.processEvents()
    timers = overlay.findChildren(QTimer)
    running = [t for t in timers if t.isActive()]

    def extra() -> list[threading.Thread]:
        return [t for t in threading.enumerate() if t.ident not in threads_before and t.is_alive()]

    run_until(lambda: not extra(), 3.0)
    left = extra()
    growth = rss[1] - rss[0]
    ok = not running and not left and growth < RSS_LIMIT_MB and not overlay.isVisible()
    detail = (
        f"RSS {rss[0]:.1f} -> {rss[1]:.1f} MB ({growth:+.2f} MB over 3 hide/show/pause "
        f"cycles, limit {RSS_LIMIT_MB:g}); overlay timers active after shutdown "
        f"{len(running)}/{len(timers)}; extra Python threads {len(left)}"
    )
    if left:
        detail += " (" + ", ".join(t.name for t in left) + ")"
    if overlay.isVisible():
        detail += "; overlay still visible"
    res.add("PASS" if ok else "FAIL", "cleanup", detail)


# -- camera --------------------------------------------------------------------------


class Refusing:
    """A factory that must never be called: it records the call and raises."""

    def __init__(self, what: str) -> None:
        self.what = what
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        raise RuntimeError(f"check_movement_macos never uses the {self.what}")


def check_camera(app: MoyenaApp, camera: Refusing, extractor: Refusing, res: Results) -> None:
    state = app.perception.camera_state
    ok = (
        camera.calls == 0
        and extractor.calls == 0
        and not app.perception.enabled
        and state is CameraState.DISABLED
    )
    res.add(
        "PASS" if ok else "FAIL",
        "camera",
        f"camera factory called {camera.calls}x, landmark model factory {extractor.calls}x "
        f"during the whole run; perception enabled={app.perception.enabled}, "
        f"camera {state.value}",
    )


# -- main ----------------------------------------------------------------------------


def throwaway_config(folder: Path) -> Path:
    path = folder / "config.toml"
    config = (
        config_mod.Config()
        .with_movement(mode="explore", range_fraction=RANGE_LIMITS[1])
        .with_character(arrival_jump=False)  # app switches during the run do not cut trips
    )
    config_mod.save(config, path)
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    ap.add_argument("--quick", action="store_true", help="reduced run (tests, development)")
    ap.add_argument("--trips", type=int, help="explorations per edge (default 2, --quick 1)")
    ap.add_argument(
        "--no-native-frame", action="store_true", help="macOS: sample Qt's geometry only"
    )
    args = ap.parse_args(argv)
    trips = args.trips or (1 if args.quick else 2)
    t_start = time.monotonic()
    threads_before = {t.ident for t in threading.enumerate() if t.ident is not None}
    before_pid = frontmost_pid()  # before Qt exists, as check_overlay_macos
    res = Results()
    camera, extractor = Refusing("camera"), Refusing("landmark model")

    with tempfile.TemporaryDirectory(prefix="moyena-movecheck-") as folder:
        qt = create_qt_app([])
        app = MoyenaApp(
            qt,
            throwaway_config(Path(folder)),
            diagnostics=False,
            camera_factory=camera,
            extractor_factory=extractor,
            activity_source=NullActivitySource(),
        )
        print(
            f"Moyena movement check: {platform.platform()}, {platform.machine()}, "
            f"Qt platform {qt.platformName()}, {'quick' if args.quick else 'full'} run",
            flush=True,
        )
        mv, loco = app.config.movement, app.overlay.locomotion
        info(
            f"throwaway config: movement {mv.mode}, range {loco.range_fraction:g} (max), "
            f"skin {app.renderer.skin.id}, arrival jump off, camera off, no activity sensor"
        )
        app.start()
        run_until(app.overlay.is_exposed, 3.0)
        run_for(0.3 if args.quick else 1.0)  # launch focus hand-back (macOS), first frames
        d = Driver(app)
        native = None if args.no_native_frame else native_frame_reader(int(app.overlay.winId()))
        sampler = FrameSampler(app.overlay, native)
        watch = FocusWatch(app.overlay, before_pid)
        watch.start()
        checks: list[tuple[str, Callable[[], None]]] = [
            (
                "boundaries",
                lambda: check_boundaries(d, sampler, res, quick=args.quick, trips=trips),
            ),
            ("drag", lambda: check_drag(d, res)),
            ("suppression", lambda: check_suppression(d, res)),
            ("expressions", lambda: check_expressions(app, res)),
        ]
        for name, check in checks:
            try:
                check()
            except Exception as exc:
                res.add("FAIL", name, f"raised {exc!r}")
                if d.loco.moving:
                    d.overlay._cancel_motion("check: error")
        watch.stop()
        try:
            check_focus(app, before_pid, watch, res)
        except Exception as exc:
            res.add("FAIL", "focus", f"raised {exc!r}")
        try:
            rss = cycle_rss(app, 0.1 if args.quick else 0.3)
            check_cleanup(app, threads_before, rss, res)
        except Exception as exc:
            res.add("FAIL", "cleanup", f"raised {exc!r}")
        check_camera(app, camera, extractor, res)
        app.lifecycle.stop()  # no-op if cleanup already stopped it

    print(f"({time.monotonic() - t_start:.0f} s)")
    print(f"RESULT: {'PASS' if res.ok else 'FAIL'}", flush=True)
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
