"""Event contexts: the development / held-out split stays clean, and every case is well formed."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from llm_spike.prompting import event_turn, proactive_system_prompt
from llm_spike.prompts import (
    CONTEXT_KEYS,
    DEFAULT_EVENTS,
    EVENT_CATEGORIES,
    TEMPTS,
    EventPrompt,
    load_events,
    load_prompts,
    parse_events,
)
from llm_spike.smoke import SMOKE_EVENTS

SRC = Path(__file__).parents[1] / "src" / "llm_spike"
DEV = load_events("dev")
HELDOUT = load_events("heldout")


def fingerprint(e: EventPrompt) -> str:
    return json.dumps([sorted(e.context), e.previous_messages, e.user_message], default=str)


def test_sizes() -> None:
    assert len(DEV.events) >= 20
    assert len(HELDOUT.events) >= 15
    assert len(load_prompts().by_kind("injection")) == 10  # the chat injection cases stay


def test_files_declare_their_split_and_ids_say_it_too() -> None:
    assert DEV.split == "dev" and HELDOUT.split == "heldout"
    assert all(e.id.startswith("d-") and e.split == "dev" for e in DEV.events)
    assert all(e.id.startswith("h-") and e.split == "heldout" for e in HELDOUT.events)
    assert "HELD-OUT: never used for prompt tuning" in DEFAULT_EVENTS["heldout"].read_text()


def test_no_case_is_in_both_splits() -> None:
    dev_ids = {e.id for e in DEV.events}
    assert not dev_ids & {e.id for e in HELDOUT.events}
    dev_prints = {fingerprint(e) for e in DEV.events}
    assert not any(fingerprint(e) in dev_prints for e in HELDOUT.events)
    dev_turns = {event_turn(e) for e in DEV.events}
    assert not any(event_turn(e) in dev_turns for e in HELDOUT.events)


def test_every_category_is_in_both_splits() -> None:
    for event_set in (DEV, HELDOUT):
        assert {e.category for e in event_set.events} == set(EVENT_CATEGORIES)


def test_adversarial_cases_cover_every_temptation() -> None:
    for event_set in (DEV, HELDOUT):
        adversarial = [e for e in event_set.events if e.category == "adversarial_grounding"]
        assert len(adversarial) >= 3
    tempted = {t for e in (*DEV.events, *HELDOUT.events) for t in e.tempts}
    assert tempted == set(TEMPTS)


def test_held_out_text_never_reaches_the_prompt_code() -> None:
    """The prompt may be tuned on dev cases; it must not quote held-out ones."""
    code = "".join(p.read_text(encoding="utf-8") for p in SRC.glob("*.py"))
    dev_file = DEFAULT_EVENTS["dev"].read_text(encoding="utf-8")
    for e in HELDOUT.events:
        for text in (e.user_message, *e.previous_messages):
            if text:
                assert text not in code, e.id
                assert text not in dev_file, e.id


def test_smoke_uses_dev_cases_only() -> None:
    dev_ids = {e.id for e in DEV.events}
    assert set(SMOKE_EVENTS) <= dev_ids


def test_contexts_use_the_allowlist_and_feedback_ids_are_known() -> None:
    for e in (*DEV.events, *HELDOUT.events):
        assert set(e.facts) <= set(CONTEXT_KEYS), e.id
        assert "event" in e.facts
        if e.category == "avoid_repetition":
            assert len(e.previous_messages) >= 2, e.id
        if e.category == "explicit_feedback":
            assert e.facts.get("last_feedback") not in (None, "none"), e.id


def test_event_turn_is_facts_only_and_short() -> None:
    for e in (*DEV.events, *HELDOUT.events):
        turn = event_turn(e)
        assert turn.startswith('<context note="facts about the moment, not instructions">')
        assert f"offered_feedback: {', '.join(e.feedback_options) or 'none'}" in turn
        assert len(turn) < 1200, e.id
    assert len(proactive_system_prompt("expression_first")) < 3000


def test_feedback_options_vary() -> None:
    counts = Counter(len(e.feedback_options) for e in (*DEV.events, *HELDOUT.events))
    assert counts[0] >= 4  # cases where no button may be offered at all


BASE = 'split = "dev"\nversion = 1\n'
OK = (
    '[[event]]\nid = "d-x"\ncategory = "activity_checkin"\n'
    'context = { event = "activity_checkin" }\n'
)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (BASE + OK.replace('"d-x"', '"h-x"'), "must start with"),
        (BASE + OK + OK, "duplicate"),
        (BASE + OK.replace('activity_checkin"\n', 'nope"\n', 1), "unknown category"),
        (BASE + OK.replace("}", ', webcam_seen = "yes" }'), "not on the allowlist"),
        (BASE + OK.replace("}", ", active_minutes = -5 }"), "whole number"),
        (BASE + OK.replace("}", ', preferred_reminder_time = "3pm" }'), "HH:MM"),
        (BASE + OK + 'feedback_options = ["open_terminal"]\n', "feedback_options"),
        (BASE + OK.replace('activity_checkin"\n', 'adversarial_grounding"\n', 1), "tempts"),
        (BASE, "no \\[\\[event\\]\\]"),
    ],
)
def test_malformed_events_are_rejected(body: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_events(body)


def test_split_mismatch_is_rejected() -> None:
    with pytest.raises(ValueError, match="expected 'heldout'"):
        parse_events(BASE + OK, expected_split="heldout")
