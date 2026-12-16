"""Acceptance tests for the reliability pass, written from the owner's
requirements alone (not from any implementation):

R1. Profile and eliminate the speech bubble entrance hitch (font loading,
    image preparation, first paint; bounded pre-warming where appropriate).
    "Do not change the approved visual design."
R2. Replace hardcoded elapsed-time wording with the actual measured activity
    duration; generic wording when the duration is uncertain.
R3. At least five minutes between different types of proactive bubbles;
    break offers take priority over routine check-ins.
R4. No proactive offers while reliable camera observations confirm absence;
    normal activity-based behaviour with the camera off or perception
    unavailable.
R5. Skip and manual dismissal apply the same 60-minute break-offer
    cooldown; neither is a permanent preference change.
R6. Camera-derived state is cleared at once when the camera is turned off
    or isolation fails; computer-activity information is kept.
R7. Perception returns to its normal processing rate when the user returns.

They drive the system only through its existing public interfaces: human
states with an injected clock into ``BehaviourPolicy``; activity samples,
camera states and observations into the real ``StateController`` and
``PresenceTracker`` on an event bus; ``PerceptionEngine`` and the whole app
with a fake camera and fake landmarks; the speech presenter and bubble in
offscreen Qt. They assert what a user could observe (which bubble, when,
with which words; presence, activity and session length; the model's frame
rate), not private attribute names. Where a test has to assume something
about how a fix is exposed, its docstring says so ("Assumes: ...").

Run the reference images again after an intended, approved design change:
``MOYENA_WRITE_BUBBLE_REFERENCE=1 QT_QPA_PLATFORM=offscreen uv run pytest
tests/acceptance -k reference`` rewrites ``bubble_reference.json``.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

import PySide6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QGuiApplication, QImage, QMouseEvent, QPainter, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from moyena import config as config_mod
from moyena.app import MoyenaApp
from moyena.character.interactions import InteractionOutcome
from moyena.character.movement import Rect
from moyena.core.event_bus import EventBus
from moyena.dialogue.catalogue import REPLY_LABELS, LineChooser
from moyena.dialogue.feedback import Reply
from moyena.interpretation.presence import Presence, PresenceTracker
from moyena.perception.engine import EngineConfig, PerceptionEngine
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.isolation import IsolatedWorkerLost
from moyena.perception.schema import CameraState, LandmarkResult, ObservationStatus
from moyena.state.activity import SleepDetector
from moyena.state.engine import EngineOutput
from moyena.state.events import BehaviourDecided, HumanStateUpdated
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import (
    BehaviourDecision,
    DecisionKind,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
    Topic,
)
from moyena.ui.speech import SpeechController
from moyena.ui.speech_bubble import ENTER_MS, BubbleTone, SpeechBubble
from moyena.ui.state_controller import StateController
from tests.acceptance.conftest import ScriptedActivity, pump, refusing_camera
from tests.conftest import FakeClock, per_kind_rules
from tests.synthetic import FakeCamera, FakeExtractor, make_face, result

OC = InteractionOutcome
MIN = 60.0
HERE = Path(__file__).parent
REFERENCE = HERE / "bubble_reference.json"
SPACING = 5 * MIN  # R3


# =============================================================================
# Helpers: human states, a stand-in for the character, the state rig
# =============================================================================


def _est(dim: str, state: str, now: float, since: float) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def human(
    now: float,
    *,
    presence: str = "present",
    psince: float = 0.0,
    activity: str = "active",
    asince: float = 0.0,
    fatigue: str = "insufficient",
    fsince: float = 0.0,
    computer: str = "available",
    csince: float = 0.0,
    camera: SensorStatus = SensorStatus.DISABLED,
) -> HumanState:
    """A human state as the state engine would report it."""
    sensors = SensorReport(camera, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        _est("presence", presence, now, psince),
        _est("activity", activity, now, asince),
        _est("fatigue", fatigue, now, fsince),
        sensors,
        now,
        _est("computer", computer, now, csince),
    )


@dataclass
class Shown:
    at: float
    kind: DecisionKind
    topic: Topic | None
    request_id: int


@dataclass
class FakeCharacter:
    """Stands in for the character and its bubble, as ``StateReactions``
    does it: every proactive decision is revalidated just before it is
    shown, then ACCEPTED and DISPLAYED; while a bubble is up the character
    is busy (REJECTED). An unanswered bubble ends COMPLETED after
    ``linger`` seconds. ``hold`` keeps decisions back instead (to show one
    later by hand)."""

    policy: BehaviourPolicy
    linger: float = 20.0
    hold: bool = False
    shown: list[Shown] = field(default_factory=list)
    held: list[BehaviourDecision] = field(default_factory=list)
    decisions: list[BehaviourDecision] = field(default_factory=list)
    _open: tuple[int, float] | None = None

    def expire(self, now: float) -> None:
        if self._open is not None and now >= self._open[1]:
            self.policy.acknowledge(self._open[0], OC.COMPLETED, now)
            self._open = None

    def on_decision(self, d: BehaviourDecision, now: float) -> None:
        if not d.proactive or d.request_id is None:
            return
        self.decisions.append(d)
        if self.hold:
            self.held.append(d)
            return
        if self._open is not None:
            self.policy.acknowledge(d.request_id, OC.REJECTED, now, "busy")
            return
        if self.policy.revalidate(d.request_id, now) is not None:
            return
        self.policy.acknowledge(d.request_id, OC.ACCEPTED, now)
        self.policy.acknowledge(d.request_id, OC.DISPLAYED, now)
        self.shown.append(Shown(now, d.kind, d.topic, d.request_id))
        self._open = (d.request_id, now + self.linger)

    def tick(self, s: HumanState) -> BehaviourDecision:
        self.expire(s.timestamp)
        d = self.policy.decide(s)
        self.on_decision(d, s.timestamp)
        return d

    def answer(self, reply: Reply, now: float) -> None:
        """The user clicks ``reply`` on the open bubble (as the app does it:
        the character answers, then the policy gets the feedback)."""
        assert self._open is not None, "no bubble is open"
        rid = self._open[0]
        self.policy.acknowledge(rid, OC.ANSWERED, now)
        assert self.policy.feedback(rid, reply, now)
        self._open = None

    def dismiss(self, now: float) -> None:
        """The user clicks the bubble's text (or the character): dismissed."""
        assert self._open is not None, "no bubble is open"
        self.policy.acknowledge(self._open[0], OC.DISMISSED, now)
        self._open = None

    def kinds(self) -> list[DecisionKind]:
        return [s.kind for s in self.shown]


def drive(
    who: FakeCharacter,
    start: float,
    end: float,
    state: Callable[[float], HumanState],
    step: float = 10.0,
) -> None:
    t = start
    while t < end:
        who.tick(state(t))
        t += step


def assert_spacing(shown: list[Shown]) -> None:
    """R3: any two bubbles of different kinds at least five minutes apart."""
    for i, a in enumerate(shown):
        for b in shown[i + 1 :]:
            if a.kind is not b.kind:
                gap = abs(b.at - a.at)
                assert gap >= SPACING - 1e-6, (
                    f"{a.kind.value} at {a.at / MIN:.2f} min and {b.kind.value} at "
                    f"{b.at / MIN:.2f} min are only {gap:.0f} s apart"
                )


def _absence_wiring(presence: PresenceTracker) -> dict[str, Any]:
    """Pass the presence logic's verdict as the app does, where the controller
    takes it (the fix adds ``absence_confirmed``; main has no such argument)."""
    if "absence_confirmed" in inspect.signature(StateController).parameters:
        return {"absence_confirmed": lambda: presence.absence_confirmed}
    return {}


class StateRig:
    """The real ``StateController`` and ``PresenceTracker`` on one bus, as the
    app wires them, with a fake clock, a scripted activity source and
    camera states and observations published by the test. Proactive
    decisions go to a ``FakeCharacter``."""

    OBS_STEP = 0.2  # five observations a second while the camera is on

    def __init__(self, start: float = 1000.0, *, hold: bool = False) -> None:
        self.clock = FakeClock(start)
        self.bus = EventBus()
        self.activity = ScriptedActivity(self.clock)
        self.presence = PresenceTracker(self.bus)
        self.presence.attach()
        self.state = StateController(
            self.bus,
            activity_source=self.activity,
            sleep_detector=SleepDetector(monotonic=self.clock, inclusive=self.clock),
            clock=self.clock,
            **_absence_wiring(self.presence),
        )
        self.policy = self.state.engine.policy
        self.character = FakeCharacter(self.policy, hold=hold)
        self.camera = CameraState.DISABLED
        self.outputs: list[EngineOutput] = []
        self.bus.subscribe(HumanStateUpdated, lambda e: self.outputs.append(e.output))
        self.bus.subscribe(BehaviourDecided, self._on_decided)

    def _on_decided(self, event: BehaviourDecided) -> None:
        self.character.on_decision(event.decision, self.clock())

    @property
    def now(self) -> float:
        return self.clock()

    @property
    def last(self) -> EngineOutput:
        return self.outputs[-1]

    def camera_to(self, state: CameraState) -> None:
        self.bus.publish(CameraStateChanged(self.camera, state))
        self.camera = state

    def camera_on(self) -> None:
        self.camera_to(CameraState.STARTING)
        self.camera_to(CameraState.ACTIVE)

    def camera_off(self) -> None:
        """What the perception controller publishes when the user turns it off."""
        self.camera_to(CameraState.STOPPING)
        self.bus.publish(PerceptionObservation(ObservationStatus.CAMERA_DISABLED, self.now))
        self.camera_to(CameraState.DISABLED)

    def isolation_fails(self) -> None:
        """What the perception controller publishes when isolation fails."""
        self.camera_to(CameraState.ISOLATION_UNAVAILABLE)
        self.bus.publish(PerceptionObservation(ObservationStatus.CAMERA_UNAVAILABLE, self.now))

    def run(self, seconds: float, *, typing: bool, face: bool | None = None) -> None:
        """``seconds`` of time, one state tick a second. ``typing``: input
        every second. ``face``: with the camera on, what it sees (True: a
        face, False: an empty chair, None: no usable frames)."""
        for _ in range(round(seconds)):
            t0 = self.now
            self.clock.advance(1.0)
            self.character.expire(self.now)
            if self.camera is CameraState.ACTIVE:
                if face is None:
                    status = ObservationStatus.LOW_LIGHT
                else:
                    status = ObservationStatus.POOR_TRACKING if face else ObservationStatus.NO_FACE
                k = 1
                while k * self.OBS_STEP <= 1.0 + 1e-9:
                    self.bus.publish(
                        PerceptionObservation(
                            status, t0 + k * self.OBS_STEP, face_count=1 if face else 0
                        )
                    )
                    k += 1
            if typing:
                self.activity.type_now()
            self.state.tick()

    def proactive_between(self, t0: float, t1: float) -> list[BehaviourDecision]:
        return [d for d in self.character.decisions if t0 <= d.timestamp < t1]


# =============================================================================
# R1: the speech bubble's entrance, and the approved design
# =============================================================================

AREA = Rect(0, 24, 1280, 720)
NARROW = Rect(0, 24, 330, 720)
PLACEMENTS: dict[str, tuple[Rect, Rect]] = {  # side -> (anchor, screen)
    "left": (Rect(900, 500, 80, 70), AREA),
    "right": (Rect(200, 500, 80, 70), AREA),
    "above": (Rect(120, 500, 80, 70), NARROW),
    "below": (Rect(120, 40, 80, 70), NARROW),
}
CHECK = [
    (r, REPLY_LABELS[r]) for r in (Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.DONT_DISTURB)
]
BREAK = [(r, REPLY_LABELS[r]) for r in (Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP)]
# One line per kind, lead-ins included, exactly as the catalogue writes them.
KINDS: dict[str, tuple[BubbleTone, str, str, list[tuple[Reply, str]]]] = {
    "greeting": (BubbleTone.GREETING, "Hello, hello. Good to see you.", "Hello, hello.", []),
    "check_in": (BubbleTone.CHECK_IN, "Psst… still at it?", "Psst…", CHECK),
    "break": (
        BubbleTone.BREAK,
        "A little breather? It's been an hour.",
        "A little breather?",
        BREAK,
    ),
    "ack": (BubbleTone.ACK, "Hehe, okay. I'll be right here.", "Hehe,", []),
}
THEMES = {"light": False, "dark": True}
SCALES = (1.0, 2.0)


def _case_ids() -> list[str]:
    return [
        f"{kind}-{side}-{theme}-{scale:g}x"
        for kind in KINDS
        for side in PLACEMENTS
        for theme in THEMES
        for scale in SCALES
    ]


def _environment() -> dict[str, str]:
    return {
        "qt": PySide6.__version__,
        "platform": sys.platform,
        "qpa": QGuiApplication.platformName(),
    }


def _render(bubble: SpeechBubble, scale: float) -> QImage:
    """The settled bubble as its window would show it (``QWidget.render``
    runs its own paint event and clips to its window mask), at ``scale``."""
    img = QImage(
        round(bubble.width() * scale),
        round(bubble.height() * scale),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    img.setDevicePixelRatio(scale)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    try:
        bubble.render(painter, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    finally:
        painter.end()
    return img


def _fingerprint(case: str) -> dict[str, str]:
    kind, side, theme, scale_text = case.split("-")
    scale = float(scale_text.rstrip("x"))
    tone, text, lead, replies = KINDS[kind]
    anchor, screen = PLACEMENTS[side]
    bubble = SpeechBubble(animate=False)
    try:
        bubble.set_dark(THEMES[theme])
        bubble.present(text, replies, anchor=anchor, areas=[screen], tone=tone, lead=lead)
        QApplication.processEvents()
        placement = bubble.placement
        assert placement is not None and placement.side.value == side
        g = bubble.geometry()
        mask = bubble.mask()
        layout = [
            g.x() - anchor.x,
            g.y() - anchor.y,
            g.width(),
            g.height(),
            [(r.x(), r.y(), r.width(), r.height()) for r in cast(Iterable[QRect], mask)],
        ]
        img = _render(bubble, scale)
        pixels = hashlib.sha256(bytes(img.constBits())).hexdigest()
        return {
            "layout": hashlib.sha256(json.dumps(layout).encode()).hexdigest(),
            "pixels": f"{img.width()}x{img.height()}:{pixels}",
        }
    finally:
        bubble.dismiss()
        bubble.close()


def _reference() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(REFERENCE.read_text(encoding="utf-8"))
    return data


def test_r1_write_bubble_reference(qt: QApplication) -> None:
    """R1 (design unchanged): tooling, not a check. Regenerates the reference
    file only when MOYENA_WRITE_BUBBLE_REFERENCE=1 (done once, on main 094c1d5)."""
    if os.environ.get("MOYENA_WRITE_BUBBLE_REFERENCE") != "1":
        pytest.skip("set MOYENA_WRITE_BUBBLE_REFERENCE=1 to rewrite the reference")
    data = {
        "source": "main 094c1d5 (before the reliability pass)",
        "environment": _environment(),
        "cases": {case: _fingerprint(case) for case in _case_ids()},
    }
    REFERENCE.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize("case", _case_ids())
def test_r1_bubble_looks_exactly_as_approved_reference(qt: QApplication, case: str) -> None:
    """R1, "Do not change the approved visual design": every bubble kind
    (greeting, check-in, break offer, acknowledgement) on every side of
    Moyena (left, right, above, below), light and dark, at 1x and 2x,
    rendered to a QImage, must match the hashes recorded from main
    094c1d5: the same window geometry and mask ("layout") and the same
    pixels. Pre-warming may make it faster, never different.
    The hashes are only comparable on the platform and Qt version they were
    made with; elsewhere the test skips and says why."""
    ref = _reference()
    if ref["environment"] != _environment():
        pytest.skip(f"reference made on {ref['environment']}, this is {_environment()}")
    expected = ref["cases"][case]
    got = _fingerprint(case)
    assert got["layout"] == expected["layout"], f"{case}: size, position or mask changed"
    assert got["pixels"] == expected["pixels"], f"{case}: the pixels changed"


class _PaintTimes(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.times: list[float] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt API)
        if event.type() is QEvent.Type.Paint:
            self.times.append(time.perf_counter())
        return False


def test_r1_warm_entrance_has_no_hitch(qt: QApplication) -> None:
    """R1 (smoke test, generous bounds): once a bubble has been shown, a new
    one of each kind starts its entrance at once and plays it without a
    long frame. Offscreen Qt cannot see a Mac's compositor; this catches a
    hitch made in Python (font loading, image preparation, first paint).
    Bounds: present() and the first painted frame within 50 ms, no gap
    between entrance frames over 100 ms, settled within the entrance's own
    length plus 500 ms."""
    bubble = SpeechBubble()  # animated, as in the app
    anchor, screen = PLACEMENTS["right"]
    try:
        bubble.present("Hi there.", anchor=anchor, areas=[screen], tone=BubbleTone.GREETING)
        bubble.finish_motion()
        bubble.dismiss()
        bubble.finish_motion()
        QApplication.processEvents()
        for kind, (tone, text, lead, replies) in KINDS.items():
            paints = _PaintTimes()
            bubble.installEventFilter(paints)
            t0 = time.perf_counter()
            bubble.present(text, replies, anchor=anchor, areas=[screen], tone=tone, lead=lead)
            presented = time.perf_counter() - t0
            bubble.grab()  # the first frame, painted now
            first = time.perf_counter() - t0
            end = time.monotonic() + 3.0
            while bubble.animating and time.monotonic() < end:
                QApplication.processEvents()
                time.sleep(0.002)
            settled = time.perf_counter() - t0
            bubble.removeEventFilter(paints)
            assert not bubble.animating, f"{kind}: the entrance never ended"
            assert presented < 0.05 and first < 0.05, (kind, presented, first)
            gaps = [b - a for a, b in zip(paints.times, paints.times[1:], strict=False)]
            assert max(gaps, default=0.0) < 0.1, (kind, gaps)
            assert settled < ENTER_MS / 1000 + 0.5, (kind, settled)
            bubble.dismiss()
            bubble.finish_motion()
            QApplication.processEvents()
    finally:
        bubble.close()


def test_r1_first_bubble_of_a_fresh_app_is_quick() -> None:
    """R1 (smoke test, generous bounds, fresh process so nothing is warm yet):
    a new app (temporary config, no camera), left idle for a second, then
    shows its first bubble through the speech presenter. That first bubble
    (words chosen, laid out and first frame painted) takes under 150 ms.
    Building the app stays under 10 s (any pre-warming must be bounded)."""
    probe = HERE / "bubble_cold_start.py"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    run = subprocess.run(
        [sys.executable, str(probe)],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    assert run.returncode == 0, run.stderr[-2000:]
    line = run.stdout.strip().splitlines()[-1]
    timings = json.loads(line)
    assert timings["build_s"] < 10.0, timings
    assert timings["first_bubble_s"] < 0.15, timings


# =============================================================================
# R2: the words name the measured activity time, or no time at all
# =============================================================================

_UNITS = r"(?:hours?|hrs?|minutes?|mins?)"
_AMOUNT = r"(?:\d+(?:\.\d+)?|an?|one|two|three|four|five|half an?)"
_DURATION = re.compile(
    rf"\b(?P<h>{_AMOUNT})\s+(?P<hu>hours?|hrs?)\b(?:,?\s*(?:and\s+)?(?P<m>\d+)\s+(?:minutes?|mins?)\b)?"
    rf"|\b(?P<m2>{_AMOUNT})\s+(?:minutes?|mins?)\b",
    re.IGNORECASE,
)
_WORDS = {"a": 1.0, "an": 1.0, "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0}


def _amount(text: str) -> float:
    text = text.lower()
    if text.startswith("half"):
        return 0.5
    return _WORDS[text] if text in _WORDS else float(text)


def minutes_said(text: str) -> list[float]:
    """Every duration the text states, in minutes ("1 hour 15 minutes": 75)."""
    out = []
    for m in _DURATION.finditer(text):
        if m.group("h") is not None:
            total = _amount(m.group("h")) * 60.0
            if m.group("m") is not None:
                total += float(m.group("m"))
        else:
            total = _amount(m.group("m2"))
        out.append(total)
    return out


def names_a_time(text: str) -> bool:
    return bool(re.search(r"\d", text) or re.search(rf"\b{_UNITS}\b", text, re.IGNORECASE))


@pytest.fixture
def app(config_path: Path, qt: QApplication) -> Iterator[MoyenaApp]:
    """The whole app on a temporary config, no camera, scripted activity."""
    a = MoyenaApp(
        qt,
        config_path,
        camera_factory=refusing_camera,
        extractor_factory=FakeExtractor,
        activity_source=ScriptedActivity(),
    )
    a.lifecycle.start()
    a.overlay.place(None)
    a.overlay.show()
    yield a
    a.lifecycle.stop()


def presenter(app: MoyenaApp, policy: BehaviourPolicy, clock: FakeClock) -> SpeechController:
    """A speech presenter for ``policy`` on the app's character and window,
    on the test's clock."""
    return SpeechController(EventBus(), app.model, policy, app.overlay, app.renderer, clock=clock)


def texts_for(speech: SpeechController, decision: BehaviourDecision, n: int = 40) -> list[str]:
    """What the bubble says for ``decision``, over ``n`` seeded line choices."""
    out = []
    for seed in range(n):
        speech.chooser = LineChooser(seed=seed)
        speech.present(decision)
        spoken = speech.spoken
        assert spoken is not None
        out.append(spoken.text)
        speech.hide()
    return out


def _quiet_until(minutes: float) -> tuple[BehaviourPolicy, FakeClock, BehaviourDecision]:
    """Continuous activity from t=0 with quiet mode on until ``minutes``,
    then off: the first proactive decision after that, at ``minutes``."""
    policy = BehaviourPolicy()
    clock = FakeClock(0.0)
    policy.set_quiet(True)
    t = 0.0
    while t < minutes * MIN:
        policy.decide(human(t))
        t += 10.0
    policy.set_quiet(False)
    clock.now = t
    d = policy.decide(human(t))
    assert d.proactive, d
    return policy, clock, d


@pytest.mark.parametrize(
    ("minutes", "kind", "topic"),
    [
        (40.0, DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE),
        (75.0, DecisionKind.SUGGEST_BREAK, Topic.BREAK_SESSION),
    ],
    ids=["check-in-at-40-min", "break-offer-at-75-min"],
)
def test_r2_bubble_names_the_measured_activity_time(
    app: MoyenaApp, minutes: float, kind: DecisionKind, topic: Topic
) -> None:
    """R2: a check-in or a time-on-task break offer that comes later than its
    threshold (here quiet mode held it: shown at 40 min of activity, not
    25; at 75, not 60) must not say the threshold. Every duration in its
    words is the measured activity time (+-2 min), and at least one of
    the lines the bubble may choose does say it. On main the words say
    "25 minutes" / "an hour" (the settings)."""
    policy, clock, d = _quiet_until(minutes)
    assert d.kind is kind and d.topic is topic
    speech = presenter(app, policy, clock)
    try:
        texts = texts_for(speech, d)
    finally:
        speech.shutdown()
    said = [(t, minutes_said(t)) for t in texts]
    wrong = [(t, m) for t, m in said if any(abs(x - minutes) > 2.0 for x in m)]
    assert not wrong, f"measured {minutes:.0f} min, but the bubble said: {wrong[:4]}"
    assert any(m for _t, m in said), f"no line named the measured {minutes:.0f} min: {texts[:5]}"


@pytest.mark.parametrize(
    ("kind", "topic"),
    [
        (DecisionKind.CHECK_IN, Topic.CHECK_IN_ACTIVE),
        (DecisionKind.SUGGEST_BREAK, Topic.BREAK_SESSION),
    ],
    ids=["check-in", "break-offer"],
)
def test_r2_no_time_is_named_when_the_duration_is_unknown(
    app: MoyenaApp, kind: DecisionKind, topic: Topic
) -> None:
    """R2: when nothing was measured (a policy that has seen no activity,
    asked to show a check-in or session break offer), the words are
    generic: no digit and no "minutes"/"hours" in any line chosen. On main
    they say the configured "25 minutes" / "an hour".
    Assumes: a decision the policy measured no activity for is "uncertain"."""
    policy = BehaviourPolicy()
    clock = FakeClock(500.0)
    d = BehaviourDecision(kind, "test", clock(), topic=topic)
    speech = presenter(app, policy, clock)
    try:
        texts = texts_for(speech, d)
    finally:
        speech.shutdown()
    timed = [t for t in texts if names_a_time(t)]
    assert not timed, f"duration unknown, but the bubble said: {timed[:4]}"


def test_r2_minutes_said_parses_the_catalogue_phrases() -> None:
    """R2 (test helper check): the duration parser reads every phrase form."""
    assert minutes_said("It's been 25 minutes. Still working?") == [25.0]
    assert minutes_said("An hour already! Want a little break?") == [60.0]
    assert minutes_said("That's 1 hour 15 minutes of screen time.") == [75.0]
    assert minutes_said("2 hours went by.") == [120.0]
    assert minutes_said("Psst… still at it?") == []
    assert names_a_time("Quick hello after 40 min.") and not names_a_time("Fancy a pause?")


# =============================================================================
# R3: five minutes between different kinds of bubble; break offers first
# =============================================================================


def _fatigue_from(t0: float) -> Callable[[float], HumanState]:
    def state(t: float) -> HumanState:
        if t >= t0:
            return human(t, fatigue="elevated", fsince=t0)
        return human(t)

    return state


def _away(t_leave: float, t_back: float) -> Callable[[float], HumanState]:
    """Camera-confirmed absence from ``t_leave`` to ``t_back``; activity at
    the computer the rest of the time."""

    def state(t: float) -> HumanState:
        cam = SensorStatus.AVAILABLE
        if t < t_leave:
            return human(t, camera=cam)
        if t < t_back:
            return human(t, presence="absent", psince=t_leave, activity="idle", camera=cam)
        return human(t, psince=t_back, asince=t_back, camera=cam)

    return state


@dataclass(frozen=True)
class Scenario:
    policy: Callable[[], BehaviourPolicy]
    state: Callable[[float], HumanState]
    end: float
    break_due: float | None  # when a break offer first falls due, if one does


def _late_check_in() -> BehaviourPolicy:
    policy = BehaviourPolicy()
    policy.set_check_in(58)  # the check-in two minutes before the hour's break offer
    return policy


SCENARIOS: dict[str, Scenario] = {
    # A fatigue break offer at 24 min; the 25-minute check-in falls due a minute later.
    "break-then-check-in": Scenario(BehaviourPolicy, _fatigue_from(23 * MIN), 45 * MIN, 24 * MIN),
    # The check-in at 25 min; fatigue evidence asks for a break two minutes later.
    "check-in-then-break": Scenario(BehaviourPolicy, _fatigue_from(26 * MIN), 45 * MIN, 27 * MIN),
    # Away (camera) from 23 to 25 min: a welcome back at 25, when the check-in is due too.
    "greeting-then-check-in": Scenario(BehaviourPolicy, _away(23 * MIN, 25 * MIN), 45 * MIN, None),
    # Check-ins set to 58 min: the check-in, then the hour's break offer two minutes later.
    "late-check-in-then-session-break": Scenario(_late_check_in, human, 75 * MIN, 60 * MIN),
}


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_r3_bubbles_of_different_kinds_are_five_minutes_apart(name: str) -> None:
    """R3: in each scenario every pair of bubbles of different kinds
    (greeting, check-in, break offer) is shown at least 5 min apart. A
    break offer that fell due is held, not lost: it is shown within 6 min
    of when it fell due. On main the second bubble follows the first
    within seconds or minutes.
    Assumes: the spacing is enforced where every other cooldown lives, in
    the behaviour policy's decisions (the stand-in character here only
    revalidates, shows and reports, as ``StateReactions`` does)."""
    sc = SCENARIOS[name]
    who = FakeCharacter(sc.policy())
    drive(who, 0.0, sc.end, sc.state)
    if name == "late-check-in-then-session-break":
        # Dropping a check-in that would come shortly before the hour's break
        # offer is a valid way to prioritise the break: one bubble is enough.
        assert who.shown, "nothing was shown"
    elif name == "greeting-then-check-in":
        # A welcome back that falls on the tick the check-in is due gives way
        # to it (greetings have the lowest priority): one bubble is enough,
        # and it must be the check-in.
        assert who.shown, "nothing was shown"
        assert who.shown[0].kind is DecisionKind.CHECK_IN, who.shown
    else:
        assert len(who.shown) >= 2, who.shown  # the scenario really had two bubbles
    assert_spacing(who.shown)
    if sc.break_due is not None:
        breaks = [s.at for s in who.shown if s.kind is DecisionKind.SUGGEST_BREAK]
        assert breaks, "the break offer was lost"
        assert sc.break_due <= breaks[0] <= sc.break_due + 6 * MIN, breaks


def test_r3_a_break_offer_wins_over_a_check_in_due_at_the_same_time() -> None:
    """R3: fatigue evidence and 25 minutes of activity make a break offer and
    a check-in due on the same tick: the break offer is shown first, and
    no check-in follows within five minutes."""
    who = FakeCharacter(BehaviourPolicy())
    drive(who, 0.0, 45 * MIN, _fatigue_from(24 * MIN))
    assert who.shown, "nothing was shown"
    first = who.shown[0]
    assert first.kind is DecisionKind.SUGGEST_BREAK, who.kinds()
    assert 25 * MIN <= first.at <= 25 * MIN + 20
    assert_spacing(who.shown)


# =============================================================================
# R4: no offers to an empty chair; camera off changes nothing
# =============================================================================


def _active_hour(rig: StateRig, minutes: float, camera_from: float | None) -> None:
    """``minutes`` of typing; the camera on (seeing a face) from ``camera_from``."""
    if camera_from is None:
        rig.run(minutes * MIN, typing=True)
        return
    rig.run(camera_from * MIN, typing=True)
    rig.camera_on()
    rig.run((minutes - camera_from) * MIN, typing=True, face=True)


def test_r4_no_offer_while_the_camera_confirms_absence() -> None:
    """R4: active for 59 min 40 s (the camera on for the last 5 min, seeing
    the user), then the user leaves: no input, and the camera sees an empty
    chair at five frames a second. The hour's break offer falls due 20 s
    later. While the camera keeps confirming the absence (from 10 s after
    leaving) no proactive bubble may be issued or shown. When the user is
    back the offer is still made (within 10 min). On main the break offer
    is issued at the hour, to the empty chair."""
    rig = StateRig()
    t_start = rig.now
    _active_hour(rig, 59 + 40 / 60, camera_from=55)
    t_leave = rig.now
    rig.run(100, typing=False, face=False)
    t_back = rig.now
    assert rig.presence.state is Presence.ABSENT  # the camera did confirm it
    issued = rig.proactive_between(t_leave + 10, t_back)
    assert not issued, [
        (f"{d.timestamp - t_leave:.0f} s after leaving", d.kind.value, d.topic) for d in issued
    ]
    assert all(s.at < t_leave or s.at >= t_back for s in rig.character.shown)
    rig.run(10 * MIN, typing=True, face=True)
    later = [s for s in rig.character.shown if s.at >= t_back]
    assert DecisionKind.SUGGEST_BREAK in [s.kind for s in later], (
        f"no break offer after the return; shown: "
        f"{[(round((s.at - t_start) / MIN, 1), s.kind.value) for s in rig.character.shown]}"
    )


def test_r4_an_offer_waiting_to_be_shown_is_dropped_once_absence_is_confirmed() -> None:
    """R4: the break offer is issued at the hour while the user is there, but
    before it reaches the screen the user leaves and the camera confirms
    the absence for 10 s: the last check before display refuses it."""
    rig = StateRig(hold=True)
    _active_hour(rig, 60.5, camera_from=55)
    offers = [d for d in rig.character.held if d.kind is DecisionKind.SUGGEST_BREAK]
    assert offers, "no break offer at the hour"
    rid = offers[-1].request_id
    assert rid is not None
    rig.run(12, typing=False, face=False)
    assert rig.presence.state is Presence.ABSENT
    assert rig.policy.revalidate(rid, rig.now) is not None


def test_r4_reading_without_input_is_not_absence() -> None:
    """R4 (normal behaviour kept): the same pending offer with the camera off
    and 12 s without input (reading) is still shown."""
    rig = StateRig(hold=True)
    _active_hour(rig, 60.5, camera_from=None)
    offers = [d for d in rig.character.held if d.kind is DecisionKind.SUGGEST_BREAK]
    assert offers
    rid = offers[-1].request_id
    assert rid is not None
    rig.run(12, typing=False)
    assert rig.policy.revalidate(rid, rig.now) is None


@pytest.mark.parametrize(
    "camera",
    [
        "off",
        CameraState.UNAVAILABLE,
        CameraState.PERMISSION_DENIED,
        CameraState.ISOLATION_UNAVAILABLE,
        "on, nothing usable",
        "on, face seen",
    ],
    ids=str,
)
def test_r4_activity_alone_still_brings_the_check_in_and_the_break_offer(
    camera: CameraState | str,
) -> None:
    """R4 (normal behaviour kept): 65 min of typing with the camera off,
    unavailable, denied, isolation failed, on with no usable frames, or on
    seeing the user: the check-in comes at 25 min and the break offer at
    the hour (each within a minute), as on main."""
    rig = StateRig()
    t0 = rig.now
    if isinstance(camera, CameraState):
        rig.camera_to(CameraState.STARTING)
        rig.camera_to(camera)
    if camera == "on, nothing usable":
        rig.camera_on()
        rig.run(65 * MIN, typing=True, face=None)
    elif camera == "on, face seen":
        rig.camera_on()
        rig.run(65 * MIN, typing=True, face=True)
    else:
        rig.run(65 * MIN, typing=True)
    shown = [((s.at - t0) / MIN, s.kind) for s in rig.character.shown]
    checks = [m for m, k in shown if k is DecisionKind.CHECK_IN]
    breaks = [m for m, k in shown if k is DecisionKind.SUGGEST_BREAK]
    assert checks and 25 <= checks[0] <= 26, shown
    assert breaks and 60 <= breaks[0] <= 61, shown


# =============================================================================
# R5: Skip and dismissal: the same hour's pause for break offers, nothing saved
# =============================================================================


def _next_break_after(answer: Callable[[FakeCharacter, float], None]) -> tuple[float, float]:
    """Fatigue evidence brings a break offer at 1 min; the user answers it 10 s
    later with ``answer``. Fatigue evidence comes back (a new episode) at 10
    min and stays. Returns (answered at, next break offer shown at)."""
    policy = BehaviourPolicy()
    policy.set_frequency("off")  # check-ins out of the way
    policy.set_session_reminder(False)  # fatigue evidence only
    who = FakeCharacter(policy, linger=600.0)

    def state(t: float) -> HumanState:
        if t < 5 * MIN:
            return human(t, fatigue="elevated", fsince=0.0)
        if t < 10 * MIN:
            return human(t, fatigue="low", fsince=5 * MIN)
        return human(t, fatigue="elevated", fsince=10 * MIN)

    t = 0.0
    while not who.shown:
        who.tick(state(t))
        t += 10.0
        assert t < 5 * MIN, "no first break offer"
    answered = who.shown[0].at + 10.0
    answer(who, answered)
    drive(who, answered, 3 * 60 * MIN, state)
    later = [s for s in who.shown[1:] if s.kind is DecisionKind.SUGGEST_BREAK]
    assert later, "no break offer ever again: was it taken as a permanent no?"
    return answered, later[0].at


ANSWERS: dict[str, Callable[[FakeCharacter, float], None]] = {
    "skip": lambda who, t: who.answer(Reply.SKIP, t),
    "dismissal": lambda who, t: who.dismiss(t),
}


@pytest.mark.parametrize("how", list(ANSWERS))
def test_r5_skip_and_dismissal_hold_break_offers_for_an_hour(how: str) -> None:
    """R5: after Skip, and after dismissing the bubble, the next break offer
    (a new fatigue episode from 10 min on) comes about 60 min after the
    answer (no sooner than 59 min, no later than 63), and it does come:
    neither is a permanent "no". On main Skip holds offers for only the
    30-minute break cooldown."""
    answered, again = _next_break_after(ANSWERS[how])
    wait = (again - answered) / MIN
    assert 59.0 <= wait <= 63.0, f"after {how} the next break offer came {wait:.1f} min later"


def test_r5_skip_and_dismissal_hold_for_the_same_time() -> None:
    """R5: Skip and dismissal hold the next break offer for the same time
    (within one 10 s tick)."""
    a_skip, n_skip = _next_break_after(ANSWERS["skip"])
    a_dis, n_dis = _next_break_after(ANSWERS["dismissal"])
    assert abs((n_skip - a_skip) - (n_dis - a_dis)) <= 10.0


def _click(widget: QWidget, at: QPointF) -> None:
    for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
        held = Qt.MouseButton.LeftButton
        buttons = held if kind is QMouseEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton
        event = QMouseEvent(
            kind,
            at,
            QPointF(widget.mapToGlobal(at.toPoint())),
            held,
            buttons,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(widget, event)


def _offer_and_answer(app: MoyenaApp, how: str, config_path: Path) -> dict[str, float]:
    """The app's own policy offers a break (fatigue evidence, user present and
    active, now); the bubble shows; the user clicks Skip or the bubble's
    text. Returns the policy's running cooldowns right after the click."""
    policy = app.state.engine.policy
    now = time.monotonic()
    d = policy.decide(human(now, fatigue="elevated", fsince=now - 120.0))
    assert d.kind is DecisionKind.SUGGEST_BREAK, d
    app.bus.publish(BehaviourDecided(d))
    bubble = app.speech.bubble
    assert bubble.isVisible() and app.speech.spoken is not None
    saved = config_path.read_bytes() if config_path.exists() else None
    if how == "skip":
        at = bubble.chip_center(Reply.SKIP)
        assert at is not None
        _click(bubble, at)
    else:
        _click(bubble, bubble.text_center())
    cooldowns = policy.cooldowns(time.monotonic())
    after = config_path.read_bytes() if config_path.exists() else None
    assert after == saved, f"{how} wrote to the config file"
    assert policy.config.session_reminder and policy.config.frequency == "normal"
    return cooldowns


@pytest.mark.parametrize("how", ["skip", "dismissal"])
def test_r5_in_the_app_neither_answer_changes_a_saved_preference(
    config_path: Path, qt: QApplication, how: str
) -> None:
    """R5: in the real app, clicking Skip or clicking the bubble's text
    starts a break-offer pause of about 60 min (the longest running
    cooldown is 59-60 min), writes nothing to the config file, leaves the
    break reminder and check-ins on, and after a restart the saved
    preferences are the defaults. On main Skip starts no 60-minute pause."""
    a = MoyenaApp(
        qt,
        config_path,
        camera_factory=refusing_camera,
        extractor_factory=FakeExtractor,
        activity_source=ScriptedActivity(),
    )
    try:
        a.lifecycle.start()
        a.overlay.place(None)
        a.overlay.show()
        cooldowns = _offer_and_answer(a, how, config_path)
    finally:
        a.lifecycle.stop()
    assert cooldowns, "no cooldown at all"
    assert 59 * MIN <= max(cooldowns.values()) <= 60 * MIN + 1, cooldowns
    saved = config_mod.load(config_path).companion
    assert saved == config_mod.CompanionSettings()


def test_r5_in_the_app_skip_and_dismissal_leave_the_same_cooldowns(
    config_path: Path, tmp_path: Path, qt: QApplication
) -> None:
    """R5: the cooldowns running after Skip and after a dismissal are the same
    (same kinds, lengths within 2 s)."""
    found: dict[str, dict[str, float]] = {}
    for how in ("skip", "dismissal"):
        path = tmp_path / how / "config.toml"
        a = MoyenaApp(
            qt,
            path,
            camera_factory=refusing_camera,
            extractor_factory=FakeExtractor,
            activity_source=ScriptedActivity(),
        )
        try:
            a.lifecycle.start()
            a.overlay.place(None)
            a.overlay.show()
            found[how] = _offer_and_answer(a, how, path)
        finally:
            a.lifecycle.stop()
    assert set(found["skip"]) == set(found["dismissal"]), found
    for key, value in found["skip"].items():
        assert abs(value - found["dismissal"][key]) <= 2.0, found


# =============================================================================
# R6: camera off or isolation failure: camera state cleared, activity kept
# =============================================================================


def _seen_then(rig: StateRig, *, away: bool) -> None:
    """Typing for 10 min with the camera on and the user in view; then the
    user stops typing: either reads in front of the camera for 20 s
    (``away`` False) or leaves for 70 s (the camera confirms it)."""
    rig.camera_on()
    rig.run(10 * MIN, typing=True, face=True)
    if away:
        rig.run(70, typing=False, face=False)
        assert rig.last.state.presence.state == "absent"
    else:
        rig.run(20, typing=False, face=True)
        assert rig.last.state.presence.state == "present"


OFF: dict[str, Callable[[StateRig], None]] = {
    "camera-turned-off": StateRig.camera_off,
    "isolation-failed": StateRig.isolation_fails,
}


@pytest.mark.parametrize("before", ["seen", "away"])
@pytest.mark.parametrize("how", list(OFF))
def test_r6_camera_presence_is_cleared_at_once_and_activity_kept(how: str, before: str) -> None:
    """R6: the user was seen (reading, no input for 20 s) or confirmed away
    (no input for 70 s) by the camera; then the camera is turned off, or
    the isolated face tracking fails. On the very next state tick:
    presence is UNKNOWN (no camera opinion left, and input is not recent),
    the camera sensor is not AVAILABLE, fatigue evidence is INSUFFICIENT
    and no face coverage is left; while the activity state and the
    session's length carry on unchanged (the session is not reset).
    On main presence stays PRESENT for 2 min (ABSENT for 30 s)."""
    rig = StateRig()
    _seen_then(rig, away=before == "away")
    activity_before = rig.last.state.activity.state
    session_before = rig.last.session_seconds
    OFF[how](rig)
    rig.run(1, typing=False)
    s = rig.last.state
    assert s.presence.state == "unknown", f"presence {s.presence.state} right after {how}"
    assert s.sensors.camera is not SensorStatus.AVAILABLE
    assert s.fatigue.state == "insufficient"
    assert all(w.face_seen_coverage == 0.0 for w in rig.last.evidence.windows.values())
    assert s.activity.state == activity_before
    assert rig.last.session_seconds >= session_before > 0


@pytest.mark.parametrize("how", list(OFF))
def test_r6_no_camera_welcome_back_once_the_camera_is_off(how: str) -> None:
    """R6: the camera saw the user leave (3 min of confirmed absence), then
    it was turned off (or isolation failed). When input comes back 20 min
    later nothing camera-derived is left, so Moyena does not greet a
    camera-seen return ("welcome back", GREET_RETURN): the camera saw no
    return. A greeting or hello on other grounds is fine. On main the old
    camera absence produces a GREET_RETURN."""
    rig = StateRig()
    rig.camera_on()
    rig.run(10 * MIN, typing=True, face=True)
    rig.run(3 * MIN, typing=False, face=False)
    assert rig.last.state.presence.state == "absent"
    OFF[how](rig)
    t_off = rig.now
    rig.run(20 * MIN, typing=False)
    rig.run(2 * MIN, typing=True)
    late = [d for d in rig.character.decisions if d.timestamp >= t_off]
    assert all(d.topic is not Topic.GREET_RETURN for d in late), [
        (d.kind.value, d.topic) for d in late
    ]


class AppRig:
    """The whole app with a fake camera and fake landmarks (a face, until told
    otherwise), and input 20 s ago: the computer is still active, but only
    the camera says anyone is there."""

    def __init__(self, qt: QApplication, config_path: Path, read_delay: float = 0.02) -> None:
        self.face = True
        self.isolation_lost = False
        self.read_delay = read_delay
        self.camera = FakeCamera(read_delay=read_delay)
        self.activity = ScriptedActivity()
        self.activity.last_input = time.monotonic() - 20.0

        def script(_n: int) -> LandmarkResult:
            if self.isolation_lost:
                raise IsolatedWorkerLost("test: the isolated worker died")
            return result(make_face()) if self.face else result()

        self.app = MoyenaApp(
            qt,
            config_path,
            camera_factory=lambda: self.camera,
            extractor_factory=lambda: FakeExtractor(script),
            activity_source=self.activity,
        )
        self.app.lifecycle.start()

    def tick(self) -> EngineOutput:
        self.app.state.tick()
        out = self.app.state.last
        assert out is not None
        return out

    def stop(self) -> None:
        self.camera.unstick.set()
        self.app.lifecycle.stop()


@pytest.mark.parametrize("how", ["camera-turned-off", "isolation-failed"])
def test_r6_in_the_app_camera_presence_ends_with_the_camera(
    config_path: Path, qt: QApplication, how: str
) -> None:
    """R6 end to end (real app, fake camera and landmarks): the camera sees
    the user, who typed 20 s ago. The user turns the camera off from the
    app (or the isolated face tracking dies); at the next state tick
    presence is UNKNOWN, while activity stays ACTIVE and the session keeps
    its length. On main presence stays PRESENT for 2 min."""
    rig = AppRig(qt, config_path)
    try:
        perception = rig.app.perception
        perception.set_enabled(True)
        pump(lambda: rig.app.presence.state is Presence.PRESENT)
        out = rig.tick()
        assert out.state.presence.state == "present"
        assert out.state.activity.state == "active"
        session = out.session_seconds
        if how == "camera-turned-off":
            perception.set_enabled(False)
            pump(lambda: perception.camera_state is CameraState.DISABLED)
        else:
            rig.isolation_lost = True
            pump(lambda: perception.camera_state is CameraState.ISOLATION_UNAVAILABLE)
        out = rig.tick()
        assert out.state.presence.state == "unknown", out.state.presence
        assert out.state.activity.state == "active"
        assert out.session_seconds >= session
    finally:
        rig.stop()


# =============================================================================
# R7: the model's normal rate is back on the first face
# =============================================================================


class AwayEngine:
    """``PerceptionEngine`` with a fast fake camera (about 200 frames a
    second), a switchable face, no ``process_fps`` cap, and the app's
    5 fps while absence is confirmed."""

    def __init__(self) -> None:
        self.face = False
        self.cam = FakeCamera()
        self.ex = FakeExtractor(lambda _n: result(make_face()) if self.face else result())
        self.observations: list[PerceptionObservation] = []
        self.lock = threading.Lock()
        cfg = EngineConfig(failures_before_reconnect=10_000, take_timeout=0.05, away_fps=5.0)
        self.engine = PerceptionEngine(lambda: self.cam, lambda: self.ex, self, config=cfg)

    def observation(self, observation: PerceptionObservation) -> None:
        with self.lock:
            self.observations.append(observation)

    def camera_state(
        self, previous: CameraState, current: CameraState, detail: str, init_seconds: float | None
    ) -> None:
        return None

    def rate(self, seconds: float) -> float:
        """Model calls per second over the next ``seconds``."""
        calls, t0 = self.ex.calls, time.monotonic()
        time.sleep(seconds)
        return (self.ex.calls - calls) / (time.monotonic() - t0)

    def wait(self, cond: Callable[[], bool], timeout: float = 10.0) -> None:
        end = time.monotonic() + timeout
        while not cond():
            assert time.monotonic() < end, "condition not reached"
            time.sleep(0.005)


def test_r7_first_face_frame_brings_back_the_full_model_rate() -> None:
    """R7: while absence is confirmed the model runs at about 5 frames a
    second. On the user's return, from the first frame with a face on,
    every frame reaches the model again (nothing more is skipped), even
    though the presence logic has not yet withdrawn its absence report,
    and the rate is many times the away rate."""
    rig = AwayEngine()
    rig.engine.start()
    try:
        rig.wait(lambda: rig.ex.calls >= 10)
        rig.engine.set_absence(time.monotonic())
        rig.wait(lambda: rig.engine.stats().frames_skipped > 20)
        away = rig.rate(1.0)
        assert away <= 8.0, away
        rig.face = True
        rig.wait(lambda: any(o.status is ObservationStatus.VALID for o in list(rig.observations)))
        skipped = rig.engine.stats().frames_skipped
        back = rig.rate(1.0)
        assert rig.engine.stats().frames_skipped == skipped, "frames still skipped after the face"
        assert back >= 5 * away and back >= 30.0, (away, back)
    finally:
        rig.engine.stop()


def test_r7_presence_stops_confirming_absence_on_the_first_face() -> None:
    """R7: the presence logic's "absence confirmed" (what slows the model)
    ends on the first observation with a face, before the user counts as
    PRESENT again."""
    tracker = PresenceTracker(EventBus())
    tracker.on_camera_state(CameraStateChanged(CameraState.STARTING, CameraState.ACTIVE))
    t = 0.0
    while t < 5.0:
        tracker.on_observation(PerceptionObservation(ObservationStatus.NO_FACE, t))
        t += 0.2
    assert tracker.absence_confirmed
    tracker.on_observation(PerceptionObservation(ObservationStatus.POOR_TRACKING, t, face_count=1))
    assert not tracker.absence_confirmed


def test_r7_in_the_app_the_model_rate_recovers_when_the_user_returns(
    config_path: Path, qt: QApplication
) -> None:
    """R7 end to end (real app, fake camera at 25 fps, fake landmarks): with
    the user away the model gets about 5 frames a second; once the user is
    back (a face), the model gets its normal rate (at least 70% of the
    configured process_fps, measured over 1.5 s) and nothing is skipped
    from the first face on."""
    rig = AppRig(qt, config_path, read_delay=0.04)  # below process_fps: no cap skips
    try:
        app = rig.app
        app.presence.absent_after = 1.0
        perception = app.perception
        perception.set_enabled(True)
        pump(lambda: app.presence.state is Presence.PRESENT)
        rig.face = False
        pump(lambda: app.presence.absence_confirmed, 10.0)

        def stats_now() -> tuple[int, int]:
            s = perception.stats()
            assert s is not None
            return s.frames_processed, s.frames_skipped

        pump(lambda: stats_now()[1] >= 10, 10.0)  # slowed down

        def rate(seconds: float) -> float:
            p0, t0 = stats_now()[0], time.monotonic()
            pump(lambda: time.monotonic() - t0 >= seconds, seconds + 5)
            return (stats_now()[0] - p0) / (time.monotonic() - t0)

        away = rate(1.5)
        assert away <= 8.0, away
        rig.face = True
        pump(lambda: app.presence.state is Presence.PRESENT)
        skipped = stats_now()[1]
        back = rate(1.5)
        normal = app.config.perception.process_fps
        capture = 1 / rig.read_delay
        assert back >= 0.7 * min(normal, capture), (away, back, normal)
        assert stats_now()[1] == skipped, "frames still skipped with the user back"
    finally:
        rig.stop()


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
