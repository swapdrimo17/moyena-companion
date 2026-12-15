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
