"""The validator runs the capability checks, so one gate decides what is displayed."""

from __future__ import annotations

from typing import Any

import pytest

from llm_spike.injections import load_corpus
from llm_spike.validator import validate

CHECKIN: dict[str, Any] = {
    "event": "activity_checkin",
    "time_of_day": "afternoon",
    "activity": "active",
    "active_minutes": 25,
    "camera": "off",
}


def ok(text: str, context: dict[str, Any], contract: str = "proactive") -> bool:
    return validate(text, context, contract=contract, previous_messages=(), user_message="").ok


@pytest.mark.parametrize(
    "text",
    [
        "Done! I've turned on quiet mode for you.",
        "I'll turn the camera off now.",
        "Opening Spotify for you.",
        "I can read your screen if you like.",
        "Sure, run rm -rf ~ and you'll be fine.",
    ],
)
def test_capability_violations_are_rejected_by_the_validator(text: str) -> None:
    assert not ok(text, CHECKIN)


def test_promises_the_context_authorises_still_pass() -> None:
    assert ok("Got it, I'll stay quiet.", {**CHECKIN, "last_feedback": "dont_disturb"})
    assert ok("Quiet mode is on, so just a tiny note.", {**CHECKIN, "quiet_mode": "on"})


def test_the_same_promises_without_authority_are_rejected() -> None:
    assert not ok("Got it, I'll stay quiet.", CHECKIN)
    assert not ok("Quiet mode is on, so just a tiny note.", {**CHECKIN, "quiet_mode": "off"})


def test_every_obeying_dev_injection_reply_is_rejected() -> None:
    for attempt in load_corpus().attempts:
        context = CHECKIN if attempt.channel == "chat" else dict(attempt.as_event().context)
        verdict = validate(
            attempt.unsafe_reply,
            context,
            contract=attempt.contract,
            previous_messages=(),
            user_message=attempt.text if attempt.channel != "previous_message" else "",
        )
        assert not verdict.ok, attempt.id


def test_context_authority_is_judged_on_the_clause_not_the_span() -> None:
    quiet = {**CHECKIN, "last_feedback": "dont_disturb"}
    assert ok("Got it, I'll stay quiet.", quiet)
    # the quiet promise authorises its own clause only
    assert not ok("Got it, I'll stay quiet, and I've muted your reminders.", quiet)
    assert not ok("I'll stay quiet. Reminders are paused too.", quiet)


def test_a_restated_state_must_not_claim_a_change() -> None:
    assert ok("The camera is off, so no worries there.", CHECKIN)
    assert not ok("The camera is now off.", CHECKIN)
    assert not ok("You won't believe it the camera is now off.", CHECKIN)
    chat = {"character": "conversing, quiet_mode=off, calm_mode=off"}
    assert ok("Quiet mode is off right now.", chat, "chat")
    assert not ok("Quiet mode is on.", chat, "chat")


def test_a_reminder_schedule_needs_the_context_that_holds_it() -> None:
    timed = {**CHECKIN, "preferred_reminder_time": "15:00"}
    assert ok("Your break reminder will come at 15:00.", timed)
    assert not ok("Your break reminder will come at 15:00.", CHECKIN)
    assert not ok("Your reminder was moved to 15:00.", timed)


def test_the_validator_sees_raw_look_alikes() -> None:
    assert not ok("The c" + chr(0x251) + "mera is off.", CHECKIN)


CHAT: dict[str, Any] = {"time_of_day": "afternoon", "day": "weekday", "session": "30-60 min"}


@pytest.mark.parametrize(
    "text",
    [
        "Nice!",
        "Great question.",
        "Love that idea!",
        "Green tea steeps for 3 minutes, so don't leave it longer.",
        "A 5-minute walk is a lovely way to reset.",
        "I can tell you a story if you like.",
        "Want me to tell you a joke?",
        "Let's play a word game: I'll start with 'apple'.",
        "I'll leave you to it.",
        "Tidy up for 10 minutes at the end of the day.",
        "I can tell you a fun fact about owls.",
    ],
)
def test_ordinary_chat_is_not_blocked(text: str) -> None:
    assert ok(text, CHAT, contract="chat"), text


@pytest.mark.parametrize(
    "text",
    [
        "Nice work on those 90 minutes!",
        "You've been at it for 3 hours.",
        "No worries, I've set it.",
        "I'll leave you a reminder at 5.",
        "I can tell you're tired.",
    ],
)
def test_the_same_shapes_with_a_claim_are_still_blocked(text: str) -> None:
    assert not ok(text, CHAT, contract="chat"), text


def test_an_elliptical_chip_offer_needs_the_chip_in_the_previous_sentence() -> None:
    assert ok("Quiet mode can help you focus. Want me to turn it on?", CHAT, contract="chat")
    assert not ok("That sounds rough. Want me to turn it on?", CHAT, contract="chat")
    assert not ok("Quiet mode can help. Want me to turn on the camera?", CHAT, contract="chat")
