"""Milestone 2: the recorders for answers and preferences.

An answer the user clicked becomes one ``AnswerRecorded``; a preference they
stated or a setting they changed becomes a ``PreferenceStated`` or a
``SettingChanged``. A bubble that was not answered becomes nothing at all.
The recorders talk to a ``MemoryPort`` and to nothing else: here it is a
small fake that keeps what it is handed and notes every call made on it.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from moyena.awareness.model import AppCategory, AppIdentity, InteractionMode, Moment
from moyena.character.interactions import CHARACTER_OUTCOMES, InteractionKind, InteractionOutcome
from moyena.config import Config
from moyena.dialogue.feedback import (
    OUTCOME_OF,
    REPLIES_FOR,
    FeedbackRecord,
    FeedbackSink,
    Outcome,
    OutcomeSink,
    Reply,
)
from moyena.memory import answers as mod
from moyena.memory import vocab
from moyena.memory.answers import AnswerRecorder, PreferenceRecorder, episode_facts
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    ForgetEverything,
    ForgetScope,
    MemoryEvent,
    MemoryPort,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    NullMemory,
    OnDone,
    OnResult,
    PreferenceKey,
    PreferenceStated,
    QueryResult,
    SettingChanged,
)
from moyena.state.policy import FREQUENCIES, BehaviourPolicy
from moyena.state.schema import Topic
from tests.test_interaction_gate import answer, config, human, moment, show

NOON_UTC = 1_797_422_400  # 2026-12-16 12:00:00 UTC
EASTERN = -300
POLICY_VERSION = 7
EDITOR = ("com.example.editor", AppCategory.CODE.value)
CANARY = "com.zzcanary.private"
WORDS = "Hello there ZZWORDS"  # free text: never a value memory takes

TOPIC_OF_KIND = {
    InteractionKind.CHECK_IN: Topic.CHECK_IN_ACTIVE,
    InteractionKind.SUGGEST_BREAK: Topic.BREAK_SESSION,
    InteractionKind.CONTEXT: Topic.MOMENT_SETTLED,
    InteractionKind.CONVERSATION: Topic.CHAT_PLAIN,
}


# A topic of the kind that shares its stored name with no other.
OWN_TOPIC_OF_KIND = {
    InteractionKind.SUGGEST_BREAK: Topic.BREAK_REMINDER,
    InteractionKind.CONVERSATION: Topic.CHAT_STRETCH,
}


class FakePort:
    """A ``MemoryPort`` that keeps what it is handed. ``calls`` names every
    call made on it, and every read of anything but ``state``. Like the real
    service, it has a stated preference in force the moment it is stated."""

    def __init__(self, state: MemoryState = MemoryState.ON) -> None:
        self.current = state
        self.events: list[MemoryEvent] = []
        self.calls: list[str] = []
        self.preferences: dict[PreferenceKey, str] = {}
        self.listeners: list[Callable[[ForgetScope], None]] = []

    @property
    def state(self) -> MemoryState:
        return self.current

    @property
    def generation(self) -> int:
        self.calls.append("generation")
        return 1

    @property
    def preferences_loaded(self) -> bool:
        self.calls.append("preferences_loaded")
        return True

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        self.calls.append("stated_preferences")
        return dict(self.preferences)

    def submit(self, event: MemoryEvent) -> None:
        self.calls.append("submit")
        self.events.append(event)
        if isinstance(event, PreferenceStated):
            key = PreferenceKey(event.subject_kind, event.attribute, event.topic, event.bundle_id)
            self.preferences[key] = event.value

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        self.calls.append("forget")
        for listener in list(self.listeners):
            listener(scope)

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        self.calls.append("sync_private_apps")

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        self.calls.append("add_forget_listener")
        self.listeners.append(listener)

    def tick(self, wall: float, monotonic: float) -> None:
        self.calls.append("tick")

    def flush(self) -> None:
        self.calls.append("flush")

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        self.calls.append("query")
        on_result(QueryResult(generation=1, ok=False))

    def export(self, path: Path, on_done: OnDone) -> None:
        self.calls.append("export")

    def close(self, timeout_s: float = 2.0) -> None:
        self.calls.append("close")

    @property
    def answers(self) -> list[AnswerRecorded]:
        return [e for e in self.events if isinstance(e, AnswerRecorded)]

    @property
    def changes(self) -> list[SettingChanged]:
        return [e for e in self.events if isinstance(e, SettingChanged)]


class World:
    """What is true at the moment of a click, as the app would say it."""

    def __init__(self) -> None:
        self.now = float(NOON_UTC)
        self.mode = "balanced"
        self.apps_on = False
        self.front: tuple[str, str] | None = EDITOR
        self.sitting: tuple[int, int] | None = (3, 42)
        self.asked: list[str] = []

    def wall(self) -> float:
        self.asked.append("wall")
        return self.now

    def utc_offset_min(self) -> int:
        self.asked.append("utc_offset_min")
        return EASTERN

    def mode_now(self) -> str:
        self.asked.append("mode")
        return self.mode

    def apps(self) -> bool:
        self.asked.append("apps_on")
        return self.apps_on

    def front_app(self) -> tuple[str, str] | None:
        self.asked.append("front_app")
        return self.front

    def sitting_now(self) -> tuple[int, int] | None:
        self.asked.append("sitting")
        return self.sitting


def recorder(
    port: MemoryPort, world: World, episode: Callable[[int], str | None] | None = None
) -> AnswerRecorder:
    return AnswerRecorder(
        port,
        wall=world.wall,
        utc_offset_min=world.utc_offset_min,
        mode=world.mode_now,
        apps_on=world.apps,
        front_app=world.front_app,
        sitting=world.sitting_now,
        policy_version=POLICY_VERSION,
        episode=episode,
    )


@pytest.fixture
def port() -> FakePort:
    return FakePort()


@pytest.fixture
def world() -> World:
    return World()


def kind_of(reply: Reply) -> InteractionKind:
    """A kind of bubble that offers ``reply``."""
    return next(kind for kind in TOPIC_OF_KIND if reply in REPLIES_FOR[kind])


def click(
    request_id: int,
    reply: Reply,
    topic: Topic | None = None,
    kind: InteractionKind | None = None,
) -> FeedbackRecord:
    kind = kind or kind_of(reply)
    return FeedbackRecord(12.5, request_id, kind, (topic or TOPIC_OF_KIND[kind]).value, reply)


# -- the fake, and the sinks -------------------------------------------------------


def test_the_fake_is_a_memory_port() -> None:
    fake: MemoryPort = FakePort()  # structurally (mypy checks this line)
    assert fake.state is MemoryState.ON


def test_it_is_both_sinks_the_policy_takes(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    sink: FeedbackSink = rec  # structurally (mypy checks this line)
    assert callable(sink.record)
    assert isinstance(rec, OutcomeSink)


# -- every answer becomes one row ----------------------------------------------------


def test_every_reply_can_be_offered_by_some_bubble() -> None:
    assert all(any(r in REPLIES_FOR[k] for k in TOPIC_OF_KIND) for r in Reply)


# The answers to her one offer of memory, made only while memory is off.
OFFER = (Reply.SHOW_ME_HOW, Reply.NEVER_MIND)
STORED = [r for r in Reply if r not in OFFER]


@pytest.mark.parametrize("reply", OFFER, ids=lambda r: r.value)
def test_an_answer_to_the_offer_of_memory_is_never_a_row(
    reply: Reply, port: FakePort, world: World
) -> None:
    rec = recorder(port, world)
    kind = InteractionKind.CONVERSATION
    rec.record(click(5, reply, TOPIC_OF_KIND[kind], kind))
    assert port.answers == [] and "submit" not in port.calls


@pytest.mark.parametrize("reply", STORED, ids=lambda r: r.value)
def test_every_answer_becomes_one_row_with_what_was_known_at_the_click(
    reply: Reply, port: FakePort, world: World
) -> None:
    kind = kind_of(reply)
    world.now = NOON_UTC + 0.4
    recorder(port, world).record(click(5, reply))
    assert port.calls.count("submit") == 1
    (got,) = port.answers
    assert got.reply == reply.value and got.reply in vocab.REPLIES
    assert got.kind == kind.value and got.kind in vocab.KINDS
    assert got.topic == vocab.storable_topic(TOPIC_OF_KIND[kind])
    assert got.started_by == ("user" if kind is InteractionKind.CONVERSATION else "moyena")
    assert got.mode == "balanced"
    assert got.policy_version == POLICY_VERSION
    assert (got.span.from_at, got.span.to_at) == (NOON_UTC, NOON_UTC)  # the wall clock, whole
    assert got.span.utc_offset_min == EASTERN
    assert got.span.day == memory_day(NOON_UTC, EASTERN) == "2026-12-16"
    assert (got.sitting_key, got.sitting_min) == (3, 42)
    assert got.thread_id > 0
    assert (got.moment, got.line_id, got.bundle_id, got.app_category) == (None, None, None, None)


@pytest.mark.parametrize(
    "reply",
    [Reply.DONT_DISTURB, Reply.QUIET_HERE, Reply.JUST_SAYING_HI, Reply.WHAT_DO_YOU_KNOW],
    ids=lambda r: r.value,
)
def test_an_answer_with_no_outcome_is_still_a_row(
    reply: Reply, port: FakePort, world: World
) -> None:
    assert reply not in OUTCOME_OF and vocab.outcome_of(reply.value) is None
    assert recorder(port, world).answered(click(1, reply))
    assert [a.reply for a in port.answers] == [reply.value]


def test_an_answer_in_a_conversation_the_user_opened_is_a_row(port: FakePort, world: World) -> None:
    """The reply counts leave conversations out; memory keeps the answer."""
    rec = recorder(port, world)
    rec.record(click(4, Reply.GOING_WELL, Topic.CHAT_PAUSE, InteractionKind.CONVERSATION))
    (got,) = port.answers
    assert (got.kind, got.topic, got.started_by) == ("conversation", "chat_pause", "user")


def test_the_time_is_the_wall_clock_at_the_click_not_the_records_monotonic_one(
    port: FakePort, world: World
) -> None:
    world.now = NOON_UTC + 15 * 3600  # 22:00 local: still the same memory day
    recorder(port, world).record(click(1, Reply.SURE))
    world.now = NOON_UTC + 20 * 3600  # 03:00 local: the memory day has not turned yet
    recorder(port, world).record(click(2, Reply.SURE))
    world.now = NOON_UTC + 21 * 3600  # 04:00 local: it has
    recorder(port, world).record(click(3, Reply.SURE))
    assert [a.span.day for a in port.answers] == ["2026-12-16", "2026-12-16", "2026-12-17"]
    assert all(a.span.from_at != 12 for a in port.answers)


def test_the_mode_is_the_one_in_force_at_the_click(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    for request_id, mode in enumerate(sorted(vocab.MODES), start=1):
        world.mode = mode
        rec.record(click(request_id, Reply.SURE))
    assert [a.mode for a in port.answers] == sorted(vocab.MODES)
    assert {m.value for m in InteractionMode} == vocab.MODES


def test_the_moment_and_the_line_are_kept_when_the_caller_knows_them(
    port: FakePort, world: World
) -> None:
    rec = recorder(port, world)
    assert rec.answered(
        click(1, Reply.SURE, Topic.MOMENT_LONG_STRETCH),
        moment=Moment.LONG_STRETCH,
        line_id="long_stretch_3",
    )
    (got,) = port.answers
    assert (got.moment, got.line_id) == ("long_stretch", "long_stretch_3")
    assert got.moment in vocab.MOMENTS


def test_a_sitting_that_is_not_known_is_stored_as_missing(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    world.sitting = None
    rec.record(click(1, Reply.SURE))
    world.sitting = (-1, 4)  # not a sitting's key
    rec.record(click(2, Reply.SURE))
    assert [(a.sitting_key, a.sitting_min) for a in port.answers] == [(None, None), (None, None)]


# -- nothing from the camera ----------------------------------------------------------


@pytest.mark.parametrize(
    ("topic", "kind", "reply"),
    [
        (Topic.BREAK_FATIGUE, InteractionKind.SUGGEST_BREAK, Reply.TAKE_BREAK),
        (Topic.CHAT_PRESENT, InteractionKind.CONVERSATION, Reply.GOING_WELL),
    ],
    ids=lambda v: getattr(v, "value", str(v)),
)
def test_a_topic_that_exists_because_of_the_camera_is_stored_as_the_plain_one(
    topic: Topic, kind: InteractionKind, reply: Reply, port: FakePort, world: World
) -> None:
    recorder(port, world).record(click(1, reply, topic, kind))
    (got,) = port.answers
    assert got.topic == vocab.storable_topic(topic) != topic.value
    assert got.topic in vocab.PLAIN_TOPICS
    assert topic.value not in repr(got)


@pytest.mark.parametrize("topic", list(Topic), ids=lambda t: t.value)
def test_whatever_the_topic_what_is_stored_is_from_the_storable_list(
    topic: Topic, port: FakePort, world: World
) -> None:
    # Under a name two topics share only an answer both of them offer is
    # stored (and a greeting offers none); under its own name, any answer.
    shared = vocab.SHARED_TOPIC_REPLIES.get(vocab.storable_topic(topic))
    replies = [Reply.SURE] if shared is None else [Reply(r) for r in sorted(shared)[:1]]
    rec = recorder(port, world)
    rec.record(click(1, Reply.SURE, topic, InteractionKind.CONTEXT))
    if shared is not None:
        assert port.answers == [] and rec.left_out == 1  # not an answer of both twins
        for reply in replies:
            rec.record(click(2, reply, topic, InteractionKind.CONTEXT))
    if not replies:
        assert port.answers == []
        return
    (got,) = port.answers
    assert got.topic == vocab.storable_topic(topic)
    assert got.topic in vocab.TOPICS


def test_a_break_offers_episode_is_never_read(port: FakePort, world: World) -> None:
    """The policy's episode key of a break offer can say that tiredness seen
    by the camera prompted it. Only a follow-up and a moment are read."""
    assert episode_facts("fatigue") == (None, None)
    assert episode_facts("session") == (None, None)
    assert episode_facts(None) == (None, None)
    assert episode_facts("moment:zznotamoment") == (None, None)
    rec = recorder(port, world, episode=lambda _rid: "fatigue")
    rec.record(click(1, Reply.TAKE_BREAK, Topic.BREAK_FATIGUE))
    (got,) = port.answers
    assert "fatigue" not in repr(got)
    assert (got.started_by, got.moment) == ("moyena", None)


# -- the app in front: only with app memory on --------------------------------------------


def test_no_app_while_app_memory_is_off_and_it_is_not_even_asked(
    port: FakePort, world: World
) -> None:
    world.apps_on = False
    recorder(port, world).record(click(1, Reply.SURE))
    (got,) = port.answers
    assert (got.bundle_id, got.app_category) == (None, None)
    assert "front_app" not in world.asked
    assert "com.example" not in repr(port.events)


def test_the_app_in_front_is_kept_with_app_memory_on(port: FakePort, world: World) -> None:
    world.apps_on = True
    recorder(port, world).record(click(1, Reply.SURE))
    (got,) = port.answers
    assert (got.bundle_id, got.app_category) == EDITOR
    assert got.app_category in vocab.APP_CATEGORIES


def test_no_app_when_none_may_be_named(port: FakePort, world: World) -> None:
    """``front_app`` says None for a private app, for none, for one unread."""
    world.apps_on = True
    world.front = None
    recorder(port, world).record(click(1, Reply.SURE))
    (got,) = port.answers
    assert (got.bundle_id, got.app_category) == (None, None)


def test_an_app_that_does_not_fit_is_left_out_and_the_answer_is_kept(
    port: FakePort, world: World
) -> None:
    world.apps_on = True
    rec = recorder(port, world)
    world.front = ("An App With A Name", AppCategory.CODE.value)
    rec.record(click(1, Reply.SURE))
    world.front = ("com.example.editor", "zznotacategory")
    rec.record(click(2, Reply.SURE))
    world.front = (" Com.Example.Editor ", AppCategory.CODE.value)  # told apart ignoring case
    rec.record(click(3, Reply.SURE))
    assert [(a.bundle_id, a.app_category) for a in port.answers] == [
        (None, None),
        (None, None),
        EDITOR,
    ]
    assert (rec.apps_left_out, rec.refused) == (2, 0)


# -- threads ---------------------------------------------------------------------------


def test_each_bubble_of_hers_is_a_thread_of_its_own(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    for request_id in (1, 2, 3):
        rec.record(click(request_id, Reply.SURE))
    assert len({a.thread_id for a in port.answers}) == 3


def test_a_bubble_and_the_follow_up_the_user_asked_for_are_one_thread(
    port: FakePort, world: World
) -> None:
    rec = recorder(port, world)
    rec.record(click(4, Reply.REMIND_IN_A_BIT, Topic.MOMENT_LONG_STRETCH))
    rec.record(click(5, Reply.GOING_WELL, Topic.MOMENT_SETTLED))  # another bubble of hers
    rec.answered(click(9, Reply.SURE, Topic.MOMENT_LONG_STRETCH), started_by="follow_up")
    first, other, follow_up = port.answers
    assert follow_up.thread_id == first.thread_id != other.thread_id
    assert [a.started_by for a in port.answers] == ["moyena", "moyena", "follow_up"]


def test_a_chain_of_follow_ups_stays_one_thread_and_ends_when_it_is_answered(
    port: FakePort, world: World
) -> None:
    rec = recorder(port, world)
    rec.record(click(1, Reply.REMIND_IN_A_BIT, Topic.MOMENT_PAUSE))
    rec.answered(click(2, Reply.REMIND_IN_A_BIT, Topic.MOMENT_PAUSE), started_by="follow_up")
    rec.answered(click(3, Reply.STILL_WORKING, Topic.MOMENT_PAUSE), started_by="follow_up")
    # Nothing was asked for after that: a later follow-up is not of this thread.
    rec.answered(click(4, Reply.SURE, Topic.MOMENT_PAUSE), started_by="follow_up")
    one, two, three, later = (a.thread_id for a in port.answers)
    assert one == two == three != later


def test_a_conversation_and_its_follow_up_are_one_thread(port: FakePort, world: World) -> None:
    """The follow-up of a conversation has a topic of its own, so the plain
    sink knows it for one without being told."""
    rec = recorder(port, world)
    rec.record(click(6, Reply.REMIND_IN_A_BIT, Topic.CHAT_STRETCH, InteractionKind.CONVERSATION))
    rec.record(click(8, Reply.GOING_WELL, Topic.FOLLOW_UP, InteractionKind.CONTEXT))
    opened, follow_up = port.answers
    assert (opened.started_by, follow_up.started_by) == ("user", "follow_up")
    assert opened.thread_id == follow_up.thread_id


def test_two_conversations_are_two_threads(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    rec.record(click(1, Reply.GOING_WELL, Topic.CHAT_PLAIN, InteractionKind.CONVERSATION))
    rec.record(click(2, Reply.TELL_JOKE, Topic.CHAT_PLAIN, InteractionKind.CONVERSATION))
    first, second = port.answers
    assert first.thread_id != second.thread_id


def test_a_break_offer_and_the_reminder_asked_for_are_one_thread(
    port: FakePort, world: World
) -> None:
    rec = recorder(port, world)
    rec.record(click(2, Reply.REMIND_LATER, Topic.BREAK_SESSION))
    rec.record(click(3, Reply.REMIND_IN_A_BIT, Topic.MOMENT_PAUSE))  # asked of another bubble
    rec.record(click(5, Reply.TAKE_BREAK, Topic.BREAK_REMINDER))
    offer, other, reminder = port.answers
    assert reminder.started_by == "follow_up"
    assert reminder.thread_id == offer.thread_id != other.thread_id


def test_the_caller_may_say_which_bubble_a_follow_up_follows(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    rec.record(click(1, Reply.REMIND_IN_A_BIT, Topic.MOMENT_PAUSE))
    rec.record(click(2, Reply.REMIND_IN_A_BIT, Topic.MOMENT_SETTLED))
    rec.answered(click(3, Reply.SURE, Topic.MOMENT_PAUSE), started_by="follow_up", follows=1)
    first, second, follow_up = port.answers
    assert follow_up.thread_id == first.thread_id != second.thread_id


def test_a_follow_up_of_an_answer_memory_never_saw_starts_a_thread(
    port: FakePort, world: World
) -> None:
    rec = recorder(port, world)
    rec.record(click(1, Reply.REMIND_IN_A_BIT, Topic.MOMENT_PAUSE))
    port.current = MemoryState.PAUSED
    rec.record(click(2, Reply.REMIND_IN_A_BIT, Topic.MOMENT_SETTLED))  # not recorded
    port.current = MemoryState.ON
    rec.answered(click(3, Reply.SURE, Topic.MOMENT_SETTLED), started_by="follow_up")
    first, follow_up = port.answers
    assert follow_up.thread_id != first.thread_id


def test_one_answer_per_bubble_the_first_report_stands(port: FakePort, world: World) -> None:
    """So the policy may call ``answered`` and also hold the recorder as its sink."""
    rec = recorder(port, world)
    feedback = click(1, Reply.SURE, Topic.MOMENT_LONG_STRETCH)
    assert rec.answered(feedback, moment=Moment.LONG_STRETCH)
    rec.record(feedback)
    assert not rec.answered(feedback)
    assert [a.moment for a in port.answers] == ["long_stretch"]
    assert rec.refused == 0


def test_a_threads_number_is_not_the_request_id(port: FakePort, world: World) -> None:
    """Request ids count every bubble she asked for and start again at 1 with
    each launch: stored, their gaps would say how many went unanswered, and
    two launches would share numbers."""
    rec = recorder(port, world)
    again = recorder(port, world)  # the next launch
    for request_id in (3, 40, 41):
        rec.record(click(request_id, Reply.SURE))
        again.record(click(request_id, Reply.SURE))
    threads = [a.thread_id for a in port.answers]
    assert len(set(threads)) == 6
    assert all(t > 1000 for t in threads)
    assert all(0 < t < 2**53 for t in threads)  # exact in JSON
    assert sorted(threads) != threads or sorted(threads, reverse=True) != threads


def test_the_threads_it_remembers_are_bounded(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    for request_id in range(1, 4 * mod.THREADS_KEPT):
        rec.record(click(request_id, Reply.SURE))
    assert len(rec._threads) == mod.THREADS_KEPT
    assert len(port.answers) == 4 * mod.THREADS_KEPT - 1


def test_forgetting_ends_the_threads_it_remembers(port: FakePort, world: World) -> None:
    rec = recorder(port, world)
    rec.record(click(1, Reply.REMIND_IN_A_BIT, Topic.MOMENT_PAUSE))
    port.forget(ForgetEverything())
    rec.answered(click(2, Reply.SURE, Topic.MOMENT_PAUSE), started_by="follow_up")
    before, after = port.answers
    assert after.thread_id != before.thread_id
    assert port.calls.count("add_forget_listener") == 1


# -- with the real policy ----------------------------------------------------------------


def with_policy(port: FakePort, world: World) -> tuple[BehaviourPolicy, AnswerRecorder]:
    """The recorder as the real policy's sink, told each request's episode."""
    holder: list[BehaviourPolicy] = []

    def episode(request_id: int) -> str | None:
        req = holder[0].interactions.get(request_id)
        return None if req is None else req.episode[0]

    rec = recorder(port, world, episode)
    pol = BehaviourPolicy(config(InteractionMode.COMPANION), feedback=rec)
    holder.append(pol)
    return pol, rec


def shown_moment(pol: BehaviourPolicy, t: float = 0.0, which: Moment = Moment.SETTLED_IN) -> int:
    pol.set_context(t, (moment(t, which),), None)
    return show(pol, pol.decide(human(t)), t)


# Everything the character may report about a bubble once it has taken it on.
REPORTS: list[InteractionOutcome] = [
    o
    for o in InteractionOutcome
    if o in CHARACTER_OUTCOMES
    and o not in (InteractionOutcome.ACCEPTED, InteractionOutcome.DISPLAYED)
]


@pytest.mark.parametrize("outcome", REPORTS, ids=lambda o: o.value)
def test_a_bubble_that_was_not_answered_leaves_nothing(
    outcome: InteractionOutcome, port: FakePort, world: World
) -> None:
    """Left until it timed out (completed), closed with a click on its words
    (dismissed), cut off (interrupted), withdrawn (cancelled), turned away
    (rejected): none is an answer. Nor is the bubble's own report that an
    option was clicked: the answer is what the policy then records."""
    pol, rec = with_policy(port, world)
    if outcome is InteractionOutcome.REJECTED:  # she was busy: it was never shown
        pol.set_context(0.0, (moment(0.0),), None)
        asked = pol.decide(human(0.0)).request_id
        assert asked is not None
        rid = asked
    else:
        rid = shown_moment(pol)
    assert pol.acknowledge(rid, outcome, 2.0)
    assert port.events == [] and port.calls == []
    assert world.asked == []
    assert (rec.refused, rec.apps_left_out, len(rec._threads)) == (0, 0, 0)


def test_a_bubble_that_was_read_and_asked_nothing_leaves_nothing(
    port: FakePort, world: World
) -> None:
    pol, _rec = with_policy(port, world)
    req = pol.interactions.issue(
        InteractionKind.GREET, "greet", ("greet", 0.0), 0.0, 60.0, topic=Topic.GREET_RESUMED.value
    )
    for outcome in (
        InteractionOutcome.ACCEPTED,
        InteractionOutcome.DISPLAYED,
        InteractionOutcome.COMPLETED,
    ):
        assert pol.acknowledge(req.id, outcome, 1.0)
    assert port.events == [] and port.calls == []


def test_a_bubble_never_shown_leaves_nothing(port: FakePort, world: World) -> None:
    pol, _rec = with_policy(port, world)
    pol.set_context(0.0, (moment(0.0),), None)
    d = pol.decide(human(0.0))
    assert d.request_id is not None
    pol.decide(human(4000.0))  # far too late to show it: expired
    req = pol.interactions.get(d.request_id)
    assert req is None or req.status is InteractionOutcome.EXPIRED
    assert port.events == [] and port.calls == []


@pytest.mark.parametrize("outcome", list(Outcome), ids=lambda o: o.value)
def test_an_outcome_that_is_not_a_click_on_an_option_is_never_recorded(
    outcome: Outcome, port: FakePort, world: World
) -> None:
    """The ``OutcomeSink`` notification, for every topic: nothing is built,
    kept or counted, so no figure can say how many bubbles went unanswered."""
    rec = recorder(port, world)
    before = {name: getattr(rec, name) for name in ("refused", "apps_left_out")}
    for topic in Topic:
        rec.record_outcome(topic, outcome)
    assert port.events == [] and port.calls == []
    assert world.asked == []
    assert {name: getattr(rec, name) for name in before} == before
    assert len(rec._threads) == 0


def test_ignored_and_closed_bubbles_between_two_answers_leave_no_trace(
    port: FakePort, world: World
) -> None:
    """Two runs that differ only in unanswered bubbles hand memory the same
    things, but for the threads' random numbers."""

    def run(unanswered: int) -> list[AnswerRecorded]:
        fake = FakePort()
        pol, _rec = with_policy(fake, World())
        t = 0.0
        answer(pol, shown_moment(pol, t), Reply.GOING_WELL, t + 1)
        others = (Moment.RETURN_TO_APP, Moment.FIRST_ACTIVITY_OF_DAY, Moment.LONG_DAY)
        for n, which in enumerate(others[:unanswered]):
            t += 2 * 3600.0
            rid = shown_moment(pol, t, which)
            pol.acknowledge(
                rid, InteractionOutcome.DISMISSED if n % 2 else InteractionOutcome.COMPLETED, t + 5
            )
        t += 2 * 3600.0
        answer(pol, shown_moment(pol, t, Moment.FREQUENT_SWITCHING), Reply.LOOKING_FOR, t + 1)
        assert fake.calls.count("submit") == len(fake.events) == 2
        return [replace(a, thread_id=0) for a in fake.answers]

    assert run(0) == run(3)


def test_the_policy_reports_a_moments_answer_through_its_sink(port: FakePort, world: World) -> None:
    pol, _rec = with_policy(port, world)
    rid = shown_moment(pol, 0.0, Moment.SETTLED_IN)
    answer(pol, rid, Reply.GOING_WELL, 1.0)
    (got,) = port.answers
    assert (got.kind, got.topic, got.reply) == ("context", "moment_settled", "going_well")
    assert (got.started_by, got.moment) == ("moyena", "settled_in")


def test_with_the_policy_a_follow_up_joins_the_thread_of_its_bubble(
    port: FakePort, world: World
) -> None:
    pol, _rec = with_policy(port, world)
    rid = shown_moment(pol, 0.0, Moment.SETTLED_IN)
    answer(pol, rid, Reply.REMIND_IN_A_BIT, 1.0)
    due = 1.0 + pol.config.remind_later
    d = pol.decide(human(due + 1.0))
    assert d.request_id is not None and d.request_id != rid
    follow_up = pol.interactions.get(d.request_id)
    assert follow_up is not None and follow_up.episode[0] == mod._EPISODE_FOLLOW_UP
    answer(pol, show(pol, d, due + 1.0), Reply.GOING_WELL, due + 2.0)
    first, second = port.answers
    assert (first.started_by, second.started_by) == ("moyena", "follow_up")
    assert second.thread_id == first.thread_id
    assert (first.moment, second.moment) == ("settled_in", None)
    assert first.topic == second.topic == "moment_settled"


def test_with_the_policy_a_conversation_is_started_by_the_user(
    port: FakePort, world: World
) -> None:
    pol, _rec = with_policy(port, world)
    d = pol.start_conversation(5.0)
    assert d is not None
    answer(pol, show(pol, d, 5.0), Reply.JUST_SAYING_HI, 6.0)
    (got,) = port.answers
    assert (got.kind, got.started_by, got.reply) == ("conversation", "user", "just_saying_hi")
    assert got.topic in vocab.TOPICS and got.moment is None


def test_the_episode_keys_it_reads_are_the_policys(port: FakePort, world: World) -> None:
    from moyena.state import policy as policy_mod  # noqa: PLC0415

    assert policy_mod._FOLLOW_UP == mod._EPISODE_FOLLOW_UP
    for which in Moment:
        assert episode_facts(f"moment:{which.value}") == (None, which)
    pol, _rec = with_policy(port, world)
    req = pol.interactions.get(shown_moment(pol, 0.0, Moment.SETTLED_IN))
    assert req is not None and req.episode[0] == f"{mod._EPISODE_MOMENT}settled_in"


# -- memory off or paused ---------------------------------------------------------------


@pytest.mark.parametrize("state", [MemoryState.OFF, MemoryState.PAUSED], ids=lambda s: s.value)
def test_with_memory_off_or_paused_nothing_is_asked_built_or_handed_on(
    state: MemoryState, world: World
) -> None:
    port = FakePort(state)
    asked: list[int] = []

    def episode(request_id: int) -> str | None:
        asked.append(request_id)
        return "follow_up"

    rec = recorder(port, world, episode)
    world.apps_on = True
    for request_id, reply in enumerate(Reply, start=1):
        rec.record(click(request_id, reply))
        assert not rec.answered(click(request_id, reply), started_by="follow_up", follows=1)
    for outcome in Outcome:
        rec.record_outcome(Topic.MOMENT_PAUSE, outcome)
    assert port.calls == [] and port.events == []
    assert world.asked == [] and asked == []
    assert (rec.refused, rec.apps_left_out, len(rec._threads)) == (0, 0, 0)


def test_with_the_port_that_is_memory_off_nothing_happens(world: World) -> None:
    rec = recorder(NullMemory(), world)
    rec.record(click(1, Reply.SURE))
    assert world.asked == []


def test_with_memory_off_the_policy_behaves_as_before(world: World) -> None:
    port = FakePort(MemoryState.OFF)
    pol, _rec = with_policy(port, world)
    rid = shown_moment(pol)
    answer(pol, rid, Reply.GOING_WELL, 1.0)
    assert pol.interactions.get(rid) is not None
    assert port.calls == [] and world.asked == []


# -- what does not fit is refused ----------------------------------------------------------


def test_what_is_outside_the_closed_lists_is_refused_counted_and_never_logged(
    port: FakePort, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    rec = recorder(port, world)
    not_a_topic = FeedbackRecord(1.0, 1, InteractionKind.CONTEXT, WORDS, Reply.SURE)
    assert not rec.answered(not_a_topic)
    assert not rec.answered(click(2, Reply.SURE), started_by=WORDS)
    assert not rec.answered(click(3, Reply.SURE), line_id=WORDS)
    assert not rec.answered(click(4, Reply.SURE), moment=WORDS)  # type: ignore[arg-type]
    world.mode = WORDS
    assert not rec.answered(click(5, Reply.SURE))
    assert rec.refused == 5
    assert port.events == [] and "submit" not in port.calls
    assert len(rec._threads) == 0  # a refused answer starts no thread
    assert caplog.records == []
    assert "ZZWORDS" not in repr(rec.__dict__)


def test_no_event_can_hold_words(port: FakePort, world: World) -> None:
    """Every text field of an answer's row is a short identifier."""
    world.apps_on = True
    rec = recorder(port, world)
    for request_id, reply in enumerate(STORED, start=1):
        rec.answered(click(request_id, reply), moment=Moment.SETTLED_IN, line_id="line_1")
    assert len(port.answers) == len(STORED)
    for got in port.answers:
        for f in fields(got):
            value = getattr(got, f.name)
            if isinstance(value, str) and f.name != "bundle_id":
                assert vocab.is_ident(value), f.name


# -- the outcome of an answer -----------------------------------------------------------


def test_the_outcome_of_an_answer_is_the_policys_own() -> None:
    assert set(vocab.OUTCOME_OF_REPLY) == {r.value for r in Reply}
    for reply in Reply:
        outcome = OUTCOME_OF.get(reply)
        expected = None if outcome is None else outcome.value
        assert vocab.OUTCOME_OF_REPLY[reply.value] == expected
        assert vocab.outcome_of(reply.value) == expected
    assert set(vocab.OUTCOME_OF_REPLY.values()) == {"accepted", "declined", "snoozed", None}


def test_no_answer_means_dismissed_or_ignored() -> None:
    """Those are not answers: nothing stored can ever be read as one."""
    never = {Outcome.DISMISSED.value, Outcome.IGNORED.value}
    assert not never & set(vocab.OUTCOME_OF_REPLY.values())
    assert all(vocab._answer_outcome(r) not in never for r in Reply)


def test_what_an_answer_means_is_fixed_for_a_version() -> None:
    """Old rows are read with the map of their time. Changing what a reply
    means (``feedback.OUTCOME_OF``) needs a new ``OUTCOME_MAP_VERSION``, and
    this list for version 1 stays as it is."""
    assert vocab.OUTCOME_MAP_VERSION == 1
    declined = {"skip", "not_now", "keep_going"}
    snoozed = {"remind_later", "remind_in_a_bit"}
    none = {"dont_disturb", "quiet_here", "just_saying_hi", "what_do_you_know", "no_recall"}
    none |= {"show_me_how", "never_mind"}  # the offer of memory: about her, not a topic
    for reply, outcome in vocab.OUTCOME_OF_REPLY.items():
        expected = (
            "declined"
            if reply in declined
            else "snoozed"
            if reply in snoozed
            else None
            if reply in none
            else "accepted"
        )
        assert vocab.outcome_of(reply, 1) == outcome == expected, reply


def test_an_answer_or_a_version_it_does_not_know() -> None:
    assert vocab.outcome_of("zznotareply") is None
    with pytest.raises(ValueError):
        vocab.outcome_of("sure", version=99)
    with pytest.raises(TypeError):
        vocab.OUTCOME_OF_REPLY["sure"] = "declined"  # type: ignore[index]


# -- stated preferences ---------------------------------------------------------------------


def preferences(port: MemoryPort, world: World) -> PreferenceRecorder:
    return PreferenceRecorder(port, world.wall, world.utc_offset_min)


def test_a_stated_preference_is_handed_on_with_its_change(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    assert prefs.state("topic", "frequency", "less", "menu", topic=Topic.MOMENT_SWITCHING)
    stated, change = port.events
    assert isinstance(stated, PreferenceStated) and isinstance(change, SettingChanged)
    assert (stated.subject_kind, stated.attribute, stated.value, stated.source) == (
        "topic",
        "frequency",
        "less",
        "menu",
    )
    assert (stated.topic, stated.bundle_id) == ("moment_switching", None)
    assert (change.setting, change.old_value, change.new_value) == ("frequency", None, "less")
    assert (change.topic, change.bundle_id, change.source) == ("moment_switching", None, "menu")
    assert stated.span == change.span
    assert (stated.span.from_at, stated.span.day) == (NOON_UTC, "2026-12-16")


def test_the_old_value_is_the_one_in_force_before(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    prefs.state("global", "frequency", "less", "settings")
    prefs.state("global", "frequency", "never", "memory_window")
    assert [(c.old_value, c.new_value) for c in port.changes] == [(None, "less"), ("less", "never")]
    key = PreferenceKey("global", "frequency")
    assert port.preferences == {key: "never"}


def test_stating_the_same_again_is_stated_and_no_change(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    prefs.state("global", "frequency", "more", "menu")
    assert prefs.state("global", "frequency", "more", "menu")
    assert len(port.events) == 3 and len(port.changes) == 1


def test_a_preference_about_a_camera_topic_is_about_the_plain_one(
    port: FakePort, world: World
) -> None:
    prefs = preferences(port, world)
    assert prefs.state("topic", "frequency", "never", "reply", topic=Topic.BREAK_FATIGUE)
    assert prefs.state("topic", "frequency", "less", "reply", topic="chat_present")
    assert prefs.state("topic", "frequency", "more", "reply", topic="greet")  # already plain
    topics = [e.topic for e in port.events if isinstance(e, PreferenceStated)]
    assert topics == [
        vocab.storable_topic(Topic.BREAK_FATIGUE),
        vocab.storable_topic(Topic.CHAT_PRESENT),
        "greet",
    ]
    assert "break_fatigue" not in repr(port.events) and "chat_present" not in repr(port.events)


def test_a_preference_about_an_app_keeps_its_bundle_id_in_lower_case(
    port: FakePort, world: World
) -> None:
    prefs = preferences(port, world)
    assert prefs.state("app", "frequency", "less", "menu", bundle_id="Com.Example.Editor")
    stated, change = port.events
    assert isinstance(stated, PreferenceStated) and isinstance(change, SettingChanged)
    assert stated.bundle_id == change.bundle_id == "com.example.editor"
    assert stated.topic is None and change.topic is None
    assert PreferenceKey("app", "frequency", None, "com.example.editor") in port.preferences


@pytest.mark.parametrize(
    ("args", "kwargs"),
    [
        (("zzsubject", "frequency", "less", "menu"), {}),
        (("global", "zzattribute", "less", "menu"), {}),
        (("global", "frequency", "zzvalue", "menu"), {}),
        (("global", "frequency", WORDS, "menu"), {}),
        (("global", "frequency", "less", "zzsource"), {}),
        (("global", "frequency", "less", "menu"), {"topic": Topic.MOMENT_PAUSE}),
        (("global", "frequency", "less", "menu"), {"bundle_id": "com.example.editor"}),
        (("topic", "frequency", "less", "menu"), {}),
        (("topic", "frequency", "less", "menu"), {"topic": "zznotatopic"}),
        (("topic", "frequency", "less", "menu"), {"topic": WORDS}),
        (
            ("topic", "frequency", "less", "menu"),
            {"topic": Topic.MOMENT_PAUSE, "bundle_id": "com.example.editor"},
        ),
        (("app", "frequency", "less", "menu"), {}),
        (("app", "frequency", "less", "menu"), {"bundle_id": "An App With A Name"}),
        (("app", "frequency", "less", "menu"), {"bundle_id": ""}),
        (("app", "frequency", "less", "menu"), {"bundle_id": "a" * 256}),
        (
            ("app", "frequency", "less", "menu"),
            {"bundle_id": "com.example.editor", "topic": Topic.MOMENT_PAUSE},
        ),
    ],
)
def test_a_preference_outside_the_lists_is_refused_counted_and_never_logged(
    args: tuple[str, str, str, str],
    kwargs: dict[str, object],
    port: FakePort,
    world: World,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    prefs = preferences(port, world)
    assert not prefs.state(*args, **kwargs)  # type: ignore[arg-type]
    assert prefs.refused == 1
    assert port.events == [] and "submit" not in port.calls
    assert world.asked == []
    assert caplog.records == []
    assert "zz" not in repr(prefs.__dict__).lower()


def test_every_value_a_preference_may_take_is_accepted(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    for attribute, values in vocab.PREFERENCE_VALUES.items():
        for source in sorted(vocab.SOURCES):
            for value in sorted(values):
                assert prefs.state("global", attribute, value, source)
    assert prefs.refused == 0
    assert {c.source for c in port.changes} == vocab.SOURCES


# -- settings ----------------------------------------------------------------------------------


def with_memory(cfg: Config, **changes: object) -> SimpleNamespace:
    """A config that also has the ``[memory]`` table."""
    return SimpleNamespace(
        companion=cfg.companion,
        awareness=cfg.awareness,
        memory=replace(MemorySettings(), **changes),  # type: ignore[arg-type]
    )


def test_each_changed_setting_is_one_change_with_both_values(port: FakePort, world: World) -> None:
    old = Config()
    new = old.with_companion(
        quiet_mode=True,
        break_reminder=False,
        break_reminder_minutes=45,
        check_ins="fewer",
        check_in_minutes=30,
        do_not_disturb_minutes=90,
        remind_later_minutes=15,
    ).with_awareness(
        enabled=True, generic_names=True, feedback_store=True, mode=InteractionMode.COMPANION
    )
    prefs = preferences(port, world)
    assert prefs.settings_changed(old, new, "menu") == 11
    got = {c.setting: (c.old_value, c.new_value) for c in port.changes}
    assert got == {
        "interaction_mode": ("balanced", "companion"),
        "quiet_mode": ("off", "on"),
        "break_reminder": ("on", "off"),
        "break_reminder_minutes": ("60", "45"),
        "check_ins": ("normal", "fewer"),
        "check_in_minutes": ("25", "30"),
        "do_not_disturb_minutes": ("60", "90"),
        "remind_later_minutes": ("10", "15"),
        "app_awareness": ("off", "on"),
        "generic_names": ("off", "on"),
        "feedback_store": ("off", "on"),
    }
    assert len(port.events) == 11
    assert {c.source for c in port.changes} == {"menu"}
    assert {(c.topic, c.bundle_id) for c in port.changes} == {(None, None)}
    assert {c.span.from_at for c in port.changes} == {NOON_UTC}


def test_the_memory_choices_are_settings_too_where_the_config_has_them(
    port: FakePort, world: World
) -> None:
    prefs = preferences(port, world)
    old = with_memory(Config())
    new = with_memory(
        Config(),
        enabled=True,
        answers=False,
        activity=False,
        apps=True,
        retain_activity_days=30,
        retain_answers_days=60,
        retain_summaries_days=120,
        retain_history_days=200,
    )
    assert prefs.settings_changed(old, new, "memory_window") == 8
    assert {c.setting: (c.old_value, c.new_value) for c in port.changes} == {
        "memory_enabled": ("off", "on"),
        "memory_answers": ("on", "off"),
        "memory_activity": ("on", "off"),
        "memory_apps": ("off", "on"),
        "memory_retain_activity_days": ("90", "30"),
        "memory_retain_answers_days": ("180", "60"),
        "memory_retain_summaries_days": ("365", "120"),
        "memory_retain_history_days": ("365", "200"),
    }
    # A config without the table (as today's) is passed over, not refused.
    assert prefs.settings_changed(Config(), Config().with_companion(quiet_mode=True), "menu") == 1
    assert prefs.refused == 0


def test_nothing_changed_is_nothing_recorded(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    cfg = Config()
    assert prefs.settings_changed(cfg, cfg, "menu") == 0
    assert prefs.settings_changed(cfg, Config(), "menu") == 0
    assert port.calls == [] and world.asked == []


def test_a_setting_outside_the_closed_list_is_not_recorded(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    old = Config()
    new = replace(
        old.with_character(calm_mode=True, skin=old.character.skin).with_movement(frequency="more"),
        height=200,
        window_mode="floating",
        awareness_explained=True,
    )
    assert new != old
    assert prefs.settings_changed(old, new, "menu") == 0
    assert port.events == [] and prefs.refused == 0


def test_a_change_to_an_app_list_is_recorded_as_changed_and_nothing_else(
    port: FakePort, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    prefs = preferences(port, world)
    old = Config().with_awareness(private_apps={"com.example.editor"})
    new = old.with_awareness(
        private_apps={"com.example.editor", CANARY}, quiet_apps={CANARY.upper()}
    )
    assert prefs.settings_changed(old, new, "menu") == 2
    assert prefs.settings_changed(new, old, "reply") == 2  # taken off the lists again
    assert [(c.setting, c.old_value, c.new_value, c.bundle_id) for c in port.changes] == [
        ("private_apps", None, "changed", None),
        ("quiet_apps", None, "changed", None),
    ] * 2
    assert len(port.events) == len(port.changes)
    for event in port.changes:
        assert "zzcanary" not in repr(event).lower()
        assert "com.example" not in repr(event)
        assert not any(ch.isdigit() for ch in event.new_value)  # not even how many
    assert "zzcanary" not in repr(prefs.__dict__).lower()
    assert "zzcanary" not in caplog.text.lower() and caplog.records == []


def test_no_change_of_settings_ever_names_an_app(port: FakePort, world: World) -> None:
    """Every setting changed at once, a canary on both lists: no event holds it."""
    prefs = preferences(port, world)
    old = with_memory(Config().with_awareness(private_apps={CANARY}, quiet_apps={CANARY}))
    changed = (
        Config()
        .with_companion(quiet_mode=True, check_ins="off", check_in_minutes=40)
        .with_awareness(
            enabled=True,
            mode=InteractionMode.QUIET,
            private_apps={CANARY, "com.zzcanary.second"},
            quiet_apps=frozenset(),
        )
    )
    new = with_memory(changed, enabled=True, apps=True)
    assert prefs.settings_changed(old, new, "settings") == len(port.events) == 9
    for event in port.events:
        assert isinstance(event, SettingChanged)
        assert "zzcanary" not in repr(event).lower()
        assert event.bundle_id is None and event.topic is None
        assert event.setting in mod.SETTING_NAMES


def test_a_value_that_cannot_be_written_is_refused_counted_and_never_logged(
    port: FakePort, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    prefs = preferences(port, world)
    old = Config()
    odd = SimpleNamespace(
        companion=replace(old.companion, quiet_mode=True),
        awareness=SimpleNamespace(
            mode=WORDS,
            enabled=True,
            generic_names="ZZWORDS yes",
            feedback_store=2,
            private_apps=frozenset(),
            quiet_apps=frozenset(),
        ),
    )
    object.__setattr__(odd.companion, "check_ins", WORDS)
    object.__setattr__(odd.companion, "check_in_minutes", 10**9)
    object.__setattr__(odd.companion, "remind_later_minutes", 12.5)
    assert prefs.settings_changed(old, odd, "menu") == 2  # the two that can be written
    assert prefs.refused == 6
    assert {c.setting for c in port.changes} == {"quiet_mode", "app_awareness"}
    assert "ZZWORDS" not in repr(port.events) and "ZZWORDS" not in repr(prefs.__dict__)
    assert caplog.records == []
    # An old value that cannot be written is stored as missing.
    assert prefs.settings_changed(odd, old, "menu") == 8
    assert {c.old_value for c in port.changes[2:]} >= {None, "on"}
    assert "ZZWORDS" not in repr(port.events)


def test_a_source_it_does_not_know_is_refused(port: FakePort, world: World) -> None:
    prefs = preferences(port, world)
    new = Config().with_companion(quiet_mode=True)
    assert prefs.settings_changed(Config(), new, "zzsource") == 0
    assert prefs.refused == 1 and port.events == []


def test_every_setting_name_and_value_fits_the_history_table() -> None:
    """``setting`` is a short identifier; a value is one, or a whole number."""
    names = [s.name for s in (*mod.SETTINGS, *mod.APP_LIST_SETTINGS)]
    assert len(names) == len(set(names)) == len(mod.SETTING_NAMES)
    assert all(vocab.is_ident(name) for name in names)
    by_name = {s.name: s for s in mod.SETTINGS}
    assert by_name["check_ins"].values == frozenset(FREQUENCIES)
    assert by_name["interaction_mode"].values == {m.value for m in InteractionMode}
    for setting in mod.SETTINGS:
        if isinstance(setting.values, frozenset):
            assert all(vocab.is_ident(word) for word in setting.values)
    assert [mod._written(v, by_name["quiet_mode"]) for v in (True, False, 1)] == ["on", "off", None]
    numbers = [mod._written(v, by_name["check_in_minutes"]) for v in (0, 25, 365, True, -1, 2.5)]
    assert numbers == ["0", "25", "365", None, None, None]
    assert all(vocab.is_ident(word) for word in ("on", "off", "changed"))


def test_every_setting_in_the_list_is_one_the_config_has() -> None:
    """A renamed key in ``Config`` must not drop out of the history unseen."""
    full = with_memory(Config())
    for setting in (*mod.SETTINGS, *mod.APP_LIST_SETTINGS):
        assert mod._read(full, setting) is not mod._MISSING, setting.name
    present = {s.name for s in mod.SETTINGS if mod._read(Config(), s) is not mod._MISSING}
    assert {s.name for s in mod.SETTINGS if s.section != "memory"} <= present


@pytest.mark.parametrize("state", [MemoryState.OFF, MemoryState.PAUSED], ids=lambda s: s.value)
def test_with_memory_off_or_paused_no_preference_or_setting_is_handed_on(
    state: MemoryState, world: World
) -> None:
    port = FakePort(state)
    prefs = preferences(port, world)
    assert not prefs.state("global", "frequency", "less", "menu")
    assert not prefs.state("zzsubject", "frequency", "less", "menu")
    old = Config()
    new = old.with_companion(quiet_mode=True).with_awareness(private_apps={CANARY})
    assert prefs.settings_changed(old, new, "menu") == 0
    assert prefs.settings_changed(old, new, "zzsource") == 0
    assert port.calls == [] and port.events == []
    assert world.asked == [] and prefs.refused == 0


# -- the package's rules -------------------------------------------------------------------------


def test_the_recorders_bring_in_no_storage_no_qt_and_no_policy() -> None:
    code = (
        "import sys; import moyena.memory.answers, moyena.memory.legacy; "
        "heavy = ('sqlite3', '_sqlite3', 'PySide6', 'numpy', 'cv2', 'mediapipe'); "
        "ours = ('moyena.config', 'moyena.state.policy', 'moyena.dialogue.feedback_store', "
        "'moyena.memory.store', 'moyena.app'); "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in heavy or m in ours))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_no_app_identity_in_a_repr(port: FakePort, world: World) -> None:
    world.apps_on = True
    world.front = (CANARY, AppCategory.CODE.value)
    rec = recorder(port, world)
    rec.record(click(1, Reply.SURE))
    assert port.answers[0].bundle_id == CANARY  # handed on, with app memory on
    assert "zzcanary" not in repr(rec).lower() and "zzcanary" not in str(rec.__dict__).lower()
    app = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.CODE)
    assert "zzcanary" not in repr(app).lower()


def iter_reply_kinds() -> Iterator[tuple[Reply, InteractionKind]]:
    for kind, replies in REPLIES_FOR.items():
        for reply in sorted(replies, key=lambda r: r.value):
            yield reply, kind


@pytest.mark.parametrize(
    ("reply", "kind"), list(iter_reply_kinds()), ids=lambda v: getattr(v, "value", str(v))
)
def test_every_reply_of_every_kind_of_bubble_is_a_row(
    reply: Reply, kind: InteractionKind, port: FakePort, world: World
) -> None:
    # On a topic that can offer it: under a name two topics share, only an
    # answer both of them offer is stored.
    topic = TOPIC_OF_KIND[kind]
    if not vocab.storable_answer(vocab.storable_topic(topic), reply.value):
        topic = OWN_TOPIC_OF_KIND[kind]
    recorder(port, world).record(click(1, reply, topic, kind))
    (got,) = port.answers
    assert (got.reply, got.kind) == (reply.value, kind.value)
