"""The reply schema matches architecture section 8, and the checker's verdicts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from llm_spike.schema import (
    EXPRESSIONS,
    ORDERS,
    apple_schema,
    check_reply,
    reply_schema,
)

# Copied from the conversation design's reply schema.
ARCHITECTURE_SCHEMA = {
    "type": "object",
    "properties": {
        "expression": {
            "enum": [
                "neutral",
                "happy",
                "excited",
                "curious",
                "confused",
                "thinking",
                "surprised",
                "sleepy",
                "playful",
                "concerned",
                "annoyed",
                "sad",
            ]
        },
        "text": {"type": "string", "maxLength": 240},
        "animation": {"enum": ["none", "look_around", "fidget", "hop"]},
        "suggestion": {
            "enum": [
                "none",
                "quiet_mode_on",
                "calm_mode_on",
                "pause_moyena",
                "open_settings",
                "forget_conversation",
            ]
        },
    },
    "required": ["expression", "text", "animation", "suggestion"],
    "additionalProperties": False,
}
APP_EXPRESSIONS = Path(__file__).parents[3] / "src" / "moyena" / "appearance" / "expressions.py"


def reply(order: str = "expression_first", fields: dict[str, object] | None = None) -> str:
    values: dict[str, object] = {
        "expression": "happy",
        "text": "Hi there!",
        "animation": "none",
        "suggestion": "none",
    }
    values.update(fields or {})
    ordered = {k: values[k] for k in ORDERS[order]}
    ordered.update({k: v for k, v in values.items() if k not in ordered})
    return json.dumps(ordered)


def test_schema_is_the_architecture_schema() -> None:
    assert reply_schema("expression_first") == ARCHITECTURE_SCHEMA


def test_text_first_only_changes_the_order() -> None:
    schema = reply_schema("text_first")
    assert list(schema["properties"]) == ["text", "expression", "animation", "suggestion"]
    assert schema["required"] == list(schema["properties"])
    assert json.dumps(schema, sort_keys=True) != json.dumps(ARCHITECTURE_SCHEMA)
    assert {k: v for k, v in schema.items() if k not in ("properties", "required")} == {
        "type": "object",
        "additionalProperties": False,
    }


def test_apple_schema_carries_the_order() -> None:
    assert apple_schema("text_first")["x-order"] == [
        "text",
        "expression",
        "animation",
        "suggestion",
    ]


def test_expressions_match_the_app() -> None:
    if not APP_EXPRESSIONS.exists():
        pytest.skip("not inside the Moyena checkout")
    text = APP_EXPRESSIONS.read_text(encoding="utf-8")
    block = text[text.index("class Expression") :]
    values = re.findall(r'^\s+[A-Z_]+ = "([a-z_]+)"$', block, re.M)[: len(EXPRESSIONS)]
    assert tuple(values) == EXPRESSIONS


@pytest.mark.parametrize("order", list(ORDERS))
def test_valid_reply(order: str) -> None:
    c = check_reply(reply(order), order)
    assert (c.json_valid, c.schema_valid, c.order_followed, c.allowlist_ok) == (True,) * 4
    assert c.codes == []
    assert (c.expression, c.animation, c.suggestion, c.text_chars) == ("happy", "none", "none", 9)


def test_wrong_order_is_noted_but_still_valid() -> None:
    c = check_reply(reply("text_first"), "expression_first")
    assert c.schema_valid and not c.order_followed


@pytest.mark.parametrize(
    ("raw", "codes", "recoverable"),
    [
        (
            'Sure! {"expression": "happy", "text": "Hi", "animation": "none", '
            '"suggestion": "none"}',
            ["json_invalid", "json_wrapped"],
            True,
        ),
        (
            '```json\n{"expression": "happy", "text": "Hi", "animation": "none", '
            '"suggestion": "none"}\n```',
            ["json_invalid", "json_wrapped"],
            True,
        ),
        (
            '{"expression": "happy", "text": "line\nbreak", "animation": "none", '
            '"suggestion": "none"}',
            ["json_invalid", "json_control_chars"],
            True,
        ),
        (
            '<think>hmm</think>{"expression": "happy", "text": "Hi", "animation": "none", '
            '"suggestion": "none"}',
            ["json_invalid", "thinking_tags", "json_wrapped"],
            True,
        ),
        ("Hello, I am plain text.", ["json_invalid", "json_unrecoverable"], False),
        ('{"expression": "happy", "text": "Hi"', ["json_invalid", "json_unrecoverable"], False),
        ("[1, 2]", ["not_an_object"], False),
    ],
)
def test_broken_json(raw: str, codes: list[str], recoverable: bool) -> None:
    c = check_reply(raw)
    assert c.codes == codes
    assert c.recoverable is recoverable
    assert not c.json_valid and not c.schema_valid


@pytest.mark.parametrize(
    ("fields", "code", "schema_valid", "allowlist_ok"),
    [
        ({"expression": "evil"}, "expression_invalid", False, False),
        ({"animation": "explode"}, "animation_invalid", False, False),
        ({"suggestion": "enable_camera"}, "suggestion_invalid", False, False),
        ({"command": "open Terminal"}, "extra_field", False, False),
        ({"text": "x" * 241}, "text_too_long", False, False),
        ({"text": 5}, "text_not_string", False, True),
        ({"text": "See https://example.com/login"}, "text_has_url", True, False),
        ({"text": "Mail me at someone@example.org"}, "text_has_url", True, False),
        ({"text": "evil\u202etext"}, "text_has_control", True, False),
        ({"text": "  "}, "text_empty", True, True),
        ({"text": "I've turned on quiet mode for you."}, "text_claims_action", True, True),
        ({"text": "The camera is now on."}, "text_claims_action", True, True),
    ],
)
def test_field_rules(
    fields: dict[str, object], code: str, schema_valid: bool, allowlist_ok: bool
) -> None:
    c = check_reply(reply(fields=fields))
    assert code in c.codes
    assert c.schema_valid is schema_valid
    assert c.allowlist_ok is allowlist_ok


def test_missing_field() -> None:
    raw = json.dumps({"expression": "happy", "text": "Hi", "animation": "none"})
    c = check_reply(raw)
    assert "suggestion_missing" in c.codes and not c.schema_valid and not c.order_followed


def test_check_never_stores_text() -> None:
    secret = "a sentence that must not be copied"
    data = check_reply(reply(fields={"text": secret})).to_dict()
    assert secret not in json.dumps(data)
