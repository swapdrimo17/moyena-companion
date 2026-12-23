"""The times a bubble says: how long the moment was, how late a follow-up is,
and the settings on the buttons. Each from what the policy knows, and never
said when it does not. Plus the menu's own way to each lasting silence."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.awareness.model import (
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    Moment,
    MomentCandidate,
)
from moyena.character.interactions import InteractionOutcome
from moyena.dialogue.catalogue import CATALOGUE, LATE_LINES, Durations, LineChooser, render
from moyena.dialogue.feedback import Reply
from moyena.state.events import BehaviourDecided
from moyena.state.policy import BehaviourPolicy, PolicyConfig, SpeechContext
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui.speech import SpeechController
from tests.conftest import FakeClock
from tests.test_interaction_gate import human

EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)


@dataclass(frozen=True, slots=True)
class LateContext:
    """A speech context that also says how late a follow-up is."""

    app: AppIdentity | None
    generic_names: bool
    late_seconds: float | None
    minutes: float | None = None


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    a.overlay.place(None)
    a.overlay.show()
    yield a
    a.speech.shutdown()


def shown_moment(
    minutes: float | None, *, config: PolicyConfig | None = None
) -> tuple[BehaviourPolicy, int]:
    """A policy with one bubble of a settled-in moment on screen."""
    pol = BehaviourPolicy(config or PolicyConfig(startup_hold=False))
    pol.apply_awareness(AwarenessSettings(enabled=True))
    pol.set_context(0.0, (MomentCandidate(Moment.SETTLED_IN, 0.0, 0.0, EDITOR, minutes),), EDITOR)
    d = pol.decide(human(0.0))
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, 0.0)
    return pol, d.request_id


def speech_for(app: MoyenaApp, pol: BehaviourPolicy) -> SpeechController:
    return SpeechController(
        app.bus,
        app.model,
        pol,
        app.overlay,
        app.renderer,
        chooser=LineChooser(seed=4),
        clock=FakeClock(0.0),
    )


def said(speech: SpeechController, rid: int, topic: Topic, times: int = 30) -> set[str]:
    out = set()
    for _ in range(times):
        speech.present(
            BehaviourDecision(DecisionKind.CONTEXT, "t", 0.0, request_id=rid, topic=topic)
        )
        assert speech.spoken is not None
        out.add(speech.spoken.text)
        speech.hide()
    return out


def test_a_line_says_the_moments_own_figure_rounded_down(app: MoyenaApp) -> None:
    pol, rid = shown_moment(38.0)
    speech = speech_for(app, pol)
    assert speech.span(rid) == 35
    texts = said(speech, rid, Topic.MOMENT_SETTLED)
    assert any("35 minutes" in t for t in texts)
    assert not any("38" in t or "{" in t for t in texts)


@pytest.mark.parametrize("minutes", [None, 2.0])
def test_without_a_figure_worth_saying_no_line_names_one(
    app: MoyenaApp, minutes: float | None
) -> None:
    pol, rid = shown_moment(minutes)
    speech = speech_for(app, pol)
    assert speech.span(rid) is None
    texts = said(speech, rid, Topic.MOMENT_SETTLED)
    unnamed = [x for x in CATALOGUE[Topic.MOMENT_SETTLED] if "{span}" not in x.text]
    assert texts <= {render(x, Durations(span=None), "Editor") for x in unnamed}
    assert len(texts) >= 4


@pytest.mark.parametrize(
    ("seconds", "late"), [(None, None), (60.0, None), (25 * 60.0, 25), (100 * 60.0, 90)]
)
@pytest.mark.parametrize("topic", [Topic.FOLLOW_UP, Topic.MOMENT_LONG_STRETCH])
def test_a_late_follow_up_says_how_late_it_is(
    app: MoyenaApp,
    monkeypatch: pytest.MonkeyPatch,
    topic: Topic,
    seconds: float | None,
    late: int | None,
) -> None:
    pol, rid = shown_moment(None)
    speech = speech_for(app, pol)
    context = LateContext(EDITOR, False, seconds)
    monkeypatch.setattr(type(pol), "speech_context", lambda _self, _rid: context)
    assert speech.late(rid) == late
    texts = said(speech, rid, topic)
    if late is None:
        assert not texts & {render(x, Durations(late=25)) for x in LATE_LINES[topic]}
    else:
        assert texts == {render(x, Durations(late=late)) for x in LATE_LINES[topic]}


def test_without_the_late_hook_a_follow_up_has_its_ordinary_words(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    @dataclass(frozen=True, slots=True)
    class Bare:
        app: AppIdentity | None
        generic_names: bool
        minutes: float | None = None

    pol, rid = shown_moment(None)
    speech = speech_for(app, pol)
    context = pol.speech_context(rid)
    assert isinstance(context, SpeechContext) and speech.late(rid) is None
    monkeypatch.setattr(type(pol), "speech_context", lambda _self, _rid: Bare(EDITOR, False))
    assert speech.late(rid) is None and speech.late(None) is None
    assert said(speech, rid, Topic.FOLLOW_UP) <= {x.text for x in CATALOGUE[Topic.FOLLOW_UP]}


def test_the_buttons_and_the_answer_say_the_configured_time(app: MoyenaApp) -> None:
    config = PolicyConfig(startup_hold=False, remind_later=25 * 60.0, do_not_disturb=120 * 60.0)
    pol, rid = shown_moment(20.0, config=config)
    speech = speech_for(app, pol)
    offers = [Reply.REMIND_IN_A_BIT in x.replies for x in CATALOGUE[Topic.MOMENT_LONG_STRETCH]]
    assert any(offers)
    labels: set[str] = set()
    for _ in range(len(offers)):
        speech.present(
            BehaviourDecision(
                DecisionKind.CONTEXT, "t", 0.0, request_id=rid, topic=Topic.MOMENT_LONG_STRETCH
            )
        )
        labels |= {c.label for c in speech.bubble.chips}
        assert len(speech.bubble.chips) == 3
        speech.hide()
    assert "Ask me in 25 min" in labels and "Ask me in 10 min" not in labels
    pol._turned_down.add(Topic.MOMENT_SETTLED)
    pol._session_quiet.add(EDITOR.bundle_id)  # no app left to make quiet: quiet for a while
    speech.present(
        BehaviourDecision(
            DecisionKind.CONTEXT, "t", 0.0, request_id=rid, topic=Topic.MOMENT_SETTLED
        )
    )
    assert speech.bubble.chips[-1].label == "Quiet for 2 hours"


# -- the menu --------------------------------------------------------------------------


def test_quiet_time_starts_and_ends_from_the_menu(app: MoyenaApp) -> None:
    app._refresh_menu()
    start, end = app.menu.start_dnd_action, app.menu.end_dnd_action
    assert start is not None and end is not None
    assert start.text() == "Quiet for an hour" and start.isEnabled() and not end.isEnabled()
    policy = app.state.engine.policy
    req = policy.start_conversation(time.monotonic())
    assert req is not None
    app.bus.publish(BehaviourDecided(req))
    start.trigger()
    assert app.speech.spoken is None  # what she was saying goes at once
    assert policy.do_not_disturb_left(time.monotonic()) > 59 * 60
    assert not start.isEnabled() and end.isEnabled()
    assert app.check_in_status().startswith("Quiet time:")
    end.trigger()
    assert policy.do_not_disturb_left(time.monotonic()) == 0
    assert start.isEnabled() and not end.isEnabled()


def test_every_lasting_silencer_has_a_place_in_the_menu(app: MoyenaApp) -> None:
    """None of them has to be on a bubble, so each must be here."""
    menu = app.menu
    assert menu.start_dnd_action is not None  # Reply.DONT_DISTURB
    assert menu.stop_recall_action is not None  # Reply.NO_RECALL
    assert not menu.stop_recall_action.isEnabled()  # memory is off: nothing to stop
    assert menu.mark_quiet_action.text() == "Keep Quiet in the Current App"  # Reply.QUIET_HERE
