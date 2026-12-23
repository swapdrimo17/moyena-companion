"""The check-in and break offer say the activity time really measured.

``{minutes}`` and ``{duration}`` come from the policy's own session measure
when the bubble shows, not from the settings, so a bubble held back by quiet
time or a cooldown says the real time. When that time is uncertain, the line
names none. Everything runs on a fake clock against the real policy.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.character.interactions import InteractionOutcome
from moyena.dialogue.catalogue import (
    CATALOGUE,
    ELAPSED_FIELDS,
    LATE_LINES,
    LineChooser,
    placeholders,
)
from moyena.dialogue.feedback import Reply
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui.speech import SpeechController
from tests.conftest import FakeClock
from tests.test_dialogue_policy import human, run, show

MIN = 60.0
TIME = re.compile(r"\b(?:\d+ hours?|an hour)(?: \d+ minutes?)?\b|\b\d+ minutes?\b")


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    a.overlay.place(None)
    a.overlay.show()
    yield a
    a.speech.shutdown()


def speech_for(app: MoyenaApp, policy: BehaviourPolicy, clock: FakeClock) -> SpeechController:
    return SpeechController(
        app.bus,
        app.model,
        policy,
        app.overlay,
        app.renderer,
        chooser=LineChooser(seed=4),
        clock=clock,
    )


def said(speech: SpeechController, decision: BehaviourDecision, times: int = 40) -> list[str]:
    """What the bubble says for ``decision``, ``times`` times over (the
    chooser picks a different variant each time)."""
    out = []
    for _ in range(times):
        speech.present(decision)
        assert speech.spoken is not None
        out.append(speech.spoken.text)
        speech.hide()
    return out


def names_a_time(texts: list[str]) -> set[str]:
    return {m for t in texts for m in TIME.findall(t)}


def generic_only(topic: Topic, texts: list[str]) -> None:
    allowed = {x.text for x in CATALOGUE[topic] if not placeholders(x.text) & ELAPSED_FIELDS}
    assert set(texts) <= allowed, texts
    assert not names_a_time(texts)


def check_in(now: float) -> BehaviourDecision:
    return BehaviourDecision(DecisionKind.CHECK_IN, "t", now, topic=Topic.CHECK_IN_ACTIVE)


def break_offer(now: float) -> BehaviourDecision:
    return BehaviourDecision(DecisionKind.SUGGEST_BREAK, "t", now, topic=Topic.BREAK_SESSION)


def test_a_check_in_held_back_by_quiet_mode_says_the_real_minutes(
    app: MoyenaApp, caplog: pytest.LogCaptureFixture
) -> None:
    pol, clock = BehaviourPolicy(), FakeClock(0.0)
    pol.set_quiet(True)
    assert run(pol, 0.0, 30 * MIN) == []  # due at 25 minutes, held back
    pol.set_quiet(False)
    found = run(pol, 30 * MIN, 31 * MIN)
    assert [d.topic for d in found] == [Topic.CHECK_IN_ACTIVE]
    clock.now = found[0].timestamp + 20  # shown a moment later
    with caplog.at_level(logging.DEBUG):
        texts = said(speech_for(app, pol, clock), found[0])
    assert names_a_time(texts) == {"30 minutes"}  # never the setting's "25 minutes"
    assert any("30 minutes" in t for t in texts) and not all("30 minutes" in t for t in texts)
    # The measured time never reaches the log.
    assert caplog.records and not any(TIME.search(r.getMessage()) for r in caplog.records)
    assert not any("30" in r.getMessage() for r in caplog.records)


def test_a_break_offer_delayed_by_quiet_time_says_the_real_time(app: MoyenaApp) -> None:
    pol, clock = BehaviourPolicy(), FakeClock(0.0)
    found = run(pol, 0.0, 26 * MIN)
    assert [d.topic for d in found] == [Topic.CHECK_IN_ACTIVE]
    at = found[0].timestamp
    rid = show(pol, found[0], at)
    assert pol.feedback(rid, Reply.DONT_DISTURB, at)  # quiet for an hour
    found = run(pol, at, 90 * MIN)
    assert [d.topic for d in found] == [Topic.BREAK_SESSION]  # due at 60, held to 85
    offer = found[0]
    assert 85 * MIN <= offer.timestamp < 86 * MIN
    clock.now = offer.timestamp + 30
    texts = said(speech_for(app, pol, clock), offer)
    assert names_a_time(texts) == {"1 hour 25 minutes"}  # not "an hour"


def test_the_time_said_is_rounded_down_never_up(app: MoyenaApp) -> None:
    pol, clock = BehaviourPolicy(PolicyConfig(session_reminder=False)), FakeClock(0.0)
    speech = speech_for(app, pol, clock)
    pol.decide(human(0.0))  # active from here on
    for now, phrase in (
        (29 * MIN + 59, "29 minutes"),
        (87 * MIN + 50, "1 hour 25 minutes"),
        (119 * MIN + 59, "1 hour 55 minutes"),
        (239 * MIN + 59, "3 hours 55 minutes"),
    ):
        pol.decide(human(now))
        clock.now = now
        assert speech.elapsed(Topic.CHECK_IN_ACTIVE) is not None
        assert names_a_time(said(speech, check_in(now))) == {phrase}


@pytest.mark.parametrize(
    "case", ["no session", "under the threshold", "after a sleep", "too long", "session ended"]
)
def test_an_uncertain_time_is_left_out(app: MoyenaApp, case: str) -> None:
    pol, clock = BehaviourPolicy(PolicyConfig(session_reminder=False)), FakeClock(0.0)
    end = {"no session": 0.0, "too long": 4 * 60 * MIN + 5 * MIN}.get(case, 70 * MIN)
    if case != "no session":
        run(pol, 0.0, end)
    clock.now = end
    if case == "under the threshold":
        pol.set_check_in(90)  # the setting changed: 70 minutes measured is under it
        pol.set_session_reminder(True, 80)
    elif case == "after a sleep":
        pol.note_sleep(end, 600.0)
    elif case == "session ended":  # idle long enough to count as a break
        run(pol, end, end + 6 * MIN, activity="idle")
        clock.now = end + 6 * MIN
    speech = speech_for(app, pol, clock)
    for topic, decision in (
        (Topic.CHECK_IN_ACTIVE, check_in(clock.now)),
        (Topic.BREAK_SESSION, break_offer(clock.now)),
    ):
        assert speech.elapsed(topic) is None
        generic_only(topic, said(speech, decision))


@pytest.mark.parametrize("late", [False, True])
def test_a_follow_up_says_it_is_late_only_when_it_is(app: MoyenaApp, late: bool) -> None:
    pol, clock = BehaviourPolicy(PolicyConfig(startup_hold=False)), FakeClock(0.0)
    talk = pol.start_conversation(0.0)
    assert talk is not None and talk.request_id is not None
    for outcome in (InteractionOutcome.DISPLAYED, InteractionOutcome.ANSWERED):
        assert pol.acknowledge(talk.request_id, outcome, 0.0)
    assert pol.feedback(talk.request_id, Reply.REMIND_IN_A_BIT, 0.0)
    clock.now = pol.config.remind_later + (20 * MIN if late else 0.0)
    follow = pol.decide(human(clock.now))
    assert follow.topic is Topic.FOLLOW_UP
    speech = speech_for(app, pol, clock)
    lines = (LATE_LINES if late else CATALOGUE)[Topic.FOLLOW_UP]
    fields = speech.durations(None, None, 20 if late else None).values()
    assert set(said(speech, follow)) <= {x.text.format(**fields) for x in lines}


def test_topics_without_an_elapsed_time_are_unchanged(app: MoyenaApp) -> None:
    pol, clock = BehaviourPolicy(), FakeClock(0.0)
    run(pol, 0.0, 30 * MIN)
    clock.now = 30 * MIN
    speech = speech_for(app, pol, clock)
    for topic in (Topic.CHECK_IN_RESUMED, Topic.BREAK_FATIGUE, Topic.BREAK_REMINDER):
        assert speech.elapsed(topic) is None
    texts = said(speech, BehaviourDecision(DecisionKind.GREET, "t", 0.0, topic=Topic.GREET_RETURN))
    assert set(texts) == {x.text for x in CATALOGUE[Topic.GREET_RETURN]}
    # Remind me later and quiet time still say the settings.
    d = speech.durations(None).values()
    assert (d["snooze"], d["quiet"]) == ("10 minutes", "an hour")
    assert "minutes" not in d and "duration" not in d
