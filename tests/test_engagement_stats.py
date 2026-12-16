"""Milestone 1.1: the engagement counters. Every counter, every bound, the
log line, and what the counters may never hold (an app, a line, a reply)."""

from __future__ import annotations

import dataclasses

from moyena.awareness.model import Moment
from moyena.state.engagement import (
    COMPANION,
    EPISODES_KEPT,
    GAPS_KEPT,
    KEY_CHARS,
    KINDS_KEPT,
    OTHER,
    EngagementStats,
    EngagementSummary,
    log_class,
    minutes,
    reason_kind,
)
from moyena.state.schema import Topic

CANARY_ID = "com.zzcanary.app"
CANARY_NAME = "ZZCANARY App"


def test_nothing_counted_is_an_empty_summary_and_no_log_line() -> None:
    stats = EngagementStats()
    s = stats.summary()
    assert s == EngagementSummary((), (), (), (), 0, None, None, None, None)
    assert (s.detected, s.initiated, s.suppressed, s.empty) == (0, 0, 0, True)
    assert stats.log_line() is None
    stats.reset_gap()  # nothing to reset is fine
    assert stats.log_line() is None


# -- opportunities detected -------------------------------------------------------


def test_an_opportunity_is_counted_once_per_kind_and_episode() -> None:
    stats = EngagementStats()
    for tick in range(600):  # on offer for ten minutes: one opportunity
        stats.opportunity("curiosity", 100.0, 100.0 + tick)
    stats.opportunity("curiosity", 700.0, 700.0)  # the next episode
    stats.opportunity("frequent_switching", 100.0, 700.0)  # another kind, same episode
    s = stats.summary()
    assert s.opportunities == (("curiosity", 2), ("frequent_switching", 1))
    assert s.detected == 3
    assert not s.empty


def test_episodes_of_any_type_tell_opportunities_apart() -> None:
    stats = EngagementStats()
    for episode in (("session", 5.0), ("session", 6.0), ["unhashable"], ["unhashable"], None):
        stats.opportunity("break", episode, 0.0)
    assert stats.summary().opportunities == (("break", 4),)


def test_the_episodes_remembered_are_bounded_and_one_on_offer_is_kept() -> None:
    stats = EngagementStats()
    stats.opportunity("check_in_active", "long", 0.0)
    for n in range(3 * EPISODES_KEPT):
        stats.opportunity("curiosity", float(n), float(n))
        stats.opportunity("check_in_active", "long", float(n))  # still on offer
    assert len(stats._seen) == EPISODES_KEPT
    s = stats.summary()
    assert s.opportunities == (("curiosity", 3 * EPISODES_KEPT), ("check_in_active", 1))


def test_an_episode_is_kept_only_as_a_hash() -> None:
    stats = EngagementStats()
    stats.opportunity("curiosity", (CANARY_ID, CANARY_NAME, 12.5), 12.5)
    stats.opportunity("curiosity", [CANARY_ID, CANARY_NAME], 13.0)
    assert stats.summary().detected == 2
    assert all(type(key) is int for key in stats._seen)
    held = repr(vars(stats))
    assert CANARY_ID not in held and CANARY_NAME not in held


# -- conversations initiated, and the gaps between them ---------------------------


def test_started_counts_by_kind_and_measures_the_gaps() -> None:
    stats = EngagementStats()
    stats.started("companion_chat", 1000.0)
    s = stats.summary()
    assert (s.started, s.initiated, s.gaps) == ((("companion_chat", 1),), 1, 0)
    assert (s.gap_min, s.gap_median, s.gap_max, s.last_gap) == (None, None, None, None)
    stats.started("curiosity_app", 1000.0 + 420.0)
    stats.started("companion_chat", 1000.0 + 420.0 + 600.0)
    stats.started("companion_play", 1000.0 + 420.0 + 600.0 + 480.0)
    s = stats.summary()
    assert s.started == (("companion_chat", 2), ("curiosity_app", 1), ("companion_play", 1))
    assert s.initiated == 4
    assert (s.gaps, s.gap_min, s.gap_median, s.gap_max, s.last_gap) == (
        3,
        420.0,
        480.0,
        600.0,
        480.0,
    )


def test_no_gap_spans_a_sleep_or_a_clock_that_went_back() -> None:
    stats = EngagementStats()
    stats.started("greet", 100.0)
    stats.reset_gap()  # asleep for hours
    stats.started("greet", 9000.0)
    assert stats.summary().gaps == 0
    stats.started("greet", 9300.0)
    assert stats.summary().gap_max == 300.0
    stats.started("greet", 50.0)  # an earlier time: no negative gap, and a new start
    stats.started("greet", 110.0)
    s = stats.summary()
    assert (s.initiated, s.gaps, s.gap_min, s.gap_max, s.last_gap) == (5, 2, 60.0, 300.0, 60.0)


def test_the_gaps_kept_are_bounded_and_the_totals_stay_right() -> None:
    stats = EngagementStats()
    stats.started("greet", 0.0)
    stats.started("greet", 5000.0)  # the longest gap, long since dropped from the window
    at = 5000.0
    for _ in range(GAPS_KEPT):
        at += 300.0
        stats.started("greet", at)
    stats.started("greet", at + 30.0)  # the shortest and the last
    assert len(stats._gaps) == GAPS_KEPT
    s = stats.summary()
    assert s.gaps == GAPS_KEPT + 2
    assert (s.gap_min, s.gap_median, s.gap_max, s.last_gap) == (30.0, 300.0, 5000.0, 30.0)


# -- opportunities suppressed, and why ---------------------------------------------


def test_missed_opportunities_are_counted_apart_from_held_decisions() -> None:
    stats = EngagementStats()
    for left in range(240, 0, -1):  # held back on 240 decisions
        stats.held(f"context: min gap, {left} s left")
    stats.held("context: no moment at a break point")
    stats.missed("curiosity", "episode over after 300 s")  # and then one lost
    stats.missed("frequent_switching", "episode over after 41.5 s")
    stats.missed("curiosity", "app went quiet")
    s = stats.summary()
    assert s.held == (
        ("context: min gap, N s left", 240),
        ("context: no moment at a break point", 1),
    )
    assert s.missed == (("episode over after N s", 2), ("app went quiet", 1))
    assert s.missed_kinds == (("curiosity", 2), ("frequent_switching", 1))
    assert s.suppressed == 3  # opportunities, not decisions
    assert (s.detected, s.initiated) == (0, 0)


def test_a_reason_kind_has_no_numbers_and_a_bounded_length() -> None:
    assert reason_kind("greet: cooldown 41 s") == reason_kind("greet: cooldown 40.5 s")
    assert reason_kind("x: request #7 waiting") == "x: request N waiting"
    assert reason_kind("no numbers") == "no numbers"
    long = reason_kind("held " + "9 " * 500)
    assert len(long) <= KEY_CHARS and not any(c.isdigit() for c in long)
    stats = EngagementStats()
    stats.opportunity("k" * 500, 1.0, 1.0)
    stats.started("k" * 500, 1.0)
    stats.held("r" * 500)
    stats.missed("k" * 500, "r" * 500)
    s = stats.summary()
    for counts in (s.opportunities, s.started, s.held, s.missed, s.missed_kinds):
        assert [len(key) for key, _n in counts] == [KEY_CHARS]


def test_every_counter_keeps_a_bounded_number_of_kinds_and_a_right_total() -> None:
    stats = EngagementStats()
    extra = 40
    for n in range(KINDS_KEPT + extra):
        kind = f"kind_{chr(ord('a') + n // 26)}{chr(ord('a') + n % 26)}"  # no digits
        stats.opportunity(kind, 0.0, 0.0)
        stats.started(kind, float(n))
        stats.held(kind)
        stats.missed("curiosity", kind)
        stats.missed(kind, "lost")
    stats.held("kind_aa")  # a kind already kept still counts under its own name
    s = stats.summary()
    for counts in (s.opportunities, s.started, s.missed, s.missed_kinds, s.held):
        assert len(counts) == KINDS_KEPT + 1
        assert dict(counts)[OTHER] >= extra
        assert all(len(key) <= KEY_CHARS for key, _n in counts)
    assert (s.detected, s.initiated) == (KINDS_KEPT + extra,) * 2
    assert s.suppressed == 2 * (KINDS_KEPT + extra)
    assert sum(n for _kind, n in s.missed_kinds) == s.suppressed
    assert dict(s.held)["kind_aa"] == 2


# -- the counts add up: a miss or an opportunity taken back ------------------------


def test_a_miss_can_be_taken_back_by_reason_and_by_kind() -> None:
    """The opportunity came back after all, or was started."""
    stats = EngagementStats()
    stats.opportunity("curiosity", 1.0, 0.0)
    stats.missed("curiosity", "companion paced, 41 s left")
    stats.missed("long_stretch", "moment passed")
    stats.unmiss("curiosity", "companion paced, 7 s left")  # the same kind of reason
    s = stats.summary()
    assert s.missed == (("moment passed", 1),)  # no key is left at nought
    assert s.missed_kinds == (("long_stretch", 1),)
    assert s.suppressed == 1 and s.detected == 1
    stats.unmiss("curiosity", "companion paced, 7 s left")  # nothing to take back: no harm
    stats.unmiss("long_stretch", "moment passed")
    assert stats.summary().missed == () and stats.summary().missed_kinds == ()


def test_a_miss_counted_under_other_is_taken_back_from_other() -> None:
    stats = EngagementStats()
    for i in range(KINDS_KEPT):
        letters = chr(97 + i % 26) + chr(97 + i // 26)  # no digits: they would be taken out
        stats.missed(f"kind {letters}", f"why {letters}")
    stats.missed("late", "one more reason")
    assert dict(stats.summary().missed)[OTHER] == 1
    assert dict(stats.summary().missed_kinds)[OTHER] == 1
    stats.unmiss("late", "one more reason")
    s = stats.summary()
    assert OTHER not in dict(s.missed) and OTHER not in dict(s.missed_kinds)
    assert s.suppressed == KINDS_KEPT


def test_an_opportunity_can_be_forgotten_as_if_never_detected() -> None:
    """Its app was made private: it is not counted at all."""
    stats = EngagementStats()
    stats.opportunity("settled_in", 5.0, 0.0)
    stats.opportunity("settled_in", 6.0, 0.0)
    stats.forget("settled_in", 5.0)
    assert stats.summary().opportunities == (("settled_in", 1),)
    stats.forget("settled_in", 5.0)  # once
    stats.forget("settled_in", 99.0)  # never detected: nothing to forget
    assert stats.summary().opportunities == (("settled_in", 1),)
    stats.forget("settled_in", 6.0)
    assert stats.summary().opportunities == () and stats.summary().empty
    assert stats._seen == {}


def test_an_opportunity_whose_bubble_was_taken_down_counts_again() -> None:
    stats = EngagementStats()
    episode = ("session", 100.0)
    stats.opportunity("break", episode, 0.0)
    stats.started("break_session", 0.0)
    stats.again("break", episode)  # taken down by a camera hold: it may be shown again
    stats.opportunity("break", episode, 30.0)
    stats.opportunity("break", episode, 31.0)
    stats.started("break_session", 40.0)
    s = stats.summary()
    assert (s.detected, s.initiated) == (2, 2)


# -- the log line ------------------------------------------------------------------


def test_the_log_line_has_the_five_counters() -> None:
    stats = EngagementStats()
    for episode in (1.0, 2.0, 3.0):
        stats.opportunity("curiosity", episode, episode)
    stats.opportunity("greet", 1.0, 1.0)
    stats.started("companion_chat", 600.0)
    stats.started("curiosity_app", 600.0 + 372.0)
    stats.started("companion_chat", 600.0 + 372.0 + 480.0)
    stats.missed("curiosity", "episode over after 300 s")
    stats.held("context: min gap, 12 s left")
    stats.held("context: min gap, 11 s left")
    stats.held("greet: cooldown 41 s")
    assert stats.log_line() == (
        "Engagement: opportunities 4 (companion 3; greet 1). "
        "Started 3 (companion 3). "
        "Missed 1 (episode over after N s 1). "
        "Held back: context: min gap, N s left 2; greet: cooldown N s 1. "
        "Gaps between her conversations: 2, min 6.2 min, median 7.1 min, max 8.0 min"
    )


def test_the_log_line_appears_as_soon_as_anything_is_counted() -> None:
    held = EngagementStats()
    held.held("context: screen locked")
    assert held.log_line() == (
        "Engagement: opportunities 0. Started 0. Missed 0. "
        "Held back: context: screen locked 1. Gaps between her conversations: 0"
    )
    seen = EngagementStats()
    seen.opportunity("curiosity", 1.0, 1.0)
    assert seen.log_line() == (
        "Engagement: opportunities 1 (companion 1). Started 0. Missed 0. "
        "Held back: nothing. Gaps between her conversations: 0"
    )
    started, missed = EngagementStats(), EngagementStats()
    started.started("greet", 1.0)
    missed.missed("curiosity", "app went quiet")
    assert started.log_line() is not None and missed.log_line() is not None


def test_minutes_are_shown_to_one_decimal() -> None:
    assert (minutes(0.0), minutes(372.0), minutes(3600.0)) == ("0.0 min", "6.2 min", "60.0 min")


# -- what it may never hold --------------------------------------------------------


def test_the_summary_is_plain_text_and_numbers() -> None:
    stats = EngagementStats()
    stats.opportunity("curiosity", (CANARY_ID, 1.0), 1.0)
    stats.started("curiosity_app", 1.0)
    stats.started("curiosity_app", 61.0)
    stats.held("context: quiet app in front")
    stats.missed("curiosity", "app went private")
    s = stats.summary()
    for field in dataclasses.fields(s):
        value = getattr(s, field.name)
        if isinstance(value, tuple):
            assert all(type(k) is str and type(n) is int for k, n in value)
        else:
            assert value is None or type(value) in (int, float)
    for text in (repr(s), repr(stats), repr(vars(stats)), stats.log_line() or ""):
        assert CANARY_ID not in text and CANARY_NAME not in text


def test_the_log_line_names_classes_never_a_topic_or_a_moment() -> None:
    """The log keeps its Milestone 1 rule: which topic a bubble had (one
    stands for camera evidence) and which moment was noticed in an app are
    not written down. Only the panel, which is not saved, shows them."""
    stats = EngagementStats()
    at = 0.0
    for moment in Moment:
        at += 1.0
        stats.opportunity(moment.value, at, at)
        stats.missed(moment.value, "quiet mode")
    for topic in Topic:
        at += 400.0
        stats.started(topic.value, at)
    for kind in ("greet", "check_in", "break", "something new"):
        stats.opportunity(kind, at, at)
    line = stats.log_line()
    assert line is not None
    for topic in Topic:
        assert topic.value not in line
    for moment in Moment:
        assert moment.value not in line
    shown = dict(stats.summary().started)
    assert shown[Topic.BREAK_FATIGUE.value] == 1  # the panel still tells them apart
    assert log_class(Moment.CURIOSITY.value) == log_class(Topic.COMPANION_PLAY.value) == COMPANION
    assert log_class(Moment.SETTLED_IN.value) == log_class(Topic.MOMENT_SETTLED.value)
    assert log_class("something new") == OTHER
    assert f"{OTHER} 1" in line
