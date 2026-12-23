"""No biometric measurement may reach the log file.

The owner's rule: never store camera frames or biometric measurements. The
log file is stored, so everything the state engine and the perception side
log must be categorical. This runs a simulated session (baseline, fatigue,
break offers, camera off) through the real state controller, character
reactions and event bus, with logging set up at DEBUG by the app's own
``setup_logging`` into a temporary folder, and then reads the file back.

The proactive dialogue (Phase 5C.1) is held to the same rule: the reasons of
its check-ins and reminders, the speech bubble's log lines, and what an
answer hands to the ``FeedbackSink``.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import fields
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.__main__ import setup_logging
from moyena.app import MoyenaApp, create_qt_app
from moyena.awareness.model import AppCategory, AppIdentity, Moment, MomentCandidate
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.dialogue.catalogue import Line, LineChooser
from moyena.dialogue.feedback import (
    FeedbackRecord,
    QuietAppRequested,
    Reply,
    TransparencyRequested,
)
from moyena.interpretation.presence import PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.engine import HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated
from moyena.state.evidence import _CAMERA_FIELDS, _Bucket
from moyena.state.policy import BehaviourPolicy, PolicyConfig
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
from moyena.state.simulation import Generator, Kind, Phase, drive
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock, per_kind_rules

# A number followed by a unit of a body measurement, or a measured quantity.
MEASUREMENT = re.compile(
    r"\d\s*ms\b"  # blink durations
    r"|\d\s*/\s*min"  # blink rates
    r"|\d\s*min\b"  # how long someone was away
    r"|\d\s*(°|deg)"  # head pose
    r"|\b\d+ (eye closures|slow eye closures|long mouth openings|blinks)\b"
    r"|eyes measurable \d"
    r"|\b(ear|eye_openness|mouth_openness|pitch|yaw|roll)\s*[=:]\s*-?\d"
    r"|\b0\.\d{2,}"  # EAR-like ratios
    r"|(PerceptionObservation|FaceFeatures|HeadPose|EngineOutput|EvidenceSnapshot"
    r"|BaselineSnapshot|WindowEvidence)\(",  # a dumped event or snapshot
    re.IGNORECASE,
)
# Milestone 1.1: the one line at quit with the engagement counters ends with
# the time between Moyena's own bubbles, in minutes. That is her timing and
# not a measurement of anyone, so that clause alone is left out of the check;
# the rest of the line is checked like every other line.
_HER_GAPS = re.compile(r"Gaps between her conversations: .*$")


def _measured(text: str) -> list[str]:
    """The lines of ``text`` that hold a measurement."""
    return [ln for ln in text.splitlines() if MEASUREMENT.search(_HER_GAPS.sub("", ln))]


class ScriptedActivity:
    """Hands the controller the activity sample the simulation produced."""

    idle_available = True
    lock_available = True

    def __init__(self) -> None:
        self.next = ActivitySample(0.0, None, None)

    def sample(self) -> ActivitySample:
        return self.next


class Presenter:
    """Shows every other request, so both reaction log lines are written."""

    def __init__(self) -> None:
        self.calls = 0
        self.state = CharacterState.IDLE

    def _show(self) -> bool:
        self.calls += 1
        return self.calls % 2 == 0

    def greet(self) -> bool:
        return self._show()

    def suggest_break(self) -> bool:
        return self._show()

    def check_in(self) -> bool:  # Phase 5C check-ins
        return self._show()

    def converse(self) -> bool:  # Milestone 1 conversations
        return self._show()

    def next_deadline(self) -> float | None:
        return None


@pytest.fixture
def log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The app's logging setup at DEBUG, writing into ``tmp_path``; the
    test runner's own handlers are put back afterwards."""
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    root.handlers.clear()
    path = tmp_path / "logs" / "moyena.log"
    try:
        setup_logging("DEBUG", path)
        yield path
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def _file_text(path: Path) -> str:
    for handler in logging.getLogger().handlers:
        handler.flush()
    return "".join(p.read_text(encoding="utf-8") for p in sorted(path.parent.glob("moyena.log*")))


def _run_session(bus: EventBus) -> StateController:
    """Baseline, then fatigue-like behaviour long enough for a fatigue break
    offer, a time-on-task offer, a short time away (the camera sees it), then
    the camera turned off."""
    clock = FakeClock(0.0)
    activity = ScriptedActivity()
    tracker = PresenceTracker(bus)
    tracker.attach()
    controller = StateController(
        bus,
        activity_source=activity,
        sleep_detector=SleepDetector(monotonic=clock, inclusive=clock),
        # Both break offers in one short session: no spacing between them.
        policy_config=PolicyConfig(
            session_limit=1500.0, break_cooldown=0.0, break_spacing=0.0, retry_interval=0.0
        ),
        clock=clock,
        absence_confirmed=lambda: tracker.absence_confirmed,
    )
    StateReactions(bus, Presenter(), policy=controller.engine.policy, clock=clock).attach()
    phases = [
        Phase(Kind.WORK, 900),
        Phase(Kind.FATIGUE, 840),
        Phase(Kind.AWAY, 30),
        Phase(Kind.FATIGUE, 30),
        # Long enough for the time-on-task offer after the mode's gap
        # (Milestone 1) that follows the fatigue offer shown on the return.
        Phase(Kind.WORK, 420, camera=False),
    ]
    camera = CameraState.DISABLED
    for kind, payload in Generator(phases):
        if kind == "obs":
            assert isinstance(payload, PerceptionObservation)
            bus.publish(payload)
        elif kind == "camera":
            assert isinstance(payload, CameraState)
            bus.publish(CameraStateChanged(camera, payload))
            camera = payload
        elif kind == "activity":
            assert isinstance(payload, ActivitySample)
            activity.next = payload
        elif kind == "tick":
            assert isinstance(payload, float)
            clock.now = payload
            controller.tick()
    tracker.detach()
    controller.stop()
    return controller


def test_a_simulated_session_writes_no_measurement_to_the_log_file(log_file: Path) -> None:
    create_qt_app([])
    bus = EventBus()
    failed: set[type] = set()

    def fails_once(event: object) -> None:
        # A failing handler makes the bus log the event; it must not dump it.
        if type(event) not in failed:
            failed.add(type(event))
            raise RuntimeError("handler failed")

    bus.subscribe(PerceptionObservation, fails_once)
    bus.subscribe(HumanStateUpdated, fails_once)
    controller = _run_session(bus)
    logging.getLogger("moyena.state").debug("debug line 12 ms, 0.287 EAR")
    text = _file_text(log_file)

    # The session exercised every path that used to leak.
    assert "State fatigue: insufficient -> low" in text
    assert "State fatigue: low -> elevated (" in text
    assert "Decision suggest_break: fatigue evidence elevated" in text
    assert "Decision suggest_break: active without a break" in text
    assert "Character: suggest_break (" in text
    assert "Character busy (idle); suggest_break not shown (" in text
    assert "failed for PerceptionObservation" in text
    assert "failed for HumanStateUpdated" in text
    # Release fixes: an offer withdrawn while the camera saw nobody, and the
    # camera ending in the middle of the session.
    assert re.search(r"Offer #\d+ withdrawn: user away \(camera\)", text)
    assert "State fatigue: elevated -> insufficient (camera off)" in text
    # Nothing camera-derived is held once the session has stopped.
    assert controller.last is None
    assert controller.engine.policy._last_state is None or not MEASUREMENT.search(
        repr(controller.engine.policy._last_state)
    )
    # The file handler stays at INFO even when the app runs at DEBUG.
    assert logging.getLogger().level == logging.DEBUG
    assert " DEBUG " not in text and "debug line" not in text

    leaks = [line for line in text.splitlines() if MEASUREMENT.search(line)]
    assert leaks == []


def test_transitions_and_decisions_keep_details_for_the_diagnostics_only() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    out = drive(eng, Generator([Phase(Kind.WORK, 900), Phase(Kind.FATIGUE, 900)])).outputs
    raised = next(
        o for o in out if any(t.startswith("fatigue: low -> elevated") for t in o.transitions)
    )
    logged = [t for t in raised.transitions if t.startswith("fatigue")]
    shown = [t for t in raised.transition_details if t.startswith("fatigue")]
    assert re.fullmatch(r"fatigue: low -> elevated \(\d indicators\)", logged[0])
    assert MEASUREMENT.search(shown[0])  # the diagnostics keep the evidence
    offers = [o.decision for o in out if o.decision.proactive]
    assert offers and all(not MEASUREMENT.search(d.reason) for d in offers)
    assert any(MEASUREMENT.search(d.detail) for d in offers)
    ledger = eng.policy.interactions.snapshot()
    reasons = [r.reason for r in (*ledger.open, *ledger.recent)]
    assert reasons and not any(MEASUREMENT.search(r) for r in reasons)


def test_a_greeting_logs_the_return_but_not_how_long_the_user_was_away() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    phases = [Phase(Kind.WORK, 300), Phase(Kind.AWAY, 600), Phase(Kind.WORK, 60)]
    out = drive(eng, Generator(phases)).outputs
    greets = [o.decision for o in out if o.decision.kind is DecisionKind.GREET]
    assert greets and all(d.reason.startswith("user back after being away") for d in greets)
    assert any(re.fullmatch(r"gone for \d+\.\d min", d.detail) for d in greets)


def test_every_way_the_camera_can_end_forgets_camera_data() -> None:
    keeps = {
        CameraState.ACTIVE,
        CameraState.STARTING,
        CameraState.AWAITING_PERMISSION,
        CameraState.RECONNECTING,
    }
    for state in set(CameraState) - keeps:
        eng = HumanStateEngine(activity_available=True, lock_available=True)
        run = drive(eng, Generator([Phase(Kind.WORK, 120)]))
        now = run.outputs[-1].state.timestamp
        assert eng.baseline.snapshot(now).open_ear_samples > 0
        eng.on_camera_state(state)
        assert eng.baseline.snapshot(now).open_ear_samples == 0, state


def test_turning_the_camera_off_forgets_camera_data_but_not_activity() -> None:
    assert set(_CAMERA_FIELDS) | {"second", "activity_known", "input_active"} == set(
        _Bucket.__slots__
    )
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    run = drive(eng, Generator([Phase(Kind.WORK, 600)]))
    now = run.outputs[-1].state.timestamp
    before = eng.evidence.snapshot(now).windows[300]
    assert eng.baseline.snapshot(now).open_ear_samples > 0
    assert before.blinks > 0 and before.activity_coverage > 0

    eng.on_camera_state(CameraState.DISABLED)
    after = eng.evidence.snapshot(now)
    w = after.windows[300]
    assert eng.baseline.snapshot(now).open_ear_samples == 0
    assert eng.baseline.snapshot(now).blink_minutes == 0
    assert (w.blinks, w.eye_known_seconds, w.camera_coverage, w.mean_pitch) == (0, 0.0, 0.0, None)
    assert after.last_visual_observation is None
    assert w.activity_coverage == before.activity_coverage  # idle-time evidence stays


def test_a_short_camera_glitch_keeps_the_baseline() -> None:
    eng = HumanStateEngine(activity_available=True, lock_available=True)
    run = drive(eng, Generator([Phase(Kind.WORK, 300)]))
    now = run.outputs[-1].state.timestamp
    samples = eng.baseline.snapshot(now).open_ear_samples
    eng.on_camera_state(CameraState.RECONNECTING)
    assert eng.baseline.snapshot(now).open_ear_samples == samples > 0


def test_time_on_task_break_offers_work_with_the_camera_turned_off() -> None:
    eng = HumanStateEngine(
        policy=BehaviourPolicy(PolicyConfig(session_limit=600.0)),
        activity_available=True,
        lock_available=True,
    )
    out = drive(
        eng, Generator([Phase(Kind.WORK, 300), Phase(Kind.WORK, 600, camera=False)])
    ).outputs
    offers = [o.decision for o in out if o.decision.proactive]
    assert [d.reason for d in offers] == ["active without a break"]
    assert offers[0].detail.startswith("active for 10 min")


# -- Phase 5C.1: the proactive dialogue -------------------------------------------

MINUTE = 60.0
BLINKS = "24 blinks/min, baseline 15; 3 slow eye closures over 400 ms; EAR 0.187"


class KeepingSink:
    def __init__(self) -> None:
        self.records: list[FeedbackRecord] = []

    def record(self, feedback: FeedbackRecord) -> None:
        self.records.append(feedback)


def _human(now: float, *, activity: str = "active", tired_since: float | None = None) -> HumanState:
    """The user at the desk; with ``tired_since``, fatigue evidence whose
    facts carry measurements, as the estimator's do."""

    def est(dim: str, state: str, since: float, evidence: tuple[str, ...] = ()) -> Estimate:
        return Estimate(dim, state, evidence, 1.0, Reliability.HIGH, now, since)

    sensors = SensorReport(SensorStatus.AVAILABLE, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    tired = (
        est("fatigue", "low", 0.0)
        if tired_since is None
        else est("fatigue", "elevated", tired_since, (BLINKS,))
    )
    presence = est("presence", "present" if activity == "active" else "unknown", 0.0)
    return HumanState(
        presence,
        est("activity", activity, now),
        tired,
        sensors,
        now,
        est("computer", "available", 0.0),
    )


def _until(
    pol: BehaviourPolicy, start: float, human: Callable[[float], HumanState]
) -> BehaviourDecision:
    """Decide every 10 s from ``start`` until something proactive is due."""
    for i in range(1000):
        d = pol.decide(human(start + 10.0 * i))
        if d.proactive:
            return d
    raise AssertionError("nothing proactive was decided")


def _check_in_active(pol: BehaviourPolicy) -> BehaviourDecision:
    return _until(pol, 0.0, _human)


def _check_in_retried(pol: BehaviourPolicy) -> BehaviourDecision:
    first = _until(pol, 0.0, _human)
    assert first.request_id is not None
    pol.acknowledge(first.request_id, InteractionOutcome.REJECTED, first.timestamp, "busy")
    return _until(pol, first.timestamp + 10.0, _human)


def _check_in_resumed(pol: BehaviourPolicy) -> BehaviourDecision:
    pol.decide(_human(0.0))
    pol.decide(_human(10.0, activity="idle"))
    return _until(pol, 10.0 + 16 * MINUTE, _human)


def _fatigue_offer(pol: BehaviourPolicy) -> BehaviourDecision:
    return _until(pol, 0.0, lambda t: _human(t, tired_since=0.0))


def _fatigue_reminder(pol: BehaviourPolicy) -> BehaviourDecision:
    first = _fatigue_offer(pol)
    assert first.request_id is not None
    pol.acknowledge(first.request_id, InteractionOutcome.DISPLAYED, first.timestamp)
    assert pol.feedback(first.request_id, Reply.REMIND_LATER, first.timestamp)
    return _until(pol, first.timestamp + 10.0, lambda t: _human(t, tired_since=0.0))


DIALOGUE_DECISIONS = [
    (_check_in_active, Topic.CHECK_IN_ACTIVE, "computer in continuous use"),
    (_check_in_retried, Topic.CHECK_IN_ACTIVE, "computer in continuous use (attempt 2 of 3)"),
    (_check_in_resumed, Topic.CHECK_IN_RESUMED, "input again after a long stretch without any"),
    (_fatigue_offer, Topic.BREAK_FATIGUE, "fatigue evidence elevated"),
    (
        _fatigue_reminder,
        Topic.BREAK_REMINDER,
        "reminder the user asked for (fatigue evidence elevated)",
    ),
]


@pytest.mark.parametrize(("make", "topic", "reason"), DIALOGUE_DECISIONS)
def test_dialogue_reasons_are_categorical_and_the_numbers_stay_in_the_detail(
    make: Callable[[BehaviourPolicy], BehaviourDecision], topic: Topic, reason: str
) -> None:
    pol = BehaviourPolicy()
    d = make(pol)
    assert (d.topic, d.reason) == (topic, reason)
    assert MEASUREMENT.search(d.detail)  # the diagnostics keep the evidence
    assert not MEASUREMENT.search(d.reason)
    ledger = pol.interactions.snapshot()
    kept = [r for req in (*ledger.open, *ledger.recent) for r in (req.reason, req.detail)]
    kept += [entry.detail for entry in ledger.log]
    assert kept and not any(MEASUREMENT.search(text) for text in kept)


def test_an_answer_hands_the_sink_categories_only() -> None:
    # A new field must be looked at here before a future sink can store it.
    assert [f.name for f in fields(FeedbackRecord)] == [
        "at",
        "request_id",
        "kind",
        "topic",
        "reply",
    ]
    sink = KeepingSink()
    pol = BehaviourPolicy(feedback=sink)
    d = _fatigue_reminder(pol)  # answers the first offer with "remind me later"
    assert d.request_id is not None
    pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, d.timestamp)
    assert pol.feedback(d.request_id, Reply.TAKE_BREAK, d.timestamp)
    assert [(r.kind, r.topic, r.reply) for r in sink.records] == [
        (InteractionKind.SUGGEST_BREAK, Topic.BREAK_FATIGUE.value, Reply.REMIND_LATER),
        (InteractionKind.SUGGEST_BREAK, Topic.BREAK_REMINDER.value, Reply.TAKE_BREAK),
    ]
    assert not any(MEASUREMENT.search(repr(r)) for r in sink.records)


def test_the_speech_bubble_logs_no_measurement_and_none_of_its_words(
    log_file: Path, tmp_path: Path
) -> None:
    """Each dialogue decision through the real app: shown, answered, closed,
    refused while busy, and dropped just before it would be shown."""
    app = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    app.lifecycle.start()
    said: list[str] = []
    try:
        app.overlay.place(None)
        app.overlay.show()
        policy = app.state.engine.policy

        def publish(d: BehaviourDecision) -> None:
            """``d`` under a request of the app's own policy, due now."""
            now = time.monotonic()
            assert d.topic is not None
            kind = InteractionKind(d.kind.value)
            episode = ("test", now)
            req = policy.interactions.issue(kind, d.reason, episode, now, 60.0, topic=d.topic.value)
            policy._last_state = None  # revalidation then checks the switches only
            policy._shown_times.clear()  # the M1 gate has its own tests (test_interaction_gate)
            app.bus.publish(
                BehaviourDecided(
                    BehaviourDecision(
                        d.kind,
                        d.reason,
                        now,
                        detail=d.detail,
                        request_id=req.id,
                        attempt=1,
                        topic=d.topic,
                    )
                )
            )

        for make, _topic, _reason in DIALOGUE_DECISIONS:
            decision = make(BehaviourPolicy())
            publish(decision)
            spoken = app.speech.spoken
            assert spoken is not None and spoken.topic is decision.topic
            said.append(spoken.text)
            publish(decision)  # busy now
            if spoken.replies:
                app.speech.bubble.replied.emit(spoken.replies[0])
                assert app.speech.spoken is not None
                said.append(app.speech.spoken.text)  # the acknowledgement
            app.speech.hide("test over")
            app.model._reaction_started = (app.model._reaction_started or 0.0) - 60.0
            app.overlay.sync()
            assert app.model.state is CharacterState.IDLE
        policy.set_quiet(True)
        publish(_check_in_active(BehaviourPolicy()))
    finally:
        app.lifecycle.stop()
    text = _file_text(log_file)

    for _make, topic, reason in DIALOGUE_DECISIONS:
        assert f"Bubble shown: {topic.value} (balanced)" in text  # the kind, not the words
        assert f"({reason})" in text
    _no_interaction_history(text)
    assert "Character busy (" in text
    assert "Not shown, check_in no longer fits: quiet mode" in text
    assert _measured(text) == []
    assert said and not any(words in text for words in said)


def _converse(app: MoyenaApp, reply: Reply) -> list[str]:
    """Click the character, answer ``reply``; the words shown."""
    app._on_click()
    spoken = app.speech.spoken
    assert spoken is not None and app.model.state is CharacterState.CONVERSING
    assert 2 <= len(spoken.replies) <= 4 and reply in spoken.replies
    app.speech.bubble.replied.emit(reply)
    ack = app.speech.spoken
    assert ack is not None
    app.speech.hide("test over")
    app.model._reaction_started = (app.model._reaction_started or 0.0) - 60.0
    app.overlay.sync()
    return [spoken.text, ack.text]


def test_conversations_and_app_bubbles_log_no_app_and_none_of_their_words(
    log_file: Path, tmp_path: Path
) -> None:
    """Milestone 1: a click conversation about a named app, its replies ("Not
    in this app", "What do you know?") and a context moment naming the app:
    the log has neither the app's name nor its bundle id, nor any words."""
    canary = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.CODE)
    other = AppIdentity("com.example.other", "Other", AppCategory.BROWSER)
    app = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    app.lifecycle.start()
    said: list[str] = []
    events: list[object] = []
    app.bus.subscribe(QuietAppRequested, events.append)
    app.bus.subscribe(TransparencyRequested, events.append)
    try:
        app.overlay.place(None)
        app.overlay.show()
        app.speech.chooser = LineChooser(seed=3)
        policy = app.state.engine.policy
        for reply in (Reply.QUIET_HERE, Reply.WHAT_DO_YOU_KNOW):
            app.speech.chooser = _Offering(reply)
            now = time.monotonic()
            policy.set_context(now - 5, (), other)
            policy.set_context(now, (), canary)  # switched just now
            said += _converse(app, reply)
        assert [type(e) for e in events] == [QuietAppRequested, TransparencyRequested]
        # A context moment that names the app (not quiet: another one).
        named = AppIdentity("com.zzcanary.two", "ZZCANARY Two", AppCategory.CODE)
        now = time.monotonic()
        cand = MomentCandidate(Moment.SETTLED_IN, now, now, named, 12.0)
        policy.set_context(now, (cand,), named)
        policy._shown_times.clear()  # the M1 gate has its own tests
        policy._last_bubble = None  # nor the spacing after the conversation
        policy._gate_from = None
        d = policy.decide(_human(now))
        assert d.kind.value == "context", d
        app.bus.publish(BehaviourDecided(d))
        spoken = app.speech.spoken
        assert spoken is not None
        said.append(spoken.text)
        for rid in policy.forget_app_context(time.monotonic()):
            app.speech.hide("app context forgotten")
            assert rid > 0
    finally:
        app.lifecycle.stop()
    text = _file_text(log_file)
    assert any("ZZCANARY" in words for words in said), said  # a bubble named it
    assert "zzcanary" not in text.lower()
    assert said and not any(words in text for words in said)
    # The moment is logged as a neutral reason: what Moyena noticed in an app
    # (here, settling into a new one) is not.
    assert "Character: context (a natural moment to talk)" in text
    assert not [m for m in Moment if m.value in text]
    _no_interaction_history(text)


def _no_interaction_history(text: str) -> None:
    """What the log may say about a bubble is what the evaluation of her
    timing needs, in the policy's own fixed lines: the topic and mode it was
    shown with, and the identifier of the reply chosen. The speech bubble
    itself logs nothing above DEBUG, and nothing says how one was closed."""
    topics, replies = "|".join(t.value for t in Topic), "|".join(r.value for r in Reply)
    for line in text.splitlines():
        if "Bubble shown" in line:
            assert re.search(rf"moyena.state.policy: Bubble shown: ({topics}) \(\w+\)$", line), line
        if "Reply chosen" in line:
            wanted = rf"moyena.state.policy: Reply chosen: ({replies}) to ({topics})$"
            assert re.search(wanted, line), line
    text = "\n".join(ln for ln in text.splitlines() if "Reply chosen: " not in ln)
    speech = [ln for ln in text.splitlines() if "moyena.ui.speech:" in ln]
    assert not [ln for ln in speech if "Bubble #" in ln], speech
    for line in text.splitlines():
        assert " answered" not in line and "hidden: " not in line, line
        assert not any(f"{r.value}" in line for r in Reply if "_" in r.value), line
        assert not re.search(r"Bubble #\d+ (?:hidden|closed|ignored|timed out)", line), line


class _Offering(LineChooser):
    """Picks, for a conversation, a line that offers ``reply``."""

    def __init__(self, reply: Reply) -> None:
        super().__init__(seed=3)
        self.reply = reply

    def choose(
        self,
        topic: Topic,
        leave_out: frozenset[str] = frozenset(),
        *,
        break_mentions: bool = True,
        category: AppCategory | None = None,
    ) -> Line:
        for _ in range(60):
            line = super().choose(
                topic, leave_out, break_mentions=break_mentions, category=category
            )
            if self.reply in line.replies:
                return line
        return line


@pytest.mark.parametrize(
    "state", [CameraState.DISABLED, CameraState.STOPPING, CameraState.ISOLATION_UNAVAILABLE]
)
def test_the_policy_keeps_no_measurement_once_the_camera_has_ended(state: CameraState) -> None:
    """Revalidation keeps the last human state; the moment the camera ends it
    is replaced by one without camera data (no waiting for the next tick), and
    a fatigue reminder asked for earlier is dropped."""
    eng = HumanStateEngine(
        policy=BehaviourPolicy(PolicyConfig(break_request_ttl=3600.0)),
        activity_available=True,
        lock_available=True,
    )
    out = drive(eng, Generator([Phase(Kind.WORK, 900), Phase(Kind.FATIGUE, 900)])).outputs
    offer = next(o.decision for o in out if o.decision.topic is Topic.BREAK_FATIGUE)
    now = out[-1].state.timestamp
    pol = eng.policy
    assert offer.request_id is not None and out[-1].state.fatigue.state == "elevated"
    pol.acknowledge(offer.request_id, InteractionOutcome.DISPLAYED, now)
    assert pol.feedback(offer.request_id, Reply.REMIND_LATER, now)
    assert "reminder" in pol.cooldowns(now)

    eng.on_camera_state(state, now)
    # Cleared in that same call: the policy, the engine and its estimators.
    for kept in (pol._last_state, eng._previous):
        assert kept is not None and kept.fatigue.state == "insufficient"
        assert kept.fatigue.evidence == () and kept.fatigue.transition_detail is None
        assert not MEASUREMENT.search(repr(kept))
    assert eng.fatigue.state.value == "insufficient" and eng.fatigue._t.detail is None
    assert "reminder" not in pol.cooldowns(now)
    assert "fatigue" not in pol.offered_episodes()
    assert eng.baseline.snapshot(now).open_ear_samples == 0
    assert eng.evidence.snapshot(now).windows[300].blinks == 0
    assert not eng.policy._camera_away and not eng._absence_confirmed

    eng.on_activity(ActivitySample(now + 1.0, 0.0, False))
    later = eng.tick(now + 1.0)
    assert pol._last_state is not None
    fatigue = pol._last_state.fatigue
    assert fatigue.state == "insufficient"
    assert not any(MEASUREMENT.search(fact) for fact in fatigue.evidence)
    assert "reminder" not in pol.cooldowns(now + 1.0)
    assert later.transitions == ("fatigue: elevated -> insufficient (camera off)",)


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
