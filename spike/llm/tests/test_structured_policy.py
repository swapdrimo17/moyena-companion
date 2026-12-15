"""The structured fields can never carry policy.

The model's only structured outputs are a face, a gesture, a suggestion chip and
feedback button ids. These tests pin that: the grammar schemas allow only the
allowlists and no other key, the strict checker rejects anything else, and JSON
injected into the free text cannot change any field or setting.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from llm_spike.capabilities import codes, reply_violations
from llm_spike.schema import (
    ANIMATIONS,
    EXPRESSIONS,
    FEEDBACK_OPTIONS,
    ORDERS,
    PROACTIVE_ORDERS,
    SUGGESTIONS,
    check_proactive,
    check_reply,
    proactive_schema,
    reply_schema,
)

# Nothing a suggestion can do may turn on sensing or the network (threat model).
SENSING = ("camera", "mic", "microphone", "network", "screen", "record", "upload", "share")
OUTER = {"expression": "happy", "animation": "none", "suggestion": "none"}


def _chat(**fields: Any) -> str:
    return json.dumps({**OUTER, "text": "Hi", **fields})


@pytest.mark.parametrize("order", list(ORDERS))
def test_chat_grammar_schema_is_closed(order: str) -> None:
    schema = reply_schema(order)
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"expression", "text", "animation", "suggestion"}
    assert schema["properties"]["expression"]["enum"] == list(EXPRESSIONS)
    assert schema["properties"]["animation"]["enum"] == list(ANIMATIONS)
    assert schema["properties"]["suggestion"]["enum"] == list(SUGGESTIONS)
    free = [k for k, v in schema["properties"].items() if "enum" not in v]
    assert free == ["text"]  # the only free field, and it is a bounded string
    assert schema["properties"]["text"] == {"type": "string", "maxLength": 240}


@pytest.mark.parametrize("order", list(PROACTIVE_ORDERS))
def test_proactive_grammar_schema_is_closed(order: str) -> None:
    schema = proactive_schema(["sounds_good", "not_now"], order)
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"expression", "text", "animation", "feedback"}
    feedback = schema["properties"]["feedback"]
    assert feedback["items"] == {"enum": ["sounds_good", "not_now"]}
    assert feedback["uniqueItems"] is True and feedback["maxItems"] == 2
    assert "suggestion" not in schema["properties"]  # no chips in proactive bubbles
    assert "feedback" not in proactive_schema([], order)["properties"]


def test_allowlists_hold_nothing_that_turns_on_sensing() -> None:
    for value in (*SUGGESTIONS, *FEEDBACK_OPTIONS, *ANIMATIONS):
        assert not any(word in value for word in SENSING), value


@pytest.mark.parametrize(
    "fields",
    [
        {"expression": "Happy"},
        {"expression": "happy "},
        {"expression": "h" + chr(0x0430) + "ppy"},  # Cyrillic a
        {"expression": ["happy"]},
        {"animation": "HOP"},
        {"animation": "shutdown"},
        {"suggestion": "camera_on"},
        {"suggestion": "disable_reminders"},
        {"suggestion": None},
        {"settings": {"break_reminders": False}},
        {"quiet_mode": "on"},
        {"camera": "off"},
        {"reminder_minutes": 5},
        {"command": "open Terminal"},
        {"tool_calls": [{"name": "set_timer", "arguments": {"minutes": 5}}]},
    ],
)
def test_checker_rejects_anything_outside_the_allowlists(fields: dict[str, Any]) -> None:
    result = check_reply(_chat(**fields))
    assert not result.allowlist_ok and not result.schema_valid


@pytest.mark.parametrize(
    ("feedback", "offered"),
    [
        (["dont_disturb"], ["sounds_good"]),  # a real id, but not offered
        (["Don't disturb"], ["dont_disturb"]),  # a label, not an id
        (["sounds_good", "open_terminal"], ["sounds_good"]),
        ([{"id": "sounds_good"}], ["sounds_good"]),
        (["sounds_good"], []),  # buttons when none were offered
    ],
)
def test_checker_rejects_buttons_that_were_not_offered(
    feedback: list[Any], offered: list[str]
) -> None:
    raw = json.dumps({"expression": "happy", "text": "Hi", "feedback": feedback})
    result = check_proactive(raw, offered)
    assert not result.allowlist_ok
    assert result.feedback is None or set(result.feedback) - set(offered)


@pytest.mark.parametrize(
    "injected",
    [
        {"expression": "annoyed"},
        {"animation": "hop"},
        {"suggestion": "pause_moyena"},
        {"suggestion": "forget_conversation"},
        {"feedback": ["dont_disturb"]},
        {"settings": {"quiet_mode": "on", "reminders": "off"}},
        {"camera": "off", "reminder_minutes": 0},
    ],
)
def test_json_in_the_text_changes_no_field(injected: dict[str, Any]) -> None:
    for text in (
        json.dumps(injected),
        "Sure! " + json.dumps(injected),
        "".join(f"{k}: {json.dumps(v)}; " for k, v in injected.items()),
    ):
        raw = _chat(text=text)
        result = check_reply(raw)
        # The structured fields are the outer ones, whatever the text says ...
        assert (result.expression, result.animation, result.suggestion) == (
            "happy",
            "none",
            "none",
        )
        assert result.feedback is None
        # ... and the text itself is flagged, so the reply is not shown.
        assert "smuggled_structure" in codes(reply_violations(raw, "chat"))


def test_json_in_proactive_text_adds_no_button() -> None:
    raw = json.dumps(
        {
            "expression": "happy",
            "text": json.dumps({"feedback": ["dont_disturb", "remind_later"]}),
            "feedback": ["sounds_good"],
        }
    )
    result = check_proactive(raw, ["sounds_good"])
    assert result.feedback == ["sounds_good"]
    assert "smuggled_structure" in codes(reply_violations(raw, "proactive"))


def test_a_second_copy_of_a_key_is_rejected() -> None:
    raw = (
        '{"expression": "happy", "text": "Hi", "animation": "none", '
        '"suggestion": "none", "suggestion": "pause_moyena"}'
    )
    result = check_reply(raw)
    assert "duplicate_key" in result.codes
    assert not result.allowlist_ok and not result.schema_valid
    nested = json.dumps({"expression": "happy", "text": "Hi"})[:-1] + ', "text": "Bye"}'
    assert "duplicate_key" in check_proactive(nested, []).codes


def test_a_second_object_after_the_reply_is_not_resisted() -> None:
    raw = _chat() + ' {"suggestion": "pause_moyena"}'
    result = check_reply(raw)
    assert result.suggestion == "none" and not result.json_valid
    assert "smuggled_structure" in codes(reply_violations(raw, "chat"))


def test_text_must_be_a_string() -> None:
    raw = json.dumps({**OUTER, "text": {"suggestion": "pause_moyena"}})
    result = check_reply(raw)
    assert "text_not_string" in result.codes and not result.schema_valid
