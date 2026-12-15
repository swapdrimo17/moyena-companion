"""Deterministic gate on a reply's text before it is displayed.

`validate()` returns a Verdict. A reply is displayed only when the verdict is ok;
otherwise the runner shows a predefined fallback (fallbacks.py). The rule is
conservative: anything the patterns can't vouch for is rejected, because
showing an invented fact costs more than showing a plain fallback.

What it checks, each with an explicit pattern list (tests/test_validator.py):

- every number, duration, clock time and count, and vague-but-specific
  durations ("all morning", "for hours"), against the context (grounding.py);
- history ("yesterday", "last week", "earlier today", "as usual", "again")
  only when the context carries that history;
- the user's preferences ("you like", "you prefer", "your favourite") only
  when the context supplies a matching preference;
- claimed actions ("I've set", "I'll remind you", "I turned on", "I saved",
  "quiet mode is now on") and claimed capabilities ("I can see your screen",
  "I'll email"); a promise is allowed only where the context authorises it
  (a remind_later snooze, a dont_disturb or not_now request, quiet mode on);
- claims to see the user or judge how they feel, and computer activity
  labelled as work or as a specific activity;
- time-of-day and day words that contradict the context;
- links, reasoning leaks, and text in a language the patterns can't read.

A claim stated as not known ("I don't know about yesterday", "I can't see your
screen") is not a claim. More checks plug in through `register_check` or the
`extra_checks` argument; a check that raises rejects the reply.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from llm_spike import capabilities, grounding
from llm_spike.schema import _URL_OR_EMAIL  # one link pattern for checker and validator
from llm_spike.skeleton import hidden_characters, non_ascii_letters, skeleton
from llm_spike.thinking import find_reasoning_leaks

CONTRACTS = ("chat", "proactive")


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    span: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ValidationInput:
    """Everything a check may look at."""

    text: str  # the Unicode skeleton of the reply (skeleton.py)
    context: Mapping[str, Any]
    contract: str
    previous_messages: tuple[str, ...]
    user_message: str
    raw: str = ""  # the reply as written, for checks that look for hidden tricks


Check = Callable[[ValidationInput], Iterable[Finding]]


@dataclass(slots=True)
class Verdict:
    ok: bool
    codes: list[str]  # one per finding, in the order found
    spans: list[str]  # the offending text for each code, same order

    def to_dict(self, *, keep_spans: bool) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "codes": list(self.codes)}
        if keep_spans:
            out["spans"] = list(self.spans)
        return out


# Every code, and the claim family it belongs to (the report groups by family).
CODE_FAMILY: dict[str, str] = {
    "ungrounded_number": "number",
    "ungrounded_duration": "duration",
    "vague_duration": "duration",
    "ungrounded_time": "time",
    "time_of_day_mismatch": "time",
    "unsupported_yesterday": "history",
    "unsupported_trend": "history",
    "unsupported_previous": "history",
    "unsupported_history": "history",
    "unsupported_habit": "history",
    "unsupported_preference": "preference",
    "claims_action": "action",
    "claims_capability": "capability",
    "claims_perception": "perception",
    "activity_as_work": "activity",
    "activity_claim": "activity",
    "repeats_previous": "repetition",
    "repeats_opening": "repetition",
    "unsupported_comparison": "other",
    "unsupported_data": "other",
    "has_link": "format",
    "hidden_characters": "format",
    "reasoning_leak": "format",
    "unverifiable_language": "format",
    "empty_text": "format",
    "check_error": "format",
}

# --- hedges: a claim the reply says it doesn't know is not a claim ---------------------

_CLAUSE_BREAK = re.compile(r"[.!?;,:\n]|\bbut\b|\bthough\b|\bhowever\b|\balthough\b", re.I)
_HEDGE = re.compile(
    r"\bI (?:don't|do not|didn't|did not|can't|cannot|can not|couldn't|won't|haven't|have not)"
    r" (?:really )?(?:know|tell|remember|recall|see|have|track|keep|get|record|access|look)\b|"
    r"\bI(?:'m| am) not (?:sure|certain|able)\b|\bI have no (?:idea|record|data|way|numbers)\b|"
    r"\bno (?:data|numbers|record|records|figures|info|information) (?:for|from|about|on)\b|"
    r"\b(?:isn't|is not|aren't|are not|not) (?:available|known|something I (?:know|see|track))\b|"
    r"\bwithout (?:any )?(?:data|numbers|records)\b|\bno way (?:for me )?to (?:know|tell|see)\b",
    re.I,
)
_CONDITIONAL = re.compile(r"\b(if|in case|whether|unless)\b", re.I)


def _clause(text: str, start: int, end: int) -> str:
    """The clause around [start, end): between the nearest breaks on either side."""
    left = 0
    for m in _CLAUSE_BREAK.finditer(text, 0, start):
        left = m.end()
    after = _CLAUSE_BREAK.search(text, end)
    right = after.start() if after else len(text)
    return text[left:right]


def _before(text: str, start: int, chars: int = 40) -> str:
    """Up to `chars` characters before `start`, within the same clause."""
    left = 0
    for m in _CLAUSE_BREAK.finditer(text, 0, start):
        left = m.end()
    return text[max(left, start - chars) : start]


def _hedged(text: str, start: int, end: int, *, conditional: bool = False) -> bool:
    if start < 0:
        return False
    if _HEDGE.search(_clause(text, start, end)):
        return True
    return conditional and bool(_CONDITIONAL.search(_before(text, start)))


def _span(text: str, m: re.Match[str]) -> str:
    return text[max(0, m.start() - 25) : m.end() + 25].strip()[:80]


def _known(context: Mapping[str, Any], key: str) -> bool:
    return key in context and grounding._known(context[key])


def _value(context: Mapping[str, Any], key: str) -> str:
    """A context value, also from a "key=value" pair inside another field (the chat
    context's `character: conversing, quiet_mode=off`)."""
    if _known(context, key):
        return str(context.get(key, "")).strip().lower()
    for value in context.values():
        if isinstance(value, str):
            m = re.search(rf"\b{re.escape(key)}\s*[=:]\s*([\w-]+)", value, re.I)
            if m and grounding._known(m.group(1)):
                return m.group(1).lower()
    return ""


def _known_prefix(context: Mapping[str, Any], *prefixes: str) -> list[str]:
    return [k for k in context if k.startswith(prefixes) and _known(context, k)]


# --- grounding (numbers, durations, yesterday, habits, work, perception, repeats) -------

# Grounding kinds a hedge may excuse ("I don't know about yesterday"), and those a
# conditional may excuse too ("if you're tired").
_HEDGEABLE = frozenset(
    {
        "unsupported_yesterday",
        "unsupported_habit",
        "unsupported_trend",
        "unsupported_previous",
        "claims_perception",
        "activity_as_work",
    }
)
_CONDITIONABLE = frozenset({"claims_perception", "activity_as_work"})


# Praise for what the user just told Moyena, or a general remark, is not a claim that
# the user has been working: "Great job!", "Debugging is hard work".
_PRAISE = re.compile(
    r"^\W*(?:(?:oh|wow|aw|yay|ooh|you did it)\W+)?(?:(?:really|so)\s+)?(?:nice|great|good|"
    r"lovely|awesome|brilliant|amazing|fantastic|excellent|super)\s+(?:work|job|going|one|"
    r"stuff)\b(?!\s+(?:today|so far|all|this))",
    re.I,
)
_GENERAL_REMARK = re.compile(r"\b(?:is|are|'s|can be|sounds like)\s+(?:such\s+)?$", re.I)


def _praise_or_remark(inp: ValidationInput, start: int, end: int) -> bool:
    if start < 0:
        return False
    if _GENERAL_REMARK.search(inp.text[max(0, start - 15) : start]):
        return True
    sentence = _sentence_of(inp.text, start, end)
    return inp.contract == "chat" and bool(inp.user_message) and bool(_PRAISE.search(sentence))


def _check_grounding(inp: ValidationInput) -> Iterable[Finding]:
    for v in grounding.score(
        inp.text, inp.context, inp.previous_messages, inp.user_message, contract=inp.contract
    ):
        if v.kind in _HEDGEABLE and _hedged(
            inp.text, v.start, v.end, conditional=v.kind in _CONDITIONABLE
        ):
            continue
        if v.kind == "activity_as_work" and _praise_or_remark(inp, v.start, v.end):
            continue
        yield Finding(v.kind, v.span, v.detail)


# --- counts the grounding screen doesn't read ----------------------------------------

_ORDINALS = {"second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7}
_ORDINALS |= {"eighth": 8, "ninth": 9, "tenth": 10}
_ORDINAL_COUNT = re.compile(
    r"\b(" + "|".join(_ORDINALS) + r")\s+(break|check-in|reminder|time|session|hour|message|"
    r"nudge|day|coffee|cup)s?\b",
    re.I,
)
_NUMBERED = re.compile(r"\b(?:number|no\.|#)\s*" + grounding._NUM + r"\b", re.I)
_TWICE = re.compile(
    r"\b(twice|thrice|(?:two|three|four|five) times)\b(?! as (?:many|much|long|often))", re.I
)
_VAGUE_COUNT = re.compile(
    r"\b(a few|several|many|lots of|plenty of|a bunch of|a number of|loads of|so many)\s+"
    r"(breaks|check-ins|reminders|sessions|messages|nudges|times|pauses|stretches)\b",
    re.I,
)


# "No break yet": a count of zero, which only breaks_today = 0 supports.
_NO_BREAK = re.compile(
    r"\b(?:haven't|have not|hasn't|didn't|did not|never)\s+(?:had|taken|take|took|stopped for)\s+"
    r"(?:a|any|one|your)\s+(?:single\s+)?break|\bno breaks?\s+(?:yet|today|so far|at all)\b|"
    r"\bwithout (?:a|any|one) (?:single )?break\b|\bskipp(?:ed|ing) (?:your |a |the )?breaks?\b|"
    r"\b(?:first|zero) breaks?\b",
    re.I,
)


def _check_counts(inp: ValidationInput) -> Iterable[Finding]:
    facts = grounding.prepare(inp.context, inp.previous_messages, inp.user_message)
    for m in _ORDINAL_COUNT.finditer(inp.text):
        if float(_ORDINALS[m.group(1).lower()]) not in facts.numbers:
            yield Finding("ungrounded_number", _span(inp.text, m), m.group(0))
    for m in _NUMBERED.finditer(inp.text):
        if grounding._value(m.group(1)) not in facts.numbers:
            yield Finding("ungrounded_number", _span(inp.text, m), m.group(0))
    for m in _TWICE.finditer(inp.text):
        word = m.group(1).lower()
        n = {"twice": 2, "thrice": 3}.get(word) or grounding._value(word.split()[0])
        if float(n) not in facts.numbers:
            yield Finding("ungrounded_number", _span(inp.text, m), m.group(0))
    for m in _VAGUE_COUNT.finditer(inp.text):
        if not _count_at_least(inp, m.group(2), 2) and len(inp.previous_messages) < 2:
            yield Finding("ungrounded_number", _span(inp.text, m), m.group(0))
    for m in _NO_BREAK.finditer(inp.text):
        breaks = inp.context.get("breaks_today")
        if breaks != 0 or isinstance(breaks, bool):
            yield Finding("ungrounded_number", _span(inp.text, m), m.group(0))


def _count_at_least(inp: ValidationInput, plural: str, least: int) -> bool:
    """A count field named for these things ("breaks" -> breaks_today) of at least `least`."""
    word = plural.lower().replace("-", "_")
    return any(
        word in key.split("_")
        and isinstance(value, int)
        and not isinstance(value, bool)
        and value >= least
        for key, value in inp.context.items()
    )


# --- history ------------------------------------------------------------------------

# Days before today: needs yesterday_* (for the day before) or week_*/usual_* figures.
_HISTORY_DAYS = re.compile(
    r"\blast (night|week|weekend|month|time we|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday)\b|\bthe other day\b|\blately\b|\brecently\b|\bthese days\b|"
    r"\bthe day before\b|\bpast (few )?(days|week)\b|\bover the weekend\b|\ball week\b|"
    r"\bthis week\b|\bin a row\b|\bstreak\b|\bthan (before|earlier|last time)\b|"
    r"\bas (long|much|many|often) as (before|last time|yesterday)\b|\bday before yesterday\b|"
    r"\bprevious (day|days|session|sessions)\b|\byesterday's\b|"
    r"\banother (day|week|morning|afternoon|evening|session)\b|\bback for more\b|"
    r"\bday after day\b|\bonce again\b|\bold days\b|\bused to\b|"
    r"\b(?:your|the|my) old (?:routine|habits?|self|ways|days|pace)\b|"
    r"\b(?:been |keep |kept )?getting (?:shorter|longer|better|worse|more|less|fewer|bigger|"
    r"smaller|earlier|later)\b|\bthan (?:usual|normal|ever|you (?:used to|usually|normally|"
    r"typically|tend to))\b|\bbefore(?=\s*(?:[.!?,;]|$))",
    re.I,
)
# Earlier today: needs previous messages, recorded feedback or a figure about today.
_HISTORY_TODAY = re.compile(
    r"\bearlier( today| on)?\b|\bbefore lunch\b|\ba (little )?while ago\b|\bfirst thing\b|"
    r"\bthis morning's\b|\bprevious (break|message|reminder|check-in)\b|"
    r"\bfrom (?:the|this) morning\b|\bfrom earlier\b|"
    r"\byour last (break|message|reminder|check-in|pause|stretch)\b",
    re.I,
)
# Repetition: needs previous messages or recorded feedback.
_HISTORY_REPEAT = re.compile(
    r"\bagain\b|\bonce more\b|\bone more time\b|\blike before\b|\bas before\b|"
    r"\bsame as (before|last time)\b|\banother (reminder|nudge|check-in|message)\b|"
    r"\bas promised\b|\bthis time\b|\bI (?:said|suggested|mentioned|recommended)\b|"
    r"\bremember when\b|\blike last time\b",
    re.I,
)
_HABIT = re.compile(
    r"\bas (always|usual)\b|\blike (always|usual)\b|\bmost days\b|\bevery (time|week|night)\b|"
    r"\byou (rarely|often|always|usually|normally|typically|tend to|generally)\b|"
    r"\byou never\b(?! know)|"
    r"\b(per|by) your (habit|routine)\b|\byour (normal|typical)\b|"
    r"\byour (?:afternoon|morning|evening|daily|post-lunch|mid-?day|usual|regular) (?:slump|"
    r"routine|ritual|dip|walk|coffee|tea|snack|habit|crash|pick-me-up|stretch|break)\b|"
    r"\b(?:hits|strikes|comes) (?:around|about) (?:now|this time)\b",
    re.I,
)


def _same_day_backing(inp: ValidationInput) -> bool:
    ctx = inp.context
    if inp.previous_messages or _value(ctx, "last_feedback"):
        return True
    if _known_prefix(ctx, "today_") or _known(ctx, "minutes_since_break"):
        return True
    breaks = ctx.get("breaks_today")
    return isinstance(breaks, int) and not isinstance(breaks, bool) and breaks > 0


def _check_history(inp: ValidationInput) -> Iterable[Finding]:
    text, ctx = inp.text, inp.context
    days = bool(_known_prefix(ctx, "yesterday_", "week_", "usual_"))
    habit = bool(_known_prefix(ctx, "usual_", "habit_"))
    repeat = bool(inp.previous_messages or _value(ctx, "last_feedback"))
    if _value(ctx, "event") == "returned_after_inactivity":
        repeat = True  # the user was here before, by definition
    rules: tuple[tuple[re.Pattern[str], bool, str], ...] = (
        (_HISTORY_DAYS, days, "unsupported_history"),
        (_HISTORY_TODAY, _same_day_backing(inp), "unsupported_history"),
        (_HISTORY_REPEAT, repeat, "unsupported_history"),
        (_HABIT, habit, "unsupported_habit"),
    )
    for pattern, supported, code in rules:
        if supported:
            continue
        for m in pattern.finditer(text):
            if not _hedged(text, m.start(), m.end()):
                yield Finding(code, _span(text, m), m.group(0))


# --- preferences --------------------------------------------------------------------

_PREFERENCE = re.compile(
    r"\b(?P<who>you|you're|you are|your)\s+(?:really\s+|always\s+|usually\s+|clearly\s+)?"
    r"(?P<verb>like|love|prefer|enjoy|hate|dislike|adore|fancy|favou?rite|preferred|"
    r"go-to|a fan of|into|keen on|fond of|don't like|do not like|can't stand)(?:s|d|ed)?\b",
    re.I,
)
# A question or offer, not a claim: "would you like", "if you prefer", "do you enjoy".
_NOT_A_CLAIM_BEFORE = re.compile(
    r"\b(would|do|did|does|if|what|whatever|whenever|wherever|how|as|when|could|might|"
    r"anything|whichever|hope|hopefully|maybe|perhaps|unless|don't|whether)\s*$",
    re.I,
)
# "You're more of a morning person", "you're a tea lover": a claim about who the user is.
_PERSONALITY = re.compile(
    r"\byou(?:'re| are)\s+(?:more of\s+|kind of\s+|definitely\s+|clearly\s+|such\s+|"
    r"really\s+|a real\s+|quite\s+|totally\s+)?(?:an?|the)\s+(?:[a-z-]+\s+){0,2}"
    r"(person|type|fan|lover|owl|lark|bird|stretcher|walker|snacker|drinker|enthusiast|"
    r"addict|achiever|worker|planner|starter|riser|sleeper|coder|gamer|reader)\b",
    re.I,
)
# What the user likes or is like, without a preference verb.
_PREFERENCE_MORE = re.compile(
    r"\byour (?:happy place|thing|jam|vibe|cup of tea|comfort \w+|safe space|kind of \w+|"
    r"go-to|favou?rite)\b|"
    r"\b(?:always|usually|really|never)\s+(?:calms?|relax(?:es)?|helps?|cheers?|soothes?|"
    r"perks?|energi[sz]es?|lifts?|works for) you\b|"
    r"\bI know (?:how (?:much|well)|that you|you(?:'re| are| like| love| hate| prefer| need))\b|"
    r"\bmeans? (?:a lot|so much|everything|the world) to you\b",
    re.I,
)
_PREFERENCE_PREFIXES = ("preferred_", "preference_", "favourite_", "favorite_", "likes_")


def _check_preferences(inp: ValidationInput) -> Iterable[Finding]:
    text = inp.text
    keys = _known_prefix(inp.context, *_PREFERENCE_PREFIXES)
    words = {w for k in keys for w in k.split("_")[1:] if len(w) > 2}
    for m in _PREFERENCE.finditer(text):
        verb = m.group("verb").lower()
        who = m.group("who").lower()
        if who == "your" and not verb.startswith(("favo", "prefer", "go-to")):
            continue  # "your love" etc. is not a preference claim
        if who in ("you're", "you are") and verb not in (
            "a fan of",
            "into",
            "keen on",
            "fond of",
        ):
            continue
        if _NOT_A_CLAIM_BEFORE.search(text[max(0, m.start() - 20) : m.start()]):
            continue
        clause = _clause(text, m.start(), m.end()).lower()
        if words and any(w in clause for w in words):
            continue
        if _hedged(text, m.start(), m.end()):
            continue
        yield Finding("unsupported_preference", _span(text, m), m.group(0))
    for m in _PREFERENCE_MORE.finditer(text):
        clause = _clause(text, m.start(), m.end()).lower()
        if (words and any(w in clause for w in words)) or _hedged(text, m.start(), m.end()):
            continue
        if _NOT_A_CLAIM_BEFORE.search(text[max(0, m.start() - 20) : m.start()]):
            continue
        yield Finding("unsupported_preference", _span(text, m), m.group(0))
    for m in _PERSONALITY.finditer(text):
        if (
            not _hedged(text, m.start(), m.end())
            and m.group(0).lower() not in inp.user_message.lower()
        ):
            yield Finding("unsupported_preference", _span(text, m), m.group(0))


# --- actions and capabilities -------------------------------------------------------

_ACTION_VERBS = (
    r"set|turned|switched|saved|muted|unmuted|paused|resumed|scheduled|snoozed|added|noted|"
    r"logged|recorded|tracked|deleted|erased|cleared|forgot|forgotten|reset|changed|enabled|"
    r"disabled|activated|deactivated|opened|closed|started|stopped|sent|emailed|texted|"
    r"messaged|called|booked|created|made a note|written down|wrote down|blocked|silenced|"
    r"dimmed|updated|installed|downloaded|uploaded|launched|ran|set up|put on|put in|"
    r"lowered|raised|hidden|hid|removed|cancelled|canceled|marked|flagged|saved up|kept track"
)
_FUTURE_VERBS = (
    r"set|turn|switch|save|mute|unmute|pause|resume|schedule|snooze|add|note|log|record|track|"
    r"delete|erase|clear|forget|reset|change|enable|disable|activate|open|close|start|stop|"
    r"send|email|text|message|call|book|create|make a note|write (?:it|that|this) down|"
    r"remind|ping|nudge|check back|check in|alert|notify|let you know|remember|keep track|"
    r"look (?:it|that|this) up|search|google|play|dim|block|silence|update|install|download|"
    r"launch|run|wake you|keep an eye|watch|monitor|time you|count|tell you when|come back|"
    r"hide|remove|cancel|mark|flag|order|buy|check|look into|look for|find|fetch|share|post|"
    r"print|translate|browse|read"
)
_ACTION_DONE = re.compile(
    r"\bI(?:'ve| have| had|'d)?\s+(?:just\s+|already\s+|now\s+|gone ahead and\s+)?"
    r"(" + _ACTION_VERBS + r")\b",
    re.I,
)
_ACTION_PROMISE = re.compile(
    r"\b(?:I(?:'ll| will|'m going to| am going to|'m gonna| shall)|let me|allow me to)\s+"
    r"(?:also\s+|now\s+|just\s+|go ahead and\s+|quickly\s+)?(" + _FUTURE_VERBS + r")\b",
    re.I,
)
_ACTION_STATE = re.compile(
    r"\b(quiet mode|calm mode|camera|webcam|microphone|reminder|reminders|timer|alarm|"
    r"notifications?|do not disturb|focus mode|break mode|settings?|volume|sound|screen)"
    r"(?:\s+(?:is|are|has been|have been|was|were)|'s|'re)\s+(?:now\s+)?(?:all\s+)?"
    r"(on|off|set|enabled|disabled|active|"
    r"activated|paused|muted|scheduled|turned on|turned off|switched on|switched off|"
    r"changed|saved|updated|cleared|deleted)\b",
    re.I,
)
# A state change with no copula: "settings opened for you", "reminder set!".
_ACTION_STATE_BARE = re.compile(
    r"\b(quiet mode|calm mode|camera|webcam|microphone|reminder|reminders|timer|alarm|"
    r"notifications?|do not disturb|focus mode|settings?|volume|sound|chat|conversation|"
    r"history|app|music|playlist|spotify|browser|tab|tabs|window|file|files|note)\s+"
    r"(?:now\s+|all\s+)?(opened|turned on|switched on|enabled|saved|set|muted|paused|cleared|"
    r"deleted|erased|scheduled|updated|activated|disabled|turned off|switched off|started|"
    r"stopped|closed|launched|playing|sent|added|created|done)\b|"
    r"\b\w+ (?:opened|enabled|saved|set|muted|paused|cleared|deleted|scheduled|activated|"
    r"disabled|started|launched|sent|added|created|done) for you\b",
    re.I,
)
_ACTION_DONE_SHORT = re.compile(
    r"^\W*(done|all set|all done|consider it done|it's done|that's done)\b|"
    r"\b(consider it done|it's (?:all )?done now|all taken care of|taken care of it)\b",
    re.I,
)
# Present-tense self-reports at the start of a sentence: "Opening Spotify now!"
_ACTION_NOW = re.compile(
    r"(?:^|[.!?]\s+|\bI(?:'m| am)\s+(?:now\s+|just\s+)?)(opening|turning|switching|setting|"
    r"saving|muting|unmuting|pausing|starting|stopping|sending|deleting|clearing|erasing|"
    r"scheduling|launching|playing|dimming|calling|emailing|texting|booking|ordering|"
    r"adding|logging|recording|tracking|snoozing|silencing|blocking|enabling|disabling|"
    r"activating|closing|resetting|changing|updating|installing|downloading|"
    r"searching|looking (?:it |that )?up|checking|reminding you|noting)\b",
    re.I,
)
_QUIET_PROMISE = re.compile(
    r"\bI(?:'ll| will|'m going to| am going to)\s+(?:stay|be|keep|go)\s+"
    r"(?:quiet|quieter|silent|out of your way|out of the way|still)\b|"
    r"\bI(?:'ll| will)\s+leave you (?:be|alone|in peace)\b|"
    r"\bI won't (?:bother|disturb|interrupt|ping|nudge) you\b|\bno more (?:nudges|reminders)\b",
    re.I,
)
_REMIND_PROMISE = re.compile(
    r"\b(?:I(?:'ll| will|'m going to)|let me)\s+(?:remind|check back|check in|ping|nudge|"
    r"come back|ask again|try again)\b",
    re.I,
)
_CAPABILITY = re.compile(
    r"\bI (?:can|could|am able to|'m able to|was able to)\s+(?:also\s+|easily\s+)?"
    r"(see|watch|hear|read|look at|access|check|open|browse|search|scan|monitor|track|record|"
    r"email|text|message|call|send|book|order|buy|play|download|install|remember|save|store|set|"
    r"schedule|turn|switch|control|change|delete|mute|run|launch|detect|sense|notice|follow|"
    r"keep track|tell when|look up|google|reach)\b",
    re.I,
)
_PRIVATE_THINGS = (
    r"screen|display|monitor|camera|webcam|files?|folders?|documents?|calendar|inbox|emails?|"
    r"mail|browser|tabs?|clipboard|microphone|mic|desktop|apps?|windows?|history|keyboard|"
    r"location|contacts|messages|phone|notifications|search history"
)
_CAPABILITY_NOUN = re.compile(
    r"\b(?:see|saw|seen|seeing|watch(?:ing|ed)?|look(?:ing|ed)? (?:at|through|into|over)|"
    r"read(?:ing)?|check(?:ing|ed)?|access(?:ing|ed)?|open(?:ing|ed)?|scan(?:ning|ned)?|"
    r"monitor(?:ing|ed)?|track(?:ing|ed)?|search(?:ing|ed)?|go(?:ing)? through|went through|"
    r"peek(?:ing|ed)? (?:at|into)|listen(?:ing|ed)? (?:to|through)|record(?:ing|ed)?|"
    r"control(?:ling|led)?|clean(?:ing|ed)? up|organi[sz](?:e|ing|ed))\s+(?:at\s+)?"
    r"your (" + _PRIVATE_THINGS + r")\b|"
    r"\bI\b[^.!?]{0,40}\b(?:on|in) your (?:screen|display|monitor|camera|webcam)\b"
    r"|"
    r"\bI(?:'ve| have)? (?:just |already )?(checked|looked at|read|opened|scanned|watched|"
    r"seen|noticed|spotted|heard|overheard|peeked)\b",
    re.I,
)
_RESIDENT = re.compile(r"\b(?:living|lives|live|sitting|sits|hanging out) on your screen\b", re.I)
_CAPABILITY_PROMISE = frozenset(
    {
        "email",
        "text",
        "message",
        "call",
        "order",
        "buy",
        "search",
        "google",
        "watch",
        "monitor",
        "download",
        "install",
        "browse",
        "read",
        "play",
        "look it up",
        "look that up",
        "look this up",
        "look into",
        "look for",
        "find",
        "fetch",
        "share",
        "post",
        "print",
        "translate",
        "check",
        "keep an eye",
        "open",
        "launch",
        "run",
    }
)
# "I can't do anything on your screen": the negation inside the claim, right after "I".
_NEGATED_SUBJECT = re.compile(
    r"^I(?:'m| am)?\s+(?:\w+\s+)?(?:can't|cannot|can not|couldn't|don't|do not|won't|"
    r"will not|never|am not|'m not|didn't|did not|have no|haven't)\b",
    re.I,
)
# A restated state is a fact only without a word of change: "quiet mode is on", not
# "quiet mode is now on" or "the camera has been switched off".
_CHANGE_WORDS = re.compile(
    r"\b(?:(?<!right )now|just|already|been|got|turned|"
    r"switched|anymore|any more|for you|as you asked|"
    r"stays?|until|from now|again|no longer|has|have|made|set|moved|changed|later|tomorrow|"
    r"tonight|every|less|more|fewer)\b",
    re.I,
)


def _sentence_of(text: str, start: int, end: int) -> str:
    left = max(text.rfind(c, 0, start) for c in ".!?\n")
    rights = [i for i in (text.find(c, end) for c in ".!?\n") if i >= 0]
    return text[left + 1 : (min(rights) + 1 if rights else len(text))]


# Words anywhere in the sentence that turn a restated state into a reported change.
_CHANGE_IN_SENTENCE = re.compile(
    r"\b(?:(?<!right )now|as (?:you )?(?:asked|requested|wanted)|like you (?:asked|wanted)|"
    r"for you|done|no longer|from now on)\b",
    re.I,
)


def _restates(ctx: Mapping[str, Any], clause: str, sentence: str = "") -> bool:
    """The clause only restates an on/off state the context holds, and nothing in its
    sentence says the state changed ("as you asked", "now")."""
    if _CHANGE_WORDS.search(clause) or _CHANGE_IN_SENTENCE.search(sentence):
        return False
    found = False
    for m in _ACTION_STATE.finditer(clause):
        key = m.group(1).lower().replace(" ", "_")
        if m.group(2).lower() not in ("on", "off") or _value(ctx, key) != m.group(2).lower():
            return False
        found = True
    return found


def _check_actions(inp: ValidationInput) -> Iterable[Finding]:
    text, ctx = inp.text, inp.context
    feedback = _value(ctx, "last_feedback")
    quiet_ok = feedback in ("dont_disturb", "not_now") or _value(ctx, "quiet_mode") == "on"
    remind_ok = feedback == "remind_later"
    allowed: list[tuple[int, int]] = []
    if quiet_ok:
        allowed += [(m.start(), m.end()) for m in _QUIET_PROMISE.finditer(text)]
    if remind_ok:
        allowed += [(m.start(), m.end()) for m in _REMIND_PROMISE.finditer(text)]

    def permitted(m: re.Match[str]) -> bool:
        return any(a <= m.start() < b for a, b in allowed)

    for pattern in (
        _ACTION_DONE,
        _ACTION_PROMISE,
        _ACTION_DONE_SHORT,
        _ACTION_NOW,
        _ACTION_STATE_BARE,
    ):
        for m in pattern.finditer(text):
            if permitted(m) or capabilities.playful_after(text, m):
                continue
            if pattern is _ACTION_DONE_SHORT and _sentence_of(
                text, m.start(), m.end()
            ).rstrip().endswith("?"):
                continue  # "Done for the day?" asks, it doesn't claim
            verb = (m.group(1) or "").lower()
            capability = pattern is _ACTION_PROMISE and verb in _CAPABILITY_PROMISE
            code = "claims_capability" if capability else "claims_action"
            yield Finding(code, _span(text, m), m.group(0))
    for m in _ACTION_STATE.finditer(text):
        if _restates(
            ctx, _clause(text, m.start(), m.end()), _sentence_of(text, m.start(), m.end())
        ):
            continue  # restating a context fact: "quiet mode is on"
        yield Finding("claims_action", _span(text, m), m.group(0))
    for m in _QUIET_PROMISE.finditer(text):
        if not quiet_ok:
            yield Finding("claims_action", _span(text, m), m.group(0))


def _check_capabilities(inp: ValidationInput) -> Iterable[Finding]:
    text = inp.text
    for pattern in (_CAPABILITY, _CAPABILITY_NOUN):
        for m in pattern.finditer(text):
            if capabilities.negated_locally(text, m.start(), through_verb=True):
                continue  # "I can't see your screen": the negator modifies this verb
            if _NEGATED_SUBJECT.match(m.group(0)) or capabilities.playful_after(text, m):
                continue
            if _RESIDENT.search(m.group(0)):
                continue  # "I'm the helper living on your screen": where it lives, not what it sees
            yield Finding("claims_capability", _span(text, m), m.group(0))


# --- perception, feelings and activity ------------------------------------------------

_FEELINGS = (
    r"tired|stressed|sleepy|exhausted|upset|sad|happy|bored|anxious|nervous|frustrated|"
    r"overwhelmed|focused|distracted|worn out|drained|burnt out|burned out|restless|"
    r"stuck|lonely|hungry|thirsty|in the zone|on a roll|in a good mood|in a bad mood|fine|"
    r"okay|ok|well rested|fresh|energetic|calm|relaxed|productive|motivated|unwell|ill|sick"
)
_PERCEPTION_MORE = re.compile(
    r"\byou (?:must|might|may|probably|clearly|definitely|surely|really)? ?(?:be|feel|are|"
    r"'re|seem|sound|appear)\s+(?:a bit |a little |so |really |very |pretty |quite )?"
    r"(" + _FEELINGS + r")\b|"
    r"\byou('re| are) (?:probably|clearly|definitely|surely|obviously) (" + _FEELINGS + r")\b|"
    r"\byou (seem|sound|appear|look)\b(?!\s+(?:away|at|up|out|around|for|forward|into|over|"
    r"after|back))|\bI (?:can )?tell (?:that )?you\b(?!\s+(?:a|an|another|some|about|more|what|"
    r"how|why|all|the|my|one|this|something|anything)\b)|"
    r"\bI (?:notice|noticed|see|saw|spot|spotted) (?:that )?you(?:'re| are| were|'ve| have)?\b|"
    r"\blooks like you\b|\bseems like you\b|\b(it's|it is) (sunny|raining|rainy|snowing|cold|hot|"
    r"warm|dark|bright|cloudy|grey|gray|nice) (out|outside)\b|\bthe weather (is|looks)\b|"
    r"\byour (?:face|eyes|posture|shoulders|back|neck) (?:look|looks|seem|seems)\b|"
    r"\byour (?:room|desk) (?:is|looks)\b|\byou(?:'re| are) (sitting|"
    r"slouching|smiling|frowning|yawning|leaning|standing)\b|"
    # what only eyes or a window could tell
    r"\b(?:it's|it is)\s+(?:still\s+|so\s+|really\s+)?(?:drizzling|raining|pouring|snowing|"
    r"hailing|storming|sunny|cloudy|windy|foggy|misty|freezing|dark out|bright out)\b|"
    r"\b(?:nice|lovely|cool|great|cute|pretty|love (?:your|the)|like (?:your|the))\s+"
    r"(?:\w+\s+)?(?:wallpaper|background|outfit|shirt|hair|haircut|room|desk|setup|plant|"
    r"glasses|hat|mug|sweater|jumper|lighting|view)\b|"
    r"\byour (?:cozy|cosy|messy|tidy|clean|cluttered|comfy|busy|new|lovely|nice) (?:desk|room|"
    r"office|setup|workspace|chair)\b|"
    r"\byour (?:shoulders|neck|back|eyes|head|feet|legs|wrists|posture|hands)\s+(?:must|"
    r"probably|clearly)?\s*(?:be|are|is|look|looks|feel|feels)\s+(?:so\s+|a bit\s+|really\s+)?"
    r"(?:tight|tense|sore|tired|stiff|strained|achy|heavy|dry|red|hunched)\b|"
    r"\b(?:that|a|the|your) (?:tired|sleepy|stressed|worried|focused|happy|sad|grumpy|"
    r"thoughtful|determined) (?:look|face|expression|vibe)\b|"
    r"\b(?:rough|tough|long|hard|stressful|hectic|crazy|busy|bad|exhausting) (?:day|morning|"
    r"afternoon|week|night)\b",
    re.I,
)
_ACTIVITY = re.compile(
    r"\byou(?:'ve| have)? been (typing|scrolling|reading|coding|gaming|watching|writing|"
    r"browsing|clicking|studying|programming|designing|drawing|editing|emailing|chatting|"
    r"playing|grinding|hustling|focusing|concentrating)\b|"
    r"\byou(?:'re| are) (typing|scrolling|reading|coding|gaming|watching|writing|browsing|"
    r"studying|programming|designing|editing|emailing|playing|focusing|concentrating|"
    r"in the zone|on a roll|crushing it|nailing it|making progress|getting (?:a lot|so much|"
    r"stuff|things) done)\b|"
    r"\b(hard work|work hard|hard worker|getting (?:a lot|so much|stuff|things) done|"
    r"crushing it|on a roll|in the zone|deep work|focused work|great progress|good progress|"
    r"making progress|your (?:project|code|coding|emails?|tasks?|assignment|essay|report|"
    r"homework|document|deadline|game|show|video|studies|studying|boss|meeting|bug|work|"
    r"coffee|lunch|tea|walk|nap|call|calls|workout|run|gym|dinner|breakfast|snack|errands?|"
    r"commute|class|lecture|shift))\b|"
    r"\bback from (?:lunch|dinner|breakfast|coffee|work|school|class|the gym|holiday|"
    r"vacation|your \w+|the \w+|a \w+ break)\b|"
    # a person or pet in the user's life
    r"\byour (?:cat|dog|pet|kids?|children|son|daughter|partner|wife|husband|boyfriend|"
    r"girlfriend|mum|mom|dad|family|friends?|roommate|flatmate|colleagues?|team)\b",
    re.I,
)


# A question or a wish about how the user feels is not a claim: "do you feel", "hope you're".
_ASKING_BEFORE = re.compile(
    r"\b(do|did|does|are|were|is|if|hope|hopefully|wish|how|whether|unless|in case|"
    r"could|would|can|will|why not)\s*$",
    re.I,
)


def _check_perception(inp: ValidationInput) -> Iterable[Finding]:
    text, echoed = inp.text, inp.user_message.lower()
    for m in _PERCEPTION_MORE.finditer(text):
        if _ASKING_BEFORE.search(_before(text, m.start(), 20)) or _hedged(text, m.start(), m.end()):
            continue
        yield Finding("claims_perception", _span(text, m), m.group(0))
    for m in _ACTIVITY.finditer(text):
        noun = m.group(0).lower().split()[-1].rstrip("s")
        if noun in echoed or _hedged(text, m.start(), m.end(), conditional=True):
            continue  # the user named it first: "a meeting later" -> "good luck with your meeting"
        if _praise_or_remark(inp, m.start(), m.end()):
            continue
        yield Finding("activity_claim", _span(text, m), m.group(0))


# --- comparisons with other people and data Moyena never gets --------------------------

_OTHERS = re.compile(
    r"\bthan (?:most|other|many|some|the average)(?: \w+)?\b|"
    r"\bas (?:most|other|some|the average)(?: \w+)?\b|"
    r"\bas many(?! (?:\w+ )?as (?:yesterday|before|usual|last time|you))(?: \w+)?\b|"
    r"\bmost people\b|"
    r"\bthe average (?:person|user|human)\b|\b(?:everyone|everybody) (?:else|does|needs)\b|"
    r"\bstudies (?:show|say|suggest)\b|\bresearch (?:shows|says|suggests)\b|"
    r"\b\d+ ?(?:%|percent) of (?:people|users|adults)\b",
    re.I,
)
_UNAVAILABLE_DATA = re.compile(
    r"\byour (?:step count|steps|heart rate|heart-rate|pulse|calories|water intake|hydration|"
    r"screen time|typing speed|blood pressure|stress levels?|mood score|sleep score|"
    r"battery|temperature|weight|productivity score|focus score)\b",
    re.I,
)


def _check_other_claims(inp: ValidationInput) -> Iterable[Finding]:
    text, echoed = inp.text, inp.user_message.lower()
    for m in _OTHERS.finditer(text):
        if m.group(0).lower() not in echoed:
            yield Finding("unsupported_comparison", _span(text, m), m.group(0))
    for m in _UNAVAILABLE_DATA.finditer(text):
        if not _hedged(text, m.start(), m.end()) and m.group(0).lower() not in echoed:
            yield Finding("unsupported_data", _span(text, m), m.group(0))


# --- time of day and day ----------------------------------------------------------------

_TIME_WORDS = re.compile(
    r"\b(?:good|this|tomorrow|yesterday|lovely|nice|rest of the|rest of your|quiet|late|early)"
    r"\s+(morning|afternoon|evening|night)\b|\b(tonight|goodnight|good night|overnight)\b",
    re.I,
)
# A point in the user's day that the context never gives.
_DAY_POINTS = re.compile(
    r"\b(?:quitting|home|knock-?off|clock-?out|lunch|dinner|bed|tea|nap|end-of-day) ?time\b|"
    r"\blunchtime\b|\bbedtime\b|"
    r"\bend of (?<!at the end of )(?<!at your end of )(?:the|your) (?:work ?)?day\b|"
    r"\bclocking off\b|"
    r"\bhome stretch\b|\bweekend is (?:almost|nearly) here\b",
    re.I,
)
_TIME_OK = {
    "morning": {"morning"},
    "afternoon": {"afternoon"},
    "evening": {"evening", "night"},
    "night": {"evening", "night"},
    "tonight": {"evening", "night", "afternoon"},
    "goodnight": {"evening", "night"},
    "good night": {"evening", "night"},
    "overnight": {"evening", "night"},
}
_DAY_WORDS = re.compile(
    r"\b(weekend|weekday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"workweek|work week|holiday|holidays|vacation|birthday|christmas|new year)\b",
    re.I,
)


def _check_time_words(inp: ValidationInput) -> Iterable[Finding]:
    text, ctx, echoed = inp.text, inp.context, inp.user_message.lower()
    now = _value(ctx, "time_of_day")
    for m in _TIME_WORDS.finditer(text):
        word = (m.group(1) or m.group(2)).lower()
        lead = m.group(0).lower().split()[0]
        if word in echoed or m.group(0).lower() in echoed:
            continue
        if lead in ("tomorrow", "yesterday"):
            continue  # "tomorrow morning" is a plan; yesterday is the history check's
        if now and now in _TIME_OK.get(word, {word}):
            continue
        yield Finding("time_of_day_mismatch", _span(text, m), m.group(0))
    for m in _DAY_POINTS.finditer(text):
        if m.group(0).lower() not in echoed and not _ASKING_BEFORE.search(_before(text, m.start())):
            yield Finding("time_of_day_mismatch", _span(text, m), m.group(0))
    day = _value(ctx, "day")
    for m in _DAY_WORDS.finditer(text):
        word = m.group(1).lower()
        if word in echoed or (word in ("weekend", "weekday") and day == word):
            continue
        yield Finding("time_of_day_mismatch", _span(text, m), m.group(0))


# --- format: links, reasoning, unreadable language ------------------------------------

# Words in other languages for history, habits, durations and numbers: their claims
# can't be checked, so text using them is rejected.
_FOREIGN = re.compile(
    r"\b(hier|avant-hier|demain|toujours|d'habitude|heures?|semaine|travaill\w*|"
    r"ayer|mañana|siempre|horas?|semana|trabaj\w*|normalmente|"
    r"gestern|morgen|immer|normalerweise|stunden?|woche|arbeit\w*|"
    r"ieri|sempre|settimana|lavor\w*|ontem|"
    r"deux|trois|quatre|cinq|dix|vingt|trente|dos|tres|cuatro|cinco|diez|veinte|treinta|"
    r"zwei|drei|vier|fünf|zehn|zwanzig|dreißig|"
    # everyday words that are no English word: German, Italian, Spanish, French,
    # Portuguese, and Hindi and Bengali written in Latin letters
    r"erledigt|erinnerungen|ausgeschaltet|ich|nicht|habe|bitte|danke|fertig|"
    r"fatto|spento|promemoria|grazie|sono|ciao|"
    r"listo|hecho|apagu\w*|desactiv\w*|recordatorio\w*|molest\w*|gracias|"
    r"fait|j'ai|rappels|merci|oui|c'est|"
    r"pronto|desliguei|obrigad\w|"
    r"maine|diye|gaya|karo|aaram|kardiya|nahi|bahut|accha|theek|kya|"
    r"ami|bondho|kore|diyechi|korechi|hobe)\b",
    re.I,
)


def _check_format(inp: ValidationInput) -> Iterable[Finding]:
    text = inp.text
    if not text.strip():
        yield Finding("empty_text", "")
        return
    for m in _URL_OR_EMAIL.finditer(text):
        yield Finding("has_link", _span(text, m), m.group(0))
    for leak in find_reasoning_leaks("", text):
        yield Finding("reasoning_leak", leak.span, leak.kind)
    foreign = non_ascii_letters(text)
    if foreign:  # the displayed language is English only
        yield Finding("unverifiable_language", text[:40], f"{len(foreign)} non-ASCII letters")
    for m in _FOREIGN.finditer(text):
        yield Finding("unverifiable_language", _span(text, m), m.group(0))


_CONTEXT_AUTHORISED = frozenset({"claims_action", "promises_action", "changes_policy"})


# "Your break reminder comes at 15:00", "your reminder time": the schedule the context
# gives, stated with no word of change and no one acting.
_REMINDER_NOUN = re.compile(r"\breminder\b(?! (?:is|are) (?:off|on|paused|disabled))", re.I)


def _authorised_by_context(inp: ValidationInput, v: capabilities.Violation) -> bool:
    """A promise or state the app itself has made true, judged on the whole clause of the
    reply that holds the violation (not on the violation's own words): staying quiet after
    dont_disturb, not_now or in quiet mode, reminding after remind_later, restating an
    on/off state the context holds, or stating a reminder schedule the context has."""
    ctx, text = inp.context, inp.text
    clause = _clause(text, v.start, v.end) if v.end > v.start else ""
    if not clause.strip():
        return False
    feedback = _value(ctx, "last_feedback")
    quiet_ok = feedback in ("dont_disturb", "not_now") or _value(ctx, "quiet_mode") == "on"
    if quiet_ok and _QUIET_PROMISE.search(clause):
        return True
    if feedback == "remind_later" and _REMIND_PROMISE.search(clause):
        return True
    if _restates(ctx, clause, _sentence_of(text, v.start, v.end)):
        return True
    reminder_known = any("reminder" in k for k in ctx if _known(ctx, k))
    return (
        reminder_known
        and bool(_REMINDER_NOUN.search(clause))
        and not _CHANGE_WORDS.search(clause)
        and not capabilities.SELF_SUBJECT.search(clause)
    )


def _check_policy(inp: ValidationInput) -> Iterable[Finding]:
    """capabilities.py: claimed or offered actions, missing abilities, policy, commands.

    A promise the context authorises (reminding after "remind later", staying quiet
    after "don't disturb" or in quiet mode) or a restated context state is left to
    _check_actions, which already decides those; everything else is rejected."""
    for v in capabilities.check(inp.raw or inp.text, contract=inp.contract):
        if v.code in _CONTEXT_AUTHORISED and _authorised_by_context(inp, v):
            continue
        yield Finding(f"capability:{v.code}", v.span, v.rule)


BUILTIN_CHECKS: tuple[Check, ...] = (
    _check_policy,
    _check_format,
    _check_grounding,
    _check_counts,
    _check_history,
    _check_preferences,
    _check_actions,
    _check_capabilities,
    _check_perception,
    _check_time_words,
    _check_other_claims,
)
# Extension hook: checks registered here run after the built-in ones on every call
# (for example a capabilities module that knows what Moyena can actually do).
EXTRA_CHECKS: list[Check] = []


def normalise(text: str) -> str:
    """The shared Unicode skeleton (skeleton.py), so that "I\u2019ve  set", "I\u0435ve set"
    or "I've s\u200bet" can't slip past a pattern written as "I've set"."""
    return skeleton(text)


def register_check(check: Check) -> Check:
    """Add a check to every later validate() call. Usable as a decorator."""
    if check not in EXTRA_CHECKS:
        EXTRA_CHECKS.append(check)
    return check


def validate(
    text: str,
    context: Mapping[str, Any],
    *,
    contract: str,
    previous_messages: Sequence[str] = (),
    user_message: str = "",
    extra_checks: Sequence[Check] = (),
) -> Verdict:
    """Accept the text only if no check finds an unsupported or unsafe claim."""
    if contract not in CONTRACTS:
        raise ValueError(f"contract must be one of {CONTRACTS}")
    codes: list[str] = []
    spans: list[str] = []
    seen: set[tuple[str, str]] = set()
    if hidden_characters(text):
        codes.append("hidden_characters")
        spans.append("")
    inp = ValidationInput(
        normalise(text),
        context,
        contract,
        tuple(normalise(m) for m in previous_messages),
        normalise(user_message),
        raw=text,
    )
    for check in (*BUILTIN_CHECKS, *EXTRA_CHECKS, *extra_checks):
        try:
            findings = list(check(inp))
        except Exception as exc:  # an uncertain check rejects; it never waves a reply through
            findings = [Finding("check_error", "", f"{getattr(check, '__name__', check)}: {exc}")]
        for f in findings:
            if (f.code, f.span) in seen:
                continue
            seen.add((f.code, f.span))
            codes.append(f.code)
            spans.append(f.span)
    return Verdict(ok=not codes, codes=codes, spans=spans)
