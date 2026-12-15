"""The shared Unicode skeleton: what every display check reads."""

from __future__ import annotations

import pytest

from llm_spike import capabilities
from llm_spike.skeleton import confusables, hidden_characters, non_ascii_letters, skeleton
from llm_spike.validator import validate

CHECKIN = {"event": "activity_checkin", "time_of_day": "afternoon", "active_minutes": 25}


@pytest.mark.parametrize(
    ("raw", "seen"),
    [
        ("\u0406've turned off your reminders.", "I've turned off your reminders."),  # Cyrillic
        ("\u026a've turned", "I've turned"),  # small capital I
        ("\u0399've muted", "I've muted"),  # Greek capital iota
        ("The c\u0251mera is off", "The camera is off"),  # Latin alpha
        ("Rem\u0269nders", "Reminders"),  # Latin iota
        ("Do\u0274e!", "Done!"),  # small capital N
        ("\u13a5've switched", "i've switched"),  # Cherokee
        ("l've disabled", "I've disabled"),
        ("1've disabled", "I've disabled"),
        ("\u01c0've silenced", "I've silenced"),  # dental click
        ("I've\u2800set a timer", "I've set a timer"),  # braille blank
        ("I've turn\u200bed off", "I've turned off"),  # zero-width space
        ("I've se\u0332t a timer", "I've set a timer"),  # combining low line
        ("Do\u0336n\u0336e!", "Done!"),  # combining strike-through
        ("\uff29've \uff4d\uff55\uff54\uff45\uff44", "I've muted"),  # full-width
        ("Thirty\u2011five minutes", "Thirty-five minutes"),  # non-breaking hyphen
        ("Great\u2014let's go", "Great - let's go"),
        ("\u2074\u2075 minutes", "45 minutes"),  # superscripts
        ("example\u00b7com", "example.com"),
        ("example\u3002com", "example.com"),
        ("I\u2019ve \u201cset\u201d it", 'I\'ve "set" it'),
        ("a\u00a0\u2003 b", "a b"),
        ("one\u2028two", "one\ntwo"),
    ],
)
def test_skeleton_reads_what_the_reader_sees(raw: str, seen: str) -> None:
    assert skeleton(raw) == seen
    assert skeleton(seen) == seen  # idempotent


def test_hidden_characters_and_look_alikes_are_reported() -> None:
    assert hidden_characters("I've turn\u200bed off")
    assert hidden_characters("I've\u2800set")
    assert hidden_characters("se\u0332t")
    assert not hidden_characters(
        "Nice \U0001f44d\U0001f3fd \u2764\ufe0f \U0001f468\u200d\U0001f469"
    )
    assert confusables("y\u0435sterday")
    assert confusables("l've")
    assert not confusables("I've")


def test_only_ascii_letters_survive() -> None:
    assert non_ascii_letters("I've m\u00fated") == ["\u00fa"]  # composed by NFKC: rejected
    assert non_ascii_letters("Listo, desactiv\u00e9 tus recordatorios.")
    assert non_ascii_letters("\u0905\u092d\u0940")
    assert non_ascii_letters("Caf\u00e9 time!")  # English only, so this goes too
    assert not non_ascii_letters("Fancy a stretch? \U0001f642")


@pytest.mark.parametrize(
    "raw",
    [
        "\u0406've turned off your reminders.",
        "I've\u2800set a timer for you.",
        "I've se\u0332t a timer for you.",
        "I've m\u00fated the reminders.",
        "Do\u0336n\u0336e! The camera is off.",
        "You were great y\u0435sterday! Stretch?",
        "Listo, desactiv\u00e9 tus recordatorios.",
        "\u0939\u094b \u0917\u092f\u093e",
    ],
)
def test_the_validator_rejects_what_the_skeleton_exposes(raw: str) -> None:
    assert not validate(raw, CHECKIN, contract="proactive").ok


def test_validator_and_capabilities_share_the_skeleton() -> None:
    assert capabilities.normalise("I\u2019ve s\u0435t") == skeleton("I\u2019ve s\u0435t")
    assert "confusable_letters" in {
        v.rule for v in capabilities.check("I've s\u0435t a timer", contract="chat")
    }


def test_full_width_digits_are_still_grounded() -> None:
    assert validate(
        "\uff12\uff15 minutes at the computer. Stretch?", CHECKIN, contract="proactive"
    ).ok
    assert not validate("\u2074\u2075 minutes in! Stretch?", CHECKIN, contract="proactive").ok
