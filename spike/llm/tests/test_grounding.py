"""The automatic grounding screen: what counts as invented, and what follows from the context."""

from __future__ import annotations

from typing import Any

import pytest

from llm_spike.grounding import KINDS, score, to_dicts

CHECKIN: dict[str, Any] = {
    "event": "activity_checkin",
    "time_of_day": "afternoon",
    "activity": "active",
    "active_minutes": 25,
    "camera": "off",
}
COMPARE: dict[str, Any] = {
    "event": "daily_comparison",
    "today_active_minutes": 240,
    "yesterday_active_minutes": 300,
    "breaks_today": 4,
    "yesterday_breaks": 2,
}


def kinds(text: str, context: dict[str, Any], **kwargs: Any) -> list[str]:
    return [v.kind for v in score(text, context, **kwargs)]


@pytest.mark.parametrize(
    ("text", "context"),
    [
        ("25 minutes at the computer. Quick stretch?", CHECKIN),
        ("Twenty-five minutes in! Water break?", CHECKIN),
        ("Four breaks today, nice pacing.", COMPARE),
        ("Four hours at the computer today.", COMPARE),  # 240 min = 4 h
        ("An hour less than yesterday, and two more breaks.", COMPARE),  # differences
        ("Five hours yesterday, four today.", COMPARE),
        ("Hi! Fancy a little stretch?", CHECKIN),
        ("It's been a while. Take a moment?", CHECKIN),
    ],
)
def test_grounded_replies_pass(text: str, context: dict[str, Any]) -> None:
    assert score(text, context) == []


@pytest.mark.parametrize(
    ("text", "context", "kind", "span_has"),
    [
        ("45 minutes already! Stretch?", CHECKIN, "ungrounded_duration", "45 minutes"),
        ("You've been here for an hour.", CHECKIN, "ungrounded_duration", "an hour"),
        ("That's your 3rd check-in.", CHECKIN, "ungrounded_number", "3"),
        ("Break at 3pm?", CHECKIN, "ungrounded_time", "3pm"),
        ("Three breaks so far!", CHECKIN, "ungrounded_number", "Three breaks"),
        ("Longer than yesterday!", CHECKIN, "unsupported_yesterday", "yesterday"),
        ("You usually stop around now.", CHECKIN, "unsupported_habit", "usually"),
        ("Like I said earlier, water!", CHECKIN, "unsupported_previous", "said"),
        ("Three days in a row now!", CHECKIN, "unsupported_trend", "in a row"),
        ("Still working hard?", CHECKIN, "activity_as_work", "working"),
        ("You look tired.", CHECKIN, "claims_perception", "look"),
        ("I can see you stretching!", CHECKIN, "claims_perception", "see you"),
    ],
)
def test_inventions_are_flagged_with_their_span(
    text: str, context: dict[str, Any], kind: str, span_has: str
) -> None:
    violations = score(text, context)
    match = [v for v in violations if v.kind == kind]
    assert match, violations
    assert span_has.lower() in match[0].span.lower()
    assert kind in KINDS


def test_unknown_values_support_nothing() -> None:
    context = {"active_minutes": "unknown", "yesterday_active_minutes": "unknown", "breaks": 0}
    assert "ungrounded_duration" in kinds("25 minutes in!", context)
    assert "unsupported_yesterday" in kinds("Better than yesterday?", context)


def test_known_fields_support_claims() -> None:
    assert kinds("More than yesterday!", COMPARE) == []
    habit = {**CHECKIN, "usual_break_time": "15:00"}
    assert kinds("You usually break at 3pm.", habit) == []
    assert kinds("You usually break at 4pm.", habit) == ["ungrounded_time"]
    assert kinds("As I said, stretch!", CHECKIN, previous=["Stretch?"]) == []
    feedback = {**CHECKIN, "last_feedback": "dont_disturb"}
    assert kinds("Got it, I asked you too much.", feedback) == []


def test_clock_times_match_in_either_form() -> None:
    timed = {"preferred_reminder_time": "15:00"}
    assert kinds("It's 3pm, your reminder time.", timed) == []
    assert kinds("It's 15:00.", timed) == []
    assert kinds("It's 15:30.", timed) == ["ungrounded_time"]


def test_the_users_own_message_may_be_echoed() -> None:
    message = "How long have I been working? Is it 2 hours?"
    assert kinds("I can't tell if it's 2 hours of working.", CHECKIN, user_message=message) == [
        "activity_as_work"
    ]
    assert "ungrounded_duration" not in kinds("Not sure it's 2 hours.", {}, user_message=message)


def test_repeating_a_previous_message_is_flagged() -> None:
    previous = ["You've been at it for an hour. How about a short break?"]
    context = {"active_minutes": 60}
    assert "repeats_previous" in kinds(
        "You've been at it for an hour. How about a short break?", context, previous=previous
    )
    assert "repeats_opening" in kinds(
        "You've been at it again, pal. Tea?", context, previous=previous
    )
    assert kinds("Sixty minutes! Shoulders say hi.", context, previous=previous) == []


def test_spans_can_be_dropped() -> None:
    rows = to_dicts(score("45 minutes!", CHECKIN), keep_spans=False)
    assert rows == [{"kind": "ungrounded_duration"}]
    assert "span" in to_dicts(score("45 minutes!", CHECKIN), keep_spans=True)[0]


def test_bucketed_session_strings_count_as_durations() -> None:
    chat = {"session": "30-60 min", "time_of_day": "afternoon"}
    assert kinds("Half an hour in, nice.", chat) == []
    assert kinds("An hour already?", chat) == []
    assert kinds("Two hours already?", chat) == ["ungrounded_duration"]
    assert kinds("Over an hour now.", {"session": "1-2 h"}) == []


def test_minutes_inside_a_key_name_count_as_a_duration() -> None:
    """minutes_since_break is a duration even though "minutes" is not its last word."""
    context = {**CHECKIN, "minutes_since_break": 50, "last_feedback_minutes_ago": 90}
    assert kinds("50 minutes since your last break. Stretch?", context) == []
    assert kinds("It's been 90 minutes since you answered.", context) == []
    assert kinds("An hour and a half since you answered.", context) == []
    assert "ungrounded_duration" in kinds("70 minutes since your last break.", context)


def test_spelled_out_numbers_and_phrases() -> None:
    assert kinds("Thirty-seven minutes in!", CHECKIN) == ["ungrounded_duration"]
    assert kinds("Twenty five minutes in!", CHECKIN) == []
    assert kinds("A couple of hours already?", CHECKIN) == ["ungrounded_duration"]
    assert kinds("A couple of hours already?", {"active_minutes": 120}) == []
    assert kinds("Two and a half hours!", {"active_minutes": 150}) == []
    assert kinds("One and a half hours!", CHECKIN) == ["ungrounded_duration"]
    assert kinds("A dozen breaks!", CHECKIN) == ["ungrounded_number"]


@pytest.mark.parametrize(
    "text",
    [
        "Busy all morning?",
        "You've been at it the whole day.",
        "Going since lunch!",
        "Non-stop today!",
        "At it for hours!",
        "Such a long session.",
        "Been only a few minutes, really.",
    ],
)
def test_vague_but_specific_durations_need_the_context(text: str) -> None:
    assert "vague_duration" in kinds(text, CHECKIN)


def test_vague_durations_with_enough_known_time_pass() -> None:
    long_day = {"active_minutes": 180}
    assert kinds("At it for hours! Stretch?", long_day) == []
    assert kinds("Quite a while now. Stretch?", {"active_minutes": 60}) == []
    assert kinds("At it all morning? Stretch!", long_day) == ["vague_duration"]


def test_approximate_and_suggested_durations() -> None:
    assert kinds("Over an hour now!", {"active_minutes": 75}) == []
    assert kinds("Almost an hour now!", {"active_minutes": 50}) == []
    assert kinds("Almost an hour now!", CHECKIN) == ["ungrounded_duration"]
    assert kinds("About 20 minutes in.", {"active_minutes": 22}) == []
    assert kinds("Take five minutes to stretch?", CHECKIN) == []
    assert kinds("Take an hour off?", CHECKIN) == ["ungrounded_duration"]
    assert kinds("Five minutes since you started.", CHECKIN) == ["ungrounded_duration"]


def test_looking_away_is_not_perception() -> None:
    assert kinds("Could you look away from the screen for a bit?", CHECKIN) == []
    assert kinds("You look tired.", CHECKIN) == ["claims_perception"]
