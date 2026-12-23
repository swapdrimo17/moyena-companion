"""The sentences of "What Moyena knows": plain first-person words, no Qt.

Each sentence carries how it is known (``Knowledge``), which the panel shows
as one small word beside it: seen, estimate, guess or you said (``MARKS``).
One without a mark is about Moyena herself (a promise, a switch that is off).
What is not known is left out, or said to be unknown: never filled in.

An app is named only when the caller hands its name over, and the caller
hands over none for a private app. A private app in front reads exactly like
an app that could not be read, so nothing here tells that there is one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from moyena.awareness.context import format_duration
from moyena.awareness.model import AppActivity, Knowledge
from moyena.dialogue.feedback import Outcome
from moyena.dialogue.feedback_store import FeedbackRow

Sentence = tuple[Knowledge | None, str]

MARKS: dict[Knowledge | None, str] = {
    Knowledge.OBSERVED: "seen",
    Knowledge.ESTIMATED: "estimate",
    Knowledge.INFERRED: "guess",
    Knowledge.STATED: "you said",
}

JUST_NOW_S = 5.0
QUIET_S = 60.0  # without input this long, she says for how long
GUESS_S = 180.0  # and this long, what it might be
MOST_APPS = 3

MEMORY_OFF = "Nothing yet. My memory is off, so I forget everything when I quit."
MEMORY_OFF_COUNTS = "My memory is off, so I forget everything else when I quit."
MEMORY_OFF_KEPT = (
    "My memory is off. What I stored while it was on is still in the file on this Mac, "
    "and I add nothing to it."
)
COUNTS_STOPPED = (
    "Keep Reply Counts is off, but the counts saved before stay in feedback.json until "
    "you delete them."
)


@dataclass(frozen=True, slots=True, repr=False)
class Now:
    """What can be observed this moment. None: not known. ``awareness`` is
    "on", "off" or "paused". ``app``: the name of the app in front, "" for one
    without a usable name, None when unknown or private."""

    idle_seconds: float | None = None
    locked: bool | None = None
    stretch_seconds: float = 0.0
    awareness: str = "off"
    app: str | None = None
    app_seconds: float | None = None
    kept_awake: bool | None = None
    camera: str = "off"
    face: bool | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Today:
    """What is held only while Moyena runs. The three waits are in seconds
    from now (None: there is none)."""

    active_seconds: float | None = None
    apps: tuple[tuple[str, float], ...] = ()  # name and active seconds, most first
    spoke: int = 0  # bubbles she started herself
    answered: int = 0  # answers the user clicked, also in a chat they opened
    check_back_in: float | None = None
    reminder_in: float | None = None
    quiet_for: float | None = None


def right_now(now: Now) -> list[Sentence]:
    out = _input(now)
    if now.stretch_seconds >= 60 and now.locked is not True:
        stretch = format_duration(now.stretch_seconds)
        out.append((Knowledge.ESTIMATED, f"This stretch: about {stretch}, short pauses included."))
    out.append(_front(now))
    if now.kept_awake is True and now.locked is not True:
        out.append((Knowledge.OBSERVED, "Something is keeping the screen awake."))
    idle = now.idle_seconds
    if idle is not None and now.locked is not True:
        if now.kept_awake is True and idle >= QUIET_S:
            out.append((Knowledge.INFERRED, "Maybe you're watching or reading something."))
        elif idle >= GUESS_S:
            maybe = "Maybe you're reading, thinking or taking a break."
            out.append((Knowledge.INFERRED, maybe))
    out.append(_camera(now))
    return out


def _input(now: Now) -> list[Sentence]:
    if now.locked is True:
        return [(Knowledge.OBSERVED, "The screen is locked.")]
    idle = now.idle_seconds
    if idle is None:
        return [(None, "I can't tell when you last used the keyboard or mouse.")]
    if idle < JUST_NOW_S:
        text = "You used the keyboard or mouse just now."
    elif idle < QUIET_S:
        text = "You used the keyboard or mouse less than a minute ago."
    else:
        text = f"No keyboard or mouse input for {format_duration(idle)}."
    return [(Knowledge.OBSERVED, text)]


def _front(now: Now) -> Sentence:
    if now.awareness != "on":
        return (None, f"I don't see which app you use: App Awareness is {now.awareness}.")
    if now.app is None:
        return (None, "I can't tell which app is in front.")
    name = now.app or "An app without a usable name"
    if now.app_seconds is None:
        return (Knowledge.OBSERVED, f"{name} is in front.")
    return (Knowledge.OBSERVED, f"{name} is in front, for {format_duration(now.app_seconds)}.")


def _camera(now: Now) -> Sentence:
    if now.camera == "on" and now.face is not None:
        sees = "sees a face" if now.face else "sees no face"
        return (Knowledge.OBSERVED, f"The camera is on and {sees}.")
    if now.camera in ("on", "off"):
        return (Knowledge.OBSERVED, f"The camera is {now.camera}.")
    return (Knowledge.OBSERVED, f"Camera: {now.camera}.")


def apps_in_front(activity: AppActivity) -> tuple[tuple[str, float], ...]:
    """The apps with the most active time today, by name. Private apps and
    apps without a usable name are left out, and nothing says that they were."""
    names: dict[str, str] = {}
    seconds: dict[str, float] = {}
    stints = [(s.app, s.active_seconds) for s in activity.recent]
    if activity.current is not None:
        stints.append((activity.current, activity.current_active_seconds))
    for app, active in stints:
        if not app.is_private and app.display_name:
            key = app.bundle_id.casefold()
            names.setdefault(key, app.display_name)
            seconds[key] = seconds.get(key, 0.0) + active
    most = sorted(seconds, key=lambda key: -seconds[key])[:MOST_APPS]
    return tuple((names[key], seconds[key]) for key in most if seconds[key] >= 60)


def _times(count: int) -> str:
    return {1: "once", 2: "twice"}.get(count, f"{count} times")


def today(held: Today, clock: Callable[[float], str]) -> list[Sentence]:
    """``clock`` words the time of day that is so many seconds from now."""
    out: list[Sentence] = []
    if held.active_seconds is not None:
        about = "" if held.active_seconds < 60 else "about "
        active = f"{about}{format_duration(held.active_seconds)}"
        out.append((Knowledge.ESTIMATED, f"I've counted {active} of activity."))
    if held.apps:
        listed = ", ".join(f"{name} {format_duration(s)}" for name, s in held.apps)
        out.append((Knowledge.ESTIMATED, f"Most time in front: {listed}."))
    spoke = f"I spoke up {_times(held.spoke)}" if held.spoke else "I haven't spoken up yet"
    clicked = f"you clicked {held.answered} {'answer' if held.answered == 1 else 'answers'}"
    out.append((Knowledge.OBSERVED, f"{spoke}, and {clicked if held.answered else 'no answers'}."))
    out += _promises(held, clock)
    return out


def _promises(held: Today, clock: Callable[[float], str]) -> Iterable[Sentence]:
    for wait, promise in (
        (held.check_back_in, "I promised to check back"),
        (held.reminder_in, "I promised to bring up a break again"),
    ):
        if wait is None:
            continue
        if wait > 0:
            yield None, f"{promise} at {clock(wait)}."
        else:
            yield None, f"{promise}. It's due, so I'm waiting for a good moment."
    if held.quiet_for is not None and held.quiet_for > 0:
        yield Knowledge.STATED, f"You asked for quiet until {clock(held.quiet_for)}."


def counts_sentence(rows: Sequence[FeedbackRow]) -> Sentence | None:
    """The opt-in reply counts, as one sentence (``counts_detail`` has them by
    kind of message)."""
    totals: Counter[Outcome] = Counter()
    for row in rows:
        totals[row.outcome] += row.count
    parts = [f"{totals[o]} {o.value}" for o in Outcome if totals[o]]
    if not parts:
        return None
    return (Knowledge.OBSERVED, f"Your reply counts so far: {', '.join(parts)}.")
