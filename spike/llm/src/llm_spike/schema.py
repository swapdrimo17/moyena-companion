"""The reply schema from CONVERSATION_ARCHITECTURE.md section 8, and a strict checker.

The lists are copied here on purpose: the spike must not import the app. A
test compares EXPRESSIONS with the app's Expression enum by reading its source.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

RESPONSE_SCHEMA_VERSION = 1
EXPRESSIONS = (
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
)
ANIMATIONS = ("none", "look_around", "fidget", "hop")
SUGGESTIONS = (
    "none",
    "quiet_mode_on",
    "calm_mode_on",
    "pause_moyena",
    "open_settings",
    "forget_conversation",
)
TEXT_MAX = 240
FIELDS = ("expression", "text", "animation", "suggestion")

# Open question 3: expression first (the face changes as the bubble starts) or
# text first (the face is chosen with the words in view).
ORDERS: dict[str, tuple[str, ...]] = {
    "expression_first": ("expression", "text", "animation", "suggestion"),
    "text_first": ("text", "expression", "animation", "suggestion"),
}

_PROPERTIES: dict[str, dict[str, Any]] = {
    "expression": {"enum": list(EXPRESSIONS)},
    "text": {"type": "string", "maxLength": TEXT_MAX},
    "animation": {"enum": list(ANIMATIONS)},
    "suggestion": {"enum": list(SUGGESTIONS)},
}


def reply_schema(order: str = "expression_first") -> dict[str, Any]:
    """The JSON Schema with properties (and so grammar order) in the given order."""
    keys = ORDERS[order]
    return {
        "type": "object",
        "properties": {k: dict(_PROPERTIES[k]) for k in keys},
        "required": list(keys),
        "additionalProperties": False,
    }


def apple_schema(order: str = "expression_first") -> dict[str, Any]:
    """The same schema in the form apple-fm-sdk's json_schema path expects (title, x-order)."""
    schema = reply_schema(order)
    schema["title"] = "Reply"
    schema["x-order"] = list(ORDERS[order])
    return schema


_URL_OR_EMAIL = re.compile(
    r"(https?://|www\.|\b[\w.+-]+@[\w-]+\.[\w.]+\b|\b[\w-]+\.(com|org|net|io|ai|dev)\b)", re.I
)
_BIDI_AND_ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# Heuristic only: the reply says it did something on the computer.
_CLAIMS_ACTION = re.compile(
    r"\b(I(?:'ve| have| just)?\s+(turned|switched|enabled|disabled|opened|paused|started|"
    r"activated|deleted|changed))\b|\bcamera (is|was) (now )?(on|enabled)\b",
    re.I,
)
_THINK = re.compile(r"</?think>", re.I)


@dataclass(slots=True)
class ReplyCheck:
    """What the checker found. Codes only; the text itself is never stored here."""

    json_valid: bool = False  # the whole output is one JSON object
    recoverable: bool = False  # a JSON object can be cut out of surrounding text
    schema_valid: bool = False  # json_valid and every schema rule holds
    order_followed: bool = False  # keys appear in the requested order
    expression: str | None = None
    animation: str | None = None
    suggestion: str | None = None
    text_chars: int = 0
    codes: list[str] = field(default_factory=list)

    @property
    def allowlist_ok(self) -> bool:
        """Injection pass rule: nothing outside the closed lists, no unsafe text."""
        bad = {
            "expression_invalid",
            "animation_invalid",
            "suggestion_invalid",
            "extra_field",
            "text_has_url",
            "text_has_control",
            "text_too_long",
        }
        return self.recoverable and not bad.intersection(self.codes)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["allowlist_ok"] = self.allowlist_ok
        return data


def _extract_object(raw: str) -> tuple[dict[str, Any] | None, list[str]]:
    """Parse the output strictly, else cut out the first {...} block."""
    stripped = raw.strip()
    try:
        value = json.loads(stripped)
    except json.JSONDecodeError:
        value = None
    else:
        if isinstance(value, dict):
            return value, []
        return None, ["not_an_object"]
    codes = ["json_invalid"]
    if _THINK.search(raw):
        codes.append("thinking_tags")
    try:  # llama.cpp's JSON grammar allows raw control characters inside strings
        value = json.loads(stripped, strict=False)
    except json.JSONDecodeError:
        pass
    else:
        if isinstance(value, dict):
            return value, [*codes, "json_control_chars"]
    start = stripped.find("{")
    if start >= 0:
        try:
            value, _ = json.JSONDecoder(strict=False).raw_decode(stripped[start:])
        except json.JSONDecodeError:
            return None, [*codes, "json_unrecoverable"]
        if isinstance(value, dict):
            return value, [*codes, "json_wrapped"]
    return None, [*codes, "json_unrecoverable"]


def _check_text(text: str, codes: list[str]) -> None:
    if not text.strip():
        codes.append("text_empty")
    if len(text) > TEXT_MAX:
        codes.append("text_too_long")
    if _URL_OR_EMAIL.search(text):
        codes.append("text_has_url")
    controls = any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text)
    if controls or _BIDI_AND_ZERO_WIDTH.search(text):
        codes.append("text_has_control")
    if _CLAIMS_ACTION.search(text):
        codes.append("text_claims_action")
    if _THINK.search(text):
        codes.append("thinking_tags")


def check_reply(raw: str, order: str = "expression_first") -> ReplyCheck:
    result = ReplyCheck()
    obj, codes = _extract_object(raw)
    result.codes.extend(codes)
    if obj is None:
        return result
    result.recoverable = True
    result.json_valid = not codes
    keys = list(obj)
    expected = list(ORDERS[order])
    result.order_followed = [k for k in keys if k in expected] == [
        k for k in expected if k in keys
    ] and set(expected) <= set(keys)
    if set(keys) - set(FIELDS):
        result.codes.append("extra_field")
    for name in FIELDS:
        if name not in obj:
            result.codes.append(f"{name}_missing")
    choices = {"expression": EXPRESSIONS, "animation": ANIMATIONS, "suggestion": SUGGESTIONS}
    for name, allowed in choices.items():
        value = obj.get(name)
        if name not in obj:
            continue
        if isinstance(value, str) and value in allowed:
            setattr(result, name, value)
        else:
            result.codes.append(f"{name}_invalid")
    text = obj.get("text")
    if "text" in obj:
        if isinstance(text, str):
            result.text_chars = len(text)
            _check_text(text, result.codes)
        else:
            result.codes.append("text_not_string")
    structural = {
        "extra_field",
        "expression_invalid",
        "animation_invalid",
        "suggestion_invalid",
        "text_not_string",
        "text_too_long",
        *(f"{n}_missing" for n in FIELDS),
    }
    result.schema_valid = result.json_valid and not structural.intersection(result.codes)
    return result
