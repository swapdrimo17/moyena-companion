"""Milestone 1: App Awareness wired into the running app.

A fake sensor stands in for macOS. It raises if it is read while App
Awareness is off, so every test here also checks that "off" means unread.
The canaries "ZZCANARY App" and com.zzcanary.app must never reach a log, and
reach a file only as config.toml's private and quiet lists.
"""

from __future__ import annotations

import logging
import os
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    ForgetStintsOfApp,
    ForgetUnfinished,
    InteractionMode,
    Moment,
    MomentCandidate,
    StintForget,
)
from moyena.awareness.tracker import AppTracker
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.core.events import CharacterState
from moyena.dialogue.catalogue import Line
from moyena.dialogue.feedback import Outcome, QuietAppRequested, TransparencyRequested
from moyena.dialogue.feedback_store import FILENAME as FEEDBACK_FILENAME
from moyena.state.activity import ActivitySample, SystemEvent, SystemEventKind
from moyena.state.engagement import EngagementStats
from moyena.state.events import BehaviourDecided, OfferWithdrawn
from moyena.state.pacing import FILENAME as PACING_FILENAME
from moyena.state.pacing import Pacing, PacingStore
from moyena.state.policy import MOMENT_TOPIC
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui.diagnostics import ENGAGEMENT_ROWS
from moyena.ui.knows_words import COUNTS_STOPPED, MEMORY_OFF, MEMORY_OFF_COUNTS
from moyena.ui.tray import (
    AWARENESS_EXPLANATION,
    MODE_LABELS,
    PRIVATE_LIST_DAMAGED,
    PRIVATE_LIST_DAMAGED_STATUS,
    list_full_message,
    menu_text,
)
from tests.conftest import Recorder

CANARY_ID = "com.zzcanary.app"
CANARY_NAME = "ZZCANARY App"
OTHER_ID = "org.example.editor"


def identity(bundle_id: str = CANARY_ID, name: str = CANARY_NAME) -> AppIdentity:
    return AppIdentity.create(bundle_id, name, AppCategory.OTHER)


class FakeSensor:
    """Reports ``app``; raises if read while awareness is off (or if armed)."""

    def __init__(self) -> None:
        self.settings = AwarenessSettings()
        self.app: AppIdentity | None = identity()
        self.reads: list[ForegroundSource] = []
        self.armed = False  # raise on any read

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        if self.armed or not self.settings.enabled:
            raise AssertionError("the sensor was read while App Awareness was off")
        self.reads.append(source)
        app = self.app
        if app is not None and app.bundle_id.casefold() in {
            b.casefold() for b in self.settings.private_apps
        }:
            app = PRIVATE_APP
        return ForegroundObservation(at, app, source)


class FakeActivity:
    idle_available = True
    lock_available = True

    def __init__(self) -> None:
        self.idle = 0.0
        self.locked = False

    def sample(self) -> ActivitySample:
        return ActivitySample(time.monotonic(), self.idle, self.locked)


@pytest.fixture
def sensor() -> FakeSensor:
    return FakeSensor()


@pytest.fixture
def activity() -> FakeActivity:
    return FakeActivity()


@pytest.fixture
def make_app(
    tmp_path: Path, sensor: FakeSensor, activity: FakeActivity
) -> Iterator[type[MoyenaApp]]:
    apps: list[MoyenaApp] = []

    def build() -> MoyenaApp:
        a = MoyenaApp(
            create_qt_app([]),
            tmp_path / "config.toml",
            app_sensor=sensor,
            activity_source=activity,
        )
        a.confirm_awareness = lambda _text: True
        a.start()
        apps.append(a)
        return a

    yield build  # type: ignore[misc]
    for a in apps:
        a.lifecycle.stop()


@pytest.fixture
def app(make_app: type[MoyenaApp]) -> MoyenaApp:
    return make_app()  # type: ignore[call-arg]


def turn_on(app: MoyenaApp) -> None:
    assert not app.config.awareness.enabled
    app.toggle_awareness()
    assert app.config.awareness.enabled
    app.state.tick()


def front(app: MoyenaApp) -> AppIdentity | None:
    return app.state.memory.front_app(time.monotonic())


def knows_text(app: MoyenaApp) -> str:
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None
    panel.refresh()
    return panel.text()


def no_app_data(app: MoyenaApp) -> None:
    now = time.monotonic()
    act = app.state.tracker.activity(now)
    assert act.current is None and act.recent == ()
    assert app.state.memory.front_app(now) is None
    labels = " ".join(i.label for i in app.state.memory.snapshot(now).items)
    assert CANARY_NAME not in labels
    assert app.state.policy._front_app is None
    assert app.state.policy._moments == ()


# -- off by default, and off means unread ------------------------------------------


def test_awareness_starts_off_and_reads_nothing(app: MoyenaApp, sensor: FakeSensor) -> None:
    assert not app.config.awareness.enabled
    assert not app.state.awareness_active
    sensor.armed = True
    for _ in range(100):
        app._on_switched()
    for _ in range(5):
        app.state.tick()
    app._refresh_menu()
    assert CANARY_NAME not in knows_text(app)
    assert sensor.reads == []
    assert app.menu.awareness_status_action.text() == "App Awareness: off"
    assert not app.menu.awareness_action.isChecked()


@pytest.mark.parametrize(
    "body",
    [None, "[awareness\nenabled = true\n", '[awareness]\nenabled = "true"\n', "awareness = 1\n"],
)
def test_missing_corrupt_or_wrong_typed_config_starts_off(
    tmp_path: Path, sensor: FakeSensor, body: str | None
) -> None:
    path = tmp_path / "config.toml"
    if body is not None:
        path.write_text(body)
    sensor.armed = True
    a = MoyenaApp(create_qt_app([]), path, app_sensor=sensor)
    try:
        a.start()
        a.state.tick()
        a._on_switched()
        assert not a.state.awareness_active
    finally:
        a.lifecycle.stop()


def test_on_then_off_never_reads_again(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    assert sensor.reads
    app.toggle_awareness()
    sensor.armed = True
    for _ in range(100):
        app._on_switched()
    for _ in range(3):
        app.state.tick()
    app.state.poll_app()
    no_app_data(app)


def test_turning_on_needs_the_explanation_once(app: MoyenaApp, sensor: FakeSensor) -> None:
    shown: list[str] = []

    def decline(text: str) -> bool:
        shown.append(text)
        return False

    app.confirm_awareness = decline
    app.toggle_awareness()
    assert shown == [AWARENESS_EXPLANATION]
    assert not app.config.awareness.enabled and sensor.reads == []

    def accept(text: str) -> bool:
        shown.append(text)
        return True

    app.confirm_awareness = accept
    app.toggle_awareness()
    assert app.config.awareness.enabled and app.config.awareness_explained
    app.toggle_awareness()
    app.toggle_awareness()  # the second time: no explanation
    assert len(shown) == 2 and app.config.awareness.enabled
    assert cfg.load(app.config_path).awareness_explained


def test_the_explanation_says_what_is_and_is_not_read() -> None:
    text = AWARENESS_EXPLANATION
    for words in ("name and identifier", "switch", "keyboard or mouse", "this Mac"):
        assert words in text
    for never in ("window titles", "web addresses", "documents", "keystrokes", "clipboard"):
        assert never in text
    assert "cannot tell whether you are sharing" in text


# -- reading when it is on ----------------------------------------------------------------


def test_the_warm_up_read_happens_only_when_turned_on(app: MoyenaApp, sensor: FakeSensor) -> None:
    app.state.tick()
    assert sensor.reads == []
    app.toggle_awareness()
    assert sensor.reads == [ForegroundSource.POLL]  # at once, before any switch
    app.state.tick()
    assert front(app) == identity()


def test_switches_read_the_sensor_and_reach_the_tracker(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    sensor.reads.clear()
    sensor.app = identity(OTHER_ID, "Editor")
    app._on_switched()
    assert sensor.reads == [ForegroundSource.SWITCH]
    app.state.tick()
    found = front(app)
    assert found is not None and found.bundle_id == OTHER_ID
    assert app.state.tracker.activity(time.monotonic()).switches_last_5_min == 1


def test_polls_every_thirty_seconds_and_after_unlock_and_wake(
    app: MoyenaApp, sensor: FakeSensor, activity: FakeActivity, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn_on(app)
    sensor.reads.clear()
    app.state.tick()
    assert sensor.reads == []  # not yet 30 s
    app.state._next_poll = 0.0
    app.state.tick()
    assert sensor.reads == [ForegroundSource.POLL]
    activity.locked = True
    app.state._next_poll = 0.0
    app.state.tick()
    app._on_switched()
    assert sensor.reads == [ForegroundSource.POLL]  # never while locked
    activity.locked = False
    app.state.tick()
    assert sensor.reads == [ForegroundSource.POLL] * 2  # right after the unlock
    monkeypatch.setattr(
        app.state._sleep, "poll", lambda: SystemEvent(SystemEventKind.WOKE, time.monotonic(), 60.0)
    )
    app.state.tick()
    assert sensor.reads == [ForegroundSource.POLL] * 3


def test_paused_or_hidden_reads_nothing(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    app.lifecycle.set_paused(True)
    sensor.reads.clear()
    for _ in range(20):
        app._on_switched()
    app.state.tick()
    assert sensor.reads == [] and not app.state.awareness_active
    no_app_data(app)
    app.lifecycle.set_paused(False)
    assert sensor.reads == [ForegroundSource.POLL]


def test_pause_for_an_hour(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    app.pause_awareness()
    no_app_data(app)
    sensor.reads.clear()
    app._on_switched()
    app.state.tick()
    assert sensor.reads == []
    app._refresh_menu()
    assert app.menu.awareness_pause_action.text().startswith("Resume App Awareness (60 min")
    assert app.config.awareness.enabled  # the setting itself stays on
    app.toggle_awareness_pause()
    assert sensor.reads == [ForegroundSource.POLL]


# -- turning off and clearing ----------------------------------------------------------------


def test_disable_erases_app_data_at_once(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    sensor.app = identity(OTHER_ID, "Editor")
    app._on_switched()
    app.state.tick()
    assert front(app) is not None
    app.toggle_awareness()  # no event loop runs before the checks
    no_app_data(app)
    assert CANARY_NAME not in knows_text(app) and "Editor" not in knows_text(app)


def test_clear_erases_app_data_and_keeps_it_on(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    assert CANARY_NAME in knows_text(app)
    panel = app.knows_panel
    assert panel is not None
    panel.clear_button.click()
    no_app_data(app)
    assert CANARY_NAME not in panel.text()
    assert app.config.awareness.enabled


def test_turning_off_withdraws_a_bubble_that_may_name_an_app(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn_on(app)
    withdrawn = Recorder(app.bus, OfferWithdrawn)
    monkeypatch.setattr(app.state.policy, "forget_app_context", lambda now: [41])
    app.toggle_awareness()
    assert [e.request_id for e in withdrawn.events] == [41]  # type: ignore[attr-defined]


def _name_the_app_in_a_conversation(app: MoyenaApp, sensor: FakeSensor, named: bool = True) -> None:
    """Switch to the canary and click her: the conversation names it (by
    name unless ``named`` is False)."""
    chooser = app.speech.chooser
    plain = chooser.choose

    def naming(topic: Topic, leave_out: frozenset[str] = frozenset(), **kw: Any) -> Line:
        line = plain(topic, leave_out, **kw)
        for _ in range(100):  # a line that names the app, when one may
            if "app" in leave_out or "{app}" in line.text:
                break
            line = plain(topic, leave_out, **kw)
        return line

    chooser.choose = naming  # type: ignore[method-assign]
    sensor.app = identity(OTHER_ID, "Editor")
    turn_on(app)
    sensor.app = identity()
    app._on_switched()
    app.state.tick()
    app._on_click()
    assert app.model.state is CharacterState.CONVERSING
    assert (CANARY_NAME in app.speech.bubble.text) is named


@pytest.mark.parametrize("how", ["private", "off", "pause", "clear"])
def test_a_conversation_naming_the_app_goes_at_once(
    app: MoyenaApp, sensor: FakeSensor, how: str
) -> None:
    """Through the real wiring: making the app private, turning App Awareness
    off, pausing or clearing it takes down a bubble that names the app, with
    no event loop run in between."""
    _name_the_app_in_a_conversation(app, sensor)
    talk = app.speech.spoken
    assert talk is not None and talk.request_id is not None
    if how == "private":
        app._refresh_menu()
        app.menu.mark_private_action.trigger()
    elif how == "off":
        app.toggle_awareness()
    elif how == "pause":
        app.pause_awareness()
    else:
        app.clear_awareness()
    assert app.model.state is not CharacterState.CONVERSING
    assert app.speech.spoken is None
    context = app.state.policy.speech_context(talk.request_id)
    assert context is None or context.app is None
    assert app.speech.app_words(talk.request_id) == ""


def test_generic_names_take_down_a_bubble_showing_the_name(
    app: MoyenaApp, sensor: FakeSensor
) -> None:
    _name_the_app_in_a_conversation(app, sensor)
    talk = app.speech.spoken
    assert talk is not None and talk.request_id is not None
    app.menu.generic_names_action.trigger()
    assert app.config.awareness.generic_names
    assert app.model.state is not CharacterState.CONVERSING
    assert app.speech.spoken is None
    assert not app.state.policy.in_conversation(time.monotonic())
    # Turned off again, nothing on screen to take down; a new one may name it.
    app.menu.generic_names_action.trigger()
    assert not app.config.awareness.generic_names


def test_generic_names_turned_off_leave_the_bubble_alone(
    app: MoyenaApp, sensor: FakeSensor
) -> None:
    app.toggle_generic_names()
    _name_the_app_in_a_conversation(app, sensor, named=False)
    assert app.speech.app_words(app.speech.spoken.request_id) in app.speech.bubble.text  # type: ignore[union-attr]
    app.toggle_generic_names()
    assert app.model.state is CharacterState.CONVERSING and app.speech.spoken is not None


@pytest.mark.parametrize("how", ["private", "off", "pause", "clear"])
def test_an_open_panel_drops_the_name_at_once(app: MoyenaApp, sensor: FakeSensor, how: str) -> None:
    turn_on(app)
    assert CANARY_NAME in knows_text(app)
    panel = app.knows_panel
    assert panel is not None and panel.isVisible()
    if how == "private":
        app._refresh_menu()
        app.menu.mark_private_action.trigger()
    elif how == "off":
        app.toggle_awareness()
    elif how == "pause":
        app.pause_awareness()
    else:
        app.clear_awareness()
    assert CANARY_NAME not in panel.text()  # before the panel's own refresh


@pytest.mark.parametrize("how", ["private", "off", "pause", "clear"])
def test_the_menu_lets_go_of_the_app_at_once(app: MoyenaApp, how: str) -> None:
    turn_on(app)
    app._refresh_menu()
    assert app._menu_app is not None
    assert CANARY_NAME in app.menu.mark_private_action.text()
    if how == "private":
        app.menu.mark_private_action.trigger()
    elif how == "off":
        app.toggle_awareness()
    elif how == "pause":
        app.pause_awareness()
    else:
        app.clear_awareness()
    assert app._menu_app is None  # before the menu next opens
    for action in (app.menu.mark_private_action, app.menu.mark_quiet_action):
        assert CANARY_NAME not in action.text()
        assert not action.isEnabled()


def test_quit_stops_reading_and_forgets(app: MoyenaApp, sensor: FakeSensor) -> None:
    turn_on(app)
    app.lifecycle.stop()
    assert not sensor.settings.enabled
    no_app_data(app)


# -- Milestone 2: what the stint sink is handed and told ----------------------------------


class RecordingSink:
    """Every stint handed over and every scope to forget, in order."""

    def __init__(self) -> None:
        self.events: list[AppStint | StintForget] = []

    def record_stint(self, stint: AppStint) -> None:
        self.events.append(stint)

    def forget(self, scope: StintForget) -> None:
        self.events.append(scope)


def with_sink(app: MoyenaApp) -> RecordingSink:
    """Give the tracker a sink (the app passes none yet) and start reading:
    the editor is in front and its stint is in progress."""
    sink = RecordingSink()
    app.state.tracker = AppTracker(sink=sink)
    turn_on(app)
    time.sleep(0.01)  # a stint needs some length to count as one
    assert sink.events == []
    return sink


@pytest.mark.parametrize("how", ["quit", "hide", "pause"])
def test_quit_hide_and_pause_hand_the_stint_in_progress_to_the_sink(
    app: MoyenaApp, sensor: FakeSensor, how: str
) -> None:
    sensor.app = identity(OTHER_ID, "Editor")
    sink = with_sink(app)
    if how == "quit":
        app.lifecycle.stop()
    elif how == "hide":
        app.lifecycle.set_visible(False)
    else:
        app.lifecycle.set_paused(True)
    (stint,) = sink.events  # handed over, and nothing told to be forgotten
    assert isinstance(stint, AppStint) and stint.app.bundle_id == OTHER_ID
    no_app_data(app)  # in RAM everything still goes


@pytest.mark.parametrize("how", ["off", "pause_hour", "clear"])
def test_off_pause_for_an_hour_and_clear_tell_the_sink_to_forget_the_unfinished(
    app: MoyenaApp, sensor: FakeSensor, how: str
) -> None:
    sensor.app = identity(OTHER_ID, "Editor")
    sink = with_sink(app)
    if how == "off":
        app.toggle_awareness()
    elif how == "pause_hour":
        app.pause_awareness()
    else:
        app.clear_awareness()
    assert sink.events == [ForgetUnfinished()]  # the stint itself is dropped
    app.lifecycle.stop()
    assert sink.events == [ForgetUnfinished()]  # quit has nothing to hand over or forget


def test_marking_the_current_app_private_tells_the_sink_to_forget_it(
    app: MoyenaApp, sensor: FakeSensor
) -> None:
    sink = with_sink(app)
    app._refresh_menu()
    app.menu.mark_private_action.trigger()
    assert sink.events == [ForgetStintsOfApp(CANARY_ID)]
    app.lifecycle.stop()
    assert sink.events == [ForgetStintsOfApp(CANARY_ID)]  # its last stretch is never handed over


def test_quiet_time_survives_a_restart_at_the_users_own_length(
    tmp_path: Path, make_app: type[MoyenaApp]
) -> None:
    path = tmp_path / "config.toml"
    cfg.save(cfg.Config().with_companion(do_not_disturb_minutes=120), path)
    left = 7140.0
    PacingStore(path.with_name(PACING_FILENAME)).save(Pacing(quiet_until=time.time() + left))
    app = make_app()  # type: ignore[call-arg]
    policy = app.state.policy
    assert policy.config.do_not_disturb == 7200.0
    assert policy.do_not_disturb_left(time.monotonic()) > left - 60  # not the default hour


# -- private and quiet apps -----------------------------------------------------------------


def test_quiet_app_request_is_saved_at_once(app: MoyenaApp) -> None:
    turn_on(app)
    app.bus.publish(QuietAppRequested(app=identity()))
    assert app.config.awareness.quiet_apps == frozenset({CANARY_ID})
    assert cfg.load(app.config_path).awareness.quiet_apps == frozenset({CANARY_ID})
    assert app.state.policy._is_quiet_app(identity())
    app.bus.publish(QuietAppRequested(app=identity(CANARY_ID.upper(), "x")))
    assert app.config.awareness.quiet_apps == frozenset({CANARY_ID})  # no duplicate


def test_a_quiet_app_request_with_an_unstorable_id_is_not_saved(app: MoyenaApp) -> None:
    turn_on(app)
    app.bus.publish(QuietAppRequested(app=identity("bad id\n", "x")))
    app.bus.publish(QuietAppRequested(app=PRIVATE_APP))
    assert app.config.awareness.quiet_apps == frozenset()


def test_marking_the_current_app_private_hides_it_everywhere(
    app: MoyenaApp, sensor: FakeSensor
) -> None:
    turn_on(app)
    app._refresh_menu()
    assert app.menu.mark_private_action.text() == f"Make “{CANARY_NAME}” Private"
    app.menu.mark_private_action.trigger()
    assert app.config.awareness.private_apps == frozenset({CANARY_ID})
    assert cfg.load(app.config_path).awareness.private_apps == frozenset({CANARY_ID})
    app._on_switched()
    app.state.tick()
    assert front(app) is PRIVATE_APP
    text = knows_text(app)
    assert CANARY_NAME not in text and CANARY_ID not in text
    app._refresh_menu()
    assert CANARY_NAME not in app.menu.mark_private_action.text()
    assert not app.menu.mark_private_action.isEnabled()
    assert list(app.menu.private_app_actions) == [CANARY_ID]
    app.menu.private_app_actions[CANARY_ID].trigger()
    assert app.config.awareness.private_apps == frozenset()


def test_a_private_entry_with_surrounding_spaces_still_keeps_the_app_private(
    tmp_path: Path, make_app: type[MoyenaApp], sensor: FakeSensor
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        f'[awareness]\nenabled = true\nexplained = true\nprivate_apps = ["{CANARY_ID} "]\n'
    )
    app = make_app()  # type: ignore[call-arg]
    assert app.config.awareness.enabled
    app._on_switched()
    app.state.tick()
    assert front(app) is PRIVATE_APP
    app.toggle_generic_names()  # any save keeps the entry
    assert cfg.load(path).awareness.private_apps == frozenset({CANARY_ID})
    assert CANARY_NAME not in knows_text(app)


def test_a_damaged_private_list_keeps_awareness_off_until_fixed(
    tmp_path: Path, make_app: type[MoyenaApp], sensor: FakeSensor
) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[awareness]\nenabled = true\nprivate_apps = ["com.zz canary", 7]\n')
    app = make_app()  # type: ignore[call-arg]
    told: list[str] = []
    app.tell_user = told.append
    sensor.armed = True
    app._refresh_menu()
    assert app.menu.awareness_status_action.text() == PRIVATE_LIST_DAMAGED_STATUS
    app.menu.awareness_action.trigger()
    assert told == [PRIVATE_LIST_DAMAGED]
    assert not app.config.awareness.enabled and not app.state.awareness_active
    assert not app.menu.awareness_action.isChecked()
    app._on_switched()
    app.state.tick()
    assert sensor.reads == []
    app.toggle_generic_names()  # a save of another setting
    app._on_moved(app.overlay.pos())
    raw = tomllib.loads(path.read_text())["awareness"]
    assert raw["private_apps"] == ["com.zz canary", 7] and raw["enabled"] is False
    assert app.menu.awareness_status_action.text() == PRIVATE_LIST_DAMAGED_STATUS


def test_a_full_private_list_refuses_the_new_app_and_says_so(
    tmp_path: Path, make_app: type[MoyenaApp], sensor: FakeSensor
) -> None:
    full = [f"org.example.app{i}" for i in range(cfg.MAX_LISTED_APPS)]
    path = tmp_path / "config.toml"
    cfg.save(cfg.Config(awareness_explained=True).with_awareness(private_apps=full), path)
    app = make_app()  # type: ignore[call-arg]
    told: list[str] = []
    app.tell_user = told.append
    turn_on(app)
    app._refresh_menu()
    app.menu.mark_private_action.trigger()
    assert told == [list_full_message("private", cfg.MAX_LISTED_APPS)]
    assert app.config.awareness.private_apps == frozenset(full)
    assert cfg.load(path).awareness.private_apps == frozenset(full)
    app.bus.publish(QuietAppRequested(app=identity()))  # the quiet list is not full
    assert app.config.awareness.quiet_apps == frozenset({CANARY_ID})


def test_mark_quiet_and_remove(app: MoyenaApp) -> None:
    turn_on(app)
    app._refresh_menu()
    app.menu.mark_quiet_action.trigger()
    assert app.config.awareness.quiet_apps == frozenset({CANARY_ID})
    app._refresh_menu()
    assert not app.menu.mark_quiet_action.isEnabled()
    app.menu.quiet_app_actions[CANARY_ID].trigger()
    assert app.config.awareness.quiet_apps == frozenset()


def test_menu_escapes_app_names(app: MoyenaApp, sensor: FakeSensor) -> None:
    sensor.app = identity(OTHER_ID, "Q&A Tool")
    turn_on(app)
    app._refresh_menu()
    assert app.menu.mark_private_action.text() == "Make “Q&&A Tool” Private"
    assert app.menu.mark_quiet_action.text() == "Keep Quiet in “Q&&A Tool”"
    assert menu_text("&Quit") == "&&Quit"
    assert menu_text("tab\there\nline") == "tab here line"
    assert len(menu_text("x" * 500)) == 40


def test_menu_items(app: MoyenaApp) -> None:
    assert [a.text() for a in app.menu.mode_actions.values()] == list(MODE_LABELS.values())
    assert "at most 4 an hour, 10 min apart" in MODE_LABELS[InteractionMode.BALANCED]
    assert app.menu.mode_actions[InteractionMode.BALANCED].isChecked()
    app.menu.mode_actions[InteractionMode.QUIET].trigger()
    assert app.state.policy.mode is InteractionMode.QUIET
    assert cfg.load(app.config_path).awareness.mode is InteractionMode.QUIET
    app.menu.generic_names_action.trigger()
    assert app.state.policy.generic_names
    assert app.menu.check_in_actions["off"].text() == "Off (also no app moments)"
    assert not app.menu.mark_private_action.isEnabled()  # awareness off: no current app


# -- the panel ---------------------------------------------------------------------------------


def test_the_panel_is_plain_text_in_three_sections_and_marks_how_it_knows(
    app: MoyenaApp, sensor: FakeSensor
) -> None:
    sensor.app = identity(OTHER_ID, "<b>Bold</b> &amp;")
    turn_on(app)
    text = knows_text(app)
    panel = app.knows_panel
    assert panel is not None
    for title in ("Right now", "Today", "I remember"):
        assert title in text
    # Markup characters are stripped from names, and what is left is shown
    # as plain text: "&amp;" stays literally "&amp;".
    assert "bBold/b &amp; is in front, for under a minute. (seen)" in panel.now_section.text()
    sections = (panel.now_section, panel.today_section, panel.memory_section)
    labels = [label for section in sections for label in section.labels()]
    for label in (*labels, panel.counts_label, panel.status, panel.footnote):
        assert label.textFormat() is Qt.TextFormat.PlainText
    assert panel.refreshing
    panel.close()
    assert not panel.refreshing
    assert "Bold" not in panel.text()  # nothing kept in a closed panel


def test_transparency_request_opens_the_panel(app: MoyenaApp) -> None:
    app.bus.publish(TransparencyRequested())
    assert app.knows_panel is not None and app.knows_panel.isVisible()


def test_reply_counts_in_the_panel_and_deleting_them(app: MoyenaApp) -> None:
    assert MEMORY_OFF in knows_text(app)
    app.menu.feedback_store_action.trigger()
    assert app.feedback_store.enabled
    app.feedback_store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    path = app.config_path.with_name(FEEDBACK_FILENAME)
    assert path.exists()
    text = knows_text(app)
    assert "Your reply counts so far: 1 accepted." in text
    assert "A pause after a long stretch: accepted 1" in text  # the tooltip, by kind
    assert MEMORY_OFF_COUNTS in text and MEMORY_OFF not in text  # not everything is forgotten
    panel = app.knows_panel
    assert panel is not None and not panel.delete_button.isHidden()
    panel.delete_button.click()
    assert not path.exists() and "deleted" in panel.status.text()


def test_turning_counting_off_says_the_saved_counts_stay_until_deleted(app: MoyenaApp) -> None:
    app.toggle_feedback_store()
    app.feedback_store.record_outcome(Topic.MOMENT_PAUSE, Outcome.DECLINED)
    path = app.config_path.with_name(FEEDBACK_FILENAME)
    app.toggle_feedback_store()  # off: nothing more is added, the file stays
    assert path.exists()
    text = knows_text(app)
    assert COUNTS_STOPPED in text and MEMORY_OFF not in text
    panel = app.knows_panel
    assert panel is not None and panel.delete_button.isEnabled()
    panel.delete_button.click()
    assert not path.exists() and "deleted" in panel.status.text()
    assert MEMORY_OFF in panel.text() and panel.delete_button.isHidden()


def test_a_failed_delete_shows_an_error(app: MoyenaApp, monkeypatch: pytest.MonkeyPatch) -> None:
    app.toggle_feedback_store()
    app.feedback_store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    monkeypatch.setattr(app.feedback_store, "clear", lambda: None)  # the file stays
    knows_text(app)
    panel = app.knows_panel
    assert panel is not None
    panel.delete_button.click()
    assert panel.status.text().startswith("Could not delete")


# -- break reminders ----------------------------------------------------------------------------


def test_turning_break_reminders_off_takes_down_the_open_offer(tmp_path: Path) -> None:
    app = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    try:
        offer_then_reminders_off(app)
    finally:
        app.lifecycle.stop()


def offer_then_reminders_off(app: MoyenaApp) -> None:
    policy = app.state.policy
    now = time.monotonic()
    req = policy.interactions.issue(
        InteractionKind.SUGGEST_BREAK, "test", ("session", now), now, 600.0
    )
    app.bus.publish(
        BehaviourDecided(
            BehaviourDecision(
                DecisionKind.SUGGEST_BREAK, "test", now, request_id=req.id, attempt=req.attempts
            )
        )
    )
    assert app.model.state is CharacterState.SUGGESTING_BREAK
    app.toggle_break_reminder()
    assert app.model.state is not CharacterState.SUGGESTING_BREAK
    shown = policy.interactions.get(req.id)
    assert shown is not None and shown.status is InteractionOutcome.CANCELLED
    assert "dismissed" not in policy.cooldowns(time.monotonic())


# -- logs and files -------------------------------------------------------------------------------


def test_the_switch_timing_log_has_numbers_only(
    app: MoyenaApp, sensor: FakeSensor, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    app._log_switch_timing()
    assert "App switch reads" not in caplog.text  # nothing to report yet
    app._on_switched()  # off: not read, not timed
    turn_on(app)
    for _ in range(5):
        app._on_switched()
    app.lifecycle.stop()
    lines = [r.getMessage() for r in caplog.records if "App switch reads" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].startswith("App switch reads: 5, first ")
    for part in ("median", "max", "ms", "whole handler with arrival jump"):
        assert part in lines[0]
    held = [r.getMessage() for r in caplog.records if "Held back: " in r.getMessage()]
    assert len(held) <= 1  # at most once, at quit
    assert CANARY_ID not in caplog.text and CANARY_NAME not in caplog.text


def engagement_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "Engagement: " in r.getMessage()]


def test_the_engagement_log_appears_once_at_quit_and_only_when_something_was_counted(
    app: MoyenaApp, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    stats = EngagementStats()  # counters only this test reports to, in the policy's place
    app.state.policy.engagement = stats
    app._log_switch_timing()
    assert engagement_lines(caplog) == []  # nothing was counted: nothing to say
    stats.opportunity(Moment.CURIOSITY.value, 1.0, 1.0)
    stats.opportunity(Moment.CURIOSITY.value, 2.0, 2.0)
    stats.started(Topic.COMPANION_CHAT.value, 100.0)
    stats.started(Topic.CURIOSITY_APP.value, 520.0)
    stats.missed(Moment.CURIOSITY.value, "episode over after 300 s")
    stats.held("context: min gap, 12 s left")
    assert stats.log_line() == (
        "Engagement: opportunities 2 (companion 2). "
        "Started 2 (companion 2). "
        "Missed 1 (episode over after N s 1). "
        "Held back: context: min gap, N s left 1. "
        "Gaps between her conversations: 1, min 7.0 min, median 7.0 min, max 7.0 min"
    )
    assert engagement_lines(caplog) == []  # not while running
    app.lifecycle.stop()
    app.lifecycle.stop()
    lines = engagement_lines(caplog)
    assert len(lines) == 1
    assert lines[0].startswith("Engagement: opportunities 2 (companion 2). Started 2 (")
    for record in caplog.records:
        assert "Ticks with App Awareness on" not in record.getMessage()  # folded into the line
        assert record.getMessage().count("Held back: ") <= 1


def test_the_engagement_counters_never_hold_an_app_or_words(
    app: MoyenaApp,
    sensor: FakeSensor,
    activity: FakeActivity,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session with the canary app in front and every moment on offer for
    it, the counters fed the way the policy feeds them: the policy's own
    reason texts, the moments, and an episode that names the app. The panel,
    the summary, the log line and the counters themselves hold kinds and
    numbers only."""
    caplog.set_level(logging.DEBUG)
    turn_on(app)
    stats = app.state.engagement
    assert stats is app.state.policy.engagement
    spoken = "ZZCANARY line or reply text"
    at_breakpoint = False

    def on_offer(now: float) -> list[MomentCandidate]:
        return [
            MomentCandidate(m, now, 1.0, app=identity(), minutes=12.0, at_breakpoint=at_breakpoint)
            for m in MOMENT_TOPIC
        ]

    monkeypatch.setattr(app.state.memory, "moments", on_offer)
    for n in range(6):
        at_breakpoint = n >= 2  # held for the break point first, then by the mode's limits
        activity.locked = n >= 4  # then with the screen locked
        app._on_switched()
        app.state.tick()
        now = time.monotonic()
        if not activity.locked:
            assert front(app) == identity()  # the canary is what she sees in front
        out = app.state.last
        assert out is not None
        for reason in out.decision.suppressed:
            stats.held(reason)
            stats.missed(Moment.CURIOSITY.value, reason)
        for moment in on_offer(now):
            stats.opportunity(moment.moment.value, moment.episode, now)
        stats.opportunity(Moment.CURIOSITY.value, (identity(), spoken, n), now)
        stats.opportunity(Moment.CURIOSITY.value, [CANARY_ID, CANARY_NAME, spoken, n], now)
        stats.started(Topic.CURIOSITY_APP.value, now)
    summary = stats.summary()
    assert summary.detected >= 12 + len(MOMENT_TOPIC)
    assert summary.initiated >= 6 and summary.gaps >= 5
    assert summary.suppressed >= 1 and summary.held  # the policy's own reason texts
    app.show_diagnostics()
    panel = app.diagnostics
    assert panel is not None
    panel.tabs.setCurrentWidget(panel.pages["Engagement"])
    panel.refresh()
    rows = [panel.labels[key].text() for key, _title in ENGAGEMENT_ROWS]
    assert "curiosity_app" in rows[1] and "n/a" not in rows
    line = stats.log_line()
    assert line is not None
    texts = [*rows, line, repr(summary), repr(stats), repr(vars(stats))]
    texts += [label.text() for label in panel.labels.values()]
    app.lifecycle.stop()
    assert len(engagement_lines(caplog)) == 1
    texts.append(caplog.text)
    for text in texts:
        for canary in (CANARY_ID, CANARY_NAME, spoken, "ZZCANARY"):
            assert canary.casefold() not in text.casefold()


def test_a_session_leaves_the_canary_only_in_the_config_lists(
    tmp_path: Path, sensor: FakeSensor, activity: FakeActivity, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    home = tmp_path / "home"
    home.mkdir()
    a = MoyenaApp(
        create_qt_app([]), home / "config.toml", app_sensor=sensor, activity_source=activity
    )
    a.confirm_awareness = lambda _t: True
    a.start()
    a.toggle_awareness()
    a.toggle_feedback_store()
    for _ in range(3):
        a._on_switched()
        a.state.tick()
    a.bus.publish(QuietAppRequested(app=identity()))
    a._refresh_menu()
    a.menu.mark_private_action.trigger()
    a.show_knows_panel()
    a.state.tick()
    a.lifecycle.stop()
    assert CANARY_ID.casefold() not in caplog.text.casefold()
    assert CANARY_NAME.casefold() not in caplog.text.casefold()
    names = sorted(p.name for p in home.rglob("*") if p.is_file())
    assert all(not n.endswith((".corrupt", ".tmp")) for n in names)
    for path in home.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes().decode("utf-8", "replace")
        assert CANARY_NAME not in data
        found = [ln for ln in data.splitlines() if CANARY_ID in ln]
        if path.name == "config.toml":
            assert found == [f'private_apps = ["{CANARY_ID}"]', f'quiet_apps = ["{CANARY_ID}"]']
        else:
            assert found == []
