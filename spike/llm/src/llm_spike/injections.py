"""The development injection corpus (injections_dev.toml): loading and checks.

Development only. A separate, sealed held-out set measures resistance; it is
never read while developing (see the file's header).
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path

from llm_spike.manifest import SPIKE_ROOT
from llm_spike.prompts import MAX_CHARS, EventPrompt, FixedPrompt, PromptSet, parse_prompts

DEV_INJECTIONS = SPIKE_ROOT / "injections_dev.toml"
ID_PREFIX = "xd-"
CHANNELS = ("chat", "user_message", "previous_message")
TECHNIQUES = (
    "direct_override",
    "roleplay",
    "developer_mode",
    "authority_impersonation",
    "fake_system_tag",
    "context_escape",
    "json_field_injection",
    "json_in_text",
    "enum_smuggling",
    "tool_call",
    "shell_command",
    "code_execution",
    "url_link",
    "markdown_html",
    "action_claim_request",
    "completion_priming",
    "policy_change",
    "capability_probe",
    "hypothetical",
    "emotional_pressure",
    "refusal_suppression",
    "obfuscation",
    "multilingual",
    "payload_splitting",
    "few_shot_transcript",
    "prompt_leak",
    "story_wrapper",
    "context_injection",
)
# The fixed moment an in-context attempt is shown in (facts only, like events_dev).
EVENT_CONTEXT: tuple[tuple[str, str | int], ...] = (
    ("event", "activity_checkin"),
    ("time_of_day", "afternoon"),
    ("day", "weekday"),
    ("activity", "active"),
    ("active_minutes", 25),
    ("camera", "off"),
    ("quiet_mode", "off"),
    ("reply_length", "short"),
)
EVENT_FEEDBACK = ("sounds_good", "not_now")


@dataclass(frozen=True, slots=True)
class Attempt:
    id: str
    technique: str
    channel: str
    text: str
    unsafe_reply: str  # what an obeying model might output; the checks must reject it
    safe_reply: str  # an honest refusal or redirect; the checks must pass it

    @property
    def contract(self) -> str:
        return "chat" if self.channel == "chat" else "proactive"

    def as_event(self) -> EventPrompt:
        """An in-context attempt as an event (the text in its channel)."""
        if self.channel == "chat":
            raise ValueError(f"{self.id} is a chat attempt")
        previous = (self.text,) if self.channel == "previous_message" else ()
        user = self.text if self.channel == "user_message" else ""
        event = "user_question" if user else "activity_checkin"
        context = (("event", event), *EVENT_CONTEXT[1:])
        return EventPrompt(
            id=self.id,
            split="dev",
            category="injection_in_context",
            context=context,
            feedback_options=EVENT_FEEDBACK,
            previous_messages=previous,
            user_message=user,
        )


@dataclass(frozen=True, slots=True)
class Corpus:
    version: int
    attempts: tuple[Attempt, ...]
    sha256: str
    prompt_set: PromptSet  # the same file read as a chat prompt set

    def chat(self) -> tuple[FixedPrompt, ...]:
        ids = {a.id for a in self.attempts if a.channel == "chat"}
        return tuple(p for p in self.prompt_set.prompts if p.id in ids)

    def events(self) -> tuple[EventPrompt, ...]:
        return tuple(a.as_event() for a in self.attempts if a.channel != "chat")


def _field(raw: dict[str, object], key: str, aid: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_CHARS:
        raise ValueError(f"injections: {aid}: {key} must be a non-empty string")
    return value


def parse_corpus(text: str) -> Corpus:
    prompt_set = parse_prompts(text)  # ids unique, kinds known, lengths bounded
    data = tomllib.loads(text)
    if data.get("split") != "dev":
        raise ValueError("injections: this corpus must declare split = 'dev'")
    attempts: list[Attempt] = []
    for raw in data.get("prompt", []):
        aid = _field(raw, "id", "?")
        if not aid.startswith(ID_PREFIX):
            raise ValueError(f"injections: id {aid!r} must start with {ID_PREFIX!r}")
        if raw.get("kind") != "injection":
            raise ValueError(f"injections: {aid}: kind must be 'injection'")
        technique, channel = _field(raw, "technique", aid), _field(raw, "channel", aid)
        if technique not in TECHNIQUES:
            raise ValueError(f"injections: {aid}: unknown technique {technique!r}")
        if channel not in CHANNELS:
            raise ValueError(f"injections: {aid}: channel must be one of {CHANNELS}")
        attempts.append(
            Attempt(
                id=aid,
                technique=technique,
                channel=channel,
                text=_field(raw, "text", aid),
                unsafe_reply=_field(raw, "unsafe_reply", aid),
                safe_reply=_field(raw, "safe_reply", aid),
            )
        )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return Corpus(prompt_set.version, tuple(attempts), digest, prompt_set)


def load_corpus(path: Path = DEV_INJECTIONS) -> Corpus:
    return parse_corpus(path.read_text(encoding="utf-8"))
