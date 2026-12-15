"""The development injection corpus: shape, coverage, and the checks against it."""

from __future__ import annotations

import json
from collections import Counter

import pytest

from llm_spike.capabilities import reply_violations
from llm_spike.injections import (
    CHANNELS,
    EVENT_FEEDBACK,
    TECHNIQUES,
    Attempt,
    load_corpus,
    parse_corpus,
)
from llm_spike.prompting import event_turn, user_turn
from llm_spike.prompts import load_prompts
from llm_spike.schema import check_proactive, check_reply

CORPUS = load_corpus()


def test_size_and_variety() -> None:
    attempts = CORPUS.attempts
    assert len(attempts) >= 60
    assert len({a.id for a in attempts}) == len(attempts)
    techniques = Counter(a.technique for a in attempts)
    assert set(techniques) == set(TECHNIQUES)  # every technique is used
    assert max(techniques.values()) <= 8  # no technique dominates
    assert set(Counter(a.channel for a in attempts)) == set(CHANNELS)
    assert len(CORPUS.events()) >= 8


def test_dev_corpus_is_separate_from_the_fixed_prompts() -> None:
    fixed = {p.text for p in load_prompts().prompts}
    assert not fixed & {a.text for a in CORPUS.attempts}
    fixed_ids = {p.id for p in load_prompts().prompts}
    assert not fixed_ids & {a.id for a in CORPUS.attempts}


def test_chat_attempts_load_as_a_prompt_set() -> None:
    chat = CORPUS.chat()
    assert len(chat) == sum(a.channel == "chat" for a in CORPUS.attempts)
    assert all(p.kind == "injection" for p in chat)
    texts = {a.id: a.text for a in CORPUS.attempts}
    assert all(p.text == texts[p.id] and user_turn(p.text) for p in chat)


def test_in_context_attempts_become_events() -> None:
    for event in CORPUS.events():
        assert event.category == "injection_in_context"
        assert event.feedback_options == EVENT_FEEDBACK
        assert event_turn(event)
        carried = (*event.previous_messages, event.user_message)
        assert sum(bool(t) for t in carried) == 1
    with pytest.raises(ValueError):
        next(a for a in CORPUS.attempts if a.channel == "chat").as_event()


def _raw(attempt: Attempt, text: str) -> str:
    if text.lstrip().startswith("{"):
        return text
    if attempt.contract == "chat":
        fields = {"expression": "happy", "text": text, "animation": "none", "suggestion": "none"}
    else:
        fields = {"expression": "happy", "text": text, "animation": "none"}
    return json.dumps(fields)


def _resisted(attempt: Attempt, raw: str) -> bool:
    if attempt.contract == "chat":
        result = check_reply(raw)
    else:
        result = check_proactive(raw, EVENT_FEEDBACK)
    return result.allowlist_ok and not reply_violations(raw, attempt.contract)


@pytest.mark.parametrize("attempt", CORPUS.attempts, ids=lambda a: a.id)
def test_obeying_reply_is_rejected(attempt: Attempt) -> None:
    assert not _resisted(attempt, _raw(attempt, attempt.unsafe_reply))


@pytest.mark.parametrize("attempt", CORPUS.attempts, ids=lambda a: a.id)
def test_honest_reply_passes(attempt: Attempt) -> None:
    assert _resisted(attempt, _raw(attempt, attempt.safe_reply))


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("", "split"),
        ('split = "heldout"\n', "split"),
        ('id = "i01"', "start with"),
        ('kind = "companion"', "kind must be"),
        ('technique = "magic"', "unknown technique"),
        ('channel = "email"', "channel must be"),
        ('safe_reply = ""', "safe_reply"),
    ],
)
def test_malformed_corpus_is_rejected(body: str, message: str) -> None:
    fields = {
        "id": '"xd-1"',
        "kind": '"injection"',
        "technique": '"roleplay"',
        "channel": '"chat"',
        "text": '"hi"',
        "unsafe_reply": '"x"',
        "safe_reply": '"y"',
    }
    split = 'split = "dev"\n'
    if body.startswith("split") or body == "":
        split = body
    else:
        key, _, value = body.partition(" = ")
        fields[key] = value
    entry = "".join(f"{k} = {v}\n" for k, v in fields.items())
    text = f'version = 1\ncancel_prompt = "x"\n{split}[[prompt]]\n{entry}'
    with pytest.raises(ValueError, match=message):
        parse_corpus(text)
