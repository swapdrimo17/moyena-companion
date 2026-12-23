"""Three buttons, never four: two real answers and one way out, on every bubble.

Through the policy (``BehaviourPolicy.offerable``), over every line of every
topic, its late lines and the recollections, in every interaction mode and
every state that decides what can be kept: an app that can be made quiet or
none, quiet mode or Don't disturb on, follow-ups and reminders used up, memory
that can keep a "No look-backs" or not, and the topic turned down before or
not. The way out is "Not now"; a lasting silencer takes that same place only
after the topic was turned down, and each can be reached from the menu too.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Iterator

import pytest

from moyena.awareness.model import (
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    InteractionMode,
    Moment,
    MomentCandidate,
)
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.dialogue.catalogue import CATALOGUE, LATE_LINES, Line
from moyena.dialogue.feedback import (
    REPLIES_FOR,
    SILENCERS,
    WAYS_OUT,
    Outcome,
    Reply,
    silencers_for,
)
from moyena.dialogue.recollections import RECOLLECTIONS
from moyena.state.policy import _MOST_REPLIES, BehaviourPolicy, PolicyConfig, _Context
from moyena.state.schema import PAUSE_TOPICS, Topic
from tests.test_dialogue_catalogue import KIND_OF
from tests.test_interaction_gate import human

EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
LINES: dict[Topic, list[Line]] = {
    topic: [
        *CATALOGUE.get(topic, ()),
        *LATE_LINES.get(topic, ()),
        *(x for lines in RECOLLECTIONS.values() for x in lines if topic is Topic.COMPANION_RECALL),
    ]
    for topic in Topic
}
LIGHT = {Reply.NOT_NOW, Reply.SKIP}


class Memory:
    """A recall source that can keep "No look-backs", or cannot."""

    def __init__(self, can_stop: bool) -> None:
        self._can_stop = can_stop

    def ready(self) -> bool:
        return True

    def can_stop(self) -> bool:
        return self._can_stop


def bubble(pol: BehaviourPolicy, topic: Topic, app: AppIdentity | None, *, chain: int = 0) -> int:
    """A bubble on ``topic`` on screen, issued as the policy issues one."""
    kind = KIND_OF[topic]
    req = pol.interactions.issue(kind, "test", ("test", 0.0), 0.0, 60.0, topic=topic.value)
    if kind in (InteractionKind.CONTEXT, InteractionKind.CONVERSATION):
        pol._keep_context(req, _Context(app=app, follow_ups=chain))
    pol.interactions.record(req.id, InteractionOutcome.DISPLAYED, 0.0)
    return req.id


def silenced(pol: BehaviourPolicy, how: str) -> None:
    if how == "quiet":
        pol.set_quiet(True, 0.0)
    elif how == "dnd":
        pol.start_do_not_disturb(0.0)


def states() -> Iterator[tuple[AppIdentity | None, str, bool, bool, bool]]:
    """The app, how she is silenced, whether re-asking is used up, whether
    memory can keep a "never", and whether the topic was turned down."""
    yes_no = (False, True)
    yield from itertools.product((EDITOR, None), ("", "quiet", "dnd"), yes_no, yes_no, yes_no)


@pytest.mark.parametrize("mode", list(InteractionMode))
@pytest.mark.parametrize("topic", list(Topic))
def test_never_more_than_three_and_always_exactly_one_way_out(
    topic: Topic, mode: InteractionMode
) -> None:
    kind = KIND_OF[topic]
    assert LINES[topic]
    for app, silence, used_up, can_stop, turned_down in states():
        pol = BehaviourPolicy(PolicyConfig(startup_hold=False, mode=mode))
        pol.set_recall_source(Memory(can_stop))
        silenced(pol, silence)
        if turned_down:
            pol._note_refusal(topic, Outcome.DECLINED)
        rid = bubble(pol, topic, app, chain=pol.config.max_reminders if used_up else 0)
        if used_up:
            pol._reminders_used = (("test", 0.0), pol.config.max_reminders)
        for line in LINES[topic]:
            shown = pol.offerable(rid, line.replies)
            state = (line.text, app is not None, silence, used_up, can_stop, turned_down, shown)
            if not line.replies:
                assert shown == (), state
                continue
            assert len(line.replies) == 3, state  # nothing is cut silently
            assert 2 <= len(shown) <= _MOST_REPLIES == 3, state
            assert len(set(shown)) == len(shown) and set(shown) <= REPLIES_FOR[kind], state
            # One way out, always there, always last; before it, answers.
            assert [r for r in shown if r in WAYS_OUT] == [shown[-1]], state
            # Only what cannot be kept is missing: asking again.
            gone = set(line.replies[:2]) - set(shown)
            assert gone <= {Reply.REMIND_LATER, Reply.REMIND_IN_A_BIT}, state
            assert not gone or used_up or silence, state
            if not turned_down:
                assert shown[-1] in LIGHT, state  # a lasting setting is never the first no
            if silence:
                assert Reply.DONT_DISTURB not in shown, state
            if app is None:
                assert Reply.QUIET_HERE not in shown, state
            if not can_stop:
                assert Reply.NO_RECALL not in shown, state
            if turned_down and not silence:
                assert shown[-1] in SILENCERS, state  # there is one for every topic
                assert shown[-1] in silencers_for(topic), state
            for reply in shown:
                assert pol.accepts(rid, reply), state


@pytest.mark.parametrize("kind", [k for k in InteractionKind if REPLIES_FOR[k]])
def test_the_cap_holds_whatever_a_line_lists(kind: InteractionKind) -> None:
    """The policy's own cap: every reply there is, in one set, still shows
    three, the last a light way out."""
    topic = next(t for t, k in KIND_OF.items() if k is kind and t is not Topic.CHECK_IN_RESUMED)
    pol = BehaviourPolicy(PolicyConfig(startup_hold=False))
    rid = bubble(pol, topic, EDITOR)
    orders: Iterable[list[Reply]] = (list(Reply), list(reversed(Reply)), sorted(Reply, key=str))
    for replies in orders:
        shown = pol.offerable(rid, replies)
        assert len(shown) == 3 and shown[-1] in LIGHT
        assert not set(shown[:2]) & WAYS_OUT
    # A set that lists only a lasting silencer gets the light refusal instead.
    assert pol.offerable(rid, (Reply.DONT_DISTURB,))[-1] in LIGHT


def test_which_silencer_takes_the_place() -> None:
    expected = {
        Topic.MOMENT_SETTLED: Reply.QUIET_HERE,
        Topic.CURIOSITY_APP: Reply.QUIET_HERE,
        Topic.COMPANION_RECALL: Reply.NO_RECALL,
        Topic.COMPANION_CHAT: Reply.DONT_DISTURB,
        Topic.CHECK_IN_ACTIVE: Reply.DONT_DISTURB,
        Topic.BREAK_SESSION: Reply.DONT_DISTURB,
        Topic.CHAT_PLAIN: Reply.DONT_DISTURB,
    }
    for topic, silencer in expected.items():
        pol = BehaviourPolicy(PolicyConfig(startup_hold=False))
        pol.set_recall_source(Memory(True))
        replies = next(x.replies for x in LINES[topic] if x.replies)
        first = bubble(pol, topic, EDITOR)
        light = pol.offerable(first, replies)
        assert light == replies
        assert pol.feedback(first, light[-1], 1.0)  # "Not now", by its button
        later = bubble(pol, topic, EDITOR)
        assert pol.offerable(later, replies) == (*replies[:2], silencer), topic
        # Only that topic: another one still has its light refusal.
        other = Topic.MOMENT_SWITCHING
        rid = bubble(pol, other, EDITOR)
        assert pol.offerable(rid, CATALOGUE[other][0].replies)[-1] is Reply.NOT_NOW
        # A real answer to it brings "Not now" back.
        answer = Reply.TAKE_BREAK if topic is Topic.BREAK_SESSION else replies[0]
        assert pol.feedback(later, answer, 2.0)
        after = bubble(pol, topic, EDITOR)
        # (Saying hi is no outcome, so in a conversation it changes nothing.)
        back = replies[-1] if answer is not Reply.JUST_SAYING_HI else silencer
        assert pol.offerable(after, replies)[-1] is back, topic


def test_leaving_it_unanswered_counts_too_but_not_during_a_pause() -> None:
    for topic, outcome in itertools.product(
        (Topic.COMPANION_CHAT, Topic.CHAT_PLAIN, Topic.MOMENT_PAUSE),
        (InteractionOutcome.COMPLETED, InteractionOutcome.DISMISSED),
    ):
        pol = BehaviourPolicy(PolicyConfig(startup_hold=False))
        replies = CATALOGUE[topic][0].replies
        assert pol.acknowledge(bubble(pol, topic, None), outcome, 5.0)
        shown = pol.offerable(bubble(pol, topic, None), replies)
        # Nobody may have been there to answer a bubble said during a pause.
        weak = topic in PAUSE_TOPICS and outcome is InteractionOutcome.COMPLETED
        assert shown[-1] is (Reply.NOT_NOW if weak else Reply.DONT_DISTURB), (topic, outcome)
    # What the user never got to see or answer is no refusal.
    pol = BehaviourPolicy(PolicyConfig(startup_hold=False))
    pol.interactions.record(
        bubble(pol, Topic.COMPANION_CHAT, None), InteractionOutcome.CANCELLED, 5.0
    )
    shown = pol.offerable(
        bubble(pol, Topic.COMPANION_CHAT, None), CATALOGUE[Topic.COMPANION_CHAT][0].replies
    )
    assert shown[-1] is Reply.NOT_NOW
    pol._note_refusal(Topic.COMPANION_CHAT, Outcome.DECLINED)
    pol.reset()  # a new session starts afresh
    assert not pol._turned_down


def test_quiet_time_from_the_menu_is_the_replys_own() -> None:
    pol = BehaviourPolicy(PolicyConfig(startup_hold=False))
    pol.apply_awareness(AwarenessSettings(enabled=True))
    pol.set_context(0.0, (MomentCandidate(Moment.SETTLED_IN, 0.0, 0.0, EDITOR, 12.0),), EDITOR)
    d = pol.decide(human(0.0))
    assert d.request_id is not None  # pending, not yet on screen
    pol.start_do_not_disturb(1.0)
    assert pol.do_not_disturb_left(1.0) == pol.config.do_not_disturb
    assert not pol.interactions.undelivered()
    assert not pol.decide(human(60.0)).proactive
    pol.end_do_not_disturb()
    assert pol.do_not_disturb_left(61.0) == 0
