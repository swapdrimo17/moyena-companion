"""Shared types for desktop awareness (Milestone 1). No Qt, no macOS.

This module is the contract between the parts of desktop awareness:

* the app sensor (``moyena.awareness.apps``) reads the frontmost app's
  identity, only while App Awareness is enabled, and hands each reading to
* the app tracker (``moyena.awareness.tracker``), pure logic on a monotonic
  clock, which turns readings and activity samples into stints, estimated
  active time and switch counts (``AppActivity``);
* the working memory (``moyena.awareness.context``) holds today's context in
  RAM, labels every item with how it is known (``Knowledge``), and proposes
  moments to speak (``MomentCandidate``);
* the engagement rules (``moyena.state.policy`` and ``moyena.dialogue``)
  decide whether a moment becomes a bubble, within the selected
  ``InteractionMode``.

Privacy rules every part keeps:

* With awareness disabled, no app identity is read at all.
* A private app is replaced by ``PRIVATE_APP`` at the sensor boundary, before
  anything else sees it: it is never named, timed per app, stored or logged.
* App identities live only in RAM. ``bundle_id`` and ``display_name`` must
  never be logged, written to disk (except the user's own private and quiet
  app settings, which are bundle ids in the config file) or put in an
  exception message. ``AppIdentity.__repr__`` hides them so an accidental
  ``%r`` cannot leak one.
* Facts, estimates, guesses and unknowns are kept apart (``Knowledge``).
  Inactivity is never taken to mean phone use, an app is never taken to mean
  productive work, and nothing claims the user is distracted.

Future milestones connect through the protocols at the end of this module
(persistent SQLite memory, episodic memory, habit statistics, explicit
preferences, structured RAG, Qwen-based reasoning). Records passed through
them carry ids, categories, numbers and monotonic or wall-clock times, never
free text the user typed.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

# -- How something is known --------------------------------------------------


class Knowledge(Enum):
    """How Moyena knows a context item. Shown in the transparency panel."""

    OBSERVED = "observed"  # read directly: the front app, a switch, idle seconds, lock
    ESTIMATED = "estimated"  # computed from observations: active minutes in an app
    INFERRED = "inferred"  # a possibility, never stated as fact: "a pause after a long stretch"
    UNKNOWN = "unknown"  # cannot be told from the permitted signals
    STATED = "stated"  # M2: the user said so (an explicit preference); never guessed


# -- App identity ---------------------------------------------------------------

DISPLAY_NAME_MAX = 32
RAW_NAME_MAX = 1024  # a raw name is cut to this before any other work
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SPACES = re.compile(r"\s+")
# Characters that could change how a bubble line reads or renders: braces would
# look like a placeholder, angle brackets like markup, and the rest are quote or
# escape characters. Removed outright rather than escaped.
_UNSAFE = re.compile(r"[{}<>\\`\"]")
# Characters that draw nothing but are letters or symbols to Unicode, so a name
# made of them would look blank: Hangul fillers, the blank Braille pattern,
# Khmer inherent vowels, the combining grapheme joiner and the Mongolian free
# variation selectors. They are treated like spaces.
BLANK_FILLERS = frozenset(
    "\u115f\u1160\u3164\uffa0\u2800\u17b4\u17b5\u034f\u180b\u180c\u180d\u180f"
)
# Combining marks kept in a row after one base character. Real scripts need a
# few (Vietnamese, Thai, Devanagari); a long run stacks above and below the
# line and would draw outside the bubble.
MAX_COMBINING_RUN = 3


def _limit_combining(text: str) -> str:
    out: list[str] = []
    run = 0
    has_base = False
    for ch in text:
        if unicodedata.category(ch).startswith("M"):
            run += 1
            if has_base and run <= MAX_COMBINING_RUN:
                out.append(ch)
            continue
        run = 0
        has_base = not ch.isspace()
        out.append(ch)
    return "".join(out)


def _sanitize_once(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    # Line breaks, tabs and other spacing controls (including U+2028 and U+2029)
    # and blank fillers separate words: they become a space, not nothing.
    text = "".join(" " if ch.isspace() or ch in BLANK_FILLERS else ch for ch in text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in {"Cf", "Cc", "Co", "Cs"})
    text = _CONTROL.sub("", text)
    text = _UNSAFE.sub("", text)
    text = _limit_combining(text)
    text = _SPACES.sub(" ", text).strip()
    if len(text) > DISPLAY_NAME_MAX:
        text = text[: DISPLAY_NAME_MAX - 1].rstrip() + "\u2026"
    return text


def sanitize_display_name(name: str | None) -> str:
    """Make an app's display name safe to show in a bubble.

    Cut to ``RAW_NAME_MAX`` characters first; NFC-normalised; line breaks,
    tabs, other whitespace and blank fillers (``BLANK_FILLERS``) turned into a
    space; control and format characters (bidi overrides, zero-width
    characters) removed; braces, angle brackets, quotes and backslashes
    removed; at most ``MAX_COMBINING_RUN`` combining marks after a base
    character (none without one); whitespace collapsed; at most
    ``DISPLAY_NAME_MAX`` characters, cut at a character boundary with a
    trailing ellipsis. Returns "" when nothing printable is left, and the
    caller then uses generic wording. Applying it twice changes nothing.
    """
    if not name:
        return ""
    text = name[:RAW_NAME_MAX]
    for _ in range(3):  # one pass is enough for real names; this makes it certain
        again = _sanitize_once(text)
        if again == text:
            break
        text = again
    return text


@dataclass(frozen=True, slots=True)
class AppIdentity:
    """One app, as Moyena may know it. Never logged; ``repr`` hides it.

    ``bundle_id`` is the stable key (``com.apple.dt.Xcode``). ``display_name``
    is sanitised (``sanitize_display_name``) and may be "" when the app has no
    usable name: build one from raw text with ``AppIdentity.create``, and an
    unsanitised name is refused. ``category`` is a coarse kind from a built-in
    table (``AppCategory``), used for generic wording and meeting-app silence.

    The only private identity is ``PRIVATE_APP``: one marked private but still
    carrying a bundle id or a name is refused, so a private app cannot travel
    with its identity attached. Errors never include the refused values.
    """

    bundle_id: str
    display_name: str
    category: AppCategory
    is_private: bool = False

    def __post_init__(self) -> None:
        if self.is_private:
            if self.bundle_id or self.display_name or self.category is not AppCategory.OTHER:
                raise ValueError("a private app must be PRIVATE_APP, with no identity")
        elif sanitize_display_name(self.display_name) != self.display_name:
            raise ValueError("display_name is not sanitised: use AppIdentity.create")

    @classmethod
    def create(cls, bundle_id: str, raw_name: str | None, category: AppCategory) -> AppIdentity:
        """An app identity with ``raw_name`` sanitised for display."""
        return cls(bundle_id, sanitize_display_name(raw_name), category)

    def __repr__(self) -> str:
        if self.is_private:
            return "AppIdentity(<private>)"
        return f"AppIdentity(<hidden>, category={self.category.value})"

    __str__ = __repr__


class AppCategory(Enum):
    """Coarse kinds of app, for generic wording ("your editor") and silence rules.

    A category says what kind of app it is, never what the user is doing in
    it: a code editor does not prove work, a browser does not prove browsing.
    """

    CODE = "code"  # editors, IDEs, terminals
    BROWSER = "browser"
    CHAT_AI = "chat_ai"  # AI assistants
    MESSAGING = "messaging"  # chat and mail
    MEETING = "meeting"  # video calls: Moyena stays silent (not proof of sharing)
    DOCUMENTS = "documents"  # writing, notes, spreadsheets, slides
    DESIGN = "design"  # creative and design tools
    MEDIA = "media"  # music, video players
    GAMES = "games"
    SYSTEM = "system"  # Finder, System Settings
    OTHER = "other"


PRIVATE_APP = AppIdentity(
    bundle_id="", display_name="", category=AppCategory.OTHER, is_private=True
)
"""Stands in for every private app. All private apps are the same "another app"."""


# -- Settings -------------------------------------------------------------------


class InteractionMode(Enum):
    """How often Moyena may start a conversation herself. User clicks are never limited."""

    QUIET = "quiet"
    BALANCED = "balanced"
    COMPANION = "companion"


@dataclass(frozen=True, slots=True)
class ModeLimits:
    min_gap_seconds: float  # between two unsolicited bubbles
    max_per_hour: int  # unsolicited bubbles in any rolling 60 minutes


MODE_LIMITS: dict[InteractionMode, ModeLimits] = {
    InteractionMode.QUIET: ModeLimits(min_gap_seconds=25 * 60, max_per_hour=2),
    InteractionMode.BALANCED: ModeLimits(min_gap_seconds=10 * 60, max_per_hour=4),
    InteractionMode.COMPANION: ModeLimits(min_gap_seconds=4 * 60, max_per_hour=8),
}
"""Hard ceilings. Learning may make Moyena quieter than her mode, never chattier."""


@dataclass(frozen=True, slots=True)
class AwarenessSettings:
    """The user's App Awareness settings (stored in config.toml)."""

    enabled: bool = False  # off by default; when off, no app identity is read
    generic_names: bool = False  # say "your editor" instead of the app's name
    private_apps: frozenset[str] = frozenset()  # bundle ids: never named, timed or kept
    quiet_apps: frozenset[str] = frozenset()  # bundle ids: Moyena stays silent in them
    mode: InteractionMode = InteractionMode.BALANCED
    feedback_store: bool = False  # opt-in: keep aggregate reply counts on disk

    def __repr__(self) -> str:
        # The app lists are bundle ids: shown as counts, never as ids.
        return (
            f"AwarenessSettings(enabled={self.enabled}, generic_names={self.generic_names}, "
            f"private_apps=<{len(self.private_apps)} hidden>, "
            f"quiet_apps=<{len(self.quiet_apps)} hidden>, mode={self.mode.value}, "
            f"feedback_store={self.feedback_store})"
        )

    __str__ = __repr__


# -- Sensor -> tracker ----------------------------------------------------------


class ForegroundSource(Enum):
    SWITCH = "switch"  # an app-activation notification
    POLL = "poll"  # a reconciliation read (start, wake, unlock, periodic check)


@dataclass(frozen=True, slots=True)
class ForegroundObservation:
    """The frontmost app at ``at`` (``time.monotonic()``).

    ``app`` is ``None`` when the front app could not be read: unknown, not
    "no app". Moyena itself is never reported (the sensor skips it).
    """

    at: float
    app: AppIdentity | None
    source: ForegroundSource


# -- Tracker output -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AppStint:
    """A continuous stretch with one app in front.

    ``active_seconds`` is an estimate: time in the stint when input was recent
    (idle below the active threshold). Locked or asleep time is never counted.
    ``ended`` is ``None`` for the current stint.
    """

    app: AppIdentity
    started: float
    ended: float | None
    active_seconds: float


@dataclass(frozen=True, slots=True)
class AppActivity:
    """What the tracker knows at ``at``. ``None`` fields are unknown."""

    at: float
    current: AppIdentity | None
    current_since: float | None
    current_active_seconds: float  # estimated active time in the current stint
    switches_last_5_min: int
    idle_seconds: float | None
    locked: bool | None
    recent: tuple[AppStint, ...] = ()  # today's finished stints, newest first, bounded


# -- Working memory -> rules and the transparency panel -------------------------


@dataclass(frozen=True, slots=True)
class ContextItem:
    """One thing Moyena knows, with how she knows it.

    ``label`` is plain text for the transparency panel ("In front: Xcode",
    "Active in it: about 25 minutes (estimated)", "Why the pause: unknown").
    It never names a private app. It may name another app, so ``repr`` hides
    the label: an accidental ``%r`` of an item, a snapshot or a candidate
    cannot put an app's name in a log.
    """

    key: str
    knowledge: Knowledge
    label: str

    def __repr__(self) -> str:
        return f"ContextItem(key={self.key!r}, knowledge={self.knowledge.value}, label=<hidden>)"

    __str__ = __repr__


@dataclass(frozen=True, slots=True)
class ContextSnapshot:
    at: float
    awareness_enabled: bool
    items: tuple[ContextItem, ...]


class Moment(Enum):
    """A natural point to start a conversation. Each fires at most once per episode."""

    PAUSE_AFTER_STRETCH = "pause_after_stretch"
    BACK_FROM_PAUSE = "back_from_pause"
    LONG_STRETCH = "long_stretch"  # long time in one app, offered at a break point
    FREQUENT_SWITCHING = "frequent_switching"
    FIRST_ACTIVITY_OF_DAY = "first_activity_of_day"
    RETURN_TO_APP = "return_to_app"  # back to an app used earlier today
    SETTLED_IN = "settled_in"  # a while in a newly opened app
    LONG_DAY = "long_day"  # many active hours today with few pauses
    SHORT_PAUSE = "short_pause"  # a brief pause inside a long one-app session
    # Milestone 1.1: a good moment for a chat during ordinary use, proposed
    # once enough active time has passed since a moment was last offered.
    CURIOSITY = "curiosity"


@dataclass(frozen=True, slots=True)
class MomentThresholds:
    """Starting values; tuned after a day of real use."""

    stretch_seconds: float = 25 * 60  # active time in one app that counts as a long stretch
    pause_min_seconds: float = 3 * 60  # idle time that counts as a pause
    pause_max_seconds: float = 10 * 60  # beyond this, ask on return instead
    back_after_seconds: float = 5 * 60  # input returning after this long without any
    long_stretch_seconds: float = 50 * 60
    switching_count: int = 8  # switches within five minutes
    return_after_seconds: float = 15 * 60  # elsewhere at least this long before a return
    settled_seconds: float = 10 * 60  # active time in an app not used earlier today
    long_day_seconds: float = 4 * 3600  # active time today
    short_pause_min_seconds: float = 60.0  # a brief pause, shorter than a real one
    short_pause_max_seconds: float = 180.0
    short_pause_after_seconds: float = 15 * 60  # active in one app since the last bubble
    breakpoint_quiet_seconds: float = (
        10.0  # continuous input in one app this recent: no break point
    )
    # Milestone 1.1, the curiosity moment.
    curiosity_active_seconds: float = 4 * 60  # active time since a moment was last offered
    curiosity_max_idle_seconds: float = 2 * 60  # idle longer than this: a pause, not a chat


@dataclass(frozen=True, slots=True)
class MomentCandidate:
    """A proposed moment. The rules decide whether it becomes a bubble.

    ``app`` is a non-private app or ``None``. ``minutes`` is an estimated
    figure the line may use (rounded down by the dialogue). ``at_breakpoint``
    is true right after a switch, during a pause, or right after input returns.
    ``facts`` are the context items behind it, for the diagnostics panel.
    ``idle_seconds`` is the observed time since the last keyboard or mouse
    input at ``at`` (None: unknown), for the rules' softer break points.
    """

    moment: Moment
    at: float
    episode: float  # identifies the episode, so the same moment is not offered twice
    app: AppIdentity | None = None
    minutes: float | None = None
    at_breakpoint: bool = True
    camera_present: bool | None = None  # face in view (camera on), None if unknown
    facts: tuple[ContextItem, ...] = field(default=())
    idle_seconds: float | None = None  # Milestone 1.1


# -- Interfaces for later milestones --------------------------------------------


@dataclass(frozen=True, slots=True)
class ForgetUnfinished:
    """Drop what is in progress and not yet handed over: the unfinished
    stint and whatever goes with it. Nothing already recorded."""


@dataclass(frozen=True, slots=True)
class ForgetStintsOfApp:
    """One app, everywhere: it was marked private."""

    bundle_id: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ForgetAllStints:
    """Everything a sink holds."""


StintForget = ForgetUnfinished | ForgetStintsOfApp | ForgetAllStints


class StintSink(Protocol):
    """Milestone 2 (episodic memory, habits): receives finished, non-private
    stints, and is told what to forget. Once, as a stint of ``PRIVATE_APP``,
    it also receives the stretch in progress of an app just made private, so
    that its seconds can be taken out of every total; that stint names no
    app. A sink that raises must never break tracking, and nothing about the
    app may be logged for it."""

    def record_stint(self, stint: AppStint) -> None: ...

    def forget(self, scope: StintForget) -> None: ...


class ContextObserver(Protocol):
    """Structured RAG and Qwen reasoning read working memory through snapshots."""

    def on_snapshot(self, snapshot: ContextSnapshot) -> None: ...


class NullStintSink:
    """Milestone 1: app history stays in RAM only."""

    def record_stint(self, stint: AppStint) -> None:
        return None

    def forget(self, scope: StintForget) -> None:
        return None
