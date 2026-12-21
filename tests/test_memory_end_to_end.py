"""Milestone 2 end to end: persistent memory through the running app.

Everything here is the real thing: ``MoyenaApp`` builds the real
``MemoryService`` through its default factory, the memory thread writes a real
SQLite file under ``tmp_path``, and the test looks at that file with a
read-only connection of its own. Only what the app takes from outside is
replaced: the front-app sensor, the activity source and the clock.

The clock is scripted. ``time.time`` and ``time.monotonic`` are the test's
for the length of a test, also where a default argument holds one of them
(the behaviour controller's clock, the service's wall clock, the sleep
detector), and the time zone is fixed five hours behind UTC. The memory
thread keeps the real monotonic clock for its own deadlines, so nothing here
waits on scripted time.

Apps are synthetic (``com.example.…``). The canary ``com.example.zzcanary``
is the app that gets marked private or deleted; it must never reach a log.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import logging
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtWidgets import QApplication

from moyena import config as cfg
from moyena.app import MoyenaApp, create_qt_app
from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    Moment,
)
from moyena.awareness.webapps import (
    browser_name,
    canonical_bundle_id,
    covered_by_private,
    is_web_app,
)
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.dialogue.feedback import Outcome, Reply
from moyena.dialogue.feedback_store import FILENAME as FEEDBACK_FILENAME
from moyena.dialogue.feedback_store import FeedbackStore
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    AppUsageQuery,
    Category,
    CountsQuery,
    DaySummaryQuery,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    MemoryQuery,
    MemoryState,
    PreferenceKey,
    PreferencesQuery,
    QueryResult,
    RecallQuery,
    RecentAnswersQuery,
    TablePageQuery,
)
from moyena.memory.retrieval import (
    Evidence,
    FactKind,
    MemoryContext,
    Purpose,
    RetrievalQuery,
    StructuredRetriever,
    render_lines,
)
from moyena.memory.vocab import storable_topic
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySample, SleepDetector
from moyena.state.events import BehaviourDecided
from moyena.state.policy import WEIGHT_STEP, PolicyConfig
from moyena.state.schema import COMPANION_TOPICS, Topic
from moyena.ui.knows_panel import DELETED as REPLY_COUNTS_DELETED
from moyena.ui.knows_panel import (
    RECALL_FAILED,
    RECALL_NONE,
    RECALL_NOTE,
    RECALL_TITLE,
    KnowsPanel,
)
from moyena.ui.memory_consent import DECLINED, ConsentResult
from moyena.ui.memory_window import DELETED, DELETING
from moyena.ui.speech import SpeechController
from moyena.ui.state_controller import StateController
from tests.memory_rig import TABLES, count, everything, profile_bytes, rows

OFFSET = -300  # minutes ahead of UTC with TZ=EST5
NOON = 1_797_440_400  # 2026-12-16 12:00 local
DAY = "2026-12-16"
NEXT_DAY = "2026-12-17"
HOUR_S = 3600
DAY_S = 86400
WAIT_S = 20.0

EDITOR = "com.example.editor"
MAIL = "com.example.mail"
CANARY = "com.example.zzcanary"
CANARY_NAME = "ZZCanary Notes"
BROWSER = "com.apple.Safari"


def identity(
    bundle_id: str, name: str = "", category: AppCategory = AppCategory.OTHER
) -> AppIdentity:
    return AppIdentity.create(bundle_id, name or bundle_id.rsplit(".", 1)[-1].title(), category)


class ScriptedClock:
    """The wall clock and the monotonic clock, moved by hand. A sleep moves
    the wall clock alone, as macOS does."""

    def __init__(self, wall: float = NOON, monotonic: float = 5000.0) -> None:
        self.wall = float(wall)
        self.mono = float(monotonic)
        self.slept = 0.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def inclusive(self) -> float:
        return self.mono + self.slept

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds

    def sleep(self, seconds: float) -> None:
        self.wall += seconds
        self.slept += seconds

    def day(self) -> str:
        return memory_day(round(self.wall), OFFSET)


class Sensor:
    """What is in front as macOS has it (``app``), reported by the rules of
    the real sensor: a private app without its identity, a private browser
    covering its web apps, and a web app as its browser, never by its name."""

    def __init__(self) -> None:
        self.settings = AwarenessSettings()
        self.app: AppIdentity | None = identity(EDITOR, "Editor", AppCategory.CODE)
        self.reads = 0

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        if not self.settings.enabled:
            raise AssertionError("the sensor was read while App Awareness was off")
        self.reads += 1
        app = self.app
        if app is not None and covered_by_private(app.bundle_id, self.settings.private_apps):
            app = PRIVATE_APP
        elif app is not None and is_web_app(app.bundle_id):
            parent = canonical_bundle_id(app.bundle_id)
            app = AppIdentity.create(parent, browser_name(parent), AppCategory.BROWSER)
        return ForegroundObservation(at, app, source)


class Activity:
    """The idle time and the lock as the script sets them, on the scripted clock."""

    idle_available = True
    lock_available = True

    def __init__(self, clock: ScriptedClock) -> None:
        self._clock = clock
        self.idle = 0.0
        self.locked = False

    def sample(self) -> ActivitySample:
        return ActivitySample(self._clock.mono, self.idle, self.locked)


def _defaults(cls: type) -> dict[str, object]:
    """The keyword defaults of a class's constructor."""
    found: dict[str, object] | None = cls.__init__.__kwdefaults__  # type: ignore[misc]
    assert found is not None
    return found


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[ScriptedClock]:
    from moyena.memory.service import MemoryService  # noqa: PLC0415

    scripted = ScriptedClock()
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "EST5"
    time.tzset()
    monkeypatch.setattr(time, "time", scripted.time)
    monkeypatch.setattr(time, "monotonic", scripted.monotonic)
    # Where a default argument was bound to the real clock at import.
    for clocked in (StateController, CharacterModel, StateReactions, SpeechController):
        monkeypatch.setitem(_defaults(clocked), "clock", scripted.monotonic)
    monkeypatch.setitem(_defaults(MemoryService), "wall", scripted.time)
    sleep = _defaults(SleepDetector)
    monkeypatch.setitem(sleep, "monotonic", scripted.monotonic)
    monkeypatch.setitem(sleep, "inclusive", scripted.inclusive)
    try:
        yield scripted
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()


@pytest.fixture
def sensor() -> Sensor:
    return Sensor()


# -- 11. Log privacy, across every test in this file -------------------------------------

# No app (identifier or name) in any log record of any logger.
APP_WORDS = ("com.example", "zzcanary", "zzsite", "com.apple.safari", "webapp", "safari")
# No stored value either: the answers a bubble offers and what a preference
# is stated about. Identifiers of more than one word only, since a plain
# English word ("never", "less") proves nothing when it turns up in a sentence.
VALUE_WORDS = tuple(
    sorted(
        {reply.value for reply in Reply if "_" in reply.value}
        | {storable_topic(topic) for topic in Topic if "_" in storable_topic(topic)}
        | {"frequency"}
    )
)
# Nothing of where memory lives.
PATH_WORDS = ("memory.sqlite3", "forget.pending", "/memory/", "export.json", "second.json")


class EveryRecord(logging.Handler):
    """Keeps the text of every log record: the message as formatted, its
    arguments and whatever an exception adds."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.texts: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            said = record.getMessage()
        except Exception:
            said = str(record.msg)
        more = (
            "" if record.exc_info is None else logging.Formatter().formatException(record.exc_info)
        )
        text = " ".join((said, repr(record.args), str(record.exc_text or ""), more))
        self.texts.append((record.name, text))


def unwanted_in(logger: str, text: str, folder: Path) -> list[str]:
    """Which of the words that must never be logged ``text`` holds."""
    low = text.lower()
    found = [word for word in APP_WORDS + PATH_WORDS if word in low]
    if str(folder).lower() in low and "memory" in low.split(str(folder).lower(), 1)[1][:40]:
        found.append("<the memory folder>")
    if logger.startswith("moyena.memory") or "memory" in low or "recall" in low:
        found += [word for word in VALUE_WORDS if word in low]
    return found


@pytest.fixture(autouse=True)
def every_log_record(tmp_path: Path) -> Iterator[EveryRecord]:
    """Every test in this file runs under it: whatever the app and memory
    logged, at any level and from setup to the last quit, names no app,
    holds no stored value and gives no path inside the memory folder."""
    handler = EveryRecord()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
    for logger, text in handler.texts:
        assert unwanted_in(logger, text, tmp_path) == [], (logger, text)


class Desk:
    """One profile folder and the apps launched on it, one after another."""

    def __init__(self, folder: Path, clock: ScriptedClock, sensor: Sensor) -> None:
        self.folder = folder
        self.clock = clock
        self.sensor = sensor
        self.activity = Activity(clock)
        self.apps: list[MoyenaApp] = []
        self.policy_config: PolicyConfig | None = None
        self.decided: list[Topic | None] = []

    @property
    def config_path(self) -> Path:
        return self.folder / "config.toml"

    @property
    def memory_dir(self) -> Path:
        return cfg.memory_dir(self.config_path)

    @property
    def file(self) -> Path:
        return self.memory_dir / "memory.sqlite3"

    def she_speaks_soon(self) -> None:
        """Before the first launch: a check-in after five minutes of use
        (the shortest the settings allow), with nothing held at the start."""
        defaults = cfg.Config()
        companion = replace(defaults.companion, check_in_minutes=5)
        cfg.save(replace(defaults, companion=companion), self.config_path)
        self.policy_config = PolicyConfig(startup_hold=False)

    def launch(self) -> MoyenaApp:
        app = MoyenaApp(
            create_qt_app([]),
            self.config_path,
            app_sensor=self.sensor,
            activity_source=self.activity,
            policy_config=self.policy_config,
        )
        app.confirm_awareness = lambda _text: True
        app.tell_memory = lambda _text: None
        app.confirm_memory_step = lambda _text: True
        self.decided = []
        app.bus.subscribe(BehaviourDecided, lambda e: self.decided.append(e.decision.topic))
        app.start()
        app.state._timer.stop()  # the script ticks; no tick of Qt's comes in between
        self.apps.append(app)
        return app

    def quit(self, app: MoyenaApp) -> None:
        app.lifecycle.stop()
        QApplication.processEvents()

    # -- time ------------------------------------------------------------------

    def use(self, app: MoyenaApp, seconds: int, *, idle: float = 0.0, locked: bool = False) -> None:
        """``seconds`` one-second ticks with this idle time and lock."""
        self.activity.locked = locked
        for _ in range(seconds):
            self.clock.advance(1.0)
            self.activity.idle = idle
            self._tick(app)

    def away(self, app: MoyenaApp, seconds: int) -> None:
        """No input for ``seconds``: the idle time grows by one each tick."""
        self.activity.locked = False
        for n in range(1, seconds + 1):
            self.clock.advance(1.0)
            self.activity.idle = float(n)
            self._tick(app)
        self.activity.idle = 0.0

    @staticmethod
    def _tick(app: MoyenaApp) -> None:
        """What a second of the running app does: the controller's tick, and
        the character's own deadlines, which a Qt timer would have applied."""
        app.state.tick()
        app.overlay.sync()

    def switch(self, app: MoyenaApp, to: AppIdentity | None) -> None:
        """Another app comes to the front; the switch watcher says so."""
        self.sensor.app = to
        if app.state.awareness_active:
            app.state.on_app_switched()

    # -- memory ----------------------------------------------------------------

    def settle(self, app: MoyenaApp) -> None:
        """Until the memory thread has nothing left to do and everything it
        posted has run on this thread."""
        deadline = time.perf_counter() + WAIT_S
        quiet = 0
        while quiet < 3:
            QApplication.processEvents()
            poster = app._memory_poster
            waiting = poster is not None and poster.waiting > 0
            service = app.memory_service
            busy = False
            if service is not None:
                for writer in (service._writer, service._previous):  # type: ignore[attr-defined]
                    busy = busy or (writer is not None and writer.is_alive() and not _rests(writer))
            quiet = 0 if (waiting or busy) else quiet + 1
            if time.perf_counter() > deadline:
                raise AssertionError("memory did not settle")
            time.sleep(0.002)

    def flush(self, app: MoyenaApp) -> None:
        sitting = app._sitting_recorder
        if sitting is not None:
            sitting.flush()
        app.memory.flush()
        self.settle(app)

    def turn_on(
        self,
        app: MoyenaApp,
        *,
        answers: bool = True,
        activity: bool = True,
        apps: bool = False,
        import_counts: bool = False,
    ) -> None:
        """The menu's Memory switch, answered with "Turn memory on"."""
        app.ask_memory_consent = lambda: ConsentResult(
            accepted=True,
            answers=answers,
            activity=activity,
            apps=apps,
            import_counts=import_counts,
        )
        switch = app.menu.memory_action
        assert switch is not None
        switch.trigger()
        self.settle(app)
        assert app.memory.state is MemoryState.ON

    def ask(self, app: MoyenaApp, query: MemoryQuery) -> QueryResult:
        got: list[QueryResult] = []
        app.memory.query(query, got.append, deadline_s=5.0)
        deadline = time.perf_counter() + WAIT_S
        while not got:
            QApplication.processEvents()
            if time.perf_counter() > deadline:
                raise AssertionError("memory did not answer")
            time.sleep(0.002)
        return got[0]

    def forget(self, app: MoyenaApp, scope: object) -> bool:
        done: list[bool] = []
        app.memory.forget(scope, done.append)  # type: ignore[arg-type]
        deadline = time.perf_counter() + WAIT_S
        while not done:
            QApplication.processEvents()
            if time.perf_counter() > deadline:
                raise AssertionError("the forget was never answered")
            time.sleep(0.002)
        self.settle(app)
        return done[0]


def _rests(writer: object) -> bool:
    lanes = writer.lanes  # type: ignore[attr-defined]
    return bool(writer.idle and not lanes.has_control() and not writer._jobs)  # type: ignore[attr-defined]


@pytest.fixture
def desk(tmp_path: Path, clock: ScriptedClock, sensor: Sensor) -> Iterator[Desk]:
    made = Desk(tmp_path, clock, sensor)
    yield made
    for app in made.apps:
        app.lifecycle.stop()
    QApplication.processEvents()


def test_the_log_watch_has_something_to_read_and_would_see_what_it_looks_for(
    desk: Desk, every_log_record: EveryRecord
) -> None:
    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    desk.switch(app, CANARY_APP)
    desk.use(app, 70)
    app._add_listed_app("private", CANARY)
    desk.settle(app)
    desk.forget(app, ForgetDay(DAY))
    desk.quit(app)
    by_logger = {name for name, _ in every_log_record.texts}
    said = " ".join(text for _, text in every_log_record.texts)
    assert "moyena.app" in by_logger and any(n.startswith("moyena.memory") for n in by_logger)
    assert "Memory turned on" in said and "forgot (day)" in said and "flushed" in said
    assert len(every_log_record.texts) >= 10

    folder = desk.folder
    assert unwanted_in("moyena.app", f"front app {CANARY}", folder) == ["com.example", "zzcanary"]
    assert unwanted_in("moyena.app", "Front app: ZZCanary Notes", folder) == ["zzcanary"]
    assert unwanted_in("moyena.memory.writer", "wrote reply tell_joke", folder) == ["tell_joke"]
    assert unwanted_in("moyena.app", "Memory: frequency set", folder) == ["frequency"]
    assert unwanted_in("moyena.app", f"opened {desk.file}", folder) == [
        "memory.sqlite3",
        "/memory/",
        "<the memory folder>",
    ]
    assert unwanted_in("moyena.app", f"could not make {desk.memory_dir}", folder) == [
        "<the memory folder>"
    ]
    assert unwanted_in("moyena.memory.writer", "memory: forgot (private), 3 rows", folder) == []


def memory_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if "memory" in t.name.lower()]


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class Watching:
    """The policy's feedback sink, with a note of every bubble that ended
    without an answer. Everything is passed on to the real sink."""

    def __init__(self, sink: object) -> None:
        self._sink = sink
        self.unanswered: list[tuple[Topic, str]] = []

    def record(self, feedback: object) -> None:
        self._sink.record(feedback)  # type: ignore[attr-defined]

    def record_outcome(self, topic: Topic, outcome: object) -> None:
        self.unanswered.append((topic, outcome.value))  # type: ignore[attr-defined]
        self._sink.record_outcome(topic, outcome)  # type: ignore[attr-defined]


def watch_unanswered(app: MoyenaApp) -> Watching:
    policy = app.state.policy
    watching = Watching(policy.feedback_sink)
    policy.feedback_sink = watching
    return watching


def until_she_speaks(desk: Desk, app: MoyenaApp, limit: int = 7200) -> Topic:
    """Tick until a bubble of her own with answers is showing; its topic."""
    for _ in range(limit):
        spoken = app.speech.spoken
        if spoken is not None and spoken.replies and spoken.request_id is not None:
            assert spoken.topic is not None
            return spoken.topic
        desk.use(app, 1)
    raise AssertionError("she never said anything of her own")


def until_quiet(desk: Desk, app: MoyenaApp, limit: int = 900) -> None:
    """Tick until no bubble is showing."""
    for _ in range(limit):
        if app.speech.spoken is None:
            return
        desk.use(app, 1)
    raise AssertionError("the bubble never went away")


# -- 1. Off by default ---------------------------------------------------------------

_OFF_SCRIPT = """
import json, sys, threading
from pathlib import Path
from moyena.app import MoyenaApp, create_qt_app

folder = Path(sys.argv[1])
seen = set()

def look():
    seen.update(name for name in ("sqlite3", "_sqlite3") if name in sys.modules)
    seen.update(t.name for t in threading.enumerate() if "memory" in t.name.lower())

app = MoyenaApp(create_qt_app([]), folder / "config.toml")
look()
app.start()
for _ in range(5):
    app.state.tick()
    look()
app._on_click()
look()
app.lifecycle.stop()
look()
print("RESULT " + json.dumps({
    "seen": sorted(seen),
    "state": app.memory.state.value,
    "files": sorted(p.name for p in folder.rglob("*")),
}))
"""


def test_off_by_default_a_launch_and_a_quit_leave_nothing_of_memory(tmp_path: Path) -> None:
    """The shipped default, in a process of its own: no memory folder, no
    thread called moyena-memory at any point, and ``sqlite3`` never imported,
    also not by the quit."""
    done = subprocess.run(
        [sys.executable, "-c", _OFF_SCRIPT, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line.removeprefix("RESULT "))
    assert out["seen"] == []
    assert out["state"] == "off"
    assert "memory" not in out["files"]
    assert not any("sqlite" in name or "forget" in name for name in out["files"])


# -- 2. Consent ----------------------------------------------------------------------


def test_agreeing_in_the_menu_makes_the_file_and_turns_memory_on(desk: Desk) -> None:
    app = desk.launch()
    assert app.memory.state is MemoryState.OFF
    assert not desk.memory_dir.exists() and memory_threads() == []

    desk.turn_on(app)

    assert app.memory.state is MemoryState.ON
    assert desk.file.is_file()
    assert mode_of(desk.file) == 0o600
    assert mode_of(desk.memory_dir) == 0o700
    assert memory_threads() == ["moyena-memory"]
    assert rows(desk.file, "SELECT value FROM meta WHERE key = 'consent_version'") == [("1",)]
    switch = app.menu.memory_action
    assert switch is not None and switch.isChecked()
    assert app.config.memory.enabled
    # Only what was agreed to is there: the two notes of turning it on.
    assert count(desk.file, "sitting") == count(desk.file, "app") == 0


def test_declining_in_the_menu_makes_nothing(desk: Desk) -> None:
    app = desk.launch()
    app.ask_memory_consent = lambda: DECLINED
    switch = app.menu.memory_action
    assert switch is not None
    switch.trigger()
    QApplication.processEvents()
    assert app.memory.state is MemoryState.OFF
    assert app.memory_service is None
    assert not desk.memory_dir.exists()
    assert memory_threads() == []
    assert not app.config.memory.enabled and not switch.isChecked()
    desk.use(app, 5)
    desk.quit(app)
    assert not desk.memory_dir.exists()
    assert not any("sqlite" in p.name or "forget" in p.name for p in desk.folder.rglob("*"))


# -- 3. Preferences and answers (2B.2), and what a new launch starts with (A2, 2C) -----


def start_a_conversation(app: MoyenaApp) -> None:
    """A click on her: the one conversation opens, with its answers."""
    app._on_click()
    spoken = app.speech.spoken
    assert spoken is not None and spoken.replies


def test_what_was_stated_and_answered_is_on_disk_and_an_unanswered_bubble_is_not(
    desk: Desk,
) -> None:
    desk.she_speaks_soon()
    app = desk.launch()
    desk.turn_on(app)
    seen = watch_unanswered(app)
    before = count(desk.file, "preference_event")

    # A bubble of her own, left alone until it goes: ignored.
    ignored = until_she_speaks(desk, app)
    until_quiet(desk, app)
    # The next one is closed with a click on its words: dismissed.
    dismissed = until_she_speaks(desk, app)
    app.speech.bubble.closed.emit()
    until_quiet(desk, app)
    assert (ignored, "ignored") in seen.unanswered
    assert (dismissed, "dismissed") in seen.unanswered
    desk.flush(app)
    assert count(desk.file, "interaction") == 0
    assert rows(desk.file, "SELECT answered FROM day_summary") in ([], [(0,)])

    # A setting changed in the menu, a preference stated, and one answer clicked.
    app.toggle_quiet()
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("topic", "frequency", "less", "menu", topic=Topic.COMPANION_CHAT)
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    reply = spoken.replies[0]
    assert spoken.topic is not None
    app.speech.bubble.replied.emit(reply)
    desk.flush(app)

    assert rows(
        desk.file,
        "SELECT kind, topic, started_by, reply, day, at, utc_offset_min FROM interaction",
    ) == [
        (
            "conversation",
            storable_topic(spoken.topic),
            "user",
            reply.value,
            DAY,
            round(desk.clock.wall),
            OFFSET,
        )
    ]
    assert rows(
        desk.file, "SELECT subject_kind, topic, attribute, value, source FROM preference"
    ) == [("topic", "companion_chat", "frequency", "less", "menu")]
    history = rows(
        desk.file,
        "SELECT setting, old_value, new_value, source FROM preference_event WHERE event_id > ?",
        (before,),
    )
    assert history == [
        ("quiet_mode", "off", "on", "menu"),
        ("frequency", None, "less", "menu"),
    ]
    # Nothing in the file says how many bubbles there were, or that two went unanswered.
    assert count(desk.file, "interaction") == 1
    stored = {name: len(found) for name, found in everything(desk.file).items()}
    assert stored["sitting"] == stored["app"] == stored["legacy_reply_count"] == 0
    assert len(seen.unanswered) >= 2


def context_now(desk: Desk, app: MoyenaApp) -> MemoryContext:
    """What the retriever hands a conversation at this scripted moment."""
    retriever = StructuredRetriever(
        app.memory, now=time.perf_counter, utc_offset_min=lambda: OFFSET
    )
    now = dt.datetime.fromtimestamp(desk.clock.wall, dt.timezone(dt.timedelta(minutes=OFFSET)))
    got: list[MemoryContext] = []
    retriever.context_for(
        RetrievalQuery(Purpose.CHAT, None, now), deadline_s=5.0, on_context=got.append
    )
    deadline = time.perf_counter() + WAIT_S
    while not got:
        QApplication.processEvents()
        assert time.perf_counter() < deadline, "the retriever never answered"
        time.sleep(0.002)
    return got[0]


def test_the_next_launch_has_the_stated_preferences_before_she_speaks_and_recalls_yesterday(
    desk: Desk,
) -> None:
    desk.she_speaks_soon()
    app = desk.launch()
    desk.turn_on(app)
    # Day one. Without a stated preference she checks in after five minutes.
    assert until_she_speaks(desk, app) is Topic.CHECK_IN_ACTIVE
    said_after = desk.clock.mono - 5000.0
    until_quiet(desk, app)
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    reply = spoken.replies[0]
    app.speech.bubble.replied.emit(reply)
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("global", "frequency", "never", "menu")
    assert recorder.state("topic", "frequency", "less", "menu", topic=Topic.COMPANION_CHAT)
    desk.quit(app)
    assert memory_threads() == []
    assert count(desk.file, "preference") == 2 and count(desk.file, "interaction") == 1

    # The next morning.
    desk.clock.sleep(20 * HOUR_S)
    assert desk.clock.day() == NEXT_DAY
    app = desk.launch()
    gate, service = app._recall_gate, app.memory_service
    assert gate is not None and service is not None
    launched = desk.clock.mono
    # The file is still being opened: what a stated preference could forbid is held.
    assert not service.preferences_loaded
    assert gate.blocks(Topic.COMPANION_CHAT, launched)
    assert gate.blocks(Topic.CHECK_IN_ACTIVE, launched)
    assert app.state.policy._proactive_gate == gate.blocks
    desk.settle(app)
    # Loaded, from the file, before a single second of the new day has been lived.
    assert service.preferences_loaded and desk.clock.mono == launched
    assert dict(service.stated_preferences) == {
        PreferenceKey("global", "frequency"): "never",
        PreferenceKey("topic", "frequency", "companion_chat"): "less",
    }
    assert gate.forbids(Topic.CHECK_IN_ACTIVE) and gate.forbids(Topic.COMPANION_CHAT)
    desk.use(app, int(said_after) * 3)
    assert desk.decided == []  # the "never" of yesterday keeps her quiet today
    desk.settle(app)
    snapshot = gate.snapshot
    assert snapshot is not None and snapshot.generation == service.generation
    assert snapshot.preferences == dict(service.stated_preferences)

    # What a conversation would be handed: what was stated first, then yesterday's answer.
    context = context_now(desk, app)
    stated = [f for f in context.facts if f.kind is FactKind.PREFERENCE]
    assert [(f.entity, f.metric, f.value, f.evidence) for f in stated] == [
        ("everything", "frequency", "never", Evidence.RECORDED),
        ("companion_chat", "frequency", "less", Evidence.RECORDED),
    ]
    assert context.facts[: len(stated)] == tuple(stated)
    answers = [f for f in context.facts if f.kind is FactKind.OUTCOME]
    assert [(f.entity, f.period, f.value, f.evidence) for f in answers] == [
        ("conversation", "yesterday", reply.value, Evidence.OBSERVED)
    ]
    assert all(line and CANARY not in line for line in render_lines(context))

    # She speaks again once the user takes the "never" back.
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("global", "frequency", "normal", "menu")
    assert until_she_speaks(desk, app) is not None


# -- 4. Activity (2B.3): sittings, hours and the day's summary ------------------------

LATE = NOON + 15 * HOUR_S + 20 * 60  # 03:20 the next morning: still memory day DAY
SUMMARY_FIGURES = (
    "day",
    "active_s",
    "observed_s",
    "sittings",
    "longest_sitting_s",
    "answered",
    "first_activity_q",
    "last_activity_q",
)
# First and last activity are quarter hours after the midnight the memory day
# began with, so 03:20 and 03:47 on the morning after are 27:15 and 27:45.
SUMMARY_OF_DAY = (DAY, 658 + 299 + 199, 1299 + 199, 3, 658, 0, 27 * 60 + 15, 27 * 60 + 45)


def test_an_hour_with_idle_a_lock_and_a_sleep_becomes_sittings_and_a_summary_on_the_right_days(
    desk: Desk,
) -> None:
    """The script, from 03:20: ten minutes of use; 400 s without input; five
    minutes of use; two minutes locked; 200 s of use; half an hour asleep
    (the monotonic clock stands still); five minutes of use; quit.

    Time between two samples is active when the later one shows input more
    recent than 60 s, so the first sitting keeps counting for 59 s after the
    last input and is dated to there, not to where the idle limit was hit.
    """
    desk.clock.wall = float(LATE)
    t0 = LATE
    assert desk.clock.day() == DAY
    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app, activity=True, apps=False)

    desk.use(app, 600)
    desk.away(app, 400)
    desk.use(app, 300)
    desk.use(app, 120, locked=True)
    desk.use(app, 200)
    desk.clock.sleep(1800)
    desk.use(app, 300)
    assert desk.clock.day() == NEXT_DAY
    desk.flush(app)

    assert rows(
        desk.file,
        "SELECT day, started_at - ?, ended_at - ?, active_s, start_kind, end_reason, "
        "utc_offset_min FROM sitting ORDER BY sitting_id",
        (t0, t0),
    ) == [
        (DAY, 1, 659, 658, "app_start", "idle", OFFSET),
        (DAY, 1001, 1300, 299, "return", "lock", OFFSET),
        (DAY, 1421, 1620, 199, "unlock", "sleep", OFFSET),
        # Dated by the wall clock: the half hour asleep lies before it.
        (NEXT_DAY, 3421, 3720, 299, "wake", "open", OFFSET),
    ]
    assert rows(desk.file, "SELECT * FROM day_hour ORDER BY day, hour") == [
        (DAY, 3, 658 + 299 + 199, 1299 + 199),
        (NEXT_DAY, 4, 299, 299),
    ]
    # Asked for, the day that closed at 04:00 has its figures whether or not
    # its stored summary has caught up with the sitting that ended it.
    asked = desk.ask(app, DaySummaryQuery(DAY))
    assert asked.ok and len(asked.rows) == 1
    assert [asked.rows[0][name] for name in SUMMARY_FIGURES] == list(SUMMARY_OF_DAY)
    # With Apps off nothing says which app any of it was.
    for table in ("app", "app_stint", "day_app", "sitting_app", "hour_app"):
        assert count(desk.file, table) == 0

    desk.quit(app)
    assert rows(desk.file, "SELECT end_reason FROM sitting ORDER BY sitting_id") == [
        ("idle",),
        ("lock",),
        ("sleep",),
        ("other",),  # the sitting that was open at quit is stored, and closed
    ]

    # Later that day the stored summary is final, and she starts with its figures.
    desk.clock.sleep(6 * HOUR_S)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 2)
    desk.settle(app)
    stored = ", ".join(SUMMARY_FIGURES)
    assert rows(desk.file, f"SELECT {stored}, dirty FROM day_summary WHERE day = ?", (DAY,)) == [
        (*SUMMARY_OF_DAY, 0)
    ]
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is not None
    yesterday = gate.snapshot.yesterday
    assert yesterday is not None
    assert (yesterday.day, yesterday.active_s, yesterday.sittings) == (DAY, 1156, 3)
    assert gate.snapshot.last_sitting_ended_at == t0 + 3720


# -- 5. Apps (2B.4): stints, totals, and the exact delete of one app -------------------

EDITOR_APP = identity(EDITOR, "Editor", AppCategory.CODE)
MAIL_APP = identity(MAIL, "Mail", AppCategory.MESSAGING)
CANARY_APP = identity(CANARY, CANARY_NAME, AppCategory.DOCUMENTS)


def app_script(desk: Desk, app: MoyenaApp, *, canary: bool) -> None:
    """Editor 200 s, the canary 150 s, Mail 70 s, the canary 40 s, Editor
    100 s, Mail 20 s. Without the canary the same seconds pass with the app
    before it still in front and no input, which is what a file that never
    held the canary must look like: time in which nothing counted."""

    def canary_or_nothing(seconds: int) -> None:
        if canary:
            desk.switch(app, CANARY_APP)
            desk.use(app, seconds)
        else:
            desk.use(app, seconds, idle=120.0)

    desk.switch(app, EDITOR_APP)
    desk.use(app, 200)
    canary_or_nothing(150)
    desk.switch(app, MAIL_APP)
    desk.use(app, 70)
    canary_or_nothing(40)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 100)
    desk.switch(app, MAIL_APP)
    desk.use(app, 20)
    desk.switch(app, EDITOR_APP)  # ends Mail's last stint
    desk.use(app, 1)
    desk.flush(app)


def totals(file: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every figure in the file, with apps by identifier and sittings by
    their order. Left out: record numbers (never reused, so a deleted app
    leaves a gap) and when a stint started and ended."""
    return {
        "app": rows(file, "SELECT bundle_id, category, first_day, last_day FROM app ORDER BY 1"),
        "sitting": rows(
            file,
            "SELECT day, started_at, ended_at, active_s, start_kind, end_reason FROM sitting "
            "ORDER BY sitting_id",
        ),
        "app_stint": rows(
            file,
            "SELECT a.bundle_id, s.day, s.active_s, "
            "(SELECT COUNT(*) FROM sitting x WHERE x.sitting_id <= s.sitting_id) "
            "FROM app_stint s JOIN app a USING (app_id) ORDER BY s.stint_id",
        ),
        "day_hour": rows(file, "SELECT * FROM day_hour ORDER BY day, hour"),
        "day_app": rows(
            file,
            "SELECT d.day, a.bundle_id, d.active_s, d.stints FROM day_app d JOIN app a "
            "USING (app_id) ORDER BY 1, 2",
        ),
        "sitting_app": rows(
            file,
            "SELECT (SELECT COUNT(*) FROM sitting x WHERE x.sitting_id <= s.sitting_id), "
            "a.bundle_id, s.active_s, s.stints FROM sitting_app s JOIN app a USING (app_id) "
            "ORDER BY 1, 2",
        ),
        "hour_app": rows(
            file,
            "SELECT h.day, h.hour, a.bundle_id, h.active_s FROM hour_app h JOIN app a "
            "USING (app_id) ORDER BY 1, 2, 3",
        ),
        "day_summary": rows(
            file, "SELECT day, active_s, observed_s, sittings, longest_sitting_s FROM day_summary"
        ),
    }


def test_deleting_an_app_in_the_memory_window_leaves_a_file_that_never_held_it(
    tmp_path: Path, clock: ScriptedClock
) -> None:
    def run(folder: Path, *, canary: bool) -> tuple[Desk, MoyenaApp]:
        folder.mkdir()
        clock.wall, clock.mono, clock.slept = float(NOON), 5000.0, 0.0
        desk = Desk(folder, clock, Sensor())
        app = desk.launch()
        app.toggle_awareness()
        desk.turn_on(app, apps=True)
        app_script(desk, app, canary=canary)
        return desk, app

    never, never_app = run(tmp_path / "never", canary=False)
    never_running = totals(never.file)
    never.quit(never_app)
    never_quit = totals(never.file)
    desk, app = run(tmp_path / "seen", canary=True)
    try:
        # Long and short stints of both kinds of app are there.
        assert rows(
            desk.file,
            "SELECT a.bundle_id, s.active_s FROM app_stint s JOIN app a USING (app_id) "
            "ORDER BY s.stint_id",
        ) == [(EDITOR, 200), (CANARY, 150), (MAIL, 70), (EDITOR, 100)]
        assert rows(
            desk.file,
            "SELECT a.bundle_id, d.active_s, d.stints FROM day_app d JOIN app a USING (app_id) "
            "ORDER BY 1",
        ) == [(EDITOR, 300, 2), (MAIL, 90, 2), (CANARY, 190, 2)]
        before = totals(desk.file)
        assert before != never_running

        # "Delete an app…" in the Memory window.
        app.show_memory_window()
        window = app.memory_window
        assert window is not None
        window.tabs.setCurrentIndex(4)
        desk.settle(app)
        box = window.app_box
        at = box.findData(CANARY)
        assert at >= 0
        box.setCurrentIndex(at)
        window.delete_app()
        assert window.status.text() == DELETING
        desk.settle(app)
        assert window.status.text() == DELETED
        assert box.findData(CANARY) == -1
        window.close()
        desk.flush(app)

        after = totals(desk.file)
        assert after == never_running
        # The seconds went out of the figures around it, to the second.
        assert after["sitting"][0][3] == before["sitting"][0][3] - 190  # type: ignore[operator]
        assert after["day_hour"][0][2] == before["day_hour"][0][2] - 190  # type: ignore[operator]
        assert CANARY.encode() not in profile_bytes(desk.folder).lower()
        desk.quit(app)
        assert totals(desk.file) == never_quit
        assert b"zzcanary" not in profile_bytes(desk.folder).lower()
    finally:
        desk.quit(app)


def test_with_apps_off_no_app_is_ever_written(desk: Desk) -> None:
    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app, apps=False)
    app_script(desk, app, canary=True)
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    app.speech.bubble.replied.emit(spoken.replies[0])
    desk.quit(app)
    for table in ("app", "app_stint", "day_app", "sitting_app", "hour_app"):
        assert count(desk.file, table) == 0
    assert rows(desk.file, "SELECT app_id FROM interaction") == [(None,)]
    assert count(desk.file, "sitting") == 1  # Activity is on: the sitting, and nothing of apps
    raw = profile_bytes(desk.memory_dir).lower()
    assert all(name.encode() not in raw for name in (EDITOR, MAIL, CANARY))


# -- 6. Private apps -------------------------------------------------------------------

WEB_APP = identity(BROWSER + ".WebApp.0A1B2C3D-ZZSITE", "ZZSite Example", AppCategory.BROWSER)
PRIVATE_BYTES = (b"zzcanary", b"zzsite", b"safari", b"webapp")


def export_bytes(desk: Desk, app: MoyenaApp, name: str = "export.json") -> bytes:
    path = desk.folder / name
    done: list[bool] = []
    app.memory.export(path, done.append)
    deadline = time.perf_counter() + WAIT_S
    while not done:
        QApplication.processEvents()
        assert time.perf_counter() < deadline, "the export was never answered"
        time.sleep(0.002)
    assert done == [True]
    assert mode_of(path) == 0o600
    return path.read_bytes()


def held_in_ram(app: MoyenaApp, now: float) -> str:
    """Everything the running app holds that could name an app, as text."""
    activity = app.state.tracker.activity(now)
    apps = [activity.current, *(stint.app for stint in activity.recent), app._menu_app]
    names = [f"{a.bundle_id} {a.display_name}" for a in apps if a is not None]
    snapshot = app.state.memory.snapshot(now)
    front = app.state.memory.front_app(now)
    service = app.memory_service
    stated = [] if service is None else [key.bundle_id for key in service.stated_preferences]
    recorders = (app._answer_recorder, app._stint_recorder, app._sitting_recorder)
    held = [
        names,
        [(item.key, item.label) for item in snapshot.items],
        None if front is None else (front.bundle_id, front.display_name),
        stated,
        [vars(r) if hasattr(r, "__dict__") else repr(r) for r in recorders],
        [app.menu.mark_private_action.text(), app.menu.mark_quiet_action.text()],
    ]
    return repr(held).lower()


def app_retriever(app: MoyenaApp) -> StructuredRetriever:
    """A retriever on the app's own port, with app facts let through."""
    return StructuredRetriever(
        app.memory, now=time.perf_counter, utc_offset_min=lambda: OFFSET, app_facts=True
    )


def facts_now(desk: Desk, app: MoyenaApp, retriever: StructuredRetriever | None = None) -> str:
    """The retriever's facts and their lines, as text. ``retriever``: one
    that was built, and asked, earlier in the run."""
    retriever = retriever or app_retriever(app)
    now = dt.datetime.fromtimestamp(desk.clock.wall, dt.timezone(dt.timedelta(minutes=OFFSET)))
    got: list[MemoryContext] = []
    retriever.context_for(
        RetrievalQuery(Purpose.CHAT, None, now, max_items=50),
        deadline_s=5.0,
        on_context=got.append,
    )
    deadline = time.perf_counter() + WAIT_S
    while not got:
        QApplication.processEvents()
        assert time.perf_counter() < deadline, "the retriever never answered"
        time.sleep(0.002)
    context = got[0]
    told = [(f.fact_id, f.entity, f.value) for f in context.facts]
    return repr((told, render_lines(context, app_name=lambda bundle_id: bundle_id))).lower()


def everything_read(desk: Desk, app: MoyenaApp) -> str:
    """Every row every query returns, as text."""
    out: list[object] = []
    for table in TABLES:
        out.append(desk.ask(app, TablePageQuery(table)).rows)
    out.append(desk.ask(app, AppUsageQuery(since_day="2026-01-01")).rows)
    out.append(desk.ask(app, RecentAnswersQuery(since_at=0)).rows)
    out.append(desk.ask(app, RecallQuery()).rows)
    out.append(desk.ask(app, CountsQuery()).rows)
    return repr(out).lower()


def test_an_app_marked_private_mid_run_is_gone_from_the_file_and_from_ram_for_good(  # noqa: PLR0915 (one run, from the marking to the launch after it)
    desk: Desk,
) -> None:
    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 100)
    desk.switch(app, CANARY_APP)
    desk.use(app, 150)
    desk.switch(app, WEB_APP)  # a web app: kept as its browser, never by its own name
    desk.use(app, 80)
    desk.switch(app, CANARY_APP)
    desk.use(app, 40)
    # With the canary in front: something stated about it, and an answer clicked.
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("app", "frequency", "less", "menu", bundle_id=CANARY)
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    app.speech.bubble.replied.emit(spoken.replies[0])
    desk.flush(app)
    desk.use(app, 30)  # and more of it, not yet written anywhere

    raw = profile_bytes(desk.memory_dir).lower()
    assert b"zzcanary" in raw and b"com.apple.safari" in raw
    assert b"webapp" not in raw and b"zzsite" not in raw
    assert rows(desk.file, "SELECT COUNT(*) FROM interaction WHERE app_id IS NOT NULL") == [(1,)]
    assert "zzcanary" in held_in_ram(app, desk.clock.mono)
    # In the file: its finished stint of 150 s. Its stretch in progress (40 s
    # at the last write, 70 s by now) is only inside the sitting's own total.
    assert rows(desk.file, "SELECT active_s FROM sitting") == [(100 + 150 + 80 + 40 - 1,)]
    assert rows(
        desk.file,
        "SELECT s.active_s FROM sitting_app s JOIN app a USING (app_id) WHERE a.bundle_id = ?",
        (CANARY,),
    ) == [(150,)]

    app._add_listed_app("private", CANARY)  # the menu's "Keep this app private"
    desk.settle(app)

    def nowhere(*, names: tuple[bytes, ...] = (b"zzcanary",)) -> None:
        raw = profile_bytes(desk.memory_dir).lower()
        assert not any(name in raw for name in names)
        ram = held_in_ram(app, desk.clock.mono)
        read = everything_read(desk, app)
        facts = facts_now(desk, app)
        for name in names:
            word = name.decode()
            assert word not in ram and word not in read and word not in facts

    nowhere()
    assert rows(desk.file, "SELECT bundle_id FROM app ORDER BY 1") == [
        (BROWSER.lower(),),
        (EDITOR,),
    ]
    assert rows(desk.file, "SELECT app_id FROM interaction") == [(None,)]  # the answer stays
    assert count(desk.file, "preference") == 0
    assert count(desk.file, "preference_event", "setting = 'frequency'") == 0
    # Its finished stretch is out of the sitting and the hour it fell in. (The
    # stretch in progress has a test of its own, below.)
    assert rows(desk.file, "SELECT active_s <= 369 - 150 FROM sitting") == [(1,)]
    assert rows(desk.file, "SELECT active_s <= 369 - 150 FROM day_hour") == [(1,)]

    # It stays in front, private now: none of that time is recorded at all.
    desk.use(app, 60)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 50)
    desk.flush(app)
    nowhere()
    assert rows(
        desk.file,
        "SELECT a.bundle_id, d.active_s FROM day_app d JOIN app a USING (app_id) ORDER BY 1",
    ) == [(BROWSER.lower(), 80), (EDITOR, 100)]
    assert b"zzcanary" not in export_bytes(desk, app)

    desk.quit(app)
    assert b"zzcanary" not in profile_bytes(desk.memory_dir).lower()
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 2)
    desk.settle(app)
    nowhere()

    # A private browser covers its web apps: what was kept as the browser goes,
    # and the web app in front is no longer recorded.
    desk.switch(app, WEB_APP)
    desk.use(app, 70)
    app._add_listed_app("private", BROWSER)
    desk.settle(app)
    desk.use(app, 70)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 5)
    desk.flush(app)
    nowhere(names=PRIVATE_BYTES)
    assert rows(desk.file, "SELECT bundle_id FROM app") == [(EDITOR,)]
    exported = export_bytes(desk, app, "second.json").lower()
    assert not any(name in exported for name in PRIVATE_BYTES)
    assert EDITOR.encode() in exported
    desk.quit(app)
    raw = profile_bytes(desk.memory_dir).lower()
    assert not any(name in raw for name in PRIVATE_BYTES)


def active_seconds(file: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every stored total of active time."""
    return {
        "sitting": rows(file, "SELECT SUM(active_s) FROM sitting"),
        "day_hour": rows(file, "SELECT day, hour, active_s FROM day_hour ORDER BY 1, 2"),
        "day_app": rows(
            file,
            "SELECT d.day, a.bundle_id, d.active_s FROM day_app d JOIN app a USING (app_id) "
            "ORDER BY 1, 2",
        ),
        "hour_app": rows(
            file,
            "SELECT h.day, h.hour, a.bundle_id, h.active_s FROM hour_app h JOIN app a "
            "USING (app_id) ORDER BY 1, 2, 3",
        ),
    }


def test_an_app_marked_private_while_in_front_leaves_the_totals_of_a_run_that_never_saw_it(
    tmp_path: Path, clock: ScriptedClock
) -> None:
    """The A1 rule for the stretch in progress: editor 100 s, the canary 70 s
    (written once, at 40 s), marked private while in front, 60 s more of it,
    editor 50 s. The control has the canary private from the start."""

    def run(folder: Path, *, private_from_the_start: bool) -> dict[str, list[tuple[object, ...]]]:
        folder.mkdir()
        clock.wall, clock.mono, clock.slept = float(NOON), 5000.0, 0.0
        desk = Desk(folder, clock, Sensor())
        app = desk.launch()
        try:
            app.toggle_awareness()
            desk.turn_on(app, apps=True)
            if private_from_the_start:
                app._add_listed_app("private", CANARY)
            desk.switch(app, EDITOR_APP)
            desk.use(app, 100)
            desk.switch(app, CANARY_APP)
            desk.use(app, 40)
            desk.flush(app)
            desk.use(app, 30)
            if not private_from_the_start:
                app._add_listed_app("private", CANARY)
            desk.settle(app)
            desk.use(app, 60)
            desk.switch(app, EDITOR_APP)
            desk.use(app, 50)
        finally:
            desk.quit(app)
        assert b"zzcanary" not in profile_bytes(desk.memory_dir).lower()
        return active_seconds(desk.file)

    control = run(tmp_path / "control", private_from_the_start=True)
    assert control["day_app"] == [(DAY, EDITOR, 150)]
    assert run(tmp_path / "marked", private_from_the_start=False) == control


# -- 7. Pending writes: a forget while the morning is still in the queue ----------------

DAY_TABLES = ("sitting", "app_stint", "interaction", "preference_event", "day_hour", "day_app")
DAY_TWO = NOON + 20 * HOUR_S  # 08:00 on NEXT_DAY, where the second launch begins


def of_day(file: Path, day: str) -> dict[str, list[tuple[object, ...]]]:
    """Every row dated ``day``, table by table."""
    found = {
        t: rows(file, f"SELECT * FROM {t} WHERE day = ? ORDER BY 1, 2", (day,)) for t in DAY_TABLES
    }
    found["hour_app"] = rows(file, "SELECT * FROM hour_app WHERE day = ? ORDER BY 1, 2, 3", (day,))
    found["day_summary"] = rows(
        file,
        "SELECT active_s, observed_s, sittings, longest_sitting_s, answered FROM day_summary "
        "WHERE day = ?",
        (day,),
    )
    return found


def click_an_answer(app: MoyenaApp) -> str:
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    reply = spoken.replies[0]
    app.speech.bubble.replied.emit(reply)
    return str(reply.value)


def a_day_on_disk_and_a_morning_still_queued(desk: Desk) -> MoyenaApp:
    """Day one, written and closed by a quit: Editor 120 s, the canary 90 s,
    Mail 70 s, an answer and a stated preference. The next morning, launched
    again and nothing of it flushed: Editor 100 s, the canary 80 s, Mail 30 s,
    Editor 20 s and still in front, and an answer (which is written at once)."""
    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    for seen, seconds in ((EDITOR_APP, 120), (CANARY_APP, 90), (MAIL_APP, 70)):
        desk.switch(app, seen)
        desk.use(app, seconds)
    click_an_answer(app)
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("topic", "frequency", "less", "menu", topic=Topic.COMPANION_CHAT)
    desk.quit(app)

    desk.clock.sleep(20 * HOUR_S)
    app = desk.launch()
    desk.settle(app)
    for seen, seconds in ((EDITOR_APP, 100), (CANARY_APP, 80), (MAIL_APP, 30), (EDITOR_APP, 20)):
        desk.switch(app, seen)
        desk.use(app, seconds)
    click_an_answer(app)
    desk.settle(app)
    # The morning's activity is in the queue and the recorders, not in the file.
    assert count(desk.file, "sitting", "day = ?", (NEXT_DAY,)) == 0
    assert count(desk.file, "app_stint", "day = ?", (NEXT_DAY,)) == 0
    assert count(desk.file, "interaction", "day = ?", (NEXT_DAY,)) == 1
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is not None and gate.snapshot.yesterday is not None
    return app


def shown(desk: Desk, app: MoyenaApp, retriever: StructuredRetriever | None = None) -> str:
    """Everything memory hands out, as text: every query's rows, the recall
    snapshot the app holds, and the retriever's facts and lines."""
    gate = app._recall_gate
    snapshot = None if gate is None else gate.snapshot
    held = None
    if snapshot is not None:
        held = (snapshot.yesterday, snapshot.last_sitting_ended_at, dict(snapshot.preferences))
    return repr((everything_read(desk, app), held, facts_now(desk, app, retriever))).lower()


def flush_quit_and_launch_again(desk: Desk, app: MoyenaApp) -> MoyenaApp:
    """What follows a forget: the queue is written, thirty more seconds of
    use, a quit (which stores what is in progress), and the next launch."""
    desk.flush(app)
    desk.use(app, 30)
    desk.quit(app)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 2)
    desk.settle(app)
    return app


def test_everything_forgotten_with_a_morning_queued_leaves_nothing_anywhere(desk: Desk) -> None:
    app = a_day_on_disk_and_a_morning_still_queued(desk)
    retriever = app_retriever(app)
    assert "interaction" in facts_now(desk, app, retriever)

    app.show_memory_window()
    window = app.memory_window
    assert window is not None
    window.delete_everything()
    desk.settle(app)
    assert window.status.text() == DELETED
    window.close()

    def nothing(app: MoyenaApp, retriever: StructuredRetriever | None = None) -> None:
        assert not desk.file.exists()
        assert not desk.memory_dir.exists() or list(desk.memory_dir.iterdir()) == []
        assert app.memory.state is MemoryState.OFF and not app.config.memory.enabled
        assert app._recall_gate is None or app._recall_gate.snapshot is None
        assert facts_now(desk, app, retriever) == "([], ())"
        assert desk.ask(app, RecallQuery()).rows == ()
        assert dict(app.memory.stated_preferences) == {}

    nothing(app, retriever)
    app = flush_quit_and_launch_again(desk, app)  # the queue has nowhere to go
    nothing(app)
    assert app.memory_service is None and memory_threads() == []


def test_today_cleared_with_a_morning_queued_keeps_yesterday_and_nothing_of_the_morning(
    desk: Desk,
) -> None:
    from moyena.ui.memory_window import KNOWS_CLEARED_WITH_MEMORY  # noqa: PLC0415

    app = a_day_on_disk_and_a_morning_still_queued(desk)
    yesterday = of_day(desk.file, DAY)
    retriever = app_retriever(app)
    assert NEXT_DAY in facts_now(desk, app, retriever) or "today" in facts_now(desk, app)
    cleared_at = round(desk.clock.wall)

    # "Clear what Moyena knows", which with memory on also deletes today.
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None
    panel.clear()
    desk.settle(app)
    assert panel.status.text() == KNOWS_CLEARED_WITH_MEMORY
    panel.close()
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is None  # what was recalled at launch is let go

    desk.flush(app)
    morning = of_day(desk.file, NEXT_DAY)
    assert all(found == [] for found in morning.values()), morning
    assert of_day(desk.file, DAY) == yesterday
    told = shown(desk, app, retriever)
    assert "today" not in told and NEXT_DAY not in told.replace(f"'last_day': '{NEXT_DAY}'", "")

    app = flush_quit_and_launch_again(desk, app)
    assert of_day(desk.file, DAY) == yesterday
    # Today holds only what came after the clearing. The cleared tracker knew
    # no app until it next looked (ten seconds on), and time with no known
    # app in front is not a sitting: twenty of the thirty seconds are.
    assert rows(
        desk.file,
        "SELECT started_at > ?, active_s FROM sitting WHERE day = ?",
        (cleared_at, NEXT_DAY),
    ) == [(1, 20)]
    assert count(desk.file, "interaction", "day = ?", (NEXT_DAY,)) == 0
    assert count(desk.file, "app_stint", "day = ?", (NEXT_DAY,)) == 0
    assert rows(
        desk.file,
        "SELECT a.bundle_id, d.active_s FROM day_app d JOIN app a USING (app_id) WHERE day = ?",
        (NEXT_DAY,),
    ) == [(EDITOR, 20)]
    asked = desk.ask(app, DaySummaryQuery(NEXT_DAY))
    assert [(r["active_s"], r["answered"]) for r in asked.rows] == [(20, 0)]
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is not None
    recalled = gate.snapshot.yesterday
    assert recalled is not None and (recalled.day, recalled.active_s) == (DAY, 279)
    assert desk.ask(app, RecentAnswersQuery(since_at=DAY_TWO)).rows == ()
    assert "earlier today" not in facts_now(desk, app)


def test_a_cleared_day_is_named_by_no_row(desk: Desk) -> None:
    app = a_day_on_disk_and_a_morning_still_queued(desk)
    assert desk.forget(app, ForgetDay(NEXT_DAY))
    desk.flush(app)
    assert NEXT_DAY.encode() not in desk.file.read_bytes()


def test_an_app_deleted_with_its_stints_queued_never_reaches_the_file(desk: Desk) -> None:
    app = a_day_on_disk_and_a_morning_still_queued(desk)
    retriever = app_retriever(app)
    assert "zzcanary" in shown(desk, app, retriever)

    assert desk.forget(app, ForgetApp(CANARY))

    def never_there(app: MoyenaApp, retriever: StructuredRetriever | None = None) -> None:
        assert b"zzcanary" not in profile_bytes(desk.memory_dir).lower()
        assert "zzcanary" not in shown(desk, app, retriever)
        assert rows(desk.file, "SELECT bundle_id FROM app ORDER BY 1") == [(EDITOR,), (MAIL,)]

    never_there(app, retriever)
    # Yesterday's sitting and hour lost its 90 s at once.
    assert rows(desk.file, "SELECT active_s FROM sitting") == [(279 - 90,)]
    desk.flush(app)
    never_there(app, retriever)
    # The morning's sitting is written without the 80 s that were on their way.
    assert rows(desk.file, "SELECT active_s FROM sitting WHERE day = ?", (NEXT_DAY,)) == [
        (229 - 80,)
    ]
    assert rows(desk.file, "SELECT active_s FROM day_hour WHERE day = ?", (NEXT_DAY,)) == [
        (229 - 80,)
    ]
    app = flush_quit_and_launch_again(desk, app)
    never_there(app)
    assert rows(
        desk.file,
        "SELECT a.bundle_id, d.active_s, d.stints FROM day_app d JOIN app a USING (app_id) "
        "WHERE d.day = ? ORDER BY 1",
        (NEXT_DAY,),
    ) == [(EDITOR, 150, 2), (MAIL, 30, 1)]
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is not None and gate.snapshot.yesterday is not None
    assert gate.snapshot.yesterday.active_s == 279 - 90


def test_answers_deleted_as_a_category_leave_no_answer_and_no_preference(desk: Desk) -> None:
    app = a_day_on_disk_and_a_morning_still_queued(desk)
    activity = rows(desk.file, "SELECT * FROM sitting"), rows(desk.file, "SELECT * FROM day_hour")
    retriever = app_retriever(app)
    assert "interaction" in facts_now(desk, app, retriever)
    service = app.memory_service
    assert service is not None and len(service.stated_preferences) == 1

    assert desk.forget(app, ForgetCategory(Category.ANSWERS))

    def none_left(app: MoyenaApp, retriever: StructuredRetriever | None = None) -> None:
        for table in ("interaction", "preference", "preference_event", "legacy_reply_count"):
            assert count(desk.file, table) == 0
        assert rows(desk.file, "SELECT DISTINCT answered FROM day_summary") == [(0,)]
        assert dict(app.memory.stated_preferences) == {}
        told = facts_now(desk, app, retriever)
        assert "interaction" not in told and "preference" not in told and "told me" not in told
        for table in ("interaction", "preference", "preference_event", "legacy_reply_count"):
            assert desk.ask(app, TablePageQuery(table)).rows == ()
        gate = app._recall_gate
        assert gate is not None
        assert gate.snapshot is None or dict(gate.snapshot.preferences) == {}
        assert desk.ask(app, RecentAnswersQuery(since_at=0)).rows == ()
        assert desk.ask(app, PreferencesQuery()).rows == ()

    none_left(app, retriever)
    assert (
        rows(desk.file, "SELECT * FROM sitting"),
        rows(desk.file, "SELECT * FROM day_hour"),
    ) == activity  # what was not asked to go stays
    app = flush_quit_and_launch_again(desk, app)
    none_left(app)
    assert count(desk.file, "sitting") == 2 and count(desk.file, "app_stint") == 5


def test_activity_deleted_as_a_category_takes_the_queued_morning_with_it(desk: Desk) -> None:
    app = a_day_on_disk_and_a_morning_still_queued(desk)
    retriever = app_retriever(app)
    assert "day_summary" in facts_now(desk, app, retriever)
    deleted_at = round(desk.clock.wall)

    assert desk.forget(app, ForgetCategory(Category.ACTIVITY))

    def none_from_before(app: MoyenaApp) -> None:
        assert count(desk.file, "sitting", "started_at <= ?", (deleted_at,)) == 0
        assert count(desk.file, "day_hour", "day = ?", (DAY,)) == 0
        assert rows(
            desk.file, "SELECT sittings, active_s FROM day_summary WHERE day = ?", (DAY,)
        ) in (
            [],
            [(0, 0)],
        )

    none_from_before(app)
    desk.flush(app)
    none_from_before(app)
    for table in ("sitting", "day_hour", "sitting_app"):
        assert count(desk.file, table) == 0
    assert "day_summary:" not in facts_now(desk, app, retriever)
    for table in ("sitting", "day_hour", "sitting_app"):
        assert desk.ask(app, TablePageQuery(table)).rows == ()
    for day in (DAY, NEXT_DAY):
        figures = desk.ask(app, DaySummaryQuery(day)).rows
        assert [(r["active_s"], r["sittings"], r["first_activity_q"]) for r in figures] in (
            [],
            [(0, 0, None)],
        )
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is None
    assert count(desk.file, "interaction") == 2 and count(desk.file, "preference") == 1

    app = flush_quit_and_launch_again(desk, app)
    none_from_before(app)
    # Only the thirty seconds after the delete are a sitting.
    assert rows(desk.file, "SELECT day, started_at > ?, active_s FROM sitting", (deleted_at,)) == [
        (NEXT_DAY, 1, 29)
    ]
    assert rows(desk.file, "SELECT day, active_s FROM day_hour") == [(NEXT_DAY, 29)]
    gate = app._recall_gate
    assert gate is not None and gate.snapshot is not None
    recalled = gate.snapshot.yesterday
    assert recalled is None or (recalled.active_s, recalled.sittings) == (0, 0)


def test_apps_deleted_as_a_category_drop_the_stints_that_were_on_their_way(desk: Desk) -> None:
    app = a_day_on_disk_and_a_morning_still_queued(desk)
    retriever = app_retriever(app)
    assert "com.example." in shown(desk, app, retriever)
    deleted_at = round(desk.clock.wall)
    sittings = rows(desk.file, "SELECT * FROM sitting")

    assert desk.forget(app, ForgetCategory(Category.APPS))
    desk.flush(app)

    for table in ("app", "app_stint", "day_app", "sitting_app", "hour_app"):
        assert count(desk.file, table) == 0
    assert count(desk.file, "interaction", "app_id IS NOT NULL") == 0
    assert b"com.example." not in profile_bytes(desk.memory_dir).lower()
    assert "com.example." not in shown(desk, app, retriever)
    # The sittings are Activity, which was not asked to go: yesterday's is as it was.
    assert rows(desk.file, "SELECT * FROM sitting WHERE day = ?", (DAY,)) == sittings
    assert rows(desk.file, "SELECT active_s FROM sitting WHERE day = ?", (NEXT_DAY,)) == [(229,)]

    app = flush_quit_and_launch_again(desk, app)
    # Apps is still on: the editor is stored again, from the delete onwards only.
    assert rows(desk.file, "SELECT bundle_id, first_day FROM app") == [(EDITOR, NEXT_DAY)]
    assert count(desk.file, "app_stint") == 0
    assert rows(desk.file, "SELECT day, active_s, stints FROM day_app") == [(NEXT_DAY, 30, 1)]
    raw = profile_bytes(desk.memory_dir).lower()
    assert b"zzcanary" not in raw and MAIL.encode() not in raw
    told = shown(desk, app)
    assert "zzcanary" not in told and MAIL not in told
    assert deleted_at < desk.clock.wall


# -- 8. Turning memory off, and App Awareness off or paused -----------------------------


def stored(file: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every table but the bookkeeping one."""
    return everything(file)


def test_turned_off_and_kept_records_nothing_more_and_no_longer_holds_her_back(  # noqa: PLR0915 (one run, from the switch to the launch after it)
    desk: Desk,
) -> None:
    desk.she_speaks_soon()
    app = desk.launch()
    app.ask_memory_turn_off = lambda: False  # "keep what is stored"
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("global", "frequency", "never", "menu")
    desk.switch(app, EDITOR_APP)
    desk.use(app, 400)
    assert desk.decided == []  # the stated "never" holds her back
    desk.switch(app, MAIL_APP)
    desk.use(app, 70)
    click_an_answer(app)
    desk.flush(app)
    desk.use(app, 20)
    desk.switch(app, EDITOR_APP)  # Mail's stint is finished and queued; the sitting is open
    desk.use(app, 30)
    kept = stored(desk.file)
    assert kept["sitting"] and kept["app_stint"] and kept["interaction"] and kept["preference"]

    app.toggle_memory()  # the menu's switch: the Memory window asks, and is told "keep"
    desk.settle(app)
    window = app.memory_window
    assert window is not None
    window.close()
    desk.settle(app)

    assert app.memory.state is MemoryState.PAUSED and not app.config.memory.enabled
    switch = app.menu.memory_action
    assert switch is not None and not switch.isChecked()
    assert memory_threads() == []  # kept, and nobody is looking: nothing runs
    # At once: the queue and the open sitting are gone, not written.
    assert stored(desk.file) == replace_history(kept, stored(desk.file))
    assert app.state.policy._proactive_gate is None
    assert dict(app.memory.stated_preferences) == {}
    assert not recorder.state("topic", "frequency", "less", "menu", topic=Topic.COMPANION_CHAT)

    # Life goes on, unrecorded; and she speaks again, as she does without memory.
    paused = stored(desk.file)
    assert until_she_speaks(desk, app) is not None
    until_quiet(desk, app)
    click_an_answer(app)
    desk.switch(app, MAIL_APP)
    desk.use(app, 200)
    app.toggle_quiet()
    desk.flush(app)
    assert stored(desk.file) == paused
    desk.quit(app)
    assert stored(desk.file) == paused

    # The next launch: still off, still kept, still silent on disk.
    desk.clock.sleep(HOUR_S)
    app = desk.launch()
    desk.settle(app)
    assert app.memory.state is MemoryState.PAUSED
    assert app.state.policy._proactive_gate is None
    desk.switch(app, EDITOR_APP)
    desk.use(app, 120)
    click_an_answer(app)
    desk.quit(app)
    assert stored(desk.file) == paused
    assert memory_threads() == []


def replace_history(
    before: dict[str, list[tuple[object, ...]]], after: dict[str, list[tuple[object, ...]]]
) -> dict[str, list[tuple[object, ...]]]:
    """``before``, with the history as it is ``after``: turning memory off is
    itself a setting change, and the one row it may add is the last thing
    memory writes."""
    extra = [row for row in after["preference_event"] if row not in before["preference_event"]]
    assert [row[4:] for row in extra] in (
        [],
        [("memory_enabled", None, None, "on", "off", "memory_window")],
    )
    return {**before, "preference_event": after["preference_event"]}


def test_turned_off_with_delete_leaves_no_file_and_nothing_in_the_folder(desk: Desk) -> None:
    app = desk.launch()
    app.ask_memory_turn_off = lambda: True  # "delete everything"
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 100)
    click_an_answer(app)
    desk.flush(app)
    desk.switch(app, CANARY_APP)
    desk.use(app, 80)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 10)
    assert desk.file.is_file()

    app.toggle_memory()
    window = app.memory_window
    assert window is not None
    assert window.status.text() == DELETING
    desk.settle(app)
    assert window.status.text() == DELETED
    window.close()

    def nothing_left() -> None:
        assert not desk.file.exists()
        assert not desk.memory_dir.exists() or list(desk.memory_dir.iterdir()) == []
        assert b"zzcanary" not in profile_bytes(desk.folder).lower()

    nothing_left()
    assert app.memory.state is MemoryState.OFF and not app.config.memory.enabled
    assert app.state.policy._proactive_gate is None
    desk.use(app, 60)
    click_an_answer(app)
    desk.flush(app)
    nothing_left()
    desk.quit(app)
    nothing_left()
    assert memory_threads() == []
    app = desk.launch()
    assert app.memory_service is None and app.memory.state is MemoryState.OFF
    desk.use(app, 5)
    desk.quit(app)
    nothing_left()


ACTIVITY_AND_APPS = (
    "sitting",
    "day_hour",
    "app",
    "app_stint",
    "day_app",
    "sitting_app",
    "hour_app",
)


def test_no_sitting_and_no_stint_while_app_awareness_is_off_or_paused(desk: Desk) -> None:
    app = desk.launch()
    desk.turn_on(app, activity=True, apps=True)
    assert not app.config.awareness.enabled

    # Memory is on, App Awareness is not: five minutes of use are not recorded.
    desk.use(app, 300)
    click_an_answer(app)
    desk.flush(app)
    for table in ACTIVITY_AND_APPS:
        assert count(desk.file, table) == 0
    assert count(desk.file, "interaction") == 1  # answers need no App Awareness
    assert desk.sensor.reads == 0

    # Turned on: now there is a sitting, and a stint when the app changes.
    app.toggle_awareness()
    desk.switch(app, EDITOR_APP)
    desk.use(app, 100)
    desk.switch(app, MAIL_APP)
    desk.use(app, 70)
    desk.flush(app)
    assert rows(desk.file, "SELECT active_s FROM sitting") == [(169,)]
    assert rows(desk.file, "SELECT active_s FROM app_stint") == [(100,)]

    # "Pause for an hour": Mail's stretch in progress is dropped, and nothing more comes.
    app.pause_awareness()
    reads = desk.sensor.reads
    desk.use(app, 200)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 100)
    desk.flush(app)
    assert desk.sensor.reads == reads
    assert rows(desk.file, "SELECT active_s FROM app_stint") == [(100,)]
    assert count(desk.file, "sitting", "ended_at > ?", (NOON + 300 + 171,)) == 0
    assert rows(desk.file, "SELECT SUM(active_s) <= 169 FROM day_hour") == [(1,)]
    assert rows(desk.file, "SELECT bundle_id FROM app") == [(EDITOR,)]
    paused = stored(desk.file)

    # Resumed and then turned off for good: the same.
    app.resume_awareness()
    desk.switch(app, MAIL_APP)
    desk.use(app, 80)
    app.toggle_awareness()
    assert not app.config.awareness.enabled
    desk.use(app, 150)
    desk.quit(app)
    after = stored(desk.file)
    assert after["app_stint"] == paused["app_stint"]  # Mail's unfinished 80 s were dropped
    assert rows(desk.file, "SELECT bundle_id FROM app") == [(EDITOR,)]
    assert count(desk.file, "sitting", "ended_at > ?", (NOON + 300 + 170 + 300 + 81,)) == 0


# -- 9. Without the camera and without a language model ---------------------------------

MEMORY_PACKAGE = Path(__file__).resolve().parents[1] / "src" / "moyena" / "memory"
# What ``moyena.memory`` may import besides the standard library and itself:
# value types and enums, and the string rules for web apps (no imports of
# their own beyond the standard library).
MEMORY_MAY_IMPORT = frozenset(
    {
        "moyena.awareness.model",
        "moyena.awareness.webapps",
        "moyena.dialogue.feedback",
        "moyena.state.schema",
    }
)
NOT_FOR_MEMORY = (
    "moyena.perception",
    "moyena.interpretation",
    "moyena.ui",
    "moyena.app",
    "moyena.appearance",
    "PySide6",
    "shiboken6",
    "cv2",
    "mediapipe",
    "numpy",
    "mlx",
    "llama",
    "torch",
    "transformers",
)


LANGUAGE_MODEL_CODE = frozenset({"mlx", "mlx_lm", "llama_cpp", "torch", "transformers", "ollama"})


def imports_of(path: Path) -> set[str]:
    """Every module a source file imports, at any depth of nesting."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "memory imports by full name"
            module = node.module or ""
            found.add(module)
            # ``from moyena.awareness import webapps`` names a module too.
            found.update(
                f"{module}.{alias.name}" for alias in node.names if module == "moyena.awareness"
            )
    return found


def test_nothing_under_memory_imports_perception_camera_model_code_or_qt() -> None:
    files = sorted(MEMORY_PACKAGE.glob("*.py"))
    assert len(files) >= 14
    sqlite_in = []
    for path in files:
        for module in imports_of(path):
            top = module.split(".")[0]
            if top == "sqlite3":
                sqlite_in.append(path.name)
            if module in ("moyena.awareness", "moyena.memory") or module.startswith(
                "moyena.memory."
            ):
                continue
            assert top in sys.stdlib_module_names or module in MEMORY_MAY_IMPORT, (
                path.name,
                module,
            )
            assert not module.startswith(NOT_FOR_MEMORY), (path.name, module)
    assert sqlite_in == ["store.py"]


_ALONE_SCRIPT = """
import importlib, json, pkgutil, sys, time
from pathlib import Path
import moyena.memory
from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import AnswerRecorded, MemorySettings, MemoryState, RecallQuery
from moyena.memory.retrieval import Purpose, RetrievalQuery, StructuredRetriever, render_lines
from moyena.memory.service import MemoryService
import datetime as dt

for found in pkgutil.iter_modules(moyena.memory.__path__):
    importlib.import_module("moyena.memory." + found.name)

posted = []
service = MemoryService(
    Path(sys.argv[1]) / "memory",
    settings=MemorySettings(enabled=True, answers=True, activity=True, apps=True),
    post=posted.append,
)

def until(done):
    deadline = time.monotonic() + 20
    while not done():
        while posted:
            posted.pop(0)()
        assert time.monotonic() < deadline
        time.sleep(0.002)

service.start()
until(lambda: service.needs_consent)
agreed = []
service.grant_consent(answers=True, activity=True, apps=True, on_done=agreed.append)
until(lambda: agreed)
now = int(time.time())
offset = -300
service.submit(AnswerRecorded(
    Span(now, now, offset, memory_day(now, offset)), thread_id=7, kind="suggest_break",
    topic="break", started_by="moyena", reply="take_break", mode="balanced", policy_version=1,
))
service.flush()
got = []
retriever = StructuredRetriever(service, now=time.monotonic, utc_offset_min=lambda: offset)
when = dt.datetime.fromtimestamp(now, dt.timezone(dt.timedelta(minutes=offset)))
until(lambda: service.stats()["commits"] >= 2)
asked = RetrievalQuery(Purpose.CHAT, None, when)
retriever.context_for(asked, deadline_s=5.0, on_context=got.append)
until(lambda: got)
lines = render_lines(got[0])
service.close()
unwanted = %r
print("RESULT " + json.dumps({
    "state": agreed,
    "lines": list(lines),
    "unwanted": sorted(name for name in sys.modules if name.startswith(unwanted)),
    "moyena": sorted(name for name in sys.modules if name.startswith("moyena.")
                     and not name.startswith("moyena.memory")),
}))
"""


def test_memory_alone_records_and_recalls_with_no_camera_model_or_qt_code_loaded(
    tmp_path: Path,
) -> None:
    """The whole package in a process of its own: turned on, an answer
    stored and handed back by the retriever, and nothing of perception, the
    camera, a model or Qt was ever imported to do it."""
    done = subprocess.run(
        [sys.executable, "-c", _ALONE_SCRIPT % (NOT_FOR_MEMORY,), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line.removeprefix("RESULT "))
    assert out["state"] == [True]
    assert any("take break" in text for text in out["lines"]), out["lines"]
    assert out["unwanted"] == []


def test_in_the_app_memory_works_with_the_camera_off_and_no_model_file(desk: Desk) -> None:
    # No model for the camera either: the settings point at a file that is not there.
    defaults = cfg.Config()
    nowhere = replace(defaults.perception, model_path=str(desk.folder / "no-such-model.task"))
    cfg.save(replace(defaults, perception=nowhere), desk.config_path)
    app = desk.launch()
    assert not app.perception.enabled and not app.perception.running
    assert app.perception.camera_state is CameraState.DISABLED
    assert not cfg.model_path(app.config.perception).exists()
    assert not any(name.split(".")[0] in LANGUAGE_MODEL_CODE for name in sys.modules)
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    desk.switch(app, EDITOR_APP)
    desk.use(app, 120)
    reply = click_an_answer(app)
    desk.quit(app)
    desk.clock.sleep(20 * HOUR_S)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 2)
    desk.settle(app)
    assert app.perception.camera_state is CameraState.DISABLED
    lines = render_lines(context_now(desk, app))
    assert any(reply.replace("_", " ") in line for line in lines), lines
    assert any("Yesterday" in line and "active" in line for line in lines), lines
    assert not any(name.split(".")[0] in LANGUAGE_MODEL_CODE for name in sys.modules)


# -- 10. The file cannot be read at launch ----------------------------------------------


@contextmanager
def the_file_held_by_another_process(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, *, never_for: Topic | None
) -> Iterator[MoyenaApp]:
    """Day one: memory on, App Awareness on with the canary private (both in
    config.toml), and "never" stated to memory, for one topic or for
    everything. The next morning Moyena is launched while another process
    holds the file, so that it cannot be read; the app is handed over as
    launched, and the file is let go at the end. The service tries again on
    its own clock, which is the real one: its first retry is brought forward
    from five seconds so that the test sees retries fail, and one succeed."""
    from moyena.memory import service as sv  # noqa: PLC0415
    from moyena.memory import store as st  # noqa: PLC0415

    desk.she_speaks_soon()
    app = desk.launch()
    app.toggle_awareness()
    app._add_listed_app("private", CANARY)
    desk.turn_on(app)
    recorder = app._preference_recorder
    assert recorder is not None
    if never_for is None:
        assert recorder.state("global", "frequency", "never", "menu")
    else:
        assert recorder.state("topic", "frequency", "never", "menu", topic=never_for)
    desk.quit(app)

    monkeypatch.setattr(st, "BUSY_TIMEOUT_MS", 50)
    monkeypatch.setattr(sv, "RETRY_FIRST_S", 0.05)
    holder = sqlite3.connect(desk.file)
    holder.execute("BEGIN EXCLUSIVE")
    desk.clock.sleep(20 * HOUR_S)
    try:
        app = desk.launch()  # it starts all the same
        desk.settle(app)
        yield app
    finally:
        holder.rollback()
        holder.close()


def test_a_file_that_cannot_be_read_at_launch_keeps_her_back_and_the_window_says_so(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from moyena.memory import service as sv  # noqa: PLC0415

    with the_file_held_by_another_process(desk, monkeypatch, never_for=Topic.COMPANION_CHAT) as app:
        service, gate = app.memory_service, app._recall_gate
        assert service is not None and gate is not None
        assert not service.preferences_loaded and service.state is MemoryState.PAUSED
        assert dict(service.stated_preferences) == {}  # unknown, which is not "none"

        # What config.toml says is in force as on any day.
        assert app.config.companion.check_in_minutes == 5
        assert app.config.memory.enabled and app.config.awareness.enabled
        assert app.state.awareness_active
        desk.switch(app, CANARY_APP)
        desk.use(app, 3)
        assert "zzcanary" not in held_in_ram(app, desk.clock.mono)
        desk.switch(app, EDITOR_APP)

        # Every topic is held, for as long as it takes: a "never" for everything
        # may be in the file, and not knowing is not "no preference".
        policy = app.state.policy
        assert policy._proactive_gate == gate.blocks
        desk.use(app, 900)
        desk.settle(app)
        tries = [r for r in caplog.records if "could not be opened" in r.getMessage()]
        assert len(tries) >= 2  # it was tried again, and failed again
        assert not service.preferences_loaded
        later = desk.clock.mono + 10 * HOUR_S
        for topic in Topic:
            assert gate.blocks(topic, later)
        for topic in COMPANION_TOPICS:
            assert policy._stated_hold(topic, later)
        assert not any(topic in COMPANION_TOPICS for topic in desk.decided)
        assert Topic.CHECK_IN_ACTIVE not in desk.decided  # nothing of her own, while unknown

        # She still answers when spoken to, and a setting still changes and is saved.
        until_quiet(desk, app)
        click_an_answer(app)
        app.toggle_quiet()
        assert cfg.load(desk.config_path).companion.quiet_mode is True
        app.toggle_quiet()

        # The Memory window says what is wrong, in its fixed words.
        app.show_memory_window()
        window = app.memory_window
        assert window is not None
        desk.settle(app)
        shown_notices = window.notices_label.text()
        assert sv.NOTICE_UNAVAILABLE in shown_notices
        assert sv.NOTICE_PREFERENCES_UNKNOWN in shown_notices
        window.close()

    # The file can be read again: the next retry loads what was stated, and it holds.
    deadline = time.perf_counter() + WAIT_S
    while not service.preferences_loaded:
        desk.use(app, 1)
        desk.settle(app)
        assert time.perf_counter() < deadline, "the file was never tried again"
    assert service.preferences_loaded and service.state is MemoryState.ON
    assert dict(service.stated_preferences) == {
        PreferenceKey("topic", "frequency", "companion_chat"): "never"
    }
    assert gate.forbids(Topic.COMPANION_CHAT) and not gate.forbids(Topic.COMPANION_PLAY)
    assert sv.NOTICE_UNAVAILABLE not in app._memory_notices()
    assert count(desk.file, "preference") == 1  # nothing was lost or replaced


def test_never_for_everything_holds_every_bubble_of_her_own_while_the_file_cannot_be_read(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    with the_file_held_by_another_process(desk, monkeypatch, never_for=None) as app:
        service = app.memory_service
        assert service is not None and not service.preferences_loaded
        desk.use(app, 900)
        assert not service.preferences_loaded
        # Read, the preference forbids every topic; unread, it must not forbid fewer.
        assert desk.decided == []


# -- 11b. What she recalls from earlier days, in "What Moyena knows" (2C) ----------------


def open_panel(app: MoyenaApp) -> KnowsPanel:
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None and panel.isVisible()
    return panel


def earlier_days(desk: Desk, app: MoyenaApp) -> str:
    """The lines of the panel's group "From earlier days", once memory has
    answered. Memory has fifty real milliseconds for an answer; one that
    missed them is asked for again, as the open panel does every minute."""
    panel = app.knows_panel
    assert panel is not None and panel.isVisible()
    deadline = time.perf_counter() + WAIT_S
    while True:
        desk.settle(app)
        text = panel.recall_label.text()
        if text and text != RECALL_FAILED:
            return text
        assert time.perf_counter() < deadline, "the panel never got its lines"
        if text == RECALL_FAILED:
            panel._recall_timer.timeout.emit()
        time.sleep(0.005)


def a_day_and_the_next_morning(desk: Desk) -> tuple[MoyenaApp, str]:
    """Day one, with memory and Apps on and the canary private: Editor in
    front for five minutes, the canary for two, Editor for three more, and
    one answer clicked. A quit, and the launch of the next morning."""
    app = desk.launch()
    app.ask_memory_turn_off = lambda: False  # "keep what is stored"
    app.toggle_awareness()
    app._add_listed_app("private", CANARY)
    desk.turn_on(app, apps=True)
    for seen, seconds in ((EDITOR_APP, 300), (CANARY_APP, 120), (EDITOR_APP, 180)):
        desk.switch(app, seen)
        desk.use(app, seconds)
    reply = click_an_answer(app)
    desk.quit(app)

    desk.clock.sleep(20 * HOUR_S)
    assert desk.clock.day() == NEXT_DAY
    app = desk.launch()
    app.ask_memory_turn_off = lambda: False
    desk.settle(app)
    desk.use(app, 2)  # the first seconds of the new day: yesterday is summarised
    desk.settle(app)
    # The canary's two minutes are in no figure.
    assert rows(
        desk.file,
        "SELECT active_s, sittings, longest_sitting_s, answered FROM day_summary WHERE day = ?",
        (DAY,),
    ) == [(478, 2, 299, 1)]
    return app, reply


def lines_of_yesterday(reply: str) -> list[str]:
    """What the panel shows on day two of ``a_day_and_the_next_morning``."""
    return [
        f"• Yesterday you chose '{reply.replace('_', ' ')}' (conversation). (Seen)",
        "• Yesterday: about 8 min active. (Estimated)",
        "• Yesterday: longest session about 5 min. (Estimated)",
        "• Yesterday: about 2 sessions. (Estimated)",
        "• Yesterday: about 8 min with code apps in front. (Estimated)",
    ]


def test_the_next_day_the_panel_shows_yesterday_until_that_day_is_deleted_in_the_memory_window(
    desk: Desk, every_log_record: EveryRecord
) -> None:
    app, reply = a_day_and_the_next_morning(desk)
    panel = open_panel(app)
    assert panel.recall_shown and panel.recall_label.text() == ""  # opening waited for nothing
    lines = earlier_days(desk, app).split("\n")
    assert lines == lines_of_yesterday(reply)
    shown = panel.text()
    assert RECALL_TITLE in shown and RECALL_NOTE in shown
    # Apps is on and the canary was in front for two minutes: no app is in a line.
    group = "\n".join(part.text() for part in panel._recall_group).lower()
    for word in ("zzcanary", "editor", "com.example", "one app"):
        assert word not in group
    assert "zzcanary" not in shown.lower()

    # Yesterday is deleted in the Memory window, with the panel left open.
    app.show_memory_window()
    window = app.memory_window
    assert window is not None
    desk.settle(app)
    assert panel.recall_label.text().split("\n") == lines
    window._delete_day_of("day_summary", {"day": DAY})
    assert panel.recall_label.text() == ""  # gone before the delete is confirmed
    assert window.status.text() == DELETING
    assert earlier_days(desk, app) == RECALL_NONE
    assert window.status.text() == DELETED
    for line in lines:
        assert line not in panel.text()
    window.close()
    panel.refresh()
    assert panel.recall_label.text() == RECALL_NONE

    desk.quit(app)
    assert count(desk.file, "day_summary", "day = ?", (DAY,)) == 0
    assert count(desk.file, "interaction") == 0
    app = desk.launch()
    desk.settle(app)
    panel = open_panel(app)
    # What the file still holds is this morning's two seconds, stored at the quit.
    # Today belongs to the panel's other groups: nothing of it is listed here.
    assert earlier_days(desk, app) == "Nothing from earlier days yet."
    assert "Yesterday" not in panel.text() and reply.replace("_", " ") not in panel.text()

    # None of it was logged: not a line, and not what a line was made from.
    said = [line.removeprefix("• ").rsplit(" (", 1)[0].lower() for line in lines]
    # The answer by its identifier only when that is more than one plain word.
    chosen = (reply, reply.replace("_", " ")) if "_" in reply else ()
    for _logger, text in every_log_record.texts:
        low = text.lower()
        for secret in (*said, *chosen, "8 min", "yesterday"):
            assert secret not in low, text


def test_the_recalled_lines_go_when_memory_is_turned_off_and_return_when_it_is_on_again(
    desk: Desk,
) -> None:
    app, reply = a_day_and_the_next_morning(desk)
    panel = open_panel(app)
    lines = earlier_days(desk, app).split("\n")
    assert lines == lines_of_yesterday(reply)

    app.toggle_memory()  # the menu's switch: the Memory window asks, and is told "keep"
    assert not panel.recall_shown  # at once
    desk.settle(app)
    assert app.memory.state is MemoryState.PAUSED and not app.config.memory.enabled
    window = app.memory_window
    assert window is not None
    window.close()
    desk.settle(app)
    panel.refresh()
    panel._recall_timer.timeout.emit()  # a minute later: still nothing is asked or shown
    desk.settle(app)
    assert not panel.recall_shown and panel.recall_label.text() == ""
    for word in (RECALL_TITLE, RECALL_NOTE, "Yesterday"):
        assert word not in panel.text()
    assert count(desk.file, "day_summary", "day = ?", (DAY,)) == 1  # kept, and not on show

    desk.turn_on(app, apps=True)
    assert panel.recall_shown
    assert earlier_days(desk, app).split("\n") == lines


def test_a_file_that_cannot_be_read_says_so_in_the_panel_and_the_lines_come_when_it_can(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    with the_file_held_by_another_process(desk, monkeypatch, never_for=Topic.COMPANION_CHAT) as app:
        service = app.memory_service
        assert service is not None and service.state is MemoryState.PAUSED
        panel = open_panel(app)
        desk.settle(app)
        assert panel.recall_shown and panel.recall_label.text() == RECALL_FAILED
        desk.use(app, 5)
        panel.refresh()
        panel._recall_timer.timeout.emit()
        desk.settle(app)
        assert panel.recall_label.text() == RECALL_FAILED
        assert not service.preferences_loaded

    # The file can be read again: the panel, still open, gets its lines.
    deadline = time.perf_counter() + WAIT_S
    while not service.preferences_loaded:
        desk.use(app, 1)
        desk.settle(app)
        assert time.perf_counter() < deadline, "the file was never tried again"
    desk.use(app, 1)
    lines = earlier_days(desk, app).split("\n")
    assert lines[0] == "• You told me the frequency for 'companion chat': 'never'. (You said)"
    assert "zzcanary" not in panel.text().lower()


# -- 12. The budget in the app ----------------------------------------------------------


class SqliteWatch:
    """Notes the thread of every SQLite connection opened, and of every
    statement run or row fetched on one, while ``on``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.on = True
        self.opened: list[tuple[int, str, bool]] = []
        self.ran: set[int] = set()
        self.statements = 0
        watch = self
        real = sqlite3.connect

        class Cursor(sqlite3.Cursor):
            def execute(self, *args: Any, **more: Any) -> Any:
                watch.note()
                return super().execute(*args, **more)

            def executemany(self, *args: Any, **more: Any) -> Any:
                watch.note()
                return super().executemany(*args, **more)

            def executescript(self, *args: Any, **more: Any) -> Any:
                watch.note()
                return super().executescript(*args, **more)

            def fetchone(self) -> Any:
                watch.note()
                return super().fetchone()

            def fetchmany(self, *args: Any, **more: Any) -> Any:
                watch.note()
                return super().fetchmany(*args, **more)

            def fetchall(self) -> Any:
                watch.note()
                return super().fetchall()

        class Connection(sqlite3.Connection):
            def cursor(self, *args: Any, **more: Any) -> Any:
                watch.note()
                return super().cursor(Cursor)

            # The shortcuts make their cursor in C, past ``cursor`` above.
            def execute(self, *args: Any, **more: Any) -> Any:
                return self.cursor().execute(*args, **more)

            def executemany(self, *args: Any, **more: Any) -> Any:
                return self.cursor().executemany(*args, **more)

            def executescript(self, *args: Any, **more: Any) -> Any:
                return self.cursor().executescript(*args, **more)

            def commit(self) -> None:
                watch.note()
                super().commit()

            def close(self) -> None:
                watch.note()
                super().close()

        def connect(*args: Any, **more: Any) -> Any:
            if not watch.on:
                return real(*args, **more)
            thread = threading.current_thread()
            watch.opened.append(
                (thread.ident or 0, thread.name, bool(more.get("check_same_thread", True)))
            )
            more.setdefault("factory", Connection)
            return real(*args, **more)

        monkeypatch.setattr(sqlite3, "connect", connect)

    def note(self) -> None:
        if self.on:
            self.statements += 1
            self.ran.add(threading.get_ident())


def test_with_memory_on_no_sqlite_call_is_made_on_the_ui_thread(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole life of the file under the app, with every connection and
    statement watched: consent, activity, answers, a preference, the Memory
    window reading its pages, a delete, an app made private, an export, a
    quit, and a launch that recalls."""
    watch = SqliteWatch(monkeypatch)
    ui = threading.get_ident()

    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app, apps=True)
    for seen, seconds in ((EDITOR_APP, 100), (CANARY_APP, 90), (MAIL_APP, 70), (EDITOR_APP, 30)):
        desk.switch(app, seen)
        desk.use(app, seconds)
    click_an_answer(app)
    recorder = app._preference_recorder
    assert recorder is not None
    assert recorder.state("topic", "frequency", "less", "menu", topic=Topic.COMPANION_CHAT)
    desk.use(app, 320)  # past the five minutes that bring a flush by themselves
    desk.settle(app)
    app.show_memory_window()
    window = app.memory_window
    assert window is not None
    for tab in range(window.tabs.count()):
        window.tabs.setCurrentIndex(tab)
        desk.settle(app)
    window.delete_today()
    desk.settle(app)
    assert window.status.text() == DELETED
    window.close()
    desk.switch(app, MAIL_APP)
    desk.use(app, 80)
    desk.switch(app, EDITOR_APP)
    app._add_listed_app("private", MAIL)
    desk.settle(app)
    assert shown(desk, app)
    export = desk.folder / "watched.json"
    exported: list[bool] = []
    app.memory.export(export, exported.append)
    desk.settle(app)
    assert exported == [True]
    desk.quit(app)
    desk.clock.sleep(20 * HOUR_S)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 5)
    desk.settle(app)
    assert context_now(desk, app).facts
    desk.quit(app)
    watch.on = False

    assert len(watch.opened) >= 2 and watch.statements > 100  # the watch saw the work
    assert {name for _, name, _ in watch.opened} == {"moyena-memory"}
    assert all(same_thread for _, _, same_thread in watch.opened)  # and SQLite enforces it
    assert ui not in {ident for ident, _, _ in watch.opened}
    assert ui not in watch.ran
    assert watch.ran <= {ident for ident, _, _ in watch.opened}
    assert count(desk.file, "sitting") >= 1  # the file the work went to


TICKS = 300


def median_tick_seconds(desk: Desk, app: MoyenaApp) -> float:
    """The controller's tick, timed on the real clock over ``TICKS`` scripted
    seconds of the same use: the editor in front, input all the time, and an
    app switch every twenty seconds."""
    took: list[float] = []
    apps = (EDITOR_APP, MAIL_APP)
    for n in range(50 + TICKS):
        if n % 20 == 0:
            desk.switch(app, apps[(n // 20) % 2])
        desk.clock.advance(1.0)
        started = time.perf_counter()
        app.state.tick()
        ended = time.perf_counter()
        app.overlay.sync()
        if n >= 50:  # the first fifty warm the caches
            took.append(ended - started)
    return sorted(took)[len(took) // 2]


def test_a_tick_with_memory_on_costs_within_a_millisecond_of_one_with_memory_off(
    tmp_path: Path, clock: ScriptedClock
) -> None:
    def launched(folder: Path, *, memory: bool) -> tuple[Desk, MoyenaApp]:
        folder.mkdir()
        desk = Desk(folder, clock, Sensor())
        app = desk.launch()
        app.toggle_awareness()
        if memory:
            desk.turn_on(app, apps=True)
        return desk, app

    off_desk, off = launched(tmp_path / "off", memory=False)
    on_desk, on = launched(tmp_path / "on", memory=True)
    try:
        assert off.memory_service is None and on.memory.state is MemoryState.ON
        # Three rounds each, turn and turn about; the quietest of each is compared.
        offs, ons = [], []
        for _ in range(3):
            offs.append(median_tick_seconds(off_desk, off))
            ons.append(median_tick_seconds(on_desk, on))
        added = min(ons) - min(offs)
        assert added < 0.001, f"memory adds {added * 1e6:.0f} µs to the median tick"
        # Memory did record through it: sittings, and the stints of the switching.
        on_desk.flush(on)
        assert count(on_desk.file, "sitting") >= 1
        assert rows(on_desk.file, "SELECT SUM(stints) >= 40 FROM day_app") == [(1,)]
        assert not (tmp_path / "off" / "memory").exists()
    finally:
        off_desk.quit(off)
        on_desk.quit(on)


# -- The gaps: the date after a long absence, and the older reply counts ----------------


def test_after_a_long_absence_nothing_is_purged_until_the_date_is_confirmed_in_the_window(
    desk: Desk,
) -> None:
    from moyena.memory.service import NOTICE_CLOCK  # noqa: PLC0415

    app = desk.launch()
    app.toggle_awareness()
    desk.turn_on(app)
    app._apply_memory_settings(replace(app.config.memory, retain_activity_days=30), "memory_window")
    desk.use(app, 120)
    desk.quit(app)
    old = "started_at < ?", (NOON + DAY_S,)
    assert count(desk.file, "sitting", *old) == 1

    # Forty days on by this Mac's clock: past the thirty-day limit, and more
    # than a week since memory last wrote. The clock may be wrong.
    desk.clock.sleep(40 * DAY_S)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 3)
    desk.settle(app)
    assert count(desk.file, "sitting", *old) == 1  # nothing is removed for being old
    app.show_memory_window()
    window = app.memory_window
    assert window is not None
    desk.settle(app)
    assert NOTICE_CLOCK in window.notices_label.text()
    assert window.confirm_clock_button.isVisible()

    window.confirm_clock_button.click()  # "The date on this Mac is right"
    desk.settle(app)
    desk.use(app, 2)
    desk.settle(app)
    assert count(desk.file, "sitting", *old) == 0  # the purge that waited has run
    assert NOTICE_CLOCK not in window.notices_label.text()
    assert not window.confirm_clock_button.isVisible()
    window.close()


def reply_counts_file(desk: Desk) -> Path:
    """feedback.json as Milestone 1 left it: two accepted check-ins, a break
    put off, and one bubble nobody answered."""
    path = desk.folder / FEEDBACK_FILENAME
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.ACCEPTED)
    store.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.ACCEPTED)
    store.record_outcome(Topic.BREAK_FATIGUE, Outcome.SNOOZED)
    store.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.IGNORED)
    assert path.is_file()
    return path


BROUGHT_ALONG = [("break", "snoozed", 1), ("check_in_active", "accepted", 2)]


def older_counts(desk: Desk) -> list[tuple[object, ...]]:
    return rows(desk.file, "SELECT topic, outcome, count FROM legacy_reply_count ORDER BY 1, 2")


def test_reply_counts_brought_along_are_in_memory_once_and_the_file_goes_last(desk: Desk) -> None:
    path = reply_counts_file(desk)
    app = desk.launch()
    app._set_awareness("reply counts", feedback_store=True)
    desk.turn_on(app, import_counts=True)
    assert older_counts(desk) == BROUGHT_ALONG  # nothing of the unanswered bubble
    assert not path.exists()
    assert app.feedback_store.summary() == ()
    desk.quit(app)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 3)
    desk.settle(app)
    assert older_counts(desk) == BROUGHT_ALONG and not path.exists()


def test_an_import_cut_short_before_the_file_was_removed_is_finished_at_the_next_launch(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moyena.memory import legacy  # noqa: PLC0415

    path = reply_counts_file(desk)
    app = desk.launch()
    app._set_awareness("reply counts", feedback_store=True)
    # The kill comes after memory's commit and before feedback.json is removed.
    with monkeypatch.context() as killed:
        killed.setattr(legacy, "finish_import", lambda _path: False)
        desk.turn_on(app, import_counts=True)
        desk.quit(app)
    assert older_counts(desk) == BROUGHT_ALONG and path.is_file()

    app = desk.launch()
    desk.settle(app)
    desk.use(app, 3)
    desk.settle(app)
    # Counted once, in memory; the file that held the same counts is gone,
    # and the older store starts again from nothing.
    assert older_counts(desk) == BROUGHT_ALONG
    assert not path.exists()
    assert app.feedback_store.summary() == ()
    # Asking again, as a second "bring my reply counts along" would, adds nothing.
    service = app.memory_service
    assert service is not None
    app._import_reply_counts(service)
    desk.settle(app)
    assert older_counts(desk) == BROUGHT_ALONG


def test_a_second_import_of_a_file_still_on_disk_counts_nothing_twice(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moyena.memory import legacy  # noqa: PLC0415

    path = reply_counts_file(desk)
    app = desk.launch()
    app._set_awareness("reply counts", feedback_store=True)
    with monkeypatch.context() as killed:
        killed.setattr(legacy, "finish_import", lambda _path: False)
        desk.turn_on(app, import_counts=True)
    assert older_counts(desk) == BROUGHT_ALONG and path.is_file()
    service = app.memory_service
    assert service is not None
    app._import_reply_counts(service)  # in the same run, the file still there
    desk.settle(app)
    assert older_counts(desk) == BROUGHT_ALONG
    assert not path.exists()  # and this time the removal went through


def test_reply_counts_gathered_after_an_import_are_left_alone_at_launch(desk: Desk) -> None:
    reply_counts_file(desk)
    app = desk.launch()
    app._set_awareness("reply counts", feedback_store=True)
    desk.turn_on(app, import_counts=True)
    desk.quit(app)
    # A file that is not the one imported: other counts, written since.
    path = desk.folder / FEEDBACK_FILENAME
    later = FeedbackStore(path, enabled=True)
    later.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.DECLINED)
    before = path.read_bytes()

    app = desk.launch()
    desk.settle(app)
    desk.use(app, 3)
    desk.settle(app)
    assert path.read_bytes() == before
    assert older_counts(desk) == BROUGHT_ALONG


def test_reply_counts_not_brought_along_stay_where_they_are(desk: Desk) -> None:
    path = reply_counts_file(desk)
    before = path.read_bytes()
    app = desk.launch()
    app._set_awareness("reply counts", feedback_store=True)
    desk.turn_on(app, import_counts=False)
    desk.quit(app)
    app = desk.launch()
    desk.settle(app)
    desk.use(app, 3)
    desk.settle(app)
    assert path.read_bytes() == before and older_counts(desk) == []


# -- What her answers taught her, across a restart -------------------------------------


def a_moment_bubble(app: MoyenaApp, topic: Topic, moment: Moment) -> int:
    """A bubble of her own about a moment, on screen: the request as the
    policy issues it for one, accepted and shown by the character."""
    policy = app.state.policy
    now = time.monotonic()
    request = policy.interactions.issue(
        InteractionKind.CONTEXT,
        "a natural moment to talk",
        (f"moment:{moment.value}", now),
        now,
        60.0,
        topic=topic.value,
    )
    assert policy.acknowledge(request.id, InteractionOutcome.ACCEPTED, now)
    assert policy.acknowledge(request.id, InteractionOutcome.DISPLAYED, now)
    return request.id


def answer_a_moment(app: MoyenaApp, topic: Topic, moment: Moment, reply: Reply) -> None:
    """The user clicks ``reply`` on a moment's bubble: the policy's own path
    for an answer, which learns from it and hands it to its feedback sink."""
    request_id = a_moment_bubble(app, topic, moment)
    policy = app.state.policy
    now = time.monotonic()
    assert policy.acknowledge(request_id, InteractionOutcome.ANSWERED, now)
    assert policy.feedback(request_id, reply, now)


def close_a_moment(app: MoyenaApp, topic: Topic, moment: Moment) -> None:
    """The user closes a moment's bubble with a click on its words."""
    request_id = a_moment_bubble(app, topic, moment)
    assert app.state.policy.acknowledge(request_id, InteractionOutcome.DISMISSED, time.monotonic())


def weight(app: MoyenaApp, topic: Topic) -> float:
    return app.state.policy.preference_weight(topic)


def taken_up(times: int) -> object:
    return pytest.approx(1.0 + WEIGHT_STEP * times)


def the_next_launch(desk: Desk, app: MoyenaApp, *, hours: int = 0) -> MoyenaApp:
    """A quit and the launch after it, up to the first seconds: memory has
    been read and has answered what the launch asked of it."""
    desk.quit(app)
    if hours:
        desk.clock.sleep(hours * HOUR_S)
    app = desk.launch()
    # Nothing is known before memory has answered: no guess is seeded.
    assert all(weight(app, topic) == 1.0 for topic in Topic)
    desk.settle(app)
    desk.use(app, 2)
    desk.settle(app)
    return app


def test_what_her_answers_taught_her_is_there_after_a_restart_until_that_day_is_deleted(
    desk: Desk,
) -> None:
    """Day one: a return to an app taken up three times, a switching moment
    closed unanswered. With memory on none of it goes to feedback.json, so
    memory is the only place the next launch can learn it from."""
    back, switching = Topic.MOMENT_RETURN, Topic.MOMENT_SWITCHING
    app = desk.launch()
    desk.turn_on(app)
    desk.use(app, 5)
    for reply in (Reply.SURE, Reply.LOOKING_FOR, Reply.REMIND_IN_A_BIT):
        answer_a_moment(app, back, Moment.RETURN_TO_APP, reply)
        desk.use(app, 2)
    close_a_moment(app, switching, Moment.FREQUENT_SWITCHING)
    desk.settle(app)
    # In the run itself she learns as she always did.
    assert weight(app, back) == taken_up(3) and weight(app, switching) == 1.0
    stored = rows(desk.file, "SELECT topic, reply FROM interaction ORDER BY interaction_id")
    assert stored == [(back.value, r) for r in ("sure", "looking_for", "remind_in_a_bit")]
    assert not (desk.folder / FEEDBACK_FILENAME).exists()

    app = the_next_launch(desk, app, hours=20)
    assert desk.clock.day() == NEXT_DAY
    assert weight(app, back) == taken_up(3)
    assert weight(app, back) > 1.0
    assert weight(app, switching) == 1.0  # closed, not answered: stored and counted nowhere
    for other in set(Topic) - {back}:
        assert weight(app, other) == 1.0

    # Day one is deleted in the Memory window.
    app.show_memory_window()
    window = app.memory_window
    assert window is not None
    desk.settle(app)
    window._delete_day_of("day_summary", {"day": DAY})
    assert weight(app, back) == 1.0  # at once, before the delete is confirmed
    assert window.status.text() == DELETING
    desk.settle(app)
    assert window.status.text() == DELETED
    assert count(desk.file, "interaction") == 0
    assert weight(app, back) == 1.0  # read again from what is left: nothing
    window.close()

    app = the_next_launch(desk, app)
    assert weight(app, back) == 1.0
    desk.quit(app)


def test_an_answer_of_today_survives_the_deletion_of_another_day(desk: Desk) -> None:
    """What is read again after a forget is what is left, not nothing."""
    back = Topic.MOMENT_RETURN
    app = desk.launch()
    desk.turn_on(app)
    desk.use(app, 5)
    answer_a_moment(app, back, Moment.RETURN_TO_APP, Reply.SURE)
    answer_a_moment(app, back, Moment.RETURN_TO_APP, Reply.SURE)
    desk.settle(app)
    app = the_next_launch(desk, app, hours=20)
    answer_a_moment(app, back, Moment.RETURN_TO_APP, Reply.SURE)
    desk.settle(app)
    assert weight(app, back) == taken_up(3)

    assert desk.forget(app, ForgetDay(DAY))
    assert weight(app, back) == taken_up(1)
    app = the_next_launch(desk, app)
    assert weight(app, back) == taken_up(1)
    desk.quit(app)


def test_reply_counts_brought_along_seed_her_after_a_restart_until_they_are_deleted(
    desk: Desk,
) -> None:
    back, switching = Topic.MOMENT_RETURN, Topic.MOMENT_SWITCHING
    path = desk.folder / FEEDBACK_FILENAME
    store = FeedbackStore(path, enabled=True)
    for outcome, times in ((Outcome.ACCEPTED, 2), (Outcome.SNOOZED, 1)):
        for _ in range(times):
            store.record_outcome(back, outcome)
    for outcome in (Outcome.DECLINED, Outcome.DISMISSED, Outcome.IGNORED, Outcome.IGNORED):
        store.record_outcome(switching, outcome)

    app = desk.launch()
    app._set_awareness("reply counts", feedback_store=True)
    assert weight(app, back) == taken_up(3)  # Milestone 1: seeded from the file
    desk.turn_on(app, import_counts=True)
    assert not path.exists()
    desk.use(app, 2)
    desk.settle(app)
    assert weight(app, back) == taken_up(3)  # counted once, wherever it is kept

    app = the_next_launch(desk, app, hours=20)
    assert weight(app, back) == taken_up(3)
    assert weight(app, switching) == 1.0

    # "Delete reply counts" in What Moyena knows.
    panel = open_panel(app)
    panel.delete_button.click()
    assert weight(app, back) == 1.0  # at once
    desk.settle(app)
    assert panel.status.text() == REPLY_COUNTS_DELETED
    assert older_counts(desk) == []
    assert weight(app, back) == 1.0
    panel.close()

    app = the_next_launch(desk, app)
    assert weight(app, back) == 1.0
    desk.quit(app)


def test_turned_off_and_kept_she_no_longer_orders_by_what_memory_holds(desk: Desk) -> None:
    back = Topic.MOMENT_RETURN
    app = desk.launch()
    app.ask_memory_turn_off = lambda: False  # "keep what is stored"
    desk.turn_on(app)
    desk.use(app, 5)
    answer_a_moment(app, back, Moment.RETURN_TO_APP, Reply.SURE)
    desk.settle(app)
    app = the_next_launch(desk, app, hours=20)
    app.ask_memory_turn_off = lambda: False
    assert weight(app, back) == taken_up(1)

    switch = app.menu.memory_action
    assert switch is not None
    switch.trigger()
    desk.settle(app)
    assert app.memory.state is MemoryState.PAUSED and not app.config.memory.enabled
    assert weight(app, back) == 1.0
    assert count(desk.file, "interaction") == 1  # kept, and not used

    app = the_next_launch(desk, app)
    assert weight(app, back) == 1.0
    desk.quit(app)


# -- The demonstration for the completion report ----------------------------------------


def test_the_demo_runs_from_off_by_default_to_no_file_left() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "memory_demo.py"
    done = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=300,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    said = done.stdout
    for expected in (
        "state: off; memory folder: does not exist;",
        "memory thread: none; sqlite3 loaded: no",
        "state: on; file mode 600, folder mode",
        "3 answers, 3 apps",
        "Yesterday: about 4",  # 48 minutes, give or take a bubble she closed first
        "its identifier in the file's bytes: 0 times",
        "confirmed by memory: yes",
        'the Memory window says: "Deleted."',
        "memory file: does not exist; left in the memory folder: nothing",
        "after 30 s more and a quit, memory file: does not exist",
        "longest unit on the memory thread",
    ):
        assert expected in said, (expected, said[-3000:])
    taken_out = re.search(r"\((\d+) s taken out\)", said)
    assert taken_out is not None and int(taken_out.group(1)) >= 600  # the ten minutes in Notes
    # Synthetic apps only, and nothing of the folder it ran in.
    assert "com.example.notes" in said and "/tmp" not in said and str(Path.home()) not in said
