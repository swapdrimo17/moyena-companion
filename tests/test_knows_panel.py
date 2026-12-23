"""The words of "What Moyena knows" (``moyena.ui.knows_words`` and
``moyena.ui.knows_memory``): first-person sentences, each marked with how it is
known; what is not known is left out or said to be unknown; and a private app
reads exactly like one that could not be read.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppCategory,
    AppIdentity,
    AppStint,
    Knowledge,
)
from moyena.dialogue.feedback import Outcome
from moyena.dialogue.feedback_store import FeedbackRow
from moyena.memory.contract import DaySummaryQuery, PreferencesQuery
from moyena.memory.retrieval import FactKind, MemoryFact, evidence_for
from moyena.state.schema import Topic
from moyena.ui.knows_memory import MAX_REMEMBERED, date_words, more_queries, remembered
from moyena.ui.knows_words import (
    Now,
    Sentence,
    Today,
    apps_in_front,
    counts_sentence,
    right_now,
    today,
)

SEEN, ESTIMATE, GUESS = Knowledge.OBSERVED, Knowledge.ESTIMATED, Knowledge.INFERRED
TODAY = "2026-12-23"


def app(bundle_id: str, name: str) -> AppIdentity:
    return AppIdentity.create(bundle_id, name, AppCategory.OTHER)


def clock(seconds: float) -> str:
    return f"9:{round(seconds / 60):02d} PM"


# -- right now ------------------------------------------------------------------------------


def test_right_now_says_what_is_seen_and_what_is_a_guess() -> None:
    now = Now(
        idle_seconds=20 * 60,
        locked=False,
        stretch_seconds=41 * 60,
        awareness="on",
        app="Player",
        app_seconds=25 * 60,
        kept_awake=True,
        camera="off",
    )
    assert right_now(now) == [
        (SEEN, "No keyboard or mouse input for 20 min."),
        (ESTIMATE, "This stretch: about 41 min, short pauses included."),
        (SEEN, "Player is in front, for 25 min."),
        (SEEN, "Something is keeping the screen awake."),
        (GUESS, "Maybe you're watching or reading something."),
        (SEEN, "The camera is off."),
    ]


@pytest.mark.parametrize(
    ("idle", "kept_awake", "guesses"),
    [(3, True, 0), (59, True, 0), (60, True, 1), (60, None, 0), (179, None, 0), (180, None, 1)],
)
def test_a_guess_is_made_only_after_a_while_without_input_and_is_marked(
    idle: float, kept_awake: bool | None, guesses: int
) -> None:
    said = right_now(Now(idle_seconds=idle, locked=False, kept_awake=kept_awake))
    guessed = [text for how, text in said if how is GUESS]
    assert len(guessed) == guesses
    assert all(text.startswith("Maybe ") for text in guessed)
    assert not [text for how, text in said if how is not GUESS and "watching" in text]


def test_what_is_not_known_is_absent_or_said_to_be_unknown() -> None:
    assert right_now(Now()) == [
        (None, "I can't tell when you last used the keyboard or mouse."),
        (None, "I don't see which app you use: App Awareness is off."),
        (SEEN, "The camera is off."),
    ]
    paused = right_now(Now(awareness="paused"))
    assert (None, "I don't see which app you use: App Awareness is paused.") in paused


def test_a_locked_screen_leaves_nothing_to_guess() -> None:
    said = right_now(Now(idle_seconds=3600, locked=True, stretch_seconds=600, kept_awake=True))
    assert said[0] == (SEEN, "The screen is locked.")
    assert len(said) == 3 and not any(how is GUESS for how, _text in said)


@pytest.mark.parametrize(
    ("camera", "face", "text"),
    [
        ("on", True, "The camera is on and sees a face."),
        ("on", False, "The camera is on and sees no face."),
        ("on", None, "The camera is on."),
        ("off", None, "The camera is off."),
    ],
)
def test_the_camera(camera: str, face: bool | None, text: str) -> None:
    assert right_now(Now(camera=camera, face=face))[-1] == (SEEN, text)


# -- today ----------------------------------------------------------------------------------


def test_today_counts_her_bubbles_and_the_answers_and_keeps_her_promises() -> None:
    held = Today(
        active_seconds=7500,
        apps=(("Editor", 3900.0), ("Mail", 1200.0)),
        spoke=3,
        answered=2,
        check_back_in=40 * 60,
        reminder_in=0,
        quiet_for=50 * 60,
    )
    assert today(held, clock) == [
        (ESTIMATE, "I've counted about 2 h 5 min of activity."),
        (ESTIMATE, "Most time in front: Editor 1 h 5 min, Mail 20 min."),
        (SEEN, "I spoke up 3 times, and you clicked 2 answers."),
        (None, "I promised to check back at 9:40 PM."),
        (
            None,
            "I promised to bring up a break again. It's due, so I'm waiting for a good moment.",
        ),
        (Knowledge.STATED, "You asked for quiet until 9:50 PM."),
    ]


@pytest.mark.parametrize(
    ("spoke", "answered", "text"),
    [
        (0, 0, "I haven't spoken up yet, and no answers."),
        (1, 0, "I spoke up once, and no answers."),
        (2, 1, "I spoke up twice, and you clicked 1 answer."),
    ],
)
def test_nothing_is_promised_that_was_not(spoke: int, answered: int, text: str) -> None:
    assert today(Today(spoke=spoke, answered=answered), clock) == [(SEEN, text)]


def test_the_apps_of_today_leave_a_private_one_out_and_do_not_say_so() -> None:
    editor = app("com.example.editor", "Editor")

    def stint(who: AppIdentity, seconds: float) -> AppStint:
        return AppStint(who, 0.0, seconds, seconds)

    activity = AppActivity(
        at=9000.0,
        current=editor,
        current_since=8000.0,
        current_active_seconds=900.0,
        switches_last_5_min=0,
        idle_seconds=0.0,
        locked=False,
        recent=(
            stint(PRIVATE_APP, 5000.0),
            stint(editor, 300.0),
            stint(app("com.x.b", "Brief"), 59.0),
        ),
    )
    assert apps_in_front(activity) == (("Editor", 1200.0),)


def test_the_reply_counts_are_one_sentence() -> None:
    rows = [
        FeedbackRow(Topic.CHECK_IN_ACTIVE, Outcome.ACCEPTED, 2),
        FeedbackRow(Topic.BREAK_SESSION, Outcome.ACCEPTED, 1),
        FeedbackRow(Topic.BREAK_SESSION, Outcome.DECLINED, 4),
    ]
    said: Sentence | None = counts_sentence(rows)
    assert said == (SEEN, "Your reply counts so far: 3 accepted, 4 declined.")
    assert counts_sentence([]) is None


# -- I remember -----------------------------------------------------------------------------


def fact(kind: FactKind, metric: str, entity: str, period: str, value: int | str) -> MemoryFact:
    how = {
        FactKind.PREFERENCE: Knowledge.STATED,
        FactKind.OUTCOME: Knowledge.OBSERVED,
    }.get(kind, Knowledge.ESTIMATED)
    evidence = evidence_for(how, supported=False)
    assert evidence is not None
    return MemoryFact(
        f"x:{period}:{entity}",
        evidence,
        kind,
        metric,
        entity,
        period,
        value,
        "min" if kind is FactKind.SUMMARY else "option",
        knowledge=how,
        generation=1,
    )


def texts(
    *facts: MemoryFact,
    rows: tuple[Mapping[str, object], ...] = (),
    apps: bool = True,
    names: Mapping[str, str] | None = None,
) -> list[str]:
    known = names or {}
    said = remembered(facts, rows, today=TODAY, apps=apps, app_name=lambda b: known.get(b, ""))
    return [text for _how, text in said]


def total(day: str, active_s: int) -> dict[str, object]:
    return {"day": day, "active_s": active_s, "longest_sitting_s": 1800, "sittings": 2}


def test_days_are_dated_newest_first_and_capped() -> None:
    rows = tuple(total(f"2026-12-{day}", 3600 * (day - 16)) for day in (17, 19, 18, 21, 20))
    assert texts(rows=rows) == [
        "Mon, Dec 21: about 5 h active, longest stretch 30 min.",
        "Sun, Dec 20: about 4 h active, longest stretch 30 min.",
        "Sat, Dec 19: about 3 h active, longest stretch 30 min.",
    ]


def test_everything_together_stays_short() -> None:
    rows = tuple(total(f"2026-12-{day}", 3600) for day in range(17, 22))
    topics = ("break", "chat", "greet", "companion_chat", "companion_play")
    facts = [
        *(fact(FactKind.PREFERENCE, "frequency", t, "current", "less") for t in topics),
        *(fact(FactKind.OUTCOME, "choice", "check_in", "yesterday", "sure") for _ in range(5)),
        fact(FactKind.SUMMARY, "category_active_estimate", "code", "yesterday", 40),
    ]
    said = texts(*facts, rows=rows)
    assert len(said) <= MAX_REMEMBERED
    assert all(len(line) <= 90 for line in said)


def test_an_app_without_a_name_is_left_out_not_hinted_at() -> None:
    used = fact(FactKind.SUMMARY, "app_active_estimate", "app:com.example.s", "yesterday", 40)
    wish = fact(FactKind.PREFERENCE, "frequency", "app:com.example.s", "current", "never")
    assert texts(used, wish) == []
    named = {"com.example.s": "Sketchpad"}
    assert texts(used, wish, names=named) == [
        "You asked for no chats while Sketchpad is in front.",
        "Yesterday, Dec 22: Sketchpad in front most, about 40 min.",
    ]
    assert texts(used, names=named, apps=False) == []


def test_todays_totals_are_left_to_the_section_above() -> None:
    assert texts(rows=(total(TODAY, 3600),)) == []


def test_every_date_says_which_day_it_was() -> None:
    assert date_words(TODAY, TODAY) == "Today, Dec 23"
    assert date_words("2026-12-22", TODAY) == "Yesterday, Dec 22"
    assert date_words("2026-12-17", TODAY) == "Thu, Dec 17"
    assert date_words("2025-12-22", TODAY) == "Mon, Dec 22 2025"
    assert date_words("", TODAY) == ""


def test_the_rest_of_the_week_is_asked_for_and_no_more() -> None:
    queries = more_queries("2027-01-02")
    days = [q.day for q in queries if isinstance(q, DaySummaryQuery)]
    assert days == [f"2026-12-{day}" for day in (31, 30, 29, 28, 27)]
    assert [type(q) for q in queries[5:]] == [PreferencesQuery]
