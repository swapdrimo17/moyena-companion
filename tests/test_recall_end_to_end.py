"""Recollections through the running app (Milestone 3A): a real memory file,
a scripted clock, and the bubble the user would see. The parts are those of
``tests/test_memory_end_to_end.py``."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from moyena.app import MoyenaApp
from moyena.awareness.model import Moment
from moyena.dialogue.feedback import Reply
from moyena.memory.contract import (
    ForgetDay,
    ForgetEverything,
    ForgetRecord,
    MemoryState,
    PreferenceKey,
)
from moyena.state.policy import PolicyConfig
from moyena.state.schema import Topic
from tests.memory_rig import count, rows
from tests.test_memory_end_to_end import (
    DAY,
    HOUR_S,
    Desk,
    answer_a_moment,
    clock,  # noqa: F401 (a fixture)
    desk,  # noqa: F401 (a fixture)
    sensor,  # noqa: F401 (a fixture)
)

RECALL = Topic.COMPANION_RECALL
NEVER = PreferenceKey("topic", "frequency", "companion_recall")
# Every answer that a recollection can be about would name this one.
SAID = '"Sunny"'


def a_first_day(desk: Desk) -> MoyenaApp:  # noqa: F811
    """One answer clicked on ``DAY``, and nothing else worth bringing up."""
    desk.policy_config = PolicyConfig(startup_hold=False)
    app = desk.launch()
    app.toggle_awareness()  # her companion bubbles come with App Awareness
    desk.turn_on(app)
    desk.use(app, 5)
    answer_a_moment(app, Topic.COMPANION_PLAY, Moment.CURIOSITY, Reply.SUNNY)
    desk.flush(app)
    assert count(desk.file, "interaction") == 1
    return app


def the_next_morning(desk: Desk, app: MoyenaApp) -> MoyenaApp:  # noqa: F811
    desk.quit(app)
    desk.clock.sleep(20 * HOUR_S)
    app = desk.launch()
    desk.settle(app)
    return app


def until_she_recalls(desk: Desk, app: MoyenaApp, limit: int = 3 * 3600) -> bool:  # noqa: F811
    """Tick until a recollection is on screen. Other bubbles are left alone."""
    for n in range(limit):
        spoken = app.speech.spoken
        if spoken is not None and spoken.topic is RECALL and spoken.request_id is not None:
            return True
        # Typing, with ten seconds' thought at the end of every minute.
        desk.use(app, 1, idle=float(max(0, n % 60 - 49)))
        talk = app._recall_talk
        if n % 60 == 0 or (talk is not None and talk._retriever._pending):
            desk.settle(app)  # memory answers in real time, the ticks are scripted
    return False


def test_she_brings_up_yesterdays_answer_once_and_keeps_what_is_answered(
    desk: Desk,  # noqa: F811
) -> None:
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    spoken = app.speech.spoken
    assert spoken is not None
    assert SAID in spoken.text and "yesterday" in spoken.text and spoken.text.endswith("?")
    assert spoken.replies == (Reply.SAME_AGAIN, Reply.DIFFERENT, Reply.NOT_NOW)
    desk.use(app, 3)
    assert app.speech.spoken is spoken  # it stays up to be read

    app.speech.bubble.replied.emit(Reply.SAME_AGAIN)
    desk.flush(app)
    assert rows(desk.file, "SELECT topic, reply FROM interaction ORDER BY interaction_id") == [
        ("companion_play", "sunny"),
        ("companion_recall", "same_again"),
    ]
    app.speech.hide()  # her thanks; its own timer runs in real time
    assert not until_she_recalls(desk, app)  # there was one thing to bring up

    # Nor after a restart on the same day.
    desk.quit(app)
    app = desk.launch()
    desk.settle(app)
    assert not until_she_recalls(desk, app, limit=3600)
    desk.quit(app)


def test_what_she_brings_up_reaches_no_log(
    desk: Desk,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    app.speech.bubble.replied.emit(Reply.DIFFERENT)
    desk.flush(app)
    desk.quit(app)
    assert caplog.records
    assert not re.search("sunny|different|yesterday|interaction:", caplog.text, re.IGNORECASE)


@pytest.mark.parametrize("scope", [ForgetDay(DAY), ForgetEverything()], ids=["day", "everything"])
def test_a_deleted_day_leaves_the_screen_at_once_and_is_not_brought_up_again(
    desk: Desk,  # noqa: F811
    scope: object,
) -> None:
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    dismissals = count(desk.file, "interaction")
    app.memory.forget(scope, lambda _ok: None)  # type: ignore[arg-type]
    assert app.speech.spoken is None  # before the delete is on disk
    desk.settle(app)
    assert not until_she_recalls(desk, app)
    assert dismissals == 1
    desk.quit(app)
    app = desk.launch()
    desk.settle(app)
    assert not until_she_recalls(desk, app, limit=3600)
    desk.quit(app)


@pytest.mark.parametrize("by", ["reply", "menu"])
def test_no_look_backs_is_kept_across_restarts_until_it_is_taken_back(
    desk: Desk,  # noqa: F811
    by: str,
) -> None:
    app = the_next_morning(desk, a_first_day(desk))
    stop = app.menu.stop_recall_action
    assert stop is not None
    if by == "reply":  # offered in the place of "Not now", once turned down
        app.state.engine.policy._turned_down.add(RECALL)
        assert until_she_recalls(desk, app)
        spoken = app.speech.spoken
        assert spoken is not None
        assert spoken.replies == (Reply.SAME_AGAIN, Reply.DIFFERENT, Reply.NO_RECALL)
        app.speech.bubble.replied.emit(Reply.NO_RECALL)
    else:
        assert until_she_recalls(desk, app)
        app._refresh_menu()
        assert stop.isEnabled()
        stop.trigger()
        assert app.speech.spoken is None  # what she was bringing up goes too
    assert not stop.isEnabled()
    assert app.memory.stated_preferences[NEVER] == "never"  # in force at once
    desk.flush(app)
    assert rows(
        desk.file, "SELECT subject_kind, topic, attribute, value, source FROM preference"
    ) == [("topic", "companion_recall", "frequency", "never", "reply")]
    # She still speaks, only not about earlier days.
    app.speech.hide()  # her thanks; its own timer runs in real time
    said = app.speech.said
    assert not until_she_recalls(desk, app)
    assert app.speech.said > said

    app = the_next_morning(desk, app)
    answer_a_moment(app, Topic.COMPANION_PLAY, Moment.CURIOSITY, Reply.HARE)
    app = the_next_morning(desk, app)
    assert app.memory.stated_preferences[NEVER] == "never"
    assert not until_she_recalls(desk, app)

    # Taken back where every stated preference can be: in the Memory window.
    pref_id = rows(desk.file, "SELECT pref_id FROM preference")[0][0]
    assert isinstance(pref_id, int)
    assert desk.forget(app, ForgetRecord("preference", pref_id))
    assert NEVER not in app.memory.stated_preferences
    assert until_she_recalls(desk, app)
    desk.quit(app)


def test_turning_memory_off_takes_it_off_the_screen_and_ends_them(
    desk: Desk,  # noqa: F811
) -> None:
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    app._turn_memory_off(delete=False)
    assert app.speech.spoken is None
    desk.settle(app)
    assert app.memory.state is not MemoryState.ON
    assert not until_she_recalls(desk, app)
    desk.quit(app)


def test_answers_turned_off_takes_yesterdays_answer_with_it(desk: Desk) -> None:  # noqa: F811
    app = the_next_morning(desk, a_first_day(desk))
    app._apply_memory_settings(replace(app.config.memory, answers=False), "memory_window")
    desk.settle(app)
    assert not until_she_recalls(desk, app)
    desk.quit(app)


def test_a_kind_of_record_turned_off_takes_its_fact_off_the_screen(desk: Desk) -> None:  # noqa: F811
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    app._apply_memory_settings(replace(app.config.memory, answers=False), "memory_window")
    assert app.speech.spoken is None
    desk.quit(app)


def test_yesterday_does_not_outlive_the_night_on_the_screen(desk: Desk) -> None:  # noqa: F811
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    desk.clock.sleep(20 * HOUR_S)
    desk.use(app, 1)
    assert app.speech.spoken is None
    desk.quit(app)


def test_her_question_is_not_asked_again_every_morning(desk: Desk) -> None:  # noqa: F811
    app = the_next_morning(desk, a_first_day(desk))
    assert until_she_recalls(desk, app)
    app.speech.bubble.replied.emit(Reply.SAME_AGAIN)
    desk.flush(app)
    app = the_next_morning(desk, app)
    assert not until_she_recalls(desk, app, limit=3600)
    desk.quit(app)


def test_quiet_mode_holds_a_recollection_like_everything_else(desk: Desk) -> None:  # noqa: F811
    app = the_next_morning(desk, a_first_day(desk))
    app.toggle_quiet()
    assert not until_she_recalls(desk, app, limit=2 * 3600)
    app.toggle_quiet()
    assert until_she_recalls(desk, app)
    desk.quit(app)


def test_without_memory_nothing_of_it_exists(desk: Desk) -> None:  # noqa: F811
    desk.policy_config = PolicyConfig(startup_hold=False)
    app = desk.launch()
    app.toggle_awareness()
    assert app._recall_talk is None and app.speech.recollect is None
    assert not until_she_recalls(desk, app, limit=3600)
    assert app.speech.said > 0
    desk.quit(app)


def test_yesterdays_time_is_brought_up_as_an_estimate(desk: Desk) -> None:  # noqa: F811
    desk.policy_config = PolicyConfig(startup_hold=False)
    app = desk.launch()
    app.toggle_awareness()  # her companion bubbles come with App Awareness
    desk.turn_on(app)
    desk.use(app, 50 * 60)
    desk.flush(app)
    app = the_next_morning(desk, app)
    assert until_she_recalls(desk, app)
    spoken = app.speech.spoken
    assert spoken is not None and "about 50 minutes" in spoken.text
    assert spoken.replies == (Reply.SOUNDS_RIGHT, Reply.NOT_QUITE, Reply.NOT_NOW)
    desk.quit(app)
