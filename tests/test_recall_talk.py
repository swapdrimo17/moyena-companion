"""Which facts Moyena may bring up, and when (Milestone 3A): ``RecallTalk``
over a memory port with canned rows. Through the app and a real file:
``tests/test_recall_end_to_end.py``."""

from __future__ import annotations

import pytest

from moyena.dialogue.recall_talk import (
    APART_S,
    REFRESH_S,
    SETTLE_S,
    START_S,
    RecallTalk,
)
from moyena.dialogue.recollections import Recollection, Shape
from moyena.memory.contract import (
    Category,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetScope,
    MemoryState,
    PreferenceKey,
    RecentAnswersQuery,
)
from moyena.memory.recall import MAX_RECALLS_PER_DAY
from tests.test_memory_retrieval import (
    CANARY_BUNDLE,
    DAY,
    HOUR,
    NOON_UTC,
    OFFSET,
    TODAY,
    YESTERDAY,
    FakePort,
    answered,
    summary,
    used,
)


class World:
    """A port, two clocks that move together, and the user's choices."""

    def __init__(self) -> None:
        self.port = FakePort()
        self.at = 0.0
        self.enabled = True
        self.off: set[Category] = set()
        self.deleting = False
        self.keeps = True
        self.talk = self.new_run()

    def new_run(self) -> RecallTalk:
        self.talk = RecallTalk(
            self.port,
            now=lambda: 100.0 + self.at,
            wall=lambda: NOON_UTC + self.at,
            utc_offset_min=lambda: OFFSET,
            enabled=lambda: self.enabled,
            allowed=lambda category: category not in self.off,
            deleting=lambda: self.deleting,
            keeps_preferences=lambda: self.keeps,
        )
        return self.talk

    def ready(self) -> bool:
        """After the reads a launch waits for."""
        self.talk.tick()
        self.wait(START_S)
        return self.talk.ready()

    def wait(self, seconds: float) -> None:
        self.at += seconds
        self.talk.tick()

    def take(self) -> Recollection:
        said = self.talk.take()
        assert said is not None
        return said


@pytest.fixture
def world() -> World:
    return World()


def picked(row_id: int, days_ago: int, reply: str, **more: object) -> dict[str, object]:
    return answered(
        row_id,
        NOON_UTC - days_ago * DAY,
        reply,
        kind="context",
        topic=str(more.pop("topic", "companion_play")),
        **more,
    )


def figures(port: FakePort, active_min: int = 200, longest_min: int = 70) -> None:
    port.summaries[YESTERDAY] = summary(YESTERDAY, active_min * 60, 4, longest_min * 60)


# -- What is brought up ---------------------------------------------------------------


def test_an_answer_of_an_earlier_day_is_brought_up_as_it_was_given(world: World) -> None:
    world.port.answers = [picked(1, 1, "sunny")]
    assert world.ready()
    said = world.take()
    assert said.shape is Shape.ANSWER
    assert dict(said.values) == {"said": "Sunny", "when": "yesterday"}

    world = World()
    world.port.answers = [picked(1, 3, "hare")]  # 2026-12-16 is a Wednesday
    assert world.ready()
    assert dict(world.take().values) == {"said": "Hare", "when": "on Sunday"}


def test_the_same_answer_on_several_days_is_brought_up_as_a_count(world: World) -> None:
    world.port.answers = [picked(i, i, "tortoise") for i in (1, 2, 4)]
    assert world.ready()
    shapes = set()
    while world.talk.ready():
        said = world.take()
        shapes.add(said.shape)
        world.wait(APART_S)
    assert shapes in ({Shape.ANSWER}, {Shape.REPEATED})  # one of them, never both


@pytest.mark.parametrize(
    "reply",
    ["not_now", "skip", "keep_going", "dont_disturb", "sure", "yes", "not_yet", "same_again"],
)
def test_a_no_or_an_answer_with_nothing_in_it_is_never_brought_up(world: World, reply: str) -> None:
    world.port.answers = [picked(i, i, reply) for i in (1, 2, 3)]
    assert not world.ready() and world.talk.take() is None


def test_nothing_of_today_and_nothing_answered_again_today(world: World) -> None:
    world.port.answers = [picked(1, 0, "sunny")]
    assert not world.ready()
    # The day as weather was answered today, in another way: yesterday's is old news.
    world = World()
    world.port.answers = [picked(1, 1, "sunny"), picked(2, 0, "stormy")]
    assert not world.ready()
    # The pace of the day is another question.
    world = World()
    world.port.answers = [picked(1, 1, "hare"), picked(2, 0, "stormy")]
    assert world.ready() and world.take().values["said"] == "Hare"


def test_yesterdays_figures_are_brought_up_as_rounded_estimates(world: World) -> None:
    figures(world.port, active_min=203, longest_min=71)
    world.port.usage = [used(YESTERDAY, "com.example.editor", "code", 100 * 60)]
    assert world.ready()
    said = [world.take()]
    world.wait(APART_S)
    said.append(world.take())
    assert said[0].shape is not said[1].shape  # not the same kind of thing twice running
    everything = {
        Shape.ACTIVE: {"about": "about 3 and a half hours", "when": "yesterday"},
        Shape.LONGEST: {"about": "about an hour", "when": "yesterday"},
        Shape.KIND: {
            "about": "about 1 and a half hours",
            "when": "yesterday",
            "apps": "code editors",
        },
    }
    for one in said:
        assert dict(one.values) == everything[one.shape]


def test_todays_figures_and_slight_ones_are_not_brought_up(world: World) -> None:
    world.port.summaries[TODAY] = summary(TODAY, 4 * HOUR, 4, HOUR)
    figures(world.port, active_min=20, longest_min=15)
    world.port.usage = [used(TODAY, "com.example.editor", "code", 9000)]
    assert not world.ready()


@pytest.mark.parametrize("category", ["games", "messaging", "media", "meeting", "system", "other"])
def test_a_kind_of_app_that_would_be_a_remark_is_never_named_nor_the_next_one_instead(
    world: World, category: str
) -> None:
    world.port.usage = [
        used(YESTERDAY, "com.example.a", category, 3 * HOUR),
        used(YESTERDAY, "com.example.editor", "code", 2 * HOUR),
    ]
    assert not world.ready()  # code editors were not in front the most


def test_no_app_is_ever_named(world: World) -> None:
    figures(world.port)
    world.port.usage = [used(YESTERDAY, CANARY_BUNDLE, "code", 3 * HOUR)]
    assert world.ready()
    heard = []
    for _ in range(12):
        while world.talk.ready():
            heard.append(world.take())
            world.wait(APART_S)
        world.wait(APART_S)
    assert heard
    assert "zzcanary" not in str([dict(r.values) for r in heard]).lower()
    assert "zzcanary" not in (repr(world.talk) + repr(heard)).lower()


# -- The user's choices ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("off", "left"),
    [
        (Category.ANSWERS, {Shape.ACTIVE, Shape.LONGEST, Shape.KIND}),
        (Category.ACTIVITY, {Shape.ANSWER, Shape.KIND}),
        (Category.APPS, {Shape.ANSWER, Shape.ACTIVE, Shape.LONGEST}),
    ],
)
def test_a_category_that_is_off_is_not_brought_up(
    world: World, off: Category, left: set[Shape]
) -> None:
    figures(world.port)
    world.port.usage = [used(YESTERDAY, "com.example.editor", "code", 2 * HOUR)]
    world.port.answers = [picked(1, 1, "sunny")]
    world.off = {off}
    heard = set()
    for _ in range(4):  # four runs' worth, so that nothing hides behind the daily share
        world.new_run()
        assert world.ready()
        heard.add(world.take().shape)
        world.wait(APART_S)
        heard.add(world.take().shape)
    assert heard <= left


@pytest.mark.parametrize(
    "key",
    [
        PreferenceKey("topic", "frequency", "companion_recall"),
        PreferenceKey("global", "frequency"),
    ],
)
def test_never_ends_them_and_less_leaves_one_a_day(world: World, key: PreferenceKey) -> None:
    figures(world.port)
    world.port.stated_preferences = {key: "less"}
    assert world.ready()
    world.take()
    world.wait(APART_S)
    assert not world.talk.ready()
    world.port.stated_preferences = {key: "never"}
    world.new_run()
    assert not world.ready()
    world.port.stated_preferences = {}  # taken back in the Memory window
    assert world.talk.ready()


@pytest.mark.parametrize("why", ["off", "paused", "no_file", "not_loaded"])
def test_without_memory_there_is_nothing_to_bring_up(world: World, why: str) -> None:
    figures(world.port)
    assert world.ready()
    if why == "off":
        world.enabled = False
    elif why == "paused":
        world.port.state = MemoryState.PAUSED
    elif why == "no_file":
        world.port.state = MemoryState.OFF
    else:
        world.port.preferences_loaded = False
    assert not world.talk.ready() and world.talk.take() is None  # at once, not at the next tick
    asked = len(world.port.asked)
    world.wait(REFRESH_S)
    assert len(world.port.asked) == asked  # and memory is asked nothing


def test_the_way_to_stop_them_is_offered_only_when_it_can_be_kept(world: World) -> None:
    assert world.talk.can_stop()
    world.keeps = False
    assert not world.talk.can_stop()
    world.keeps, world.enabled = True, False
    assert not world.talk.can_stop()


# -- Not again, and not too often ------------------------------------------------------------


def test_two_a_day_hours_apart_and_never_the_same_thing(world: World) -> None:
    figures(world.port)
    world.port.answers = [picked(1, 1, "sunny"), picked(2, 1, "hare"), picked(3, 2, "so_so")]
    assert world.ready()
    first = world.take()
    assert not world.talk.ready()
    world.wait(APART_S - 1)
    assert not world.talk.ready()
    world.wait(1)
    second = world.take()
    assert (first.shape, first.values) != (second.shape, second.values)
    world.wait(APART_S)
    assert MAX_RECALLS_PER_DAY == 2 and not world.talk.ready()


def test_the_same_answer_of_another_day_waits_its_days(world: World) -> None:
    """Sunny on Tuesday is said on Wednesday. The user picks it every day;
    she does not come back to it until three days have gone by."""
    world.port.answers = [picked(1, 1, "sunny")]
    assert world.ready()
    world.take()
    for day in (1, 2):
        world.port.answers.append(picked(1 + day, 1 - day, "sunny"))
        world.wait(DAY)
        assert not world.talk.ready(), day
    world.port.answers.append(picked(9, -2, "sunny"))
    world.wait(DAY)
    assert world.talk.ready()


RECALL = {"topic": "companion_recall"}


def test_one_answered_today_before_a_restart_is_this_days_share(world: World) -> None:
    figures(world.port)
    world.port.answers = [picked(5, 0, "same_again", **RECALL)]
    assert not world.ready()


@pytest.mark.parametrize(
    ("reply", "left"),
    [
        ("same_again", {Shape.ACTIVE, Shape.LONGEST}),
        ("different_today", {Shape.ACTIVE, Shape.LONGEST}),
        ("sounds_right", {Shape.ANSWER}),
        ("not_quite", {Shape.ANSWER}),
        ("not_now", set()),
        ("no_recall", {Shape.ANSWER, Shape.ACTIVE, Shape.LONGEST}),
    ],
)
def test_the_kind_answered_in_an_earlier_run_waits_its_days(
    world: World, reply: str, left: set[Shape]
) -> None:
    figures(world.port)
    world.port.answers = [picked(1, 1, "sunny"), picked(5, 1, reply, **RECALL)]
    heard = set()
    if world.ready():
        heard.add(world.take().shape)
        world.wait(APART_S)
    if (more := world.talk.take()) is not None:
        heard.add(more.shape)
    assert heard <= left and bool(heard) == bool(left)
    world = World()
    figures(world.port)
    world.port.answers = [picked(1, 1, "sunny"), picked(5, 3, reply, **RECALL)]
    assert world.ready()  # the days have gone by


def test_an_answer_she_may_have_brought_up_already_does_not_come_back_with_every_launch(
    world: World,
) -> None:
    """Picked once, brought up and answered the day after, and a new run
    each morning: it is never asked about again."""
    world.port.answers = [picked(1, 0, "sunny")]
    heard = 0
    for day in range(1, 8):
        world.at = day * DAY
        world.new_run()
        if world.ready():
            world.take()
            heard += 1
            world.port.answers.append(picked(100 + day, -day, "same_again", **RECALL))
    assert heard == 1


@pytest.mark.parametrize(
    "scope", [ForgetDay("2026-01-01"), ForgetCategory(Category.ACTIVITY)], ids=["day", "category"]
)
def test_an_unrelated_delete_does_not_make_her_say_it_again(
    world: World, scope: ForgetScope
) -> None:
    world.port.answers = [picked(1, 1, "sunny")]
    assert world.ready()
    world.take()
    world.port.forget(scope)
    for _ in range(4):
        world.wait(APART_S)
        assert not world.talk.ready()


def test_an_answer_given_in_two_ways_is_never_said_as_one_count(world: World) -> None:
    ways = [("context", 2), ("conversation", 3)]
    world.port.answers = [
        answered(10 * n + i, NOON_UTC - i * DAY - n, "going_well", kind=kind, topic="chat")
        for n, (kind, times) in enumerate(ways)
        for i in range(1, times + 1)
    ]
    assert not world.ready()


def test_only_the_newest_answer_of_a_day_is_that_days_answer(world: World) -> None:
    world.port.answers = [picked(1, 1, "sunny"), picked(2, 1, "stormy")]
    world.port.answers[1]["at"] = NOON_UTC - DAY + 60
    assert world.ready()
    assert world.take().values["said"] == "Stormy"
    world.wait(APART_S)
    assert not world.talk.ready()  # the question has been brought up


def test_what_an_app_was_open_for_is_never_brought_up(world: World) -> None:
    """The answer outlives an app the user makes private later."""
    world.port.answers = [picked(1, 1, "fixing_up", topic="curiosity_app", app_id=None)]
    assert not world.ready()


def test_an_answer_just_given_is_known_before_anything_is_brought_up(world: World) -> None:
    world.port.answers = [picked(1, 1, "sunny")]
    assert world.ready()
    world.port.answers.append(picked(2, 0, "stormy"))
    world.talk.answered()
    assert not world.talk.ready()
    world.wait(SETTLE_S)
    assert not world.talk.ready()


def test_until_memory_has_said_what_was_answered_today_nothing_is_said(world: World) -> None:
    figures(world.port)
    world.port.failing = {RecentAnswersQuery}
    assert not world.ready()
    world.port.failing = set()
    world.wait(REFRESH_S)
    assert world.talk.ready()


def test_between_midnight_and_four_yesterday_would_be_the_wrong_word(world: World) -> None:
    figures(world.port)
    world.at = 16 * HOUR  # 23:00 local (07:00 at NOON_UTC)
    assert world.ready()
    world.wait(HOUR)
    assert not world.talk.ready()
    world.wait(3 * HOUR - 60)
    assert not world.talk.ready()


def test_a_new_day_drops_what_was_read_on_the_last(world: World) -> None:
    figures(world.port)
    assert world.ready()
    world.at += DAY
    assert not world.talk.ready()  # "yesterday" is another day now, before any tick
    world.talk.tick()
    assert not world.talk.ready()  # there is no summary of the new yesterday


# -- Nothing forgotten ----------------------------------------------------------------------


def test_a_forget_drops_everything_before_it_is_even_queued(world: World) -> None:
    figures(world.port)
    world.port.answers = [picked(1, 1, "sunny")]
    assert world.ready()
    held: list[bool] = []
    world.port.listeners.append(lambda _scope: held.append(world.talk.ready()))
    world.deleting = True
    world.port.forget(ForgetDay(YESTERDAY))
    assert held == [False]
    asked = len(world.port.asked)
    world.wait(SETTLE_S)
    assert len(world.port.asked) == asked  # not while the delete is unanswered
    world.port.answers, world.port.summaries = [], {}
    world.deleting = False
    world.wait(1)
    assert len(world.port.asked) > asked and not world.talk.ready()


def test_an_answer_read_before_a_forget_and_delivered_after_it_is_void(world: World) -> None:
    figures(world.port)
    world.talk.tick()
    world.port.hold = True
    world.wait(START_S)
    assert world.port.held
    world.port.forget(ForgetDay(YESTERDAY))
    world.port.hold = False
    world.port.release()
    assert not world.talk.ready()


def test_everything_forgotten_leaves_nothing_to_say(world: World) -> None:
    figures(world.port)
    assert world.ready()
    world.port.forget(ForgetEverything())
    world.port.summaries = {}
    assert not world.talk.ready()
    world.wait(SETTLE_S)
    assert not world.talk.ready()


def test_a_delete_that_could_not_be_confirmed_ends_them_for_the_run(world: World) -> None:
    figures(world.port)
    assert world.ready()
    world.talk.delete_failed()
    for _ in range(3):
        assert not world.talk.ready() and world.talk.take() is None
        world.wait(REFRESH_S)


# -- Bounded -----------------------------------------------------------------------------


def test_memory_is_read_after_the_launch_and_then_every_ten_minutes(world: World) -> None:
    figures(world.port)
    for _ in range(int(START_S)):
        world.wait(1)
    assert world.port.asked == []
    world.wait(1)
    one_read = len(world.port.asked)
    assert 0 < one_read <= 8
    for _ in range(int(REFRESH_S) - 1):
        world.wait(1)
    assert len(world.port.asked) == one_read
    world.wait(1)
    assert one_read < len(world.port.asked) <= 2 * one_read
