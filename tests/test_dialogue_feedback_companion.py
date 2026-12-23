"""Milestone 1.1: the companionship answers through the policy, and the words
of a curiosity bubble through the speech controller.

The catalogue's own rules are in ``tests/test_dialogue_catalogue.py``. Here:
every new answer is one the policy takes on a context bubble (and only
there), reaches the feedback sink as an id, and silences nothing; and the
speech controller passes the kind of app in front to the line chooser, so a
line for one kind of app is said only for an app of that kind that may be
named.

How many replies show, and which way out, is in ``tests/test_three_replies.py``;
here is what the ways out do on her own bubbles.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.awareness.model import (
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    Moment,
    MomentCandidate,
)
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.dialogue.catalogue import (
    ACKNOWLEDGEMENTS,
    CATALOGUE,
    GENERIC_APP,
    REPLY_LABELS,
    REPLY_SETS,
    Durations,
    Line,
    LineChooser,
    Tone,
    render,
)
from moyena.dialogue.feedback import (
    OUTCOME_OF,
    SILENCERS,
    WAYS_OUT,
    FeedbackRecord,
    Outcome,
    Reply,
)
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import (
    COMPANION_TOPICS,
    BehaviourDecision,
    DecisionKind,
    Topic,
)
from moyena.ui.speech import Showing, SpeechController
from tests.conftest import FakeClock
from tests.test_interaction_gate import human
from tests.test_policy_curiosity import C, Desk, answer, config, moment, one, show

EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
PLAYER = AppIdentity("com.example.player", "Player", AppCategory.MEDIA)
FINDER = AppIdentity("com.example.finder", "Finder", AppCategory.SYSTEM)

# A recollection's lines are in tests/test_recollections.py.
WRITTEN = COMPANION_TOPICS - {Topic.COMPANION_RECALL}
COMPANION_REPLIES = frozenset(
    r
    for topic in WRITTEN
    for line in CATALOGUE[topic]
    for r in line.replies
    # Her questions' answers: not the ways out, not the deferral.
    if r not in WAYS_OUT and r is not Reply.REMIND_IN_A_BIT
)


class Kept:
    """A feedback sink that keeps what it is given, to look at."""

    def __init__(self) -> None:
        self.records: list[FeedbackRecord] = []

    def record(self, feedback: FeedbackRecord) -> None:
        self.records.append(feedback)


def context_bubble(
    front: AppIdentity | None = EDITOR, *, generic_names: bool = False
) -> tuple[BehaviourPolicy, int, Kept]:
    """A policy with one context bubble about ``front`` on screen."""
    kept = Kept()
    pol = BehaviourPolicy(PolicyConfig(startup_hold=False), feedback=kept)
    pol.apply_awareness(AwarenessSettings(enabled=True, generic_names=generic_names))
    pol.set_context(0.0, (MomentCandidate(Moment.SETTLED_IN, 0.0, 0.0, front, 12.0),), front)
    d = pol.decide(human(0.0))
    assert d.kind is DecisionKind.CONTEXT and d.request_id is not None
    assert pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, 0.0)
    return pol, d.request_id, kept


def asked(rid: int, topic: Topic) -> BehaviourDecision:
    """The same bubble with ``topic``'s words, as the policy will ask for it."""
    return BehaviourDecision(DecisionKind.CONTEXT, "t", 0.0, request_id=rid, topic=topic)


@pytest.mark.parametrize("reply", [Reply(v) for v in sorted(r.value for r in COMPANION_REPLIES)])
def test_the_policy_takes_every_companionship_answer_and_stays_as_talkative(reply: Reply) -> None:
    pol, rid, kept = context_bubble()
    assert pol.accepts(rid, reply)
    assert pol.feedback(rid, reply, 5.0)
    # The answer reaches the sink as ids only, and is taken once.
    (record,) = kept.records
    assert (record.request_id, record.kind, record.reply) == (rid, InteractionKind.CONTEXT, reply)
    assert not pol.accepts(rid, reply) and not pol.feedback(rid, reply, 6.0)
    # An answer to her question took it up; it is never a "no", and it
    # switches nothing off: no quiet time, no quiet app.
    assert OUTCOME_OF[reply] is Outcome.ACCEPTED
    assert pol.do_not_disturb_left(5.0) == 0 and not pol.quiet
    assert pol.quiet_app_for(rid) == EDITOR  # still an app she may speak in
    assert ACKNOWLEDGEMENTS[reply] and REPLY_LABELS[reply]


def test_companionship_answers_belong_to_her_own_bubbles_only() -> None:
    """A click conversation keeps its own replies: the new answers are not
    taken there, so a wrong catalogue entry could not show one."""
    pol = BehaviourPolicy(PolicyConfig(startup_hold=False))
    talk = pol.start_conversation(1.0)
    assert talk is not None and talk.request_id is not None
    pol.acknowledge(talk.request_id, InteractionOutcome.DISPLAYED, 1.0)
    for reply in COMPANION_REPLIES - {
        Reply.TELL_JOKE,
        Reply.GOING_WELL,
        Reply.SO_SO,
        Reply.BIT_TIRING,
    }:
        assert not pol.accepts(talk.request_id, reply), reply
        assert pol.offerable(talk.request_id, (reply, Reply.JUST_SAYING_HI)) == (
            Reply.JUST_SAYING_HI,
        )


def test_not_now_on_an_app_question_holds_nothing_and_quiet_here_comes_after_it() -> None:
    """The first no is always the light one: "Not now" on a question about an
    app leaves her as she was. Asked again, the same place offers "Not in this
    app", which is kept at once."""
    pol, rid, _kept = context_bubble(EDITOR)
    how = REPLY_SETS["how"]
    assert pol.offerable(rid, how) == how == (Reply.GOING_WELL, Reply.SO_SO, Reply.NOT_NOW)
    assert pol.feedback(rid, Reply.NOT_NOW, 5.0)
    assert pol.do_not_disturb_left(5.0) == 0 and pol.quiet_app_for(rid) == EDITOR
    assert Desk(pol).tick(4000.0).proactive  # she still speaks in this app
    pol, rid, _kept = context_bubble(EDITOR)
    pol._turned_down.add(Topic.MOMENT_SETTLED)
    assert pol.offerable(rid, how) == (Reply.GOING_WELL, Reply.SO_SO, Reply.QUIET_HERE)
    assert pol.feedback(rid, Reply.QUIET_HERE, 5.0)
    assert not Desk(pol).tick(4000.0).proactive  # quiet in this app at once


def test_quiet_time_on_her_own_bubble_silences_her_at_once() -> None:
    """ "Quiet for an hour" on a curiosity bubble, once she was turned down,
    is the policy's own Don't disturb: taken at once, for the whole configured
    time, with nothing new learnt and nothing kept but the reply's id."""
    kept = Kept()
    pol = BehaviourPolicy(config(C), feedback=kept)
    desk = Desk(pol)
    d = one(pol, 0.0, [moment(0.0)])
    assert d.kind is DecisionKind.CONTEXT and d.topic in WRITTEN
    rid = show(pol, d, 0.0)
    replies = REPLY_SETS["yet"]
    assert pol.offerable(rid, replies) == replies  # never the first no
    pol._turned_down.add(d.topic)
    # (An app question would offer "Not in this app" in that place instead.)
    assert pol.offerable(rid, replies)[-1] in SILENCERS
    answer(pol, rid, Reply.DONT_DISTURB, 3.0)
    assert pol.do_not_disturb_left(3.0) == pol.config.do_not_disturb > 0
    (record,) = kept.records
    assert (record.request_id, record.reply) == (rid, Reply.DONT_DISTURB)
    assert Reply.DONT_DISTURB not in OUTCOME_OF  # a preference, not an outcome
    # Not one bubble while it lasts, with the curiosity moment on offer on
    # every tick; and it is not offered a second time while it holds.
    end = 3.0 + pol.config.do_not_disturb
    assert desk.run(4.0, end - 1.0, step=7.0) == []
    assert pol.do_not_disturb_left(end - 1.0) > 0
    talk = pol.start_conversation(end - 600.0)  # a click is still answered
    assert talk is not None and talk.request_id is not None
    show(pol, talk, end - 600.0)
    assert talk.topic is not None
    pol._turned_down.add(talk.topic)
    assert Reply.DONT_DISTURB not in pol.offerable(talk.request_id, replies)
    # When it is over she may speak again.
    assert pol.do_not_disturb_left(end + 1.0) == 0
    assert desk.run(end + 1.0, end + 3600.0) != []


# -- the speech controller ---------------------------------------------------------


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    a.overlay.place(None)
    a.overlay.show()
    yield a
    a.speech.shutdown()


def speech_for(
    app: MoyenaApp, policy: BehaviourPolicy, chooser: LineChooser | None = None
) -> SpeechController:
    return SpeechController(
        app.bus,
        app.model,
        policy,
        app.overlay,
        app.renderer,
        chooser=chooser or LineChooser(seed=4),
        clock=FakeClock(0.0),
    )


def said(speech: SpeechController, decision: BehaviourDecision, times: int) -> list[str]:
    texts = []
    for _ in range(times):
        speech.present(decision)
        assert speech.spoken is not None and speech.spoken.showing is Showing.OFFER
        texts.append(speech.spoken.text)
        speech.hide()
    return texts


def _rendered(lines: list[Line], app: str) -> set[str]:
    # (The moment's own 12 minutes, as a line says them.)
    return {render(x, Durations(span=10), app) for x in lines}


def _app_lines(category: AppCategory | None) -> tuple[list[Line], list[Line]]:
    """The app question's lines for ``category`` and the ones for any app
    (no nudge: nothing was snoozed; none for an hour: this chooser has no
    clock)."""
    lines = [x for x in CATALOGUE[Topic.CURIOSITY_APP] if x.tone is not Tone.NUDGE and not x.hours]
    return (
        [x for x in lines if category in x.categories],
        [x for x in lines if not x.categories],
    )


@pytest.mark.parametrize(
    ("front", "generic", "name"),
    [(EDITOR, False, "Editor"), (PLAYER, False, "Player"), (EDITOR, True, "your editor")],
    ids=["code", "media", "generic wording"],
)
def test_a_curiosity_bubble_leans_on_the_kind_of_app_in_front(
    app: MoyenaApp, front: AppIdentity, generic: bool, name: str
) -> None:
    pol, rid, _kept = context_bubble(front, generic_names=generic)
    speech = speech_for(app, pol)
    fits, any_app = _app_lines(front.category)
    assert fits and GENERIC_APP[front.category] in ("your editor", "the player")
    texts = said(speech, asked(rid, Topic.CURIOSITY_APP), 30)
    # The lines for this kind of app first, then all of them in turn; never
    # a line for another kind of app.
    assert set(texts[: len(fits)]) == _rendered(fits, name)
    assert set(texts) == _rendered(fits + any_app, name)
    assert all(a != b for a, b in itertools.pairwise(texts))
    assert all(text.endswith("?") for text in texts)  # the kind of app is only asked about


def test_a_curiosity_bubble_about_no_particular_kind_of_app_fits_every_app(
    app: MoyenaApp,
) -> None:
    # An app of no particular kind: only the lines that fit every app.
    pol, rid, _kept = context_bubble(FINDER)
    speech = speech_for(app, pol)
    _fits, any_app = _app_lines(None)
    texts = said(speech, asked(rid, Topic.CURIOSITY_APP), 20)
    assert set(texts) == _rendered(any_app, "Finder")
    # No app that may be named: no kind either, and no app in the words.
    pol, rid, _kept = context_bubble(None)
    speech = speech_for(app, pol)
    assert speech.app_category(rid, Topic.CURIOSITY_APP) is None
    unnamed = [x for x in any_app if "{app}" not in x.text]
    texts = said(speech, asked(rid, Topic.CURIOSITY_APP), 20)
    assert set(texts) == _rendered(unnamed, "") and len(unnamed) >= 2


def test_the_kind_of_app_is_passed_only_where_a_line_can_use_it(app: MoyenaApp) -> None:
    """Every other topic is chosen exactly as before: no category reaches the
    chooser, so one written before the kinds of app still works."""
    calls: list[tuple[Topic, AppCategory | None]] = []

    class Noting(LineChooser):
        def choose(
            self,
            topic: Topic,
            leave_out: frozenset[str] = frozenset(),
            *,
            break_mentions: bool = True,
            category: AppCategory | None = None,
        ) -> Line:
            calls.append((topic, category))
            return super().choose(
                topic, leave_out, break_mentions=break_mentions, category=category
            )

    pol, rid, _kept = context_bubble(EDITOR)
    speech = speech_for(app, pol, Noting(seed=4))
    assert speech.app_category(rid, Topic.CURIOSITY_APP) is AppCategory.CODE
    for topic in (Topic.CURIOSITY_APP, Topic.MOMENT_SETTLED, Topic.COMPANION_CHAT):
        speech.present(asked(rid, topic))
        speech.hide()
    assert calls == [
        (Topic.CURIOSITY_APP, AppCategory.CODE),
        (Topic.MOMENT_SETTLED, None),
        (Topic.COMPANION_CHAT, None),
    ]


def test_a_cheer_shows_no_answers_and_only_needs_reading_time(app: MoyenaApp) -> None:
    pol, rid, _kept = context_bubble(EDITOR)
    speech = speech_for(app, pol)
    cheers = {x.text for x in CATALOGUE[Topic.COMPANION_CHEER]}
    for _ in range(len(cheers)):
        speech.present(asked(rid, Topic.COMPANION_CHEER))
        spoken = speech.spoken
        assert spoken is not None and spoken.showing is Showing.OFFER
        assert spoken.text in cheers and spoken.replies == ()
        assert "Editor" not in spoken.text and "?" not in spoken.text
        assert speech.bubble.timer_active  # it closes by itself: nothing to answer
        speech.hide()


def test_nag_words_on_another_moment_count_as_a_break_mention(app: MoyenaApp) -> None:
    """Every nag line is break-themed. Shown for a request that is not the
    gentle nag itself (here a settled-in moment), its words count as a break
    mention like any other break-themed line. The nag's own spacing, which
    leaves the break offers alone, is tested with the policy."""
    kept = Kept()
    pol = BehaviourPolicy(PolicyConfig(startup_hold=False, session_reminder=True), feedback=kept)
    pol.apply_awareness(AwarenessSettings(enabled=True))
    pol.set_context(0.0, (MomentCandidate(Moment.SETTLED_IN, 0.0, 0.0, EDITOR, 12.0),), EDITOR)
    d = pol.decide(human(0.0))
    assert d.kind is DecisionKind.CONTEXT and d.request_id is not None
    assert pol.break_mention_allowed(0.0)
    speech = speech_for(app, pol)
    speech.present(asked(d.request_id, Topic.COMPANION_NUDGE))
    spoken = speech.spoken
    assert spoken is not None and spoken.text in {x.text for x in CATALOGUE[Topic.COMPANION_NUDGE]}
    assert spoken.replies == (
        Reply.GOOD_IDEA,
        Reply.JUST_DID,
        Reply.NOT_NOW,
    )
    assert pol.acknowledge(d.request_id, InteractionOutcome.DISPLAYED, 0.0)
    assert not pol.break_mention_allowed(1.0)  # the shared spacing started
