"""Milestone 1 review fixes in the speech controller and the bubble: words
never outlive the bubble, reprs and logs hold no words or outcomes, a joke is
given time to be read, and break-themed lines follow the policy's spacing."""

from __future__ import annotations

import itertools
import logging
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.appearance.expressions import Expression
from moyena.awareness.model import AppCategory, AppIdentity, InteractionMode, Moment
from moyena.character.interactions import InteractionOutcome
from moyena.dialogue.catalogue import CATALOGUE, JOKES, Durations, LineChooser, render
from moyena.dialogue.feedback import Reply
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui import speech as speech_module
from moyena.ui.speech import JOKE_SECONDS, Showing, SpeechController, Spoken
from tests.conftest import FakeClock
from tests.test_interaction_gate import config, moment, one

C = InteractionMode.COMPANION
CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.CODE)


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


def test_spoken_repr_hides_the_words() -> None:
    spoken = Spoken(
        7,
        Showing.OFFER,
        Topic.MOMENT_SETTLED,
        "How's ZZCANARY App so far?",
        Expression.CURIOUS,
        (Reply.GOING_WELL, Reply.SO_SO),
    )
    text = repr(spoken) + str(spoken)
    assert "zzcanary" not in text.lower() and "<hidden>" in text


def test_a_hidden_bubble_keeps_none_of_its_words(app: MoyenaApp) -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY)
    speech = speech_for(app, pol, FakeClock(0.0))
    speech.bubble.animate = False
    speech.present(d)
    assert speech.spoken is not None and "ZZCANARY" in speech.spoken.text
    assert "ZZCANARY" in speech.bubble.text
    speech.hide("test")
    bubble = speech.bubble
    assert not bubble.isVisible()
    assert bubble.text == "" and bubble.display_text == "" and bubble.lines == ()
    assert "zzcanary" not in repr(bubble._content).lower()
    assert "zzcanary" not in repr(vars(bubble) if hasattr(bubble, "__dict__") else "").lower()


def test_bubbles_log_nothing_at_info_and_no_outcome_at_all(
    app: MoyenaApp, caplog: pytest.LogCaptureFixture
) -> None:
    pol = BehaviourPolicy(config(C))
    clock = FakeClock(0.0)
    speech = speech_for(app, pol, clock)
    d = one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY)
    with caplog.at_level(logging.DEBUG, logger=speech_module.__name__):
        speech.present(d)
        assert d.request_id is not None
        pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, 0.0)
        speech.hide("closed by a click")
    mine = [r for r in caplog.records if r.name == speech_module.__name__]
    assert mine and all(r.levelno <= logging.DEBUG for r in mine)
    text = "\n".join(r.getMessage() for r in mine).lower()
    for absent in ("closed", "click", "answered", "zzcanary", "ignored", "timed"):
        assert absent not in text, absent


def test_a_joke_stays_up_long_enough_to_read(app: MoyenaApp) -> None:
    pol = BehaviourPolicy(config(C))
    clock = FakeClock(1.0)
    speech = speech_for(app, pol, clock)
    talk = pol.start_conversation(1.0)
    assert talk is not None and talk.request_id is not None
    assert app.model.converse()
    pol.acknowledge(talk.request_id, InteractionOutcome.DISPLAYED, 1.0)
    joke_line = BehaviourDecision(
        DecisionKind.CONVERSATION, "t", 1.0, request_id=talk.request_id, topic=Topic.CHAT_PLAIN
    )
    for _ in range(20):
        speech.present(joke_line)
        assert speech.spoken is not None
        if Reply.TELL_JOKE in speech.spoken.replies:
            break
    assert speech.spoken is not None and Reply.TELL_JOKE in speech.spoken.replies
    speech._on_reply(Reply.TELL_JOKE)  # as a click on the answer
    ack = speech.spoken
    assert ack is not None and ack.showing is Showing.ACK
    assert ack.text in {j.text for j in JOKES}
    assert speech.bubble.timer_active
    assert speech.bubble._timer.interval() == round(JOKE_SECONDS * 1000)


def test_break_themed_lines_follow_the_policys_spacing(app: MoyenaApp) -> None:
    """A break-themed line is chosen only while the policy allows a break
    mention, and once shown it starts the shared spacing."""
    breaky = {
        render(x, Durations(), "Editor")
        for x in CATALOGUE[Topic.MOMENT_LONG_STRETCH]
        if x.break_themed
    }
    pol = BehaviourPolicy(config(C, session_reminder=True))
    clock = FakeClock(0.0)
    speech = speech_for(app, pol, clock)
    said: list[tuple[float, bool, bool]] = []  # when, allowed, break-themed
    for i in range(30):
        t = i * 400.0
        clock.now = t
        d = one(pol, t, [moment(t, Moment.LONG_STRETCH)])
        if d.kind is not DecisionKind.CONTEXT or d.request_id is None:
            continue
        allowed = pol.break_mention_allowed(t)
        speech.present(d)
        assert speech.spoken is not None
        is_break = speech.spoken.text in breaky
        pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, t)
        said.append((t, allowed, is_break))
        if is_break:
            assert allowed
            assert not pol.break_mention_allowed(t + 1)  # the spacing started
        pol.acknowledge(d.request_id, InteractionOutcome.COMPLETED, t + 30)
        speech.hide()
    assert any(b for _t, _a, b in said) and any(not a for _t, a, _b in said)
    breaks = [t for t, _a, b in said if b]
    # At most one per spacing, and twice that after one went unanswered.
    assert all(b - a >= 2 * pol.config.break_spacing for a, b in itertools.pairwise(breaks))
