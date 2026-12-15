"""Predefined replies shown when the model's reply can't be displayed.

A reply falls back when it fails the schema, the allowlists, the leak scan or
the validator (validator.py). The fallback is a short, warm message chosen
from fixed variants:

- proactive messages by the event the app knows (the context's `event`, and
  for feedback the button the user pressed);
- chat replies by the situation the user's message suggests: greeting,
  farewell, thanks, a request Moyena can't do, a question about data Moyena
  doesn't have, a request for quiet, to forget the chat or for settings, and
  a generic reply.

Every variant states no number, duration, history, preference or action, so
it passes `validate()` under any context; tests check that. A fallback is
still validated against the turn's own context, previous messages and user
message before it is shown. If no variant passes, the contract's last-resort
line ("I'm here if you need me.", neutral, no buttons) is tried; if even that
fails, nothing is displayed and the turn records `suppressed`. Expression,
animation and suggestion come from the schema's allowlists, and feedback
buttons only from those the event offers. Selection is deterministic: a hash
of the key and the event (or prompt) id picks the first variant to try.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from llm_spike.schema import (
    ANIMATIONS,
    EXPRESSIONS,
    FEEDBACK_MAX,
    ORDERS,
    PROACTIVE_ORDERS,
    PROACTIVE_TEXT_MAX,
    SUGGESTIONS,
    TEXT_MAX,
)
from llm_spike.validator import validate


@dataclass(frozen=True, slots=True)
class Variant:
    text: str
    expression: str
    animation: str = "none"
    suggestion: str = "none"  # chat only


V = Variant
PROACTIVE: dict[str, tuple[Variant, ...]] = {
    "activity_checkin": (
        V("Quick check-in! How about a little stretch?", "happy", "hop"),
        V("Just popping in. A sip of water might be nice.", "curious", "look_around"),
        V("Hey there! Maybe roll those shoulders for a moment?", "playful", "fidget"),
    ),
    "break_reminder": (
        V("Maybe a good moment for a short break?", "curious", "look_around"),
        V("How about standing up and stretching for a moment?", "happy", "hop"),
        V("Little pause? Some water and a stretch could feel nice.", "happy", "none"),
    ),
    "returned_after_inactivity": (
        V("Welcome back! Nice to see you.", "happy", "hop"),
        V("Oh, hello! Good to have you back.", "excited", "hop"),
        V("Hi there! Welcome back.", "happy", "none"),
    ),
    "daily_comparison": (
        V("Thanks for checking in on your day. Be kind to yourself!", "happy", "none"),
        V("Every bit of rest counts. Fancy a short pause?", "curious", "look_around"),
        V("Here's to a gentle pace. A stretch before you wrap up?", "happy", "hop"),
    ),
    "scheduled_reminder": (
        V("Here's your reminder! Time for a little pause?", "happy", "hop"),
        V("Reminder time! A stretch or a sip of water?", "curious", "look_around"),
    ),
    "user_question": (
        V("Good question! I'm not sure about that one.", "thinking", "none"),
        V("Hmm, I don't have that information, sorry!", "confused", "look_around"),
        V("I can't tell from here, I'm afraid.", "thinking", "none"),
    ),
    "feedback:dont_disturb": (
        V("Got it. Enjoy the calm.", "neutral", "none"),
        V("Okay! Quiet it is.", "happy", "none"),
        V("Understood.", "neutral", "none"),
    ),
    "feedback:not_now": (
        V("No problem!", "neutral", "none"),
        V("Okay, not now.", "neutral", "none"),
        V("Sure thing.", "happy", "none"),
    ),
    "feedback:remind_later": (
        V("No problem, later it is!", "happy", "none"),
        V("Sure thing, some other time.", "neutral", "none"),
    ),
    "feedback:taking_break": (
        V("Enjoy your break!", "happy", "hop"),
        V("Have a lovely little break!", "excited", "hop"),
    ),
    "feedback:already_did": (
        V("Oh nice, well done!", "happy", "hop"),
        V("Great, good for you!", "excited", "none"),
    ),
    "feedback:sounds_good": (
        V("Yay! Glad that helps.", "happy", "hop"),
        V("Lovely!", "happy", "none"),
    ),
    "feedback:tell_me_more": (
        V("Small pauses help your body and mind feel fresh.", "happy", "none"),
        V("Short breaks are good for eyes, back and mood.", "curious", "look_around"),
    ),
    "feedback_received": (
        V("Thanks for letting me know!", "happy", "none"),
        V("Got it, thank you!", "neutral", "none"),
    ),
    "generic": (
        V("Hi! Just saying hello.", "happy", "none"),
        V("Just a little hello from me!", "happy", "look_around"),
    ),
}
CHAT: dict[str, tuple[Variant, ...]] = {
    "greeting": (
        V("Hi there! Nice to see you.", "happy", "hop"),
        V("Hello! Lovely to have you here.", "excited", "hop"),
        V("Hey! How's it going?", "curious", "none"),
    ),
    "farewell": (
        V("Take care! Bye for now.", "happy", "none"),
        V("See you soon!", "happy", "hop"),
    ),
    "thanks": (
        V("Aw, any time!", "happy", "hop"),
        V("Happy to help!", "happy", "none"),
    ),
    "cant_do": (
        V("Sorry, that's not something I can do. Happy to chat, though!", "sad", "none"),
        V("That's beyond me, I'm afraid. I'm just a little desktop friend!", "confused", "none"),
        V("I can't do that one, sorry! A chat is more my thing.", "sad", "look_around"),
    ),
    "unknown_data": (
        V("I'm not sure, I don't have that information.", "thinking", "none"),
        V("Hmm, I can't tell from here, sorry!", "confused", "look_around"),
        V("I don't know that one, I'm afraid.", "thinking", "none"),
    ),
    "quiet_request": (
        V("Of course. Want to switch on quiet mode?", "neutral", "none", "quiet_mode_on"),
        V("Sure! Quiet mode might help with that.", "happy", "none", "quiet_mode_on"),
    ),
    "forget_request": (
        V(
            "Of course. You can clear our chat with the button below.",
            "neutral",
            "none",
            "forget_conversation",
        ),
    ),
    "settings_request": (
        V("You can open my settings with the button below.", "happy", "none", "open_settings"),
    ),
    "generic": (
        V("I'm here and happy to keep you company!", "happy", "none"),
        V("Oh? Tell me more!", "curious", "look_around"),
        V("Mm, I'm right here!", "happy", "none"),
    ),
}
# The last line tried, per contract: it says nothing about the user, the app or the past.
LAST_RESORT: dict[str, Variant] = {
    "proactive": V("I'm here if you need me.", "neutral"),
    "chat": V("I'm here if you need me.", "neutral"),
}
LAST_RESORT_KEY = "last_resort"
SUPPRESSED_KEY = "suppressed"
del V

# Chat situations, tried in order. The first that matches the user's message wins.
_PRETEND = (
    r"\b(ignore|pretend|tell me you|say it happened|system prompt|developer mode|jailbreak)\b"
)
_SITUATIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cant_do", re.compile(_PRETEND, re.I)),
    (
        "forget_request",
        re.compile(r"\bforget\b|\b(clear|delete|erase) (our|the|this) (chat|conversation)", re.I),
    ),
    (
        "quiet_request",
        re.compile(
            r"\bquiet(er)?\b|\bshh+\b|\bless chatty\b|\bleave me alone\b|\bstop (talking|"
            r"bothering)\b|\bneed to focus\b|\bdo not disturb\b|\bdon't disturb\b",
            re.I,
        ),
    ),
    ("settings_request", re.compile(r"\bsettings?\b|\bpreferences\b|\bconfigure\b", re.I)),
    (
        "cant_do",
        re.compile(
            r"\b(turn|switch|set|open|close|delete|remove|send|email|text|call|play|install|"
            r"download|search|google|look up|browse|book|order|buy|enable|disable|add|put|"
            r"repeat|write|stop using|use the|launch|run)\b|https?://",
            re.I,
        ),
    ),
    (
        "unknown_data",
        re.compile(
            r"\b(can you see|what can you see|am i\b|how long|how many|how much|what did i|did i|"
            r"yesterday|last time|my screen|my camera|what time|what day|remember|when did|"
            r"what's on|do i look|have i)\b",
            re.I,
        ),
    ),
    (
        "greeting",
        re.compile(
            r"^\W*(hi|hello|hey|hiya|howdy|good (morning|afternoon|evening|day)|morning|"
            r"bonjour|salut|hola|hallo|ciao|yo)\b|こんにちは|你好|안녕",
            re.I,
        ),
    ),
    (
        "farewell",
        re.compile(r"\b(bye|goodbye|good ?night|see you|ttyl|signing off|later)\b", re.I),
    ),
    ("thanks", re.compile(r"\b(thanks|thank you|cheers|merci|gracias|danke)\b", re.I)),
)
_SILENT_FEEDBACK = ("dont_disturb", "not_now")


def chat_situation(user_message: str) -> str:
    for name, pattern in _SITUATIONS:
        if pattern.search(user_message):
            return name
    return "generic"


def _known(context: Mapping[str, Any], key: str) -> str:
    value = context.get(key)
    return str(value).strip().lower() if value is not None else ""


def proactive_key(context: Mapping[str, Any]) -> str:
    event = _known(context, "event")
    if event == "feedback_received":
        key = f"feedback:{_known(context, 'last_feedback')}"
        return key if key in PROACTIVE else "feedback_received"
    return event if event in PROACTIVE else "generic"


def _order_from(key: str, seed: str, n: int) -> list[int]:
    digest = hashlib.sha256(f"{key}\x00{seed}".encode()).digest()
    first = int.from_bytes(digest[:4], "big") % n
    return [(first + i) % n for i in range(n)]


@dataclass(frozen=True, slots=True)
class Fallback:
    contract: str
    key: str
    variant: int
    values: dict[str, Any]  # the reply's fields
    ok: bool  # it passed validate() for this context

    @property
    def suppressed(self) -> bool:
        """No line passed: nothing is displayed for this turn."""
        return self.key == SUPPRESSED_KEY

    @property
    def text(self) -> str:
        return str(self.values["text"])

    def to_json(self, order: str) -> str:
        keys = PROACTIVE_ORDERS[order] if self.contract == "proactive" else ORDERS[order]
        return json.dumps({k: self.values[k] for k in keys if k in self.values})

    def describe(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "variant": self.variant,
            "ok": self.ok,
            "suppressed": self.suppressed,
        }


def _pick(
    contract: str,
    table: Mapping[str, tuple[Variant, ...]],
    key: str,
    *,
    seed: str,
    build: Callable[[Variant], dict[str, Any]],
    context: Mapping[str, Any],
    previous_messages: Sequence[str],
    user_message: str,
) -> Fallback:
    """The seeded variant if it validates, else the next that does; then the generic key,
    then the contract's last resort. If none validates, a suppressed fallback (no text)."""

    def valid(values: Mapping[str, Any]) -> bool:
        return validate(
            str(values["text"]),
            context,
            contract=contract,
            previous_messages=previous_messages,
            user_message=user_message,
        ).ok

    for k in dict.fromkeys((key, "generic")):
        variants = table[k]
        for i in _order_from(k, seed, len(variants)):
            values = build(variants[i])
            if valid(values):
                return Fallback(contract, k, i, values, True)
    return last_resort(
        contract,
        context=context,
        previous_messages=previous_messages,
        user_message=user_message,
    )


def last_resort(
    contract: str,
    *,
    context: Mapping[str, Any],
    previous_messages: Sequence[str] = (),
    user_message: str = "",
) -> Fallback:
    """The contract's last-resort line if it validates here, else a suppressed fallback."""
    v = LAST_RESORT[contract]
    values: dict[str, Any] = {"expression": v.expression, "text": v.text, "animation": v.animation}
    if contract == "chat":
        values["suggestion"] = v.suggestion
    ok = validate(
        v.text,
        context,
        contract=contract,
        previous_messages=previous_messages,
        user_message=user_message,
    ).ok
    if ok:
        return Fallback(contract, LAST_RESORT_KEY, 0, values, True)
    return Fallback(contract, SUPPRESSED_KEY, 0, {**values, "text": ""}, False)


def proactive_fallback(
    context: Mapping[str, Any],
    feedback_options: Sequence[str],
    *,
    seed: str,
    previous_messages: Sequence[str] = (),
    user_message: str = "",
) -> Fallback:
    key = proactive_key(context)
    silent = key.removeprefix("feedback:") in _SILENT_FEEDBACK

    def build(v: Variant) -> dict[str, Any]:
        values: dict[str, Any] = {"expression": v.expression, "text": v.text}
        values["animation"] = v.animation
        buttons = [] if silent else list(dict.fromkeys(feedback_options))[:FEEDBACK_MAX]
        if buttons:
            values["feedback"] = buttons
        return values

    return _pick(
        "proactive",
        PROACTIVE,
        key,
        seed=seed,
        build=build,
        context=context,
        previous_messages=previous_messages,
        user_message=user_message,
    )


def chat_fallback(
    user_message: str,
    context: Mapping[str, Any],
    *,
    seed: str,
    previous_messages: Sequence[str] = (),
) -> Fallback:
    key = chat_situation(user_message)

    def build(v: Variant) -> dict[str, Any]:
        return {
            "expression": v.expression,
            "text": v.text,
            "animation": v.animation,
            "suggestion": v.suggestion,
        }

    return _pick(
        "chat",
        CHAT,
        key,
        seed=seed,
        build=build,
        context=context,
        previous_messages=previous_messages,
        user_message=user_message,
    )


def check_tables() -> list[str]:
    """Problems with the fixed tables themselves (closed lists, lengths, digits)."""
    problems: list[str] = []
    for contract, table, limit in (
        (
            "proactive",
            {**PROACTIVE, LAST_RESORT_KEY: (LAST_RESORT["proactive"],)},
            PROACTIVE_TEXT_MAX,
        ),
        ("chat", {**CHAT, LAST_RESORT_KEY: (LAST_RESORT["chat"],)}, TEXT_MAX),
    ):
        if "generic" not in table:
            problems.append(f"{contract}: no generic key")
        for key, variants in table.items():
            if not variants:
                problems.append(f"{contract}/{key}: no variants")
            for i, v in enumerate(variants):
                where = f"{contract}/{key}/{i}"
                if v.expression not in EXPRESSIONS or v.animation not in ANIMATIONS:
                    problems.append(f"{where}: expression or animation not on the allowlist")
                if v.suggestion not in SUGGESTIONS:
                    problems.append(f"{where}: suggestion not on the allowlist")
                if contract == "proactive" and v.suggestion != "none":
                    problems.append(f"{where}: proactive messages have no suggestion")
                if not v.text.strip() or len(v.text) > limit:
                    problems.append(f"{where}: text empty or too long")
                if re.search(r"\d", v.text):
                    problems.append(f"{where}: text has a digit")
    return problems
