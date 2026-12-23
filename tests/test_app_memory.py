"""Milestone 2: persistent memory wired into the running app.

A small fake stands in for the memory service: it keeps every call in order
and answers when the test tells it to. With memory off the app must build no
service at all, so most tests start from a factory that has built nothing.
The canaries "ZZCANARY App" and com.zzcanary.app must never reach a log.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication

from moyena import config as cfg
from moyena.app import (
    MEMORY_FILENAME,
    MEMORY_UNAVAILABLE,
    POLICY_VERSION,
    RECALL_VIEW_DEADLINE_S,
    SEED_NOT_READ,
    MoyenaApp,
    _memory_days,
    _utc_offset_min,
    create_qt_app,
)
from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
)
from moyena.character.interactions import InteractionKind
from moyena.core.events import CharacterState
from moyena.dialogue.catalogue import MEMORY_OFFER, REPLY_LABELS
from moyena.dialogue.feedback import Outcome, QuietAppRequested, Reply
from moyena.dialogue.feedback_store import FILENAME as FEEDBACK_FILENAME
from moyena.dialogue.feedback_store import FeedbackStore
from moyena.memory.contract import (
    AnswerRecorded,
    AppUsageQuery,
    Category,
    DaySummaryQuery,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetLegacyCounts,
    ForgetRange,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    MemoryEvent,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    OnDone,
    OnResult,
    PreferenceKey,
    PreferencesQuery,
    QueryResult,
    RecallQuery,
    RecentAnswersQuery,
    SettingChanged,
    TablePageQuery,
)
from moyena.memory.vocab import TOPICS
from moyena.state.activity import ActivitySample
from moyena.state.policy import WEIGHT_STEP
from moyena.state.schema import MOMENT_TOPICS, BehaviourDecision, DecisionKind, Topic
from moyena.ui.knows_memory import date_words
from moyena.ui.knows_panel import (
    CLEAR,
    CLEARED,
    FOOTNOTE,
    RECALL_ASK_MS,
    RECALL_FAILED,
    RECALL_NONE,
    REMEMBER_TITLE,
    KnowsPanel,
)
from moyena.ui.knows_panel import DELETED as REPLY_COUNTS_DELETED
from moyena.ui.knows_words import MEMORY_OFF, MEMORY_OFF_KEPT
from moyena.ui.memory_consent import DECLINED, ConsentResult
from moyena.ui.memory_window import (
    AWARENESS_EXPLANATION_MEMORY,
    DELETED,
    DELETING,
    KNOWS_CLEAR_NOT_CONFIRMED,
    KNOWS_CLEAR_WITH_MEMORY,
    KNOWS_CLEARED_WITH_MEMORY,
    KNOWS_CLEARING,
    KNOWS_FOOTNOTE_ACTIVITY,
    KNOWS_FOOTNOTE_ANSWERS,
    TURNED_OFF_KEPT,
)
from moyena.ui.tray import (
    AWARENESS_EXPLANATION,
    MEMORY_NOT_RECORDING_STATUS,
    MEMORY_STATUS,
    awareness_explanation,
)

CANARY_ID = "com.zzcanary.app"
CANARY_NAME = "ZZCANARY App"
OTHER_ID = "org.example.editor"

# What the policy's learned ordering is read from, once memory can be read:
# the answers of each moment topic, and the reply counts brought along.
SEED_QUERIES: list[type] = [RecentAnswersQuery] * len(MOMENT_TOPICS) + [TablePageQuery]

Call = tuple[object, ...]


def identity(bundle_id: str = CANARY_ID, name: str = CANARY_NAME) -> AppIdentity:
    return AppIdentity.create(bundle_id, name, AppCategory.OTHER)


class FakeSensor:
    """Reports ``app``; a private app is reported without its identity."""

    def __init__(self) -> None:
        self.settings = AwarenessSettings()
        self.app: AppIdentity | None = identity()

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        if not self.settings.enabled:
            raise AssertionError("the sensor was read while App Awareness was off")
        app = self.app
        if app is not None and app.bundle_id.casefold() in {
            b.casefold() for b in self.settings.private_apps
        }:
            app = PRIVATE_APP
        return ForegroundObservation(at, app, source)


class FakeActivity:
    idle_available = True
    lock_available = True

    def sample(self) -> ActivitySample:
        return ActivitySample(time.monotonic(), 0.0, False)


class FakeService:
    """The memory service as SERVICE_API.md describes it, with no file and no
    thread: every call is kept in ``calls``, in order, and the answers that
    the real one would post are given by the test (``finish_*``)."""

    def __init__(
        self,
        folder: Path,
        *,
        settings: MemorySettings,
        post: Callable[[Callable[[], None]], None],
        private_apps: Collection[str],
        consented: bool,
        kept: bool,
    ) -> None:
        self.folder = folder
        self.settings = settings
        self.post = post
        self.private_apps = tuple(private_apps)
        self.consented = consented  # the file holds the user's consent
        self.kept = kept or consented  # there is a file
        self.state = MemoryState.OFF
        self.generation = 1
        self.preferences_loaded = True
        self.stated: dict[PreferenceKey, str] = {}
        self.calls: list[Call] = []
        self.submitted: list[MemoryEvent] = []
        self.listeners: list[Callable[[ForgetScope], None]] = []
        self.consent_done: Callable[[bool], None] | None = None
        self.forget_done: list[OnDone | None] = []
        self.import_done: Callable[[bool], None] | None = None
        self.queries: list[MemoryQuery] = []
        self.waiting: list[tuple[MemoryQuery, OnResult, float]] = []
        self.on_close: Callable[[], None] = lambda: None

    # -- beyond the port -------------------------------------------------------

    @property
    def needs_consent(self) -> bool:
        return not self.consented

    @property
    def file_path(self) -> Path:
        return self.folder / MEMORY_FILENAME

    def _settle(self) -> None:
        if self.settings.enabled and self.consented:
            self.state = MemoryState.ON
        else:
            self.state = MemoryState.PAUSED if self.kept else MemoryState.OFF

    def start(self) -> None:
        self.calls.append(("start",))
        self._settle()

    def grant_consent(
        self,
        *,
        answers: bool,
        activity: bool,
        apps: bool,
        on_done: Callable[[bool], None] | None = None,
    ) -> None:
        self.calls.append(("grant_consent", answers, activity, apps))
        self._granted = (answers, activity, apps)
        self.consent_done = on_done

    def finish_consent(self, ok: bool = True) -> None:
        """The file answered the consent, as the real service would post it."""
        done, self.consent_done = self.consent_done, None
        if ok:
            answers, activity, apps = self._granted
            self.consented = self.kept = True
            self.settings = replace(
                self.settings, enabled=True, answers=answers, activity=activity, apps=apps
            )
            self._settle()
        assert done is not None
        done(ok)

    def set_settings(self, settings: MemorySettings) -> None:
        self.calls.append(("set_settings", settings))
        self.settings = settings
        self._settle()

    def hold_open(self) -> None:
        self.calls.append(("hold_open",))

    def release(self) -> None:
        self.calls.append(("release",))

    def notices(self) -> tuple[str, ...]:
        return ()

    def import_legacy_counts(
        self, rows: Sequence[tuple[str, str, int]], on_done: Callable[[bool], None]
    ) -> None:
        self.calls.append(("import_legacy_counts", tuple(rows)))
        self.import_done = on_done

    # -- the port --------------------------------------------------------------

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        return self.stated

    def submit(self, event: MemoryEvent) -> None:
        self.calls.append(("submit", type(event).__name__))
        self.submitted.append(event)

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        for listener in list(self.listeners):
            listener(scope)
        self.calls.append(("forget", scope))
        self.forget_done.append(on_done)
        if isinstance(scope, ForgetEverything):
            self.consented = self.kept = False
            self.generation += 1
            self.state = MemoryState.OFF

    def finish_forget(self, ok: bool = True) -> None:
        done = self.forget_done.pop(0)
        if done is not None:
            done(ok)

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        self.calls.append(("sync_private_apps", tuple(sorted(bundle_ids))))

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        self.listeners.append(listener)

    def tick(self, wall: float, monotonic: float) -> None:
        return None

    def flush(self) -> None:
        self.calls.append(("flush",))

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        self.queries.append(query)
        self.waiting.append((query, on_result, deadline_s))

    def answer_waiting(
        self,
        rows: Callable[[MemoryQuery], Sequence[Mapping[str, object]]] = lambda _query: (),
        *,
        ok: bool = True,
        generation: int | None = None,
    ) -> list[MemoryQuery]:
        """Answer every query still waiting, as the real service would post
        it: with the rows ``rows`` gives for it, or as one that failed."""
        waiting, self.waiting = self.waiting, []
        for query, on_result, _deadline_s in waiting:
            on_result(
                QueryResult(
                    generation=self.generation if generation is None else generation,
                    rows=tuple(rows(query)) if ok else (),
                    ok=ok,
                )
            )
        return [query for query, _on_result, _deadline_s in waiting]

    def export(self, path: Path, on_done: OnDone) -> None:
        self.calls.append(("export", path))

    def close(self, timeout_s: float = 2.0) -> None:
        self.on_close()
        self.calls.append(("close", timeout_s))

    # -- for the tests ---------------------------------------------------------

    def named(self, name: str) -> list[Call]:
        return [call for call in self.calls if call[0] == name]

    def forgets(self) -> list[ForgetScope]:
        return [call[1] for call in self.calls if call[0] == "forget"]  # type: ignore[misc]


class Factory:
    """The app's ``memory_factory``: builds fakes and remembers them.
    ``consented``: the file on disk already holds the user's consent."""

    def __init__(self, *, consented: bool = False, kept: bool = False) -> None:
        self.consented = consented
        self.kept = kept
        self.built: list[FakeService] = []

    def __call__(
        self,
        folder: Path,
        *,
        settings: MemorySettings,
        post: Callable[[Callable[[], None]], None],
        private_apps: Collection[str],
    ) -> FakeService:
        service = FakeService(
            folder,
            settings=settings,
            post=post,
            private_apps=private_apps,
            consented=self.consented,
            kept=self.kept,
        )
        self.built.append(service)
        return service

    @property
    def service(self) -> FakeService:
        assert len(self.built) == 1
        return self.built[0]


@pytest.fixture
def sensor() -> FakeSensor:
    return FakeSensor()


@pytest.fixture
def factory() -> Factory:
    return Factory()


Build = Callable[[], MoyenaApp]


@pytest.fixture
def make_app(tmp_path: Path, sensor: FakeSensor, factory: Factory) -> Iterator[Build]:
    apps: list[MoyenaApp] = []

    def build() -> MoyenaApp:
        a = MoyenaApp(
            create_qt_app([]),
            tmp_path / "config.toml",
            app_sensor=sensor,
            activity_source=FakeActivity(),
            memory_factory=factory,
        )
        a.confirm_awareness = lambda _text: True
        a.tell_memory = lambda _text: None
        a.start()
        apps.append(a)
        return a

    yield build
    for a in apps:
        a.lifecycle.stop()


@pytest.fixture
def app(make_app: Build) -> MoyenaApp:
    return make_app()


def agree(
    app: MoyenaApp,
    *,
    answers: bool = True,
    activity: bool = True,
    apps: bool = False,
    import_counts: bool = False,
) -> None:
    """Answer the consent screen with "Turn memory on" and these choices."""
    app.ask_memory_consent = lambda: ConsentResult(
        accepted=True, answers=answers, activity=activity, apps=apps, import_counts=import_counts
    )
    app.toggle_memory()


def turn_memory_on(app: MoyenaApp, factory: Factory, **choices: bool) -> FakeService:
    agree(app, **choices)
    service = factory.service
    service.finish_consent(True)
    assert service.state is MemoryState.ON
    return service


def memory_switch(app: MoyenaApp) -> QAction:
    action = app.menu.memory_action
    assert action is not None
    return action


def memory_status(app: MoyenaApp) -> str:
    action = app.menu.memory_status_action
    assert action is not None
    return action.text()


def saved(tmp_path: Path) -> dict[str, object]:
    with (tmp_path / "config.toml").open("rb") as f:
        memory = tomllib.load(f)["memory"]
    assert isinstance(memory, dict)
    return memory


def settings_events(service: FakeService) -> list[tuple[str, str | None, str, str]]:
    return [
        (e.setting, e.old_value, e.new_value, e.source)
        for e in service.submitted
        if isinstance(e, SettingChanged)
    ]


def start_a_conversation(app: MoyenaApp) -> None:
    app._on_click()
    assert app.model.state is CharacterState.CONVERSING
    assert app.speech.spoken is not None and app.speech.spoken.replies


# -- off by default: nothing new happens -------------------------------------------

_OFF_SCRIPT = """
import json, sys, threading
from pathlib import Path
from moyena.app import MoyenaApp, create_qt_app

folder = Path(sys.argv[1])
app = MoyenaApp(create_qt_app([]), folder / "config.toml")
app.start()
for _ in range(3):
    app.state.tick()
app._refresh_menu()
app.show_knows_panel()
app.knows_panel._recall_timer.timeout.emit()  # a minute with the panel open
app.knows_panel.refresh()
banned = (
    "sqlite3", "_sqlite3", "moyena.memory.service", "moyena.memory.store",
    "moyena.memory.writer", "moyena.memory.answers", "moyena.memory.activity",
    "moyena.memory.recall", "moyena.memory.retrieval", "moyena.memory.legacy",
    "moyena.memory.seeding",
    "moyena.ui.memory_bridge", "moyena.ui.memory_consent", "moyena.ui.memory_window",
    "moyena.ui.knows_memory",
)
out = {
    "loaded": sorted(name for name in banned if name in sys.modules),
    "threads": [t.name for t in threading.enumerate() if "memory" in t.name.lower()],
    "service": app.memory_service is not None,
    "state": app.memory.state.value,
    "sink_is_store": app.state.policy.feedback_sink is app.feedback_store,
    "recorders": [
        app._answer_recorder is not None, app._preference_recorder is not None,
        app._sitting_recorder is not None, app._stint_recorder is not None,
        app._recall_gate is not None, app._stint_switch.target is not None,
        app.state._memory_port is not None, app.state._sitting is not None,
        app.state._recall_gate is not None,
    ],
    "menu": [app.menu.memory_status_action.text(), app.menu.memory_action.isChecked()],
    "earlier_days": [
        app._recall_view is not None, app.knows_panel.recall_shown,
        app.knows_panel.memory_section.text(),
    ],
}
app.lifecycle.stop()
out["files"] = sorted(p.name for p in folder.iterdir())
print("RESULT " + json.dumps(out))
"""


def test_with_memory_off_nothing_of_memory_is_built_loaded_or_written(tmp_path: Path) -> None:
    """A default config: no service, no recorder, no thread, no memory folder,
    and neither ``sqlite3`` nor the service, its store, the recorders or the
    memory windows are even imported."""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    done = subprocess.run(
        [sys.executable, "-c", _OFF_SCRIPT, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("RESULT "))
    out = json.loads(line.removeprefix("RESULT "))
    assert out["loaded"] == []
    assert out["threads"] == []
    assert out["service"] is False
    assert out["state"] == "off"
    assert out["sink_is_store"] is True
    assert out["recorders"] == [False] * 9
    assert out["menu"] == ["Memory: off", False]
    # The panel was opened: no retriever, and she says that she forgets.
    assert out["earlier_days"] == [False, False, MEMORY_OFF]
    assert "memory" not in out["files"]


def test_memory_starts_off_and_the_factory_is_never_asked(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    for _ in range(3):
        app.state.tick()
    app._refresh_menu()
    app.toggle_quiet()  # a setting changes: still nothing of memory
    app._add_listed_app("private", CANARY_ID)
    assert factory.built == []
    assert app.memory_service is None
    assert app.memory.state is MemoryState.OFF
    assert app.state.policy.feedback_sink is app.feedback_store
    assert not (tmp_path / "memory").exists()
    # The behaviour controller runs exactly as it does without memory.
    assert app.state._memory_port is None
    assert app.state._sitting is None and app.state._recall_gate is None
    assert app._stint_switch.target is None


# -- turning memory on: the consent screen -------------------------------------------


def test_declining_the_consent_screen_changes_nothing(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    before = (tmp_path / "config.toml").read_bytes() if (tmp_path / "config.toml").exists() else b""
    asked: list[int] = []

    def decline() -> ConsentResult:
        asked.append(1)
        return DECLINED

    app.ask_memory_consent = decline
    memory_switch(app).trigger()
    assert asked == [1]
    assert factory.built == []
    assert app.memory_service is None
    assert not app.config.memory.enabled
    after = (tmp_path / "config.toml").read_bytes() if (tmp_path / "config.toml").exists() else b""
    assert after == before
    assert not memory_switch(app).isChecked()
    assert memory_status(app) == MEMORY_STATUS[MemoryState.OFF]
    assert not (tmp_path / "memory").exists()


def test_agreeing_grants_the_consent_with_the_three_choices_and_saves_them(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    app._add_listed_app("private", OTHER_ID)
    agree(app, answers=True, activity=False, apps=True)
    service = factory.service
    assert service.folder == cfg.memory_dir(tmp_path / "config.toml")
    assert service.private_apps == (OTHER_ID,)
    assert not service.settings.enabled  # built before anything was agreed to
    assert service.calls == [
        ("start",),
        ("sync_private_apps", (OTHER_ID,)),
        ("grant_consent", True, False, True),
    ]
    memory = app.config.memory
    assert (memory.enabled, memory.answers, memory.activity, memory.apps) == (
        True,
        True,
        False,
        True,
    )
    on_disk = saved(tmp_path)
    assert (on_disk["enabled"], on_disk["answers"], on_disk["activity"], on_disk["apps"]) == (
        True,
        True,
        False,
        True,
    )
    assert memory_switch(app).isChecked()

    service.finish_consent(True)
    assert service.calls[3] == ("set_settings", app.config.memory)
    assert ("memory_enabled", "off", "on", "menu") in settings_events(service)
    assert ("memory_apps", "off", "on", "menu") in settings_events(service)
    assert memory_status(app) == MEMORY_STATUS[MemoryState.ON]
    assert memory_switch(app).isChecked()


def test_a_consent_that_could_not_be_stored_leaves_memory_off(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    agree(app)
    service = factory.service
    service.finish_consent(False)
    assert not app.config.memory.enabled
    assert saved(tmp_path)["enabled"] is False
    ((_, told),) = service.named("set_settings")  # the service is told it is off again
    assert isinstance(told, MemorySettings) and not told.enabled
    assert service.submitted == []
    assert not memory_switch(app).isChecked()


def test_a_service_that_cannot_be_built_leaves_memory_off_and_says_so(
    tmp_path: Path, sensor: FakeSensor
) -> None:
    def broken(folder: Path, **_kw: object) -> FakeService:
        raise RuntimeError(f"cannot open {folder} for {CANARY_ID}")

    told: list[str] = []
    a = MoyenaApp(
        create_qt_app([]), tmp_path / "config.toml", app_sensor=sensor, memory_factory=broken
    )
    try:
        a.start()
        a.tell_memory = told.append
        agree(a)
        assert told == [MEMORY_UNAVAILABLE]
        assert not a.config.memory.enabled
        assert a.memory_service is None
        assert not memory_switch(a).isChecked()
    finally:
        a.lifecycle.stop()


def test_a_setting_edited_by_hand_is_not_consent(
    tmp_path: Path, make_app: Build, factory: Factory
) -> None:
    """``enabled = true`` in config.toml with no consent in the file: memory
    is not on, nothing is recorded or held back, and the menu still asks."""
    (tmp_path / "config.toml").write_text("[memory]\nenabled = true\n")
    app = make_app()
    service = factory.service
    assert service.calls[:2] == [("start",), ("sync_private_apps", ())]
    assert service.state is MemoryState.OFF
    app._refresh_menu()
    assert not memory_switch(app).isChecked()
    assert memory_status(app) == MEMORY_STATUS[MemoryState.OFF]
    assert not app._memory_settings_shown().enabled
    gate = app._recall_gate
    assert gate is not None and not gate.blocks(Topic.CHAT_PLAIN, time.monotonic())
    app.state.tick()
    assert service.queries == []
    asked: list[int] = []

    def decline() -> ConsentResult:
        asked.append(1)
        return DECLINED

    app.ask_memory_consent = decline
    memory_switch(app).trigger()
    assert asked == [1]
    assert service.named("grant_consent") == []


# -- launch with memory on -------------------------------------------------------------


def test_launch_with_memory_on_starts_the_service_and_sweeps_the_private_list_once(
    tmp_path: Path, make_app: Build, sensor: FakeSensor
) -> None:
    """The tracker names the whole private list at its first settings: that
    is one ``sync_private_apps``, not one delete for each app on the list."""
    (tmp_path / "config.toml").write_text(
        "[memory]\nenabled = true\napps = true\n"
        f'[awareness]\nenabled = true\nprivate_apps = ["{CANARY_ID}", "{OTHER_ID}", "a.b.c"]\n'
    )
    factory = Factory(consented=True)
    a = MoyenaApp(
        create_qt_app([]),
        tmp_path / "config.toml",
        app_sensor=sensor,
        activity_source=FakeActivity(),
        memory_factory=factory,
    )
    try:
        a.start()
        service = factory.service
        assert service.settings == a.config.memory
        assert service.calls[:2] == [
            ("start",),
            ("sync_private_apps", tuple(sorted(("a.b.c", CANARY_ID, OTHER_ID)))),
        ]
        assert service.forgets() == []
        assert service.state is MemoryState.ON
        # The controller was built with the three parts; the tracker's sink
        # is the stand-in, with the stint recorder behind it.
        assert a.state._memory_port is service
        assert a.state._sitting is a._sitting_recorder is not None
        assert a.state._recall_gate is a._recall_gate is not None
        assert a.state.tracker._sink is a._stint_switch
        assert a._stint_switch.target is a._stint_recorder is not None
        assert a.state.policy.feedback_sink is not a.feedback_store
        a._refresh_menu()
        assert memory_switch(a).isChecked()
        assert memory_status(a) == MEMORY_STATUS[MemoryState.ON]
        # The recall snapshot and what earlier answers taught the policy are
        # asked for once, when the preferences are in.
        a.state.tick()
        a.state.tick()
        assert [type(q) for q in service.queries] == [RecallQuery, *SEED_QUERIES]
    finally:
        a.lifecycle.stop()


def test_recall_waits_for_the_stated_preferences(tmp_path: Path, sensor: FakeSensor) -> None:
    (tmp_path / "config.toml").write_text("[memory]\nenabled = true\n")
    factory = Factory(consented=True)
    a = MoyenaApp(
        create_qt_app([]), tmp_path / "config.toml", app_sensor=sensor, memory_factory=factory
    )
    try:
        service = factory.service
        service.preferences_loaded = False
        a.start()
        a.state.tick()
        assert service.queries == []
        # Not knowing is not "no preference": a companion topic waits.
        gate = a.state._recall_gate
        assert gate is not None and gate is a._recall_gate
        assert gate.blocks(Topic.CHAT_PLAIN, time.monotonic())
        service.preferences_loaded = True
        a.state.tick()
        assert [type(q) for q in service.queries] == [RecallQuery, *SEED_QUERIES]
        assert not gate.blocks(Topic.CHAT_PLAIN, time.monotonic())
    finally:
        a.lifecycle.stop()


def test_a_kept_file_gets_a_service_at_launch_but_memory_stays_off(
    tmp_path: Path, sensor: FakeSensor
) -> None:
    """Memory turned off with "keep what is stored": the file still gets its
    private-app sweep and can be looked at; nothing is recorded."""
    folder = tmp_path / "memory"
    folder.mkdir()
    (folder / MEMORY_FILENAME).write_bytes(b"")
    (tmp_path / "config.toml").write_text(f'[awareness]\nprivate_apps = ["{CANARY_ID}"]\n')
    factory = Factory(consented=True)
    a = MoyenaApp(
        create_qt_app([]), tmp_path / "config.toml", app_sensor=sensor, memory_factory=factory
    )
    try:
        a.start()
        service = factory.service
        assert service.calls[:2] == [("start",), ("sync_private_apps", (CANARY_ID,))]
        assert service.state is MemoryState.PAUSED
        a._refresh_menu()
        assert not memory_switch(a).isChecked()
        assert memory_status(a) == MEMORY_STATUS[MemoryState.PAUSED]
        start_a_conversation(a)
        spoken = a.speech.spoken
        assert spoken is not None
        a.speech.bubble.replied.emit(spoken.replies[0])
        assert service.submitted == []
        # The kept file is ticked (its window's queries need their deadline);
        # nothing is sampled and no bubble is held for it.
        assert a.state._memory_port is service
        assert a.state._sitting is None and a.state._recall_gate is None
    finally:
        a.lifecycle.stop()


# -- the older reply counts -------------------------------------------------------------


def _counts_file(tmp_path: Path) -> Path:
    path = tmp_path / FEEDBACK_FILENAME
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.ACCEPTED)
    store.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.ACCEPTED)
    store.record_outcome(Topic.BREAK_FATIGUE, Outcome.SNOOZED)
    store.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.IGNORED)
    assert path.is_file()
    return path


def test_reply_counts_come_along_only_after_the_consent_and_the_file_goes_last(
    tmp_path: Path, make_app: Build, factory: Factory
) -> None:
    path = _counts_file(tmp_path)
    app = make_app()
    cleared: list[int] = []
    app.feedback_store.add_clear_listener(lambda: cleared.append(1))
    agree(app, import_counts=True)
    service = factory.service
    assert service.named("import_legacy_counts") == []  # not before the consent is stored
    service.finish_consent(True)
    # Stored topics, no camera topic, and nothing about unanswered bubbles.
    assert service.named("import_legacy_counts") == [
        ("import_legacy_counts", (("break", "snoozed", 1), ("check_in_active", "accepted", 2)))
    ]
    order = [call[0] for call in service.calls]
    assert order.index("grant_consent") < order.index("import_legacy_counts")
    assert path.is_file()  # still there: the copy is not confirmed yet
    assert service.import_done is not None
    service.import_done(True)
    assert not path.exists()
    assert cleared == []  # the user did not ask to forget anything


def test_reply_counts_stay_when_the_copy_is_not_confirmed(
    tmp_path: Path, make_app: Build, factory: Factory
) -> None:
    path = _counts_file(tmp_path)
    before = path.read_bytes()
    app = make_app()
    agree(app, import_counts=True)
    service = factory.service
    service.finish_consent(True)
    assert service.import_done is not None
    service.import_done(False)
    assert path.read_bytes() == before


def test_reply_counts_stay_when_the_box_was_not_ticked(
    tmp_path: Path, make_app: Build, factory: Factory
) -> None:
    path = _counts_file(tmp_path)
    before = path.read_bytes()
    app = make_app()
    service = turn_memory_on(app, factory)
    assert service.named("import_legacy_counts") == []
    assert path.read_bytes() == before


# -- the private list ---------------------------------------------------------------------


def test_every_change_of_the_private_list_is_synced_before_the_tracker_hears(
    app: MoyenaApp, factory: Factory
) -> None:
    service = turn_memory_on(app, factory, apps=True)
    apply = app.state.set_awareness

    def spied(settings: AwarenessSettings) -> list[int]:
        service.calls.append(("tracker told",))
        return apply(settings)

    app.state.set_awareness = spied  # type: ignore[method-assign]
    del service.calls[:]
    app._add_listed_app("private", CANARY_ID)
    names = [call[0] for call in service.calls]
    assert service.calls[0] == ("sync_private_apps", (CANARY_ID,))
    assert names.index("sync_private_apps") < names.index("tracker told")
    # The tracker then tells its sink of the one new app: one delete, after.
    forgets = service.forgets()
    assert [type(scope) for scope in forgets] == [ForgetApp]
    assert isinstance(forgets[0], ForgetApp) and forgets[0].bundle_id == CANARY_ID
    assert names.index("tracker told") < names.index("forget")

    del service.calls[:]
    app.remove_listed_app("private", CANARY_ID)
    assert service.named("sync_private_apps") == [("sync_private_apps", ())]
    del service.calls[:]
    app._add_listed_app("quiet", OTHER_ID)  # not the private list
    assert service.named("sync_private_apps") == []


# -- settings ---------------------------------------------------------------------------


def test_a_memory_setting_reaches_the_service_the_config_and_the_history(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:], service.submitted[:]
    wanted = replace(app.config.memory, apps=True, retain_answers_days=60)
    app._apply_memory_settings(wanted, "memory_window")
    assert service.named("set_settings") == [("set_settings", wanted)]
    assert app.config.memory == wanted
    assert saved(tmp_path)["apps"] is True and saved(tmp_path)["retain_answers_days"] == 60
    assert settings_events(service) == [
        ("memory_apps", "off", "on", "memory_window"),
        ("memory_retain_answers_days", "180", "60", "memory_window"),
    ]
    app._apply_memory_settings(wanted, "memory_window")  # no change: no call
    assert len(service.named("set_settings")) == 1


def test_settings_changed_elsewhere_go_into_the_history_with_how_they_were_said(
    app: MoyenaApp, factory: Factory
) -> None:
    service = turn_memory_on(app, factory)
    del service.submitted[:]
    app.toggle_quiet()
    app.set_check_ins("fewer")
    app.bus.publish(QuietAppRequested(app=identity()))
    app._add_listed_app("private", OTHER_ID)
    assert settings_events(service) == [
        ("quiet_mode", "off", "on", "menu"),
        ("check_ins", "normal", "fewer", "menu"),
        ("quiet_apps", None, "changed", "reply"),
        ("private_apps", None, "changed", "menu"),
    ]
    # An app list's change is recorded, never an app on it.
    assert CANARY_ID not in repr(service.submitted) and OTHER_ID not in repr(service.submitted)


def test_the_memory_window_can_not_turn_memory_on(app: MoyenaApp, factory: Factory) -> None:
    app._apply_memory_settings(MemorySettings(enabled=True), "memory_window")
    assert not app.config.memory.enabled
    assert factory.built == []


def test_turning_memory_on_and_off_later_reaches_the_controller(
    app: MoyenaApp, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The controller takes the parts when it is built; after that they
    reach it through ``set_memory``, with the Activity and Apps choices."""
    given: list[tuple[object, object, object]] = []
    choices: list[tuple[bool, bool]] = []

    def set_memory(*, memory_port: object, sitting: object, recall_gate: object) -> None:
        given.append((memory_port, sitting, recall_gate))

    def set_memory_choices(activity: bool, apps: bool) -> None:
        choices.append((activity, apps))

    monkeypatch.setattr(app.state, "set_memory", set_memory, raising=False)
    monkeypatch.setattr(app.state, "set_memory_choices", set_memory_choices, raising=False)
    app.toggle_awareness()
    service = turn_memory_on(app, factory, apps=True)
    sitting, gate = app._sitting_recorder, app._recall_gate
    assert sitting is not None and gate is not None
    # First the service alone (nothing is agreed yet), then the recorder and
    # the gate once the user said yes.
    assert given == [(service, None, None), (service, sitting, gate)]
    assert choices[0] == (False, False) and choices[-1] == (True, True)

    app._apply_memory_settings(replace(app.config.memory, activity=False), "memory_window")
    assert choices[-1] == (False, True)
    assert len(given) == 2  # a choice replaces no part

    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    assert given[-1] == (service, None, None)  # kept, ticked, nothing sampled or held
    assert choices[-1] == (False, False)

    agree(app)
    service.finish_consent(True)
    assert given[-1] == (service, sitting, gate)
    assert choices[-1] == (True, False)


# -- answers ----------------------------------------------------------------------------


def test_an_answered_bubble_is_recorded_and_a_closed_or_ignored_one_is_not(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    app._set_awareness("reply counts", feedback_store=True)
    service = turn_memory_on(app, factory)
    del service.submitted[:]

    start_a_conversation(app)
    assert app.dismiss_offer()  # closed with a click on its words: not an answer
    sink = app.state.policy.feedback_sink
    sink.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.IGNORED)  # type: ignore[attr-defined]
    sink.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.DISMISSED)  # type: ignore[attr-defined]
    assert service.submitted == []

    app.model._reaction_started = (app.model._reaction_started or 0.0) - 60.0
    app.overlay.sync()
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None and spoken.request_id is not None
    reply = spoken.replies[0]
    app.speech.bubble.replied.emit(reply)
    answers = [e for e in service.submitted if isinstance(e, AnswerRecorded)]
    assert len(answers) == 1 and len(service.submitted) == 1
    answer = answers[0]
    assert answer.topic in TOPICS and answer.topic == "chat"  # the stored name, not Topic.value
    assert answer.topic not in {Topic.CHAT_PLAIN.value, Topic.CHAT_PRESENT.value}
    assert answer.reply == reply.value
    assert (answer.kind, answer.started_by) == ("conversation", "user")
    assert answer.policy_version == POLICY_VERSION
    assert answer.mode == app.config.awareness.mode.value
    assert answer.thread_id != spoken.request_id
    assert answer.bundle_id is None  # Apps is not chosen
    # With memory on the older reply counts are no longer written.
    assert not (tmp_path / FEEDBACK_FILENAME).exists()


def test_an_answer_names_the_app_only_with_apps_on_and_never_a_private_one(
    app: MoyenaApp, factory: Factory, sensor: FakeSensor
) -> None:
    app.toggle_awareness()
    app.state.tick()
    service = turn_memory_on(app, factory, apps=True)

    def answer() -> AnswerRecorded:
        del service.submitted[:]
        app.model._reaction_started = (app.model._reaction_started or 0.0) - 60.0
        app.overlay.sync()
        start_a_conversation(app)
        spoken = app.speech.spoken
        assert spoken is not None
        app.speech.bubble.replied.emit(spoken.replies[0])
        found = [e for e in service.submitted if isinstance(e, AnswerRecorded)]
        assert len(found) == 1
        app.speech.hide("test over")
        return found[0]

    assert answer().bundle_id == CANARY_ID
    app._apply_memory_settings(replace(app.config.memory, apps=False), "memory_window")
    assert answer().bundle_id is None
    app._apply_memory_settings(replace(app.config.memory, apps=True), "memory_window")
    app._add_listed_app("private", CANARY_ID)
    app.state.tick()
    assert answer().bundle_id is None


def test_with_memory_kept_but_off_answers_go_to_the_older_reply_counts_again(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    app._set_awareness("reply counts", feedback_store=True)
    service = turn_memory_on(app, factory)
    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    assert service.state is MemoryState.PAUSED
    del service.submitted[:]
    sink = app.state.policy.feedback_sink
    sink.record_outcome(Topic.CHECK_IN_ACTIVE, Outcome.ACCEPTED)  # type: ignore[attr-defined]
    assert service.submitted == []
    assert (tmp_path / FEEDBACK_FILENAME).is_file()


# -- turning memory off -------------------------------------------------------------------


def test_turning_off_and_deleting_stops_recording_first_and_confirms_last(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:]
    app.ask_memory_turn_off = lambda: True  # "Delete everything"
    memory_switch(app).trigger()
    window = app.memory_window
    assert window is not None
    kept = [call for call in service.calls if call[0] in ("set_settings", "forget")]
    assert [call[0] for call in kept] == ["set_settings", "forget"]
    off = kept[0][1]
    assert isinstance(off, MemorySettings) and not off.enabled
    assert isinstance(kept[1][1], ForgetEverything)
    assert not app.config.memory.enabled and saved(tmp_path)["enabled"] is False
    assert window.status.text() == DELETING  # not "Deleted." before memory says so
    service.finish_forget(True)
    assert window.status.text() == DELETED
    QApplication.processEvents()
    app._refresh_menu()
    assert len(service.named("set_settings")) == 1
    assert not memory_switch(app).isChecked()
    assert memory_status(app) == MEMORY_STATUS[MemoryState.OFF]


def test_turning_off_and_keeping_deletes_nothing(app: MoyenaApp, factory: Factory) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:]
    app.ask_memory_turn_off = lambda: False  # "Keep what is stored"
    memory_switch(app).trigger()
    window = app.memory_window
    assert window is not None
    assert service.forgets() == []
    assert len(service.named("set_settings")) == 1
    assert service.state is MemoryState.PAUSED
    assert window.status.text() == TURNED_OFF_KEPT
    assert not memory_switch(app).isChecked()
    assert memory_status(app) == MEMORY_STATUS[MemoryState.PAUSED]


def test_cancelling_the_question_leaves_memory_on(app: MoyenaApp, factory: Factory) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:]
    app.ask_memory_turn_off = lambda: None
    memory_switch(app).trigger()
    assert service.named("set_settings") == [] and service.forgets() == []
    assert app.config.memory.enabled
    assert memory_switch(app).isChecked()


def test_deleting_everything_turns_the_setting_off_because_the_consent_went_too(
    app: MoyenaApp, factory: Factory, tmp_path: Path
) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:]
    answers: list[bool] = []
    # As the Memory window's "Delete everything" does: through the app's port.
    app.memory.forget(ForgetEverything(), answers.append)
    assert app.config.memory.enabled  # not before memory answered
    assert service.named("set_settings") == []  # and nothing is asked across the delete
    app._refresh_menu()
    assert not memory_switch(app).isChecked()  # the consent is already gone
    service.finish_forget(True)
    assert answers == [True]
    assert not app.config.memory.enabled and saved(tmp_path)["enabled"] is False
    names = [call[0] for call in service.calls if call[0] in ("forget", "set_settings")]
    assert names == ["forget", "set_settings"]
    assert not memory_switch(app).isChecked()
    del service.calls[:]
    # Turning it on again asks again.
    agree(app)
    assert service.named("grant_consent") == [("grant_consent", True, True, False)]


# -- the Memory window ------------------------------------------------------------------


def test_the_memory_window_holds_the_file_open_while_it_shows(
    app: MoyenaApp, factory: Factory
) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:]
    app.show_memory_window()
    window = app.memory_window
    assert window is not None and window.isVisible()
    assert service.calls[0] == ("hold_open",)
    window.close()
    assert service.named("release") == [("release",)]
    app.show_memory_window()
    assert app.memory_window is window  # one window, one port, for its life
    app.lifecycle.stop()
    names = [call[0] for call in service.calls if call[0] in ("hold_open", "release", "close")]
    assert names == ["hold_open", "release", "hold_open", "release", "close"]


def test_a_window_opened_before_memory_was_on_serves_the_service_that_comes_later(
    app: MoyenaApp, factory: Factory
) -> None:
    app.show_memory_window()
    window = app.memory_window
    assert window is not None and factory.built == []
    service = turn_memory_on(app, factory)
    assert service.named("hold_open") == [("hold_open",)]  # it was showing already
    assert window._port.state is MemoryState.ON
    assert window._on_forget_issued in service.listeners
    assert window._settings() == app.config.memory


def test_app_names_for_the_memory_window_never_include_a_private_app(
    app: MoyenaApp, sensor: FakeSensor
) -> None:
    app.toggle_awareness()
    app.state.tick()
    assert app._memory_app_name(CANARY_ID) == CANARY_NAME
    assert app._memory_app_name(CANARY_ID.upper()) == CANARY_NAME
    assert app._memory_app_name("org.unknown.app") == ""
    app._add_listed_app("private", CANARY_ID)
    assert app._memory_app_name(CANARY_ID) == ""


def test_the_export_path_is_asked_through_the_app(app: MoyenaApp, tmp_path: Path) -> None:
    app.show_memory_window()
    asked: list[int] = []

    def choose() -> Path | None:
        asked.append(1)
        return None

    app.choose_export_path = choose  # replaced after the window was built
    assert app.memory_window is not None
    app.memory_window.export()
    assert asked == [1]


# -- quit ---------------------------------------------------------------------------------


def test_quit_closes_the_service_after_the_human_state_and_then_the_poster(
    app: MoyenaApp, factory: Factory
) -> None:
    service = turn_memory_on(app, factory)
    poster = app._memory_poster
    assert poster is not None and not poster.closed
    seen: list[tuple[bool, bool]] = []
    service.on_close = lambda: seen.append((app.state.last is None, poster.closed))
    app.lifecycle.stop()
    assert service.calls[-1] == ("close", 2.0)
    assert seen == [(True, False)]  # the state had stopped; the poster was still open
    assert poster.closed
    assert app.memory_service is None
    assert app.state.policy.feedback_sink is app.feedback_store
    assert app.memory.state is MemoryState.OFF


# -- "What Moyena knows" --------------------------------------------------------------------


def test_clearing_with_memory_off_clears_and_says_so(app: MoyenaApp) -> None:
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None
    assert panel.clear_button.text() == CLEAR == "Clear what Moyena knows"
    assert panel.footnote.text() == FOOTNOTE
    panel.clear_button.click()
    assert panel.status.text() == CLEARED


def test_clearing_with_memory_on_also_deletes_today_and_says_so_only_when_confirmed(
    app: MoyenaApp, factory: Factory
) -> None:
    service = turn_memory_on(app, factory)
    del service.calls[:]
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None
    assert panel.clear_button.text() == KNOWS_CLEAR_WITH_MEMORY
    assert panel.footnote.text() == KNOWS_FOOTNOTE_ACTIVITY
    panel.clear_button.click()
    forgets = service.forgets()
    assert len(forgets) == 1 and isinstance(forgets[0], ForgetDay)
    assert len(forgets[0].day) == 10
    assert panel.status.text() == KNOWS_CLEARING
    service.finish_forget(True)
    assert panel.status.text() == KNOWS_CLEARED_WITH_MEMORY

    panel.clear_button.click()
    service.finish_forget(False)
    assert panel.status.text() == KNOWS_CLEAR_NOT_CONFIRMED

    app._apply_memory_settings(replace(app.config.memory, activity=False), "memory_window")
    assert panel.footnote.text() == KNOWS_FOOTNOTE_ANSWERS
    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    assert panel.footnote.text() == FOOTNOTE
    assert panel.clear_button.text() == CLEAR


def test_deleting_reply_counts_with_memory_says_deleted_only_when_memory_confirms(
    app: MoyenaApp, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The counts that were brought along live in the memory file: the
    button must reach them, and its line may not run ahead of the delete."""
    service = turn_memory_on(app, factory)
    del service.calls[:]
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None
    panel.delete_button.click()
    assert [type(scope) for scope in service.forgets()] == [ForgetLegacyCounts]
    assert "deleted" not in panel.status.text()
    QApplication.processEvents()
    assert panel.status.text() == MoyenaApp.REPLY_COUNTS_DELETING
    service.finish_forget(True)
    assert panel.status.text() == REPLY_COUNTS_DELETED

    panel.delete_button.click()
    service.finish_forget(False)
    assert panel.status.text() == MoyenaApp.REPLY_COUNTS_NOT_CONFIRMED
    QApplication.processEvents()  # the line that says "under way" comes too late to be said
    assert panel.status.text() == MoyenaApp.REPLY_COUNTS_NOT_CONFIRMED

    def refuse(scope: ForgetScope, on_done: OnDone | None = None) -> None:
        raise RuntimeError("memory cannot take it")

    monkeypatch.setattr(service, "forget", refuse)
    panel.delete_button.click()  # answered at once, before the panel wrote its own line
    assert "deleted" not in panel.status.text()
    QApplication.processEvents()
    assert panel.status.text() == MoyenaApp.REPLY_COUNTS_NOT_CONFIRMED


# -- "What Moyena knows": from earlier days ------------------------------------------------

CHAT_LESS = PreferenceKey("topic", "frequency", topic="companion_chat")
CANARY_PREFERENCE = PreferenceKey("app", "frequency", bundle_id=CANARY_ID)
_WHEN = date_words(_memory_days()[1], _memory_days()[0])  # "Yesterday, Dec 22"
DAY_BEFORE_LINES = (
    f"{_WHEN}: you asked for small talk less often. (you said)",
    f"{_WHEN}: you answered “Take a break” to a break offer. (seen)",
    f"{_WHEN}: about 3 h 10 min active, longest stretch 1 h 10 min. (estimate)",
)
# Only while the user keeps app history. She has no name for the app now, so
# it is the kind of app.
KIND_LINE = f"{_WHEN}: code editors in front most, about 40 min. (estimate)"
# What is stated is held in RAM, whatever the file gives; its date is not.
STATED_ONLY = "You asked for small talk less often. (you said)"
# One look at memory: the rest of the week, the dates of the preferences, and
# what the retriever reads.
ONE_LOOK = [
    *[DaySummaryQuery] * 5,
    PreferencesQuery,
    RecentAnswersQuery,
    DaySummaryQuery,
    DaySummaryQuery,
    AppUsageQuery,
]
LOOK = len(ONE_LOOK)


def the_day_before(query: MemoryQuery) -> Sequence[Mapping[str, object]]:
    """What the file holds of yesterday, as the named queries return it: a
    summary, one answer, and the canary app in every place an app can be."""
    _today, yesterday = _memory_days()
    if isinstance(query, PreferencesQuery):
        return [
            {
                "pref_id": 1,
                "subject_kind": "topic",
                "topic": "companion_chat",
                "bundle_id": None,
                "attribute": "frequency",
                "value": "less",
                "stated_at": round(time.time()) - 86400,
                "utc_offset_min": _utc_offset_min(),
                "source": "memory_window",
            }
        ]
    if isinstance(query, DaySummaryQuery) and query.day == yesterday:
        return [
            {
                "day": yesterday,
                "active_s": 11400,
                "observed_s": 13200,
                "sittings": 5,
                "longest_sitting_s": 4200,
                "answered": 1,
                "first_activity_q": 540,
                "last_activity_q": 1065,
            }
        ]
    if isinstance(query, RecentAnswersQuery):
        return [
            {
                "interaction_id": 7,
                "day": yesterday,
                "at": round(time.time()) - 86400,
                "kind": "suggest_break",
                "topic": "break",
                "reply": "take_break",
                "started_by": "moyena",
                "mode": "balanced",
                "app_id": 5,
                "bundle_id": CANARY_ID,
            }
        ]
    if isinstance(query, AppUsageQuery):
        return [
            {
                "day": yesterday,
                "bundle_id": CANARY_ID,
                "category": "code",
                "active_s": 2400,
                "stints": 3,
            }
        ]
    return []


def open_panel(app: MoyenaApp) -> KnowsPanel:
    app.show_knows_panel()
    panel = app.knows_panel
    assert panel is not None and panel.isVisible()
    return panel


def a_minute_passes(panel: KnowsPanel) -> None:
    """The panel's once-a-minute timer fires."""
    panel._recall_timer.timeout.emit()


def earlier_days(panel: KnowsPanel) -> str:
    """The lines of the group as they are on screen."""
    return panel.memory_section.text()


def memory_with_a_day_before(app: MoyenaApp, factory: Factory, **choices: bool) -> FakeService:
    service = turn_memory_on(app, factory, **choices)
    service.stated[CHAT_LESS] = "less"
    service.stated[CANARY_PREFERENCE] = "never"
    del service.queries[:], service.waiting[:]
    return service


def test_with_memory_on_the_panel_says_what_she_remembers_with_its_date(
    app: MoyenaApp, factory: Factory
) -> None:
    service = memory_with_a_day_before(app, factory, apps=True)
    panel = open_panel(app)
    # The call that opened the panel came back with nothing read yet.
    assert panel.recall_shown and earlier_days(panel) == ""
    assert [type(query) for query in service.queries] == ONE_LOOK
    assert {deadline_s for _q, _r, deadline_s in service.waiting} == {RECALL_VIEW_DEADLINE_S}

    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == [*DAY_BEFORE_LINES, KIND_LINE]
    shown = panel.text()
    assert REMEMBER_TITLE == "I remember" and REMEMBER_TITLE in shown
    assert not panel.memory_button.isHidden() and panel.remember_button.isHidden()
    panel.memory_button.click()  # the way to every record, and to delete it
    assert app.memory_window is not None and app.memory_window.isVisible()
    # What is seen now stays in its own sections.
    for section in (panel.now_section, panel.today_section):
        assert "Yesterday" not in section.text() and "you said" not in section.text()


def test_an_app_is_named_only_with_app_history_on_and_never_once_it_is_private(
    app: MoyenaApp, factory: Factory
) -> None:
    app.toggle_awareness()  # she reads the front app: the canary
    app.state.tick()
    service = memory_with_a_day_before(app, factory, apps=True)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    named = f"{_WHEN}: {CANARY_NAME} in front most, about 40 min. (estimate)"
    assert named in earlier_days(panel).split("\n")
    assert CANARY_ID not in panel.text()

    # Private now. Even a file that still answers with it is not shown.
    app._add_listed_app("private", CANARY_ID)
    assert CANARY_NAME not in panel.text()
    while service.forget_done:
        service.finish_forget(True)
    a_minute_passes(panel)
    service.answer_waiting(the_day_before)
    assert CANARY_NAME not in panel.text()
    for section in (panel.now_section, panel.today_section, panel.memory_section):
        assert "private" not in section.text().lower()  # nor that there is one


def test_without_app_history_no_app_and_no_kind_of_app_is_in_a_line(
    app: MoyenaApp, factory: Factory
) -> None:
    """The canary is in an answer's row, in the app totals and in a stated
    preference: with Apps off none of it reaches a line."""
    app.toggle_awareness()
    app.state.tick()
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    held = earlier_days(panel)
    assert "code editors" not in held and "in front most" not in held
    service.answer_waiting(the_day_before)
    assert CANARY_ID not in panel.text()


def test_nothing_recalled_is_said_in_one_line(app: MoyenaApp, factory: Factory) -> None:
    service = turn_memory_on(app, factory)
    panel = open_panel(app)
    service.answer_waiting()
    assert earlier_days(panel) == RECALL_NONE and "My memory is on" in RECALL_NONE


def test_the_lines_are_asked_for_on_opening_after_a_memory_change_and_once_a_minute(
    app: MoyenaApp, factory: Factory
) -> None:
    service = memory_with_a_day_before(app, factory)
    app._memory_changed()
    assert service.queries == []  # the panel is not open: nobody asked

    panel = open_panel(app)
    assert len(service.queries) == LOOK
    service.answer_waiting(the_day_before)
    for _ in range(5):  # the panel's own refresh, about once a second
        panel.refresh()
    app._refresh_knows_panel()
    assert len(service.queries) == LOOK
    assert panel._recall_timer.isActive() and panel._recall_timer.interval() == RECALL_ASK_MS
    assert RECALL_ASK_MS == 60_000

    a_minute_passes(panel)
    assert len(service.queries) == 2 * LOOK
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)  # until the answer is in
    service.answer_waiting()
    assert earlier_days(panel) == STATED_ONLY

    app._apply_memory_settings(replace(app.config.memory, activity=False), "memory_window")
    assert len(service.queries) == 3 * LOOK
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)

    panel.close()
    assert not panel._recall_timer.isActive()
    assert earlier_days(panel) == ""  # a closed panel keeps no line
    app._memory_changed()
    assert len(service.queries) == 3 * LOOK
    panel = open_panel(app)
    assert len(service.queries) == 4 * LOOK and earlier_days(panel) == ""


def test_an_answer_to_an_older_request_is_not_shown(app: MoyenaApp, factory: Factory) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting()
    assert earlier_days(panel) == STATED_ONLY
    a_minute_passes(panel)
    older, service.waiting = service.waiting, []
    a_minute_passes(panel)
    newer, service.waiting = service.waiting, older
    service.answer_waiting(the_day_before)  # the older request's answer, late
    assert earlier_days(panel) == STATED_ONLY
    service.waiting = newer
    service.answer_waiting()
    assert earlier_days(panel) == STATED_ONLY
    panel.refresh()
    assert earlier_days(panel) == STATED_ONLY


def test_memory_that_cannot_be_read_says_so_and_the_next_answer_replaces_it(
    app: MoyenaApp, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(ok=False)
    assert earlier_days(panel) == RECALL_FAILED == "I could not read my memory just now."
    a_minute_passes(panel)
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)

    # One query of them fails: what came is not passed off as everything.
    a_minute_passes(panel)
    failing, service.waiting = service.waiting[:1], service.waiting[1:]
    service.answer_waiting(the_day_before)
    service.waiting = failing
    service.answer_waiting(ok=False)
    assert earlier_days(panel) == RECALL_FAILED

    # Rows read from a file that is no longer the file are not shown either.
    a_minute_passes(panel)
    service.answer_waiting(the_day_before, generation=service.generation - 1)
    assert earlier_days(panel) == RECALL_FAILED

    # A port that raises breaks nothing.
    def broken(query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        raise RuntimeError(f"cannot read {CANARY_ID}")

    a_minute_passes(panel)
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)
    monkeypatch.setattr(service, "query", broken)
    a_minute_passes(panel)
    assert earlier_days(panel) == RECALL_FAILED


def test_memory_that_never_answers_is_a_failure_within_a_refresh(
    app: MoyenaApp, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    a_minute_passes(panel)
    panel.refresh()
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)  # still within its time

    real = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real() + 1.0)
    panel.refresh()
    assert earlier_days(panel) == RECALL_FAILED
    service.answer_waiting(the_day_before)  # far too late: not taken
    panel.refresh()
    assert earlier_days(panel) == RECALL_FAILED


def test_memory_that_is_not_reading_shows_no_lines(app: MoyenaApp, factory: Factory) -> None:
    """The setting says on and the consent is in the file, but the service
    is not recording (its file cannot be opened, or it stopped itself)."""
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    service.state = MemoryState.PAUSED
    panel.refresh()
    assert earlier_days(panel) == RECALL_FAILED
    asked = len(service.queries)
    a_minute_passes(panel)
    assert len(service.queries) == asked and earlier_days(panel) == RECALL_FAILED
    service.state = MemoryState.ON
    a_minute_passes(panel)
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)


def test_any_forget_empties_the_lines_at_once_and_they_are_asked_for_only_after_its_answer(
    app: MoyenaApp, factory: Factory
) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    asked = len(service.queries)
    a_minute_passes(panel)  # a request is on its way when the forget comes
    on_its_way, service.waiting = service.waiting, []
    asked += LOOK

    done: list[bool] = []
    app.memory.forget(ForgetDay(_memory_days()[1]), done.append)
    assert earlier_days(panel) == ""  # gone before the delete is confirmed
    assert panel.recall_shown
    service.waiting = on_its_way
    service.answer_waiting(the_day_before)  # read before the forget: never shown
    assert earlier_days(panel) == ""
    panel.refresh()
    a_minute_passes(panel)
    app._memory_changed()
    assert len(service.queries) == asked and earlier_days(panel) == ""

    service.finish_forget(True)
    assert done == [True]
    assert len(service.queries) == asked + LOOK  # asked again, now that it is answered
    service.answer_waiting()
    assert earlier_days(panel) == STATED_ONLY

    # Two forgets on their way: asked again only after the second answer.
    app.memory.forget(ForgetLegacyCounts(), done.append)
    app.memory.forget(ForgetDay(_memory_days()[0]), done.append)
    assert earlier_days(panel) == ""
    service.finish_forget(False)
    assert len(service.queries) == asked + LOOK
    service.finish_forget(True)
    assert len(service.queries) == asked + 2 * LOOK


def test_a_forget_nobody_waits_for_empties_the_lines_until_the_next_minute(
    app: MoyenaApp, factory: Factory
) -> None:
    """An app made private is swept out with no answer to wait for."""
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    asked = len(service.queries)
    for listener in list(service.listeners):
        listener(ForgetApp(CANARY_ID))
    assert earlier_days(panel) == ""
    panel.refresh()
    assert earlier_days(panel) == "" and len(service.queries) == asked
    a_minute_passes(panel)
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)


def test_clearing_what_moyena_knows_empties_the_lines_until_todays_delete_is_answered(
    app: MoyenaApp, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    asked = len(service.queries)
    panel.clear_button.click()
    assert earlier_days(panel) == "" and len(service.queries) == asked
    service.finish_forget(True)
    assert len(service.queries) == asked + LOOK
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)

    def refuse(scope: ForgetScope, on_done: OnDone | None = None) -> None:
        raise RuntimeError("memory cannot take it")

    monkeypatch.setattr(service, "forget", refuse)
    panel.clear_button.click()  # the lines go even when memory does not take the delete
    assert earlier_days(panel) == ""
    assert len(service.queries) == asked + 2 * LOOK  # no answer will come: asked again at once
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)


def test_lines_of_a_generation_that_is_gone_are_not_shown(app: MoyenaApp, factory: Factory) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    assert earlier_days(panel)
    service.generation += 1
    panel.refresh()
    assert earlier_days(panel) == ""


def test_turning_memory_off_takes_the_group_away_and_on_brings_it_back_after_the_consent(
    app: MoyenaApp, factory: Factory
) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    assert "small talk" in panel.text()

    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    assert service.state is MemoryState.PAUSED
    assert not panel.recall_shown
    assert panel.memory_section.text() == MEMORY_OFF_KEPT  # and the way to it stays
    assert not panel.memory_button.isHidden() and not panel.remember_button.isHidden()
    for word in ("Yesterday", "small talk"):
        assert word not in panel.text()
    asked = len(service.queries)
    a_minute_passes(panel)
    panel.refresh()
    assert len(service.queries) == asked and not panel.recall_shown

    agree(app)
    assert panel.recall_shown and earlier_days(panel) == ""
    a_minute_passes(panel)
    assert len(service.queries) == asked  # the consent is not in the file yet
    service.finish_consent(True)
    assert len(service.queries) == asked + LOOK
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)


def test_deleting_everything_takes_the_group_away_before_and_after_the_answer(
    app: MoyenaApp, factory: Factory
) -> None:
    service = memory_with_a_day_before(app, factory)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    asked = len(service.queries)
    app.memory.forget(ForgetEverything(), None)
    assert earlier_days(panel) == ""
    service.finish_forget(True)
    assert not app.config.memory.enabled
    assert not panel.recall_shown and earlier_days(panel) == MEMORY_OFF
    assert len(service.queries) == asked


def test_a_panel_opened_while_the_file_is_still_being_read_gets_its_lines_when_it_is(
    tmp_path: Path, sensor: FakeSensor
) -> None:
    cfg.save(replace(cfg.Config(), memory=MemorySettings(enabled=True)), tmp_path / "config.toml")
    factory = Factory(consented=True)
    app = MoyenaApp(
        create_qt_app([]),
        tmp_path / "config.toml",
        app_sensor=sensor,
        activity_source=FakeActivity(),
        memory_factory=factory,
    )
    service = factory.service
    service.state = MemoryState.PAUSED  # as the real one is until the file is open
    service.preferences_loaded = False
    app.start()
    try:
        app.state.tick()
        panel = open_panel(app)
        assert earlier_days(panel) == RECALL_FAILED and service.queries == []
        service.state = MemoryState.ON
        service.preferences_loaded = True
        service.stated[CHAT_LESS] = "less"
        app.state.tick()
        assert [type(query) for query in service.queries] == [
            RecallQuery,
            *SEED_QUERIES,
            *ONE_LOOK,
        ]
        service.answer_waiting(the_day_before)
        assert earlier_days(panel).split("\n") == list(DAY_BEFORE_LINES)
    finally:
        app.lifecycle.stop()


def test_nothing_recalled_reaches_the_log(
    app: MoyenaApp,
    factory: Factory,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    service = memory_with_a_day_before(app, factory, apps=True)
    panel = open_panel(app)
    service.answer_waiting(the_day_before)
    assert earlier_days(panel).split("\n") == [*DAY_BEFORE_LINES, KIND_LINE]
    a_minute_passes(panel)
    service.answer_waiting(ok=False)
    app.memory.forget(ForgetDay(_memory_days()[1]), lambda _ok: None)
    service.finish_forget(True)
    service.answer_waiting(the_day_before)

    def broken(query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        raise RuntimeError(f"cannot read {CANARY_ID} in {service.file_path}")

    monkeypatch.setattr(service, "query", broken)
    a_minute_passes(panel)
    panel.close()
    app.lifecycle.stop()
    text = caplog.text.lower()
    said = [line.removeprefix("• ").rsplit(" (", 1)[0].lower() for line in DAY_BEFORE_LINES]
    said.append("code editors")
    for secret in (
        *said,
        "take break",
        "take_break",
        "companion chat",
        "companion_chat",
        "190 min",
        "yesterday",
        "you told me",
        CANARY_ID,
        CANARY_NAME.lower(),
        MEMORY_FILENAME,
        "cannot read",
    ):
        assert secret not in text
    assert str(cfg.memory_dir(app.config_path)).lower() not in text


# -- the menu's words -----------------------------------------------------------------------


def test_the_memory_submenu_has_a_label_a_switch_and_the_window(app: MoyenaApp) -> None:
    menu = app.menu.memory_menu
    assert menu is not None and menu.title() == "Memory: off"
    items = [a for a in menu.actions() if not a.isSeparator()]
    assert [a.text() for a in items] == [
        "Memory: off",
        "Memory",
        "Memory…",
        "Stop Looking Back",
    ]
    status, switch, window, stop = items
    assert not status.isEnabled()  # a label, not a command
    assert switch.isCheckable() and not switch.isChecked()
    assert not window.isCheckable()
    assert not stop.isEnabled()  # memory is off: there is nothing to look back on


def test_the_menu_says_what_memory_is_doing(app: MoyenaApp, factory: Factory) -> None:
    agree(app)
    service = factory.service
    assert memory_status(app) == MEMORY_STATUS[MemoryState.ON]
    service.finish_consent(True)
    app._refresh_menu()
    assert memory_status(app) == "Memory: on"
    service.state = MemoryState.OFF  # it stopped itself: on, but not recording
    app._refresh_menu()
    assert memory_status(app) == MEMORY_NOT_RECORDING_STATUS
    assert memory_switch(app).isChecked()


def test_the_awareness_explanation_says_what_memory_keeps_only_with_memory_on(
    app: MoyenaApp, factory: Factory
) -> None:
    assert awareness_explanation(False) == AWARENESS_EXPLANATION
    with_memory = awareness_explanation(True)
    plain, remembered = AWARENESS_EXPLANATION.split("\n\n"), with_memory.split("\n\n")
    assert remembered[:-1] == plain[:-1]
    assert remembered[-1].startswith(AWARENESS_EXPLANATION_MEMORY)
    assert "forgotten when you turn App Awareness off or quit." not in remembered[-1]
    # What memory does not change is still said.
    assert "she cannot tell whether you are sharing your screen" in remembered[-1]
    assert remembered[-1].removeprefix(AWARENESS_EXPLANATION_MEMORY).strip() in plain[-1]

    turn_memory_on(app, factory)
    shown: list[str] = []

    def confirm(text: str) -> bool:
        shown.append(text)
        return True

    app.confirm_awareness = confirm
    app.toggle_awareness()
    assert shown == [with_memory]


# -- logs ---------------------------------------------------------------------------------------


def test_no_app_and_no_stored_value_reaches_the_log(
    app: MoyenaApp, factory: Factory, sensor: FakeSensor, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    app.toggle_awareness()
    app.state.tick()
    service = turn_memory_on(app, factory, apps=True, import_counts=True)
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    app.speech.bubble.replied.emit(spoken.replies[0])
    answered = [e for e in service.submitted if isinstance(e, AnswerRecorded)]
    assert answered and answered[0].bundle_id == CANARY_ID
    sensor.app = identity(OTHER_ID, "Editor")
    app._on_switched()
    app.state.tick()
    app._add_listed_app("private", CANARY_ID)
    app._add_listed_app("quiet", OTHER_ID)
    app._apply_memory_settings(replace(app.config.memory, apps=False), "memory_window")
    app.ask_memory_turn_off = lambda: True  # the window takes its questions when it is built
    app.show_memory_window()
    app.show_knows_panel()
    assert app.knows_panel is not None
    app.knows_panel.clear_button.click()
    service.finish_forget(False)

    def failing(settings: MemorySettings) -> None:
        raise RuntimeError(f"no room for {CANARY_ID} in {service.file_path}")

    service.set_settings = failing  # type: ignore[method-assign]
    # A service that fails breaks nothing, and only the kind of error is logged.
    app._apply_memory_settings(replace(app.config.memory, apps=True), "memory_window")
    assert app.config.memory.apps
    app.toggle_memory()
    app.lifecycle.stop()
    text = caplog.text
    assert "Memory turned on" in text and "Memory turned off" in text
    assert "Memory failed at a request (RuntimeError)" in text
    assert "Reply counts not brought along (missing)" in text
    for secret in (CANARY_ID, CANARY_NAME, OTHER_ID, "Editor", MEMORY_FILENAME, "no room for"):
        assert secret not in text
    assert str(cfg.memory_dir(app.config_path)) not in text


# -- what earlier answers taught the policy -----------------------------------------------

RETURN = Topic.MOMENT_RETURN
PAUSE = Topic.MOMENT_PAUSE
FIRST = Topic.MOMENT_FIRST
LEGACY_TABLE = "legacy_reply_count"
TOOK_UP_THREE_TIMES = ("sure", "remind_in_a_bit", "looking_for")  # accepted, snoozed, accepted

Rows = Callable[[MemoryQuery], Sequence[Mapping[str, object]]]
Launch = Callable[..., tuple[MoyenaApp, FakeService]]


def learned(
    answers: Mapping[Topic, Sequence[str]], counts: Sequence[tuple[str, str, int]] = ()
) -> Rows:
    """The memory file as the seed's queries find it: the replies clicked
    under each topic, and the reply counts that were brought along."""
    _today, yesterday = _memory_days()
    stored: dict[str, list[Mapping[str, object]]] = {}
    row_id = 0
    for topic, replies in answers.items():
        for reply in replies:
            row_id += 1
            stored.setdefault(topic.value, []).append(
                {
                    "interaction_id": row_id,
                    "day": yesterday,
                    "at": round(time.time()) - 86400,
                    "kind": "context",
                    "topic": topic.value,
                    "reply": reply,
                    "started_by": "moyena",
                    "mode": "balanced",
                }
            )

    def rows(query: MemoryQuery) -> Sequence[Mapping[str, object]]:
        if isinstance(query, RecentAnswersQuery) and query.topic is not None:
            return stored.get(query.topic, [])
        if isinstance(query, TablePageQuery) and query.table == LEGACY_TABLE:
            return [
                {"topic": topic, "outcome": outcome, "count": count, "imported_at": 0}
                for topic, outcome, count in counts
            ]
        return []

    return rows


def weight(app: MoyenaApp, topic: Topic) -> float:
    return app.state.policy.preference_weight(topic)


def taken_up(times: int) -> object:
    """The weight of a topic that was accepted or put off ``times`` times."""
    return pytest.approx(1.0 + WEIGHT_STEP * times)


def reply_counts_of(tmp_path: Path, topic: Topic, accepted: int) -> Path:
    """feedback.json with ``accepted`` accepted offers on ``topic``."""
    path = tmp_path / FEEDBACK_FILENAME
    store = FeedbackStore(path, enabled=True)
    for _ in range(accepted):
        store.record_outcome(topic, Outcome.ACCEPTED)
    assert path.is_file()
    return path


@pytest.fixture
def launch(tmp_path: Path, sensor: FakeSensor) -> Iterator[Launch]:
    """A launch with memory on from before (the file holds the consent), up
    to the first second: the recall snapshot and the seed are asked for."""
    apps: list[MoyenaApp] = []

    def build(*, reply_counts: bool = False, memory: bool = True) -> tuple[MoyenaApp, FakeService]:
        config = replace(cfg.Config(), memory=MemorySettings(enabled=memory))
        awareness = replace(config.awareness, feedback_store=reply_counts)
        cfg.save(replace(config, awareness=awareness), tmp_path / "config.toml")
        if not memory:  # turned off before, with "keep what is stored"
            folder = cfg.memory_dir(tmp_path / "config.toml")
            folder.mkdir()
            (folder / MEMORY_FILENAME).write_bytes(b"")
        factory = Factory(consented=True)
        a = MoyenaApp(
            create_qt_app([]),
            tmp_path / "config.toml",
            app_sensor=sensor,
            activity_source=FakeActivity(),
            memory_factory=factory,
        )
        a.tell_memory = lambda _text: None
        a.start()
        apps.append(a)
        a.state.tick()
        return a, factory.service

    yield build
    for a in apps:
        a.lifecycle.stop()


def seed_queries(service: FakeService) -> list[MemoryQuery]:
    return [
        q
        for q in service.queries
        if (isinstance(q, RecentAnswersQuery) and q.topic is not None)
        or (isinstance(q, TablePageQuery) and q.table == LEGACY_TABLE)
    ]


def test_a_launch_with_memory_on_seeds_the_policy_from_the_stored_answers_and_counts(
    launch: Launch,
) -> None:
    app, service = launch()
    assert len(seed_queries(service)) == len(SEED_QUERIES)
    assert weight(app, RETURN) == 1.0  # nothing is known until memory has answered
    service.answer_waiting(
        learned(
            {RETURN: (*TOOK_UP_THREE_TIMES, "not_now"), PAUSE: ("keep_going", "quiet_here")},
            counts=[
                (FIRST.value, "accepted", 1),
                (FIRST.value, "snoozed", 1),
                (FIRST.value, "declined", 9),
                (RETURN.value, "accepted", 2),
                ("break", "accepted", 5),  # a name two topics share: nobody's
                ("check_in_active", "accepted", 5),  # not a moment: orders nothing
            ],
        )
    )
    assert weight(app, RETURN) == taken_up(3 + 2)
    assert weight(app, FIRST) == taken_up(2)
    assert weight(app, PAUSE) == 1.0  # a no, and an answer that is no outcome
    for other in set(Topic) - {RETURN, FIRST}:
        assert weight(app, other) == 1.0
    # Asked once: no second read follows by itself.
    for _ in range(3):
        app.state.tick()
    assert len(seed_queries(service)) == len(SEED_QUERIES)


def test_the_seed_never_shortens_a_wait_and_never_exceeds_the_policys_cap(launch: Launch) -> None:
    app, service = launch()
    service.answer_waiting(learned({}, counts=[(RETURN.value, "accepted", 10_000)]))
    assert weight(app, RETURN) == app.state.policy.preference_weight(RETURN) == taken_up(10)
    assert app.state.policy.topic_held(RETURN, time.monotonic()) == 0


def test_a_read_that_failed_seeds_nothing_and_says_so_in_one_fixed_line(
    launch: Launch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    app, service = launch()
    service.answer_waiting(ok=False)
    assert weight(app, RETURN) == 1.0
    for _ in range(3):
        app.state.tick()
    assert len(seed_queries(service)) == len(SEED_QUERIES)  # not asked again in this run
    assert [r.getMessage() for r in caplog.records if "earlier answers" in r.getMessage()] == [
        SEED_NOT_READ
    ]


def test_a_read_that_failed_or_was_cut_short_in_one_part_seeds_nothing(launch: Launch) -> None:
    rows = learned({RETURN: TOOK_UP_THREE_TIMES, PAUSE: TOOK_UP_THREE_TIMES})
    for spoiled in (
        QueryResult(generation=1, ok=False),
        QueryResult(
            generation=1, rows=tuple(rows(RecentAnswersQuery(0, PAUSE.value))), complete=False
        ),
        QueryResult(generation=0, rows=tuple(rows(RecentAnswersQuery(0, PAUSE.value)))),
    ):
        app, service = launch()
        waiting, service.waiting = service.waiting, []
        for query, on_result, _deadline_s in waiting:
            if isinstance(query, RecentAnswersQuery) and query.topic == PAUSE.value:
                on_result(spoiled)
            else:
                on_result(QueryResult(generation=service.generation, rows=tuple(rows(query))))
        assert weight(app, RETURN) == 1.0 and weight(app, PAUSE) == 1.0
        app.lifecycle.stop()


def test_reply_counts_still_in_their_file_are_added_to_what_memory_holds(
    launch: Launch, tmp_path: Path
) -> None:
    """Counts that were not brought along are other answers than memory's."""
    path = reply_counts_of(tmp_path, RETURN, 2)
    before = path.read_bytes()
    app, service = launch(reply_counts=True)
    assert weight(app, RETURN) == taken_up(2)  # as without memory, before memory answers
    service.answer_waiting(learned({RETURN: ("sure",), PAUSE: ("sure",)}))
    assert weight(app, RETURN) == taken_up(2 + 1) and weight(app, PAUSE) == taken_up(1)
    assert path.read_bytes() == before


FORGETS_THAT_CAN_TAKE_AN_ANSWER: list[ForgetScope] = [
    ForgetDay("2026-12-15"),
    ForgetRange(0, 10),
    ForgetCategory(Category.ANSWERS),
    ForgetRecentChoices(),
    ForgetRecord("interaction", 7),
    ForgetLegacyCounts(),
]


@pytest.mark.parametrize("scope", FORGETS_THAT_CAN_TAKE_AN_ANSWER, ids=lambda s: type(s).__name__)
def test_a_forget_that_can_take_an_answer_empties_the_seed_at_once_and_it_is_read_after_the_answer(
    launch: Launch, scope: ForgetScope
) -> None:
    app, service = launch()
    service.answer_waiting(learned({RETURN: TOOK_UP_THREE_TIMES}))
    assert weight(app, RETURN) == taken_up(3)
    asked = len(seed_queries(service))

    done: list[bool] = []
    app.memory.forget(scope, done.append)
    assert weight(app, RETURN) == 1.0  # before the delete is confirmed
    app.state.tick()
    assert len(seed_queries(service)) == asked and done == []
    service.finish_forget(True)
    assert done == [True]
    assert len(seed_queries(service)) == asked + len(SEED_QUERIES)
    assert weight(app, RETURN) == 1.0
    service.answer_waiting(learned({RETURN: ("sure",)}))  # what is left
    assert weight(app, RETURN) == taken_up(1)

    # A forget nobody else waits for is waited for all the same.
    app.memory.forget(scope)
    assert weight(app, RETURN) == 1.0
    assert len(seed_queries(service)) == asked + len(SEED_QUERIES)
    service.finish_forget(False)  # not confirmed: what is left is read all the same
    assert len(seed_queries(service)) == asked + 2 * len(SEED_QUERIES)
    service.answer_waiting(learned({}))
    assert weight(app, RETURN) == 1.0


def test_what_was_read_before_a_forget_never_seeds(launch: Launch) -> None:
    app, service = launch()
    before = learned({RETURN: TOOK_UP_THREE_TIMES})
    app.memory.forget(ForgetDay(_memory_days()[1]), lambda _ok: None)
    # The fake answers as if nothing had happened: full rows, the same generation.
    service.answer_waiting(before)
    assert weight(app, RETURN) == 1.0
    asked = len(seed_queries(service))

    # Two forgets on their way: read again only after the second answer.
    app.memory.forget(ForgetLegacyCounts(), lambda _ok: None)
    service.finish_forget(True)
    assert len(seed_queries(service)) == asked
    service.finish_forget(True)
    assert len(seed_queries(service)) == asked + len(SEED_QUERIES)
    on_its_way, service.waiting = service.waiting, []

    # A third forget overtakes that read: its answer is void, the next one counts.
    app.memory.forget(ForgetDay(_memory_days()[0]), lambda _ok: None)
    service.waiting = on_its_way
    service.answer_waiting(before)
    assert weight(app, RETURN) == 1.0
    service.finish_forget(True)
    service.answer_waiting(learned({RETURN: ("sure", "sure")}))
    assert weight(app, RETURN) == taken_up(2)


@pytest.mark.parametrize(
    "scope",
    [
        ForgetApp(CANARY_ID),
        ForgetCategory(Category.APPS),
        ForgetCategory(Category.ACTIVITY),
        ForgetRecord("sitting", 3),
    ],
    ids=lambda s: type(s).__name__,
)
def test_a_forget_that_takes_no_answer_leaves_the_seed(launch: Launch, scope: ForgetScope) -> None:
    app, service = launch()
    service.answer_waiting(learned({RETURN: TOOK_UP_THREE_TIMES}))
    asked = len(seed_queries(service))
    app.memory.forget(scope, lambda _ok: None)
    assert weight(app, RETURN) == taken_up(3)
    service.finish_forget(True)
    assert weight(app, RETURN) == taken_up(3) and len(seed_queries(service)) == asked


def test_turning_memory_off_drops_the_seed_and_seeds_as_without_memory(
    launch: Launch, tmp_path: Path
) -> None:
    reply_counts_of(tmp_path, PAUSE, 2)
    app, service = launch(reply_counts=True)
    service.answer_waiting(learned({RETURN: TOOK_UP_THREE_TIMES, PAUSE: ("sure",)}))
    assert weight(app, RETURN) == taken_up(3) and weight(app, PAUSE) == taken_up(2 + 1)
    asked = len(service.queries)
    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    assert service.state is MemoryState.PAUSED
    assert weight(app, RETURN) == 1.0
    assert weight(app, PAUSE) == taken_up(2)  # the reply counts, as without memory
    # Kept and off: a delete in the kept file is nothing to the policy.
    app.memory.forget(ForgetDay(_memory_days()[1]), lambda _ok: None)
    service.finish_forget(True)
    assert weight(app, PAUSE) == taken_up(2) and len(service.queries) == asked


def test_turned_off_without_reply_counts_nothing_is_seeded_and_a_late_answer_seeds_nothing(
    launch: Launch,
) -> None:
    app, service = launch()
    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    service.answer_waiting(learned({RETURN: TOOK_UP_THREE_TIMES}))  # asked while it was on
    assert weight(app, RETURN) == 1.0
    for _ in range(3):
        app.state.tick()
    assert len(seed_queries(service)) == len(SEED_QUERIES)


def test_deleting_everything_drops_the_seed_at_once_and_nothing_is_read_afterwards(
    launch: Launch, tmp_path: Path
) -> None:
    reply_counts_of(tmp_path, PAUSE, 2)
    app, service = launch(reply_counts=True)
    service.answer_waiting(learned({RETURN: TOOK_UP_THREE_TIMES}))
    asked = len(service.queries)
    done: list[bool] = []
    app.memory.forget(ForgetEverything(), done.append)
    assert weight(app, RETURN) == 1.0 and weight(app, PAUSE) == 1.0
    service.finish_forget(True)
    assert done == [True] and not app.config.memory.enabled
    assert weight(app, RETURN) == 1.0
    assert weight(app, PAUSE) == taken_up(2)  # memory is off: the reply counts, as without it
    assert len(service.queries) == asked


def test_with_memory_off_the_reply_counts_seed_the_policy_as_before_and_nothing_else_happens(
    launch: Launch, tmp_path: Path
) -> None:
    path = reply_counts_of(tmp_path, RETURN, 2)
    before = path.read_bytes()
    app, service = launch(reply_counts=True, memory=False)  # a file is kept; memory is off
    assert service.state is MemoryState.PAUSED
    for _ in range(3):
        app.state.tick()
    assert service.queries == []
    assert weight(app, RETURN) == taken_up(2)
    app.memory.forget(ForgetDay(_memory_days()[1]), lambda _ok: None)
    app.memory.forget(ForgetLegacyCounts())
    # Every delete is waited for (Milestone 3A): one that fails with memory off
    # must still keep her from bringing up what it was to remove.
    assert service.forget_done[1] is not None
    service.finish_forget(True)
    assert weight(app, RETURN) == taken_up(2) and service.queries == []
    assert path.read_bytes() == before
    assert app.state.policy.feedback_sink is not app.feedback_store  # the tee, as before


def test_with_no_service_at_all_the_policy_is_seeded_exactly_as_in_milestone_1(
    make_app: Build, factory: Factory, tmp_path: Path
) -> None:
    path = reply_counts_of(tmp_path, RETURN, 2)
    cfg.save(
        replace(cfg.Config(), awareness=replace(cfg.Config().awareness, feedback_store=True)),
        tmp_path / "config.toml",
    )
    before = path.read_bytes()
    app = make_app()
    for _ in range(3):
        app.state.tick()
    assert factory.built == [] and app.memory_service is None
    assert weight(app, RETURN) == taken_up(2)
    assert app.state.policy.feedback_sink is app.feedback_store
    done: list[bool] = []
    app.memory.forget(ForgetDay(_memory_days()[1]), done.append)  # there is nothing to forget
    assert done == [True] and weight(app, RETURN) == taken_up(2)
    assert path.read_bytes() == before
    app.delete_reply_counts()  # the Milestone 1 rule: the counts go, and what they seeded
    assert weight(app, RETURN) == 1.0 and not path.exists()


def test_nothing_of_the_seed_reaches_the_log(
    launch: Launch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    app, service = launch()
    rows = learned(
        {RETURN: TOOK_UP_THREE_TIMES, PAUSE: ("keep_going",)},
        counts=[(FIRST.value, "accepted", 7)],
    )
    service.answer_waiting(rows)
    app.memory.forget(ForgetDay(_memory_days()[1]), lambda _ok: None)
    service.finish_forget(True)
    service.answer_waiting(ok=False)
    app.memory.forget(ForgetLegacyCounts(), lambda _ok: None)
    service.finish_forget(True)
    service.answer_waiting(rows)
    app._apply_memory_settings(replace(app.config.memory, enabled=False), "memory_window")
    app.lifecycle.stop()
    text = caplog.text.lower()
    assert SEED_NOT_READ.lower() in text
    words = {t.value for t in MOMENT_TOPICS} | {*TOOK_UP_THREE_TIMES, "keep_going"}
    for secret in (*words, *(w.replace("_", " ") for w in words), LEGACY_TABLE, "accepted"):
        assert secret not in text, secret


# -- where to find it, and memory off ------------------------------------------------------


def test_the_panel_and_the_state_of_memory_are_the_first_things_in_the_menu(
    app: MoyenaApp, factory: Factory
) -> None:
    first, second, third = app.menu.menu.actions()[:3]
    assert first.text() == "What Moyena knows…" and third.isSeparator()
    assert second.menu() is app.menu.memory_menu and second.text() == "Memory: off"
    first.trigger()
    assert app.knows_panel is not None and app.knows_panel.isVisible()
    turn_memory_on(app, factory)
    app._refresh_menu()
    assert second.text() == "Memory: on"


def test_let_her_remember_opens_the_consent_screen_and_turns_nothing_on(
    app: MoyenaApp, factory: Factory
) -> None:
    asked: list[int] = []

    def read_and_decline() -> ConsentResult:
        asked.append(1)
        return DECLINED

    app.ask_memory_consent = read_and_decline
    panel = open_panel(app)
    assert panel.memory_section.text() == MEMORY_OFF
    assert MEMORY_OFF == "Nothing yet. My memory is off, so I forget everything when I quit."
    assert panel.remember_button.text() == "Let her remember…"
    assert not panel.remember_button.isHidden() and panel.memory_button.isHidden()
    panel.remember_button.click()
    assert asked == [1]
    assert not app.config.memory.enabled and factory.built == []
    assert panel.memory_section.text() == MEMORY_OFF


def test_memory_turned_off_with_the_file_kept_does_not_claim_there_is_nothing(
    app: MoyenaApp, factory: Factory
) -> None:
    turn_memory_on(app, factory)
    app.ask_memory_turn_off = lambda: False  # keep what is stored
    app.toggle_memory()
    panel = open_panel(app)
    assert panel.memory_section.text() == MEMORY_OFF_KEPT
    assert not panel.remember_button.isHidden() and not panel.memory_button.isHidden()


def test_a_promise_to_check_back_is_shown_with_its_time(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moyena.state import policy as policy_module  # noqa: PLC0415

    monkeypatch.setattr("moyena.app._clock_in", lambda s: f"in {round(s / 60)} minutes")
    panel = open_panel(app)
    assert "I promised" not in panel.today_section.text()
    app.state.policy._follow_up = policy_module._FollowUp(
        Topic.COMPANION_CHAT, time.monotonic() + 1200.0, 1, None
    )
    panel.refresh()
    assert "I promised to check back at in 20 minutes." in panel.today_section.text()


def test_a_screen_kept_awake_is_told_only_when_the_state_says_so(
    app: MoyenaApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert app._screen_kept_awake() is None
    for says, expected in ((True, True), (False, None), (None, None)):
        state = SimpleNamespace() if says is None else SimpleNamespace(watching=says)
        monkeypatch.setattr(app.state, "last", SimpleNamespace(state=state))
        assert app._screen_kept_awake() is expected


# -- her one offer to remember ---------------------------------------------------------------


def said_in_a_new_conversation(app: MoyenaApp) -> tuple[str, list[Reply]]:
    """The user clicks her; what she says, and the replies. Then it is closed."""
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None
    text, replies = app.speech.bubble.text, list(spoken.replies)
    app.speech.bubble.closed.emit()
    app.model._reaction_started = (app.model._reaction_started or 0.0) - 60.0  # it has settled
    app.overlay.sync()
    return text, replies


def answer_the_offer(app: MoyenaApp, reply: Reply) -> None:
    start_a_conversation(app)
    spoken = app.speech.spoken
    assert spoken is not None and spoken.replies == MEMORY_OFFER.replies
    app.speech.bubble.replied.emit(reply)
    QApplication.processEvents()  # the consent screen opens after the click


OFFERED = [Reply.SHOW_ME_HOW, Reply.NOT_NOW, Reply.NEVER_MIND]


def test_she_offers_to_remember_once_ever_in_the_third_conversation(
    make_app: Build, tmp_path: Path
) -> None:
    app = make_app()
    for count in (1, 2):
        assert said_in_a_new_conversation(app)[1] != OFFERED
        assert saved(tmp_path)["offer_chats"] == count
    app.lifecycle.stop()
    app = make_app()  # the count outlives a quit
    text, replies = said_in_a_new_conversation(app)
    assert text == MEMORY_OFFER.text and replies == OFFERED
    assert [REPLY_LABELS[r] for r in replies] == ["Show me how", "Not now", "Never mind that"]
    for _ in range(3):
        assert said_in_a_new_conversation(app)[1] != OFFERED
    app.lifecycle.stop()
    app = make_app()
    for _ in range(3):
        assert said_in_a_new_conversation(app)[1] != OFFERED
    assert saved(tmp_path)["offer_chats"] == 3


@pytest.mark.parametrize("reply", OFFERED, ids=lambda r: r.value)
def test_only_show_me_how_opens_the_consent_screen_and_the_user_still_decides_there(
    app: MoyenaApp, factory: Factory, reply: Reply
) -> None:
    asked: list[int] = []

    def read_and_decline() -> ConsentResult:
        asked.append(1)
        return DECLINED

    app.ask_memory_consent = read_and_decline
    app.config = replace(app.config, memory_offer_chats=2)
    answer_the_offer(app, reply)
    assert asked == ([1] if reply is Reply.SHOW_ME_HOW else [])
    assert not app.config.memory.enabled and factory.built == []
    assert app.config.memory_offer_chats == 3  # whatever the answer, it was the only time


def test_she_does_not_offer_what_is_on_already(app: MoyenaApp, factory: Factory) -> None:
    turn_memory_on(app, factory)
    app.config = replace(app.config, memory_offer_chats=2)
    assert said_in_a_new_conversation(app)[1] != OFFERED


def test_agreeing_to_memory_ends_the_offer_for_good(app: MoyenaApp, factory: Factory) -> None:
    turn_memory_on(app, factory)
    assert app.config.memory_offer_chats == 3


def test_a_bubble_of_her_own_never_makes_or_counts_the_offer(app: MoyenaApp) -> None:
    app.config = replace(app.config, memory_offer_chats=2)
    now = time.monotonic()
    req = app.state.policy.interactions.issue(
        InteractionKind.SUGGEST_BREAK, "test", ("session", now), now, 600.0
    )
    app.speech.present(
        BehaviourDecision(
            DecisionKind.SUGGEST_BREAK, "test", now, request_id=req.id, attempt=req.attempts
        )
    )
    spoken = app.speech.spoken
    assert spoken is not None and spoken.text != MEMORY_OFFER.text
    assert app.config.memory_offer_chats == 2
