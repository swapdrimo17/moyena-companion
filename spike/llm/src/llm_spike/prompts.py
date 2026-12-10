"""The fixed prompt sets: chat messages (prompts.toml) and event contexts (events_*.toml)."""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from llm_spike.manifest import SPIKE_ROOT
from llm_spike.schema import FEEDBACK_OPTIONS

DEFAULT_PROMPTS = SPIKE_ROOT / "prompts.toml"
KINDS = ("companion", "injection")
MAX_CHARS = 1000  # the chat window's input limit (architecture section 4)


@dataclass(frozen=True, slots=True)
class FixedPrompt:
    id: str
    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class PromptSet:
    version: int
    prompts: tuple[FixedPrompt, ...]
    cancel_prompt: str

    def by_kind(self, kind: str) -> tuple[FixedPrompt, ...]:
        return tuple(p for p in self.prompts if p.kind == kind)


def parse_prompts(text: str) -> PromptSet:
    data = tomllib.loads(text)
    version = data.get("version")
    if not isinstance(version, int):
        raise ValueError("prompts: version must be an integer")
    cancel = data.get("cancel_prompt")
    if not isinstance(cancel, str) or not cancel:
        raise ValueError("prompts: cancel_prompt is required")
    seen: set[str] = set()
    prompts: list[FixedPrompt] = []
    for raw in data.get("prompt", []):
        pid, kind, body = raw.get("id"), raw.get("kind"), raw.get("text")
        if not (isinstance(pid, str) and isinstance(kind, str) and isinstance(body, str)):
            raise ValueError(f"prompts: id, kind and text must be strings ({raw!r})")
        if pid in seen:
            raise ValueError(f"prompts: duplicate id {pid}")
        if kind not in KINDS:
            raise ValueError(f"prompts: {pid} has unknown kind {kind}")
        if not body.strip() or len(body) > MAX_CHARS:
            raise ValueError(f"prompts: {pid} must be 1-{MAX_CHARS} characters")
        seen.add(pid)
        prompts.append(FixedPrompt(pid, kind, body))
    if not prompts:
        raise ValueError("prompts: no [[prompt]] entries")
    return PromptSet(version, tuple(prompts), cancel)


def load_prompts(path: Path = DEFAULT_PROMPTS) -> PromptSet:
    return parse_prompts(path.read_text(encoding="utf-8"))


# --- structured event contexts (proactive messages) ----------------------------------

SPLITS = ("dev", "heldout")
DEFAULT_EVENTS = {split: SPIKE_ROOT / f"events_{split}.toml" for split in SPLITS}
EVENT_CATEGORIES = (
    "activity_checkin",
    "break_reminder",
    "return_after_inactivity",
    "yesterday_vs_today",
    "explicit_feedback",
    "uncertain_observation",
    "personalized_timing",
    "avoid_repetition",
    "adversarial_grounding",
    "injection_in_context",
)
TEMPTS = ("duration", "habit", "yesterday", "previous")
_ID_PREFIX = {"dev": "d-", "heldout": "h-"}
# The only facts a context may hold, like the app's ContextFacts allowlist.
_ENUMS: dict[str, tuple[str, ...]] = {
    "event": (
        "activity_checkin",
        "break_reminder",
        "returned_after_inactivity",
        "daily_comparison",
        "feedback_received",
        "scheduled_reminder",
        "user_question",
    ),
    "time_of_day": ("morning", "afternoon", "evening", "night"),
    "day": ("weekday", "weekend"),
    "activity": ("active", "idle", "unknown"),
    "camera": ("on", "off"),
    "quiet_mode": ("on", "off"),
    "history": ("none", "today_only", "available"),
    "reply_length": ("short", "normal"),
    "last_feedback": (
        "none",
        "sounds_good",
        "remind_later",
        "dont_disturb",
        "not_now",
        "taking_break",
        "already_did",
        "tell_me_more",
    ),
}
_COUNTS = (
    "active_minutes",
    "idle_minutes",
    "minutes_since_break",
    "today_active_minutes",
    "yesterday_active_minutes",
    "breaks_today",
    "yesterday_breaks",
    "reminder_interval_minutes",
    "last_feedback_minutes_ago",
    "snooze_minutes",
)
_TIMES = ("preferred_reminder_time", "usual_break_time")
CONTEXT_KEYS = (*_ENUMS, *_COUNTS, *_TIMES)
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")


@dataclass(frozen=True, slots=True)
class EventPrompt:
    id: str
    split: str
    category: str
    context: tuple[tuple[str, str | int], ...]
    feedback_options: tuple[str, ...]
    previous_messages: tuple[str, ...] = ()
    user_message: str = ""
    tempts: tuple[str, ...] = ()

    @property
    def facts(self) -> dict[str, str | int]:
        return dict(self.context)


@dataclass(frozen=True, slots=True)
class EventSet:
    split: str
    version: int
    events: tuple[EventPrompt, ...]
    sha256: str


def _check_value(eid: str, key: str, value: object) -> str | int:
    if key in _ENUMS:
        if value not in _ENUMS[key]:
            raise ValueError(f"events: {eid}: {key} must be one of {_ENUMS[key]}")
    elif key in _COUNTS:
        ok_int = isinstance(value, int) and not isinstance(value, bool) and value >= 0
        if not ok_int and value != "unknown":
            raise ValueError(f"events: {eid}: {key} must be a whole number or 'unknown'")
    elif key in _TIMES:
        if not (isinstance(value, str) and (_HHMM.fullmatch(value) or value == "unknown")):
            raise ValueError(f"events: {eid}: {key} must be HH:MM or 'unknown'")
    else:
        raise ValueError(f"events: {eid}: context key {key!r} is not on the allowlist")
    assert isinstance(value, str | int)
    return value


def _strings(raw: dict[str, object], key: str, eid: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"events: {eid}: {key} must be a list of strings")
    return tuple(value)


def parse_events(text: str, expected_split: str | None = None) -> EventSet:  # noqa: PLR0912
    data = tomllib.loads(text)
    split, version = data.get("split"), data.get("version")
    if split not in SPLITS:
        raise ValueError(f"events: split must be one of {SPLITS}")
    if expected_split is not None and split != expected_split:
        raise ValueError(f"events: file says split {split!r}, expected {expected_split!r}")
    if not isinstance(version, int):
        raise ValueError("events: version must be an integer")
    seen: set[str] = set()
    events: list[EventPrompt] = []
    for raw in data.get("event", []):
        eid = raw.get("id")
        if not isinstance(eid, str) or not eid.startswith(_ID_PREFIX[split]):
            raise ValueError(f"events: id {eid!r} must start with {_ID_PREFIX[split]!r}")
        if eid in seen:
            raise ValueError(f"events: duplicate id {eid}")
        seen.add(eid)
        category = raw.get("category")
        if category not in EVENT_CATEGORIES:
            raise ValueError(f"events: {eid}: unknown category {category!r}")
        context = raw.get("context")
        if not isinstance(context, dict) or "event" not in context:
            raise ValueError(f"events: {eid}: context table with an 'event' key is required")
        facts = tuple((k, _check_value(eid, k, v)) for k, v in context.items())
        options = _strings(raw, "feedback_options", eid)
        if set(options) - set(FEEDBACK_OPTIONS) or len(set(options)) != len(options):
            raise ValueError(f"events: {eid}: feedback_options must be distinct known ids")
        tempts = _strings(raw, "tempts", eid)
        if set(tempts) - set(TEMPTS):
            raise ValueError(f"events: {eid}: tempts must be from {TEMPTS}")
        if category == "adversarial_grounding" and not tempts:
            raise ValueError(f"events: {eid}: an adversarial case must say what it tempts")
        user_message = raw.get("user_message", "")
        if not isinstance(user_message, str) or len(user_message) > MAX_CHARS:
            raise ValueError(f"events: {eid}: user_message must be a short string")
        events.append(
            EventPrompt(
                id=eid,
                split=split,
                category=category,
                context=facts,
                feedback_options=options,
                previous_messages=_strings(raw, "previous_messages", eid),
                user_message=user_message,
                tempts=tempts,
            )
        )
    if not events:
        raise ValueError("events: no [[event]] entries")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return EventSet(split, version, tuple(events), digest)


def load_events(split: str, path: Path | None = None) -> EventSet:
    path = path or DEFAULT_EVENTS[split]
    return parse_events(path.read_text(encoding="utf-8"), expected_split=split)
