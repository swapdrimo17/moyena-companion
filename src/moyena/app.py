"""Wires the Qt-free core to the Qt UI and owns the event loop.

Milestone 1, App Awareness: the settings live in ``config.awareness`` and
reach the sensor, tracker, working memory and policy through
``StateController.set_awareness`` (at start and on every change, see
``_set_awareness``). The App Awareness menu, "Not while I'm in this app"
(``QuietAppRequested``), "What do you know?" (``TransparencyRequested``) and
the "What Moyena knows" panel (``KnowsPanel``) are wired here. No app name or
bundle id is logged.

Milestone 2, persistent memory. Off by default, and off means nothing: no
service, no recorder, no thread, no file, and none of the memory service, its
store, ``sqlite3``, the recorders or the memory windows is imported. The
service (``memory_factory``; the real one is imported only then) is built when
the user turns memory on, or at launch when ``[memory] enabled`` is set or a
memory file is kept from before. The recorders are built with it and never
without it. Turning memory on always goes through the consent screen; the
Memory window and the "What Moyena knows" panel talk to ``self.memory``, the
one port the app has for its whole life (``NullMemory`` until a service
exists). With memory on the panel also shows what she recalls from earlier
days: ``_RecallView`` holds memory's retriever, built when the panel first
asks and never with memory off, and lets go of its lines at any forget. The
behaviour controller gets the service, the sitting recorder and
the recall gate when it is built, if memory is on at launch, and through its
``set_memory`` when memory is turned on or off later; the tracker takes its
stint sink only once, so it is given ``_StintSwitch``, which does nothing
until the stint recorder is attached. With memory on the older reply counts
are no longer written, so the policy's learned ordering of moments is seeded
from memory instead: read once when memory can first be read, dropped at once
by a forget that could have removed an answer and read again after its
answer, and dropped for the reply counts' own seed when memory is turned
off. Logs say what happened in fixed words
and counts: never a stored value, an app or a path inside the memory folder.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import signal
import socket
import sys
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from enum import Enum
from functools import partial
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from PySide6.QtCore import (
    QDateTime,
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QSocketNotifier,
    Qt,
    QTimer,
)
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from moyena import config as config_mod
from moyena.appearance.skins import skin_named
from moyena.awareness.apps import AppSensor
from moyena.awareness.model import (
    PRIVATE_APP,
    AppIdentity,
    AppStint,
    InteractionMode,
    Knowledge,
    StintForget,
    StintSink,
)
from moyena.awareness.webapps import canonical_bundle_id, covered_by_private
from moyena.character.fold.activities import catalogue_for
from moyena.character.interactions import InteractionKind
from moyena.character.movement import Point
from moyena.character.perception_reactions import PerceptionReactions
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.character.utility import Surroundings
from moyena.core.event_bus import EventBus
from moyena.core.events import (
    AwarenessChanged,
    CharacterState,
    PausedChanged,
    QuitRequested,
    ReduceMotionChanged,
    VisibilityChanged,
)
from moyena.core.lifecycle import Lifecycle
from moyena.dialogue.catalogue import LineChooser, duration_phrase
from moyena.dialogue.feedback import (
    FeedbackRecord,
    MemoryConsentRequested,
    Outcome,
    QuietAppRequested,
    RecallStopRequested,
    TransparencyRequested,
)
from moyena.dialogue.feedback_store import FILENAME as FEEDBACK_FILENAME
from moyena.dialogue.feedback_store import FeedbackRow, FeedbackStore
from moyena.interpretation.presence import Presence, PresenceTracker
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    Category,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetLegacyCounts,
    ForgetRange,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    MemoryEvent,
    MemoryPort,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    NullMemory,
    OnDone,
    OnResult,
    PreferenceKey,
    QueryResult,
    TablePageQuery,
)
from moyena.perception.isolation.errors import WORKER_LOST_HELP
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySource
from moyena.state.engine import EngineOutput
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.pacing import FILENAME as PACING_FILENAME
from moyena.state.pacing import PacingStore
from moyena.state.policy import PolicyConfig
from moyena.state.schema import MOMENT_TOPICS, ActivityState, ComputerState, Topic
from moyena.ui.diagnostics import DiagnosticsPanel
from moyena.ui.knows_panel import KnowsPanel, Recalled
from moyena.ui.knows_words import Now, Today, apps_in_front
from moyena.ui.macos import (
    IS_MACOS,
    DisplayOptionsWatcher,
    LaunchFocusGuard,
    SwitchWatcher,
    make_accessory_app,
    prepare_qt_environment,
    reduce_motion_enabled,
)
from moyena.ui.overlay import OverlayWindow
from moyena.ui.perception_controller import (
    CameraFactory,
    ExtractorFactory,
    PerceptionController,
)
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech import SpeechController
from moyena.ui.state_controller import StateController
from moyena.ui.tray import (
    MEMORY_NOT_RECORDING_STATUS,
    MEMORY_STATUS,
    PRIVATE_LIST_DAMAGED,
    PRIVATE_LIST_DAMAGED_STATUS,
    AwarenessActions,
    AwarenessMenuState,
    ControlMenu,
    MemoryActions,
    MemoryMenuState,
    Tray,
    awareness_explanation,
    character_icon,
    list_full_message,
)

if TYPE_CHECKING:
    from moyena.dialogue.recall_talk import RecallTalk
    from moyena.memory.activity import SittingRecorder, StintRecorder
    from moyena.memory.answers import AnswerRecorder, PreferenceRecorder
    from moyena.memory.recall import RecallGate, RecallSnapshot
    from moyena.memory.retrieval import MemoryContext
    from moyena.ui.memory_bridge import UiPoster
    from moyena.ui.memory_consent import ConsentResult
    from moyena.ui.memory_window import MemoryWindow

log = logging.getLogger(__name__)

# Notifications closer together than this are one switch (a swipe posts a Space
# change and an app activation, sometimes well apart on a slow swipe).
SWITCH_BURST = 1.0
SWITCH_STARTUP_GRACE = 2.0  # seconds after start when switches are not the user's
# During a Space swipe macOS briefly reports the window as not exposed, and a
# hidden character does not animate. Retry this often, for this long, until
# the window is drawn on the new Space again.
ARRIVAL_RETRY_MS = 40
ARRIVAL_RETRY_FOR = 1.5
ARRIVAL_NOT_SEEN = "ambient is not running"
LONG_STRETCH_SECONDS = 45 * 60.0  # active this long without a break: ``Surroundings.long_stretch``
AWARENESS_PAUSE_SECONDS = 3600.0  # "Pause App Awareness for an Hour"

# Milestone 2: persistent memory.
POLICY_VERSION = 1
"""Which rules the behaviour policy follows, as the row of an answer records
it. Raise it when a change to the policy changes what an answer means."""
MEMORY_FILENAME = "memory.sqlite3"  # in ``config.memory_dir``; the service owns it
MEMORY_FORGET_MARKER = "forget.pending"  # a delete that was not finished before a kill
MEMORY_CLOSE_SECONDS = 2.0  # how long quitting waits for memory, at most
EXPORT_FILENAME = "moyena-memory.json"
RECALL_VIEW_DEADLINE_S = 0.5  # memory's time to answer for "What Moyena knows"; nobody waits
_ANSWER_TABLES = frozenset({"interaction", "legacy_reply_count"})
SEED_NOT_READ = (
    "Memory: earlier answers could not be read, so they order nothing until the next launch"
)
MEMORY_UNAVAILABLE = (
    "Memory could not be turned on, so it stays off and nothing is recorded. "
    "Try again from Moyena's menu."
)


def _utc_offset_min() -> int:
    """Minutes this Mac's clock is ahead of UTC now."""
    offset = dt.datetime.now().astimezone().utcoffset() or dt.timedelta()
    return round(offset.total_seconds() / 60)


def _takes_answers(scope: ForgetScope) -> bool:
    """Whether a forget can remove an answer the user clicked or a reply count
    that was brought along: what the policy's learned ordering is seeded
    from. Forgetting an app does not: the answer stays, without its app."""
    if isinstance(scope, ForgetCategory):
        return scope.category is Category.ANSWERS
    if isinstance(scope, ForgetRecord):
        return scope.table in _ANSWER_TABLES
    return isinstance(
        scope,
        ForgetEverything | ForgetDay | ForgetRange | ForgetRecentChoices | ForgetLegacyCounts,
    )


def _memory_days() -> tuple[str, str]:
    """Today's memory day (it starts at 04:00) and the one before it."""
    today = memory_day(round(time.time()), _utc_offset_min())
    yesterday = dt.date.fromisoformat(today) - dt.timedelta(days=1)
    return today, yesterday.isoformat()


def _clock_in(seconds: float) -> str:
    """The time of day ``seconds`` from now, as this Mac writes it ("9:40 PM")."""
    at = QDateTime.fromSecsSinceEpoch(round(time.time() + seconds))
    return QLocale.system().toString(at.time(), QLocale.FormatType.ShortFormat)


class MemoryServiceLike(MemoryPort, Protocol):
    """What the app calls on the memory service beyond ``MemoryPort``
    (``moyena.memory.service.MemoryService``; tests pass a small fake)."""

    @property
    def needs_consent(self) -> bool: ...

    @property
    def file_path(self) -> Path: ...

    @property
    def settings(self) -> MemorySettings: ...

    def start(self) -> None: ...

    def grant_consent(
        self,
        *,
        answers: bool,
        activity: bool,
        apps: bool,
        on_done: Callable[[bool], None] | None = None,
    ) -> None: ...

    def set_settings(self, settings: MemorySettings) -> None: ...

    def hold_open(self) -> None: ...

    def release(self) -> None: ...

    def notices(self) -> tuple[str, ...]: ...

    def import_legacy_counts(
        self, rows: Sequence[tuple[str, str, int]], on_done: Callable[[bool], None]
    ) -> None: ...


class MemoryFactory(Protocol):
    """Builds the memory service: the folder its file lives in, the
    ``[memory]`` settings, the function that carries its results onto the UI
    thread, and the private list as it stands."""

    def __call__(
        self,
        folder: Path,
        *,
        settings: MemorySettings,
        post: Callable[[Callable[[], None]], None],
        private_apps: Collection[str],
    ) -> MemoryServiceLike: ...


def _real_memory_service(
    folder: Path,
    *,
    settings: MemorySettings,
    post: Callable[[Callable[[], None]], None],
    private_apps: Collection[str],
) -> MemoryServiceLike:
    """The real service. Its module (and through it the store and
    ``sqlite3``) is imported here and nowhere else in the app, so that with
    memory off none of it is ever loaded. It is a plain import statement, not
    a name in a string: the packaged app holds only the modules PyInstaller
    can find by reading the imports."""
    from moyena.memory.service import MemoryService  # noqa: PLC0415

    return MemoryService(folder, settings=settings, post=post, private_apps=private_apps)


def _why_not(exc: Exception) -> str:
    """The kind of error only: its text could hold a path or a value. A
    missing module is named, which is neither."""
    missing = f": {exc.name}" if isinstance(exc, ModuleNotFoundError) else ""
    return type(exc).__name__ + missing


class _MemorySwitch:
    """The app's one ``MemoryPort``: ``NullMemory`` until a service exists,
    then the service. Whoever is built before memory is turned on (the
    behaviour controller, the Memory window) holds this and needs no second
    port later. Forget listeners added before the service exists reach it
    when it is attached. ``on_emptied`` is called after a delete of
    everything asked for through this port has been answered (and after its
    own ``on_done``): the consent went with the file. ``on_forget_asked``
    and ``on_forget_answered`` are called around every forget that will be
    answered, one for one: before it is handed on, and after its ``on_done``
    (or when it could not be handed on at all). ``answer_wanted`` says of a
    forget nobody else waits for whether the app itself needs its answer, and
    ``on_forget_failed`` is called when a delete could not be confirmed."""

    def __init__(
        self,
        on_emptied: Callable[[], None],
        on_forget_asked: Callable[[], None] = lambda: None,
        on_forget_answered: Callable[[], None] = lambda: None,
        answer_wanted: Callable[[ForgetScope], bool] = lambda _scope: False,
        on_forget_failed: Callable[[], None] = lambda: None,
    ) -> None:
        self._port: MemoryPort = NullMemory()
        self._listeners: list[Callable[[ForgetScope], None]] = []
        self._on_emptied = on_emptied
        self._on_forget_asked = on_forget_asked
        self._on_forget_answered = on_forget_answered
        self._answer_wanted = answer_wanted
        self._on_forget_failed = on_forget_failed

    def attach(self, port: MemoryPort) -> None:
        self._port = port
        for listener in self._listeners:
            port.add_forget_listener(listener)

    @property
    def state(self) -> MemoryState:
        return self._port.state

    @property
    def generation(self) -> int:
        return self._port.generation

    @property
    def preferences_loaded(self) -> bool:
        return self._port.preferences_loaded

    @property
    def stated_preferences(self) -> Mapping[PreferenceKey, str]:
        return self._port.stated_preferences

    def submit(self, event: MemoryEvent) -> None:
        self._port.submit(event)

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        everything = isinstance(scope, ForgetEverything)
        if on_done is None and not everything and not self._answer_wanted(scope):
            self._port.forget(scope)  # nobody waits for it, and no answer is asked for
            return
        open_ = [True]  # this forget has not been answered yet

        def settled() -> None:
            if open_[0]:
                open_[0] = False
                self._on_forget_answered()

        def answered(ok: bool) -> None:
            if not ok:
                self._on_forget_failed()
            try:
                if on_done is not None:
                    on_done(ok)
                if everything:
                    self._on_emptied()
            finally:
                settled()

        self._on_forget_asked()
        try:
            self._port.forget(scope, answered)
        except Exception:
            self._on_forget_failed()
            settled()  # it was not taken: no answer will follow
            raise

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        self._port.sync_private_apps(bundle_ids)

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        self._listeners.append(listener)
        self._port.add_forget_listener(listener)

    def tick(self, wall: float, monotonic: float) -> None:
        self._port.tick(wall, monotonic)

    def flush(self) -> None:
        self._port.flush()

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        self._port.query(query, on_result, deadline_s=deadline_s)

    def export(self, path: Path, on_done: OnDone) -> None:
        self._port.export(path, on_done)

    def close(self, timeout_s: float = 2.0) -> None:
        self._port.close(timeout_s)


class _Tally:
    """The queries of one request for the lines from earlier days: how many
    were asked, and how many memory read and answered in time."""

    __slots__ = ("asked", "due", "read")

    def __init__(self, due: float) -> None:
        self.asked = 0
        self.read = 0
        self.due = due


class _CountedPort(_MemorySwitch):
    """The port the recall view's retriever asks through: the app's port,
    with the queries of each request counted. The retriever answers with what
    it has when a query fails or is late; the count tells that answer from
    one where memory was read in full. Nothing else differs."""

    def __init__(self, port: MemoryPort, now: Callable[[], float]) -> None:
        super().__init__(lambda: None)
        self.attach(port)
        self._now = now
        self._tally = _Tally(0.0)

    def count(self, due: float) -> _Tally:
        """A new count, for the request that is asked next."""
        self._tally = _Tally(due)
        return self._tally

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        tally = self._tally
        tally.asked += 1

        def answered(result: QueryResult) -> None:
            # Read, from the file as it is now, and in time.
            if result.ok and result.generation == self.generation and self._now() <= tally.due:
                tally.read += 1
            on_result(result)

        super().query(query, answered, deadline_s=deadline_s)


class _RecallView:
    """What "What Moyena knows" shows under "I remember": memory's retriever
    and a few named queries, asked without waiting for them, and the sentences
    made from their last answer (``knows_memory``).

    It is built the first time the panel needs it with memory on, and never
    before: with memory off there is no retriever, and its module is not
    imported. ``apps``: whether the user keeps app history now; without it no
    app is named. ``app_name`` names an app, and never a private one.

    Nothing that may have been forgotten is shown. The lines go at once when
    anything is forgotten (``emptied`` is then called, inside the forget, and
    must ask nothing of memory), and whatever was asked before that is void.
    A context whose generation is gone is dropped when it is looked at. An
    answer where memory was not read in full is a failure, never "nothing".
    ``changed`` is called when an answer has arrived. Nothing here is logged.
    """

    def __init__(
        self,
        port: MemoryPort,
        *,
        changed: Callable[[], None],
        emptied: Callable[[], None],
        apps: Callable[[], bool],
        app_name: Callable[[str], str],
    ) -> None:
        from moyena.memory.retrieval import StructuredRetriever  # noqa: PLC0415 (only with memory)
        from moyena.ui.knows_memory import CHAR_BUDGET  # noqa: PLC0415

        self._apps = apps
        self._app_name = app_name
        self._rows: list[Mapping[str, object]] = []  # what the named queries gave so far
        self._today = ""  # the memory day of the request
        self._port = _CountedPort(port, self._now)
        self._retriever = StructuredRetriever(
            self._port,
            now=self._now,
            utc_offset_min=_utc_offset_min,
            app_facts=True,
            char_budget=CHAR_BUDGET,
        )
        self._changed = changed
        self._emptied = emptied
        self._serial = 0  # the request whose answer is still wanted
        self._context: MemoryContext | None = None  # what the lines were made from
        self._lines: tuple[tuple[Knowledge, str], ...] = ()
        self._answered = False
        self._failed = False
        self._looking = False
        port.add_forget_listener(self._on_forget)

    @staticmethod
    def _now() -> float:
        return time.monotonic()

    def ask(self) -> None:
        """Ask memory again. This returns at once: the answer comes through
        memory's callbacks, and until it does the lines stay as they are."""
        from moyena.memory.retrieval import Purpose, RetrievalQuery  # noqa: PLC0415
        from moyena.ui.knows_memory import MOST_FACTS, more_queries  # noqa: PLC0415

        self._serial += 1
        serial = self._serial
        self._rows = []
        self._today = _memory_days()[0]
        tally = self._port.count(self._now() + RECALL_VIEW_DEADLINE_S)
        zone = dt.timezone(dt.timedelta(minutes=_utc_offset_min()))
        query = RetrievalQuery(
            Purpose.PROACTIVE, None, dt.datetime.fromtimestamp(time.time(), zone), MOST_FACTS
        )
        try:
            if self._port.state is MemoryState.ON:
                # Memory answers in the order it is asked, so these are in when
                # the context is; one that is not makes the count fall short.
                for more in more_queries(self._today):
                    self._port.query(
                        more, partial(self._row, serial), deadline_s=RECALL_VIEW_DEADLINE_S
                    )
            self._retriever.context_for(
                query,
                deadline_s=RECALL_VIEW_DEADLINE_S,
                on_context=partial(self._take, serial, tally),
            )
        except Exception:
            self._take(serial, tally, None)
            raise

    def _row(self, serial: int, result: QueryResult) -> None:
        if serial == self._serial and result.ok:
            self._rows += result.rows

    def _take(self, serial: int, tally: _Tally, context: MemoryContext | None) -> None:
        if serial != self._serial:
            return  # asked before a newer request, a forget or a close: not wanted
        self._serial += 1  # one answer for one request
        rows, self._rows = self._rows, []
        self._context, self._lines = None, ()
        read = context is not None and tally.asked > 0 and tally.read == tally.asked
        if context is not None and read and self._retriever.is_current(context):
            from moyena.ui.knows_memory import remembered  # noqa: PLC0415

            # Only its generation is kept: the facts may be about an app.
            self._context = replace(context, facts=())
            self._lines = remembered(
                context.facts, rows, today=self._today, apps=self._apps(), app_name=self._app_name
            )
        self._answered = True
        self._failed = not read
        if not self._looking:
            self._changed()

    def shown(self) -> Recalled:
        """What to show now. Called about once a second while the panel is
        open, so a request memory never answered ends here, as a failure."""
        self._looking = True
        try:
            self._retriever.expire()
        finally:
            self._looking = False
        context = self._context
        if context is not None and not self._retriever.is_current(context):
            self.empty()  # that generation was forgotten
        elif self._answered and not self._failed and self._port.state is not MemoryState.ON:
            self.empty()  # memory stopped: what it said is not kept on show
            self._answered = self._failed = True
        return Recalled(self._lines, self._answered, self._failed)

    def empty(self) -> None:
        """Hold no line, and take no answer to what was asked so far."""
        self._serial += 1
        self._context, self._lines, self._rows = None, (), []
        self._answered = self._failed = False

    def _on_forget(self, scope: ForgetScope) -> None:
        self.empty()
        self._emptied()


class _StintSwitch:
    """The tracker's ``StintSink`` for the app's whole life. The tracker takes
    its sink once, when it is built; the stint recorder exists only while a
    memory service does. Without one nothing is kept, as with no sink."""

    def __init__(self) -> None:
        self.target: StintSink | None = None

    def record_stint(self, stint: AppStint) -> None:
        if self.target is not None:
            self.target.record_stint(stint)

    def forget(self, scope: StintForget) -> None:
        if self.target is not None:
            self.target.forget(scope)


class _FeedbackTee:
    """The policy's feedback sink once a memory service exists. An answer
    goes to the answer recorder, which hands it on only while memory is on.
    The older reply counts (``FeedbackStore``) get it only while memory is
    not on: with memory on, feedback.json is no longer written. A bubble
    that ended without an answer never reaches memory at all. A recorder
    that fails never costs the policy its answer."""

    def __init__(
        self,
        store: FeedbackStore,
        recorder: AnswerRecorder,
        memory_on: Callable[[], bool],
        on_answer: Callable[[], None],
    ) -> None:
        self._on_answer = on_answer  # memory is about to hold another answer
        self._store = store
        self._recorder = recorder
        self._memory_on = memory_on
        self.faults = 0

    def record(self, feedback: FeedbackRecord) -> None:
        if not self._memory_on():
            self._store.record(feedback)
        try:
            self._recorder.record(feedback)  # does nothing unless memory is on
            self._on_answer()
        except Exception as exc:
            self.faults += 1
            if self.faults == 1:  # the kind of error only: never what it was about
                log.warning("An answer could not be handed to memory (%s)", type(exc).__name__)

    def record_outcome(self, topic: Topic, outcome: Outcome) -> None:
        if not self._memory_on():
            self._store.record_outcome(topic, outcome)


class _ShownWatch(QObject):
    """Tells when a window is shown and when it is hidden or closed, before
    the window itself hears of it."""

    def __init__(
        self, window: QWidget, on_shown: Callable[[], None], on_hidden: Callable[[], None]
    ) -> None:
        super().__init__(window)
        self._on_shown = on_shown
        self._on_hidden = on_hidden
        window.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt override)
        kind = event.type()
        if kind == QEvent.Type.Show:
            self._on_shown()
        elif kind == QEvent.Type.Hide:
            self._on_hidden()
        return False


_CAMERA_STATUS = {
    CameraState.DISABLED: "off",
    CameraState.AWAITING_PERMISSION: "waiting for permission",
    CameraState.STARTING: "starting",
    CameraState.ACTIVE: "on",
    CameraState.RECONNECTING: "reconnecting",
    CameraState.UNAVAILABLE: "unavailable",
    CameraState.PERMISSION_DENIED: "access denied",
    CameraState.ISOLATION_UNAVAILABLE: "off (privacy isolation could not be set up)",
    CameraState.STOPPING: "turning off",
    CameraState.RELEASE_UNCONFIRMED: "stopping; release not confirmed",
}


class MoyenaApp:
    def __init__(
        self,
        qt_app: QApplication,
        config_path: Path,
        *,
        reset_position: bool = False,
        diagnostics: bool | None = None,
        camera_factory: CameraFactory | None = None,
        extractor_factory: ExtractorFactory | None = None,
        activity_source: ActivitySource | None = None,
        policy_config: PolicyConfig | None = None,
        app_sensor: AppSensor | None = None,
        feedback_path: Path | None = None,
        memory_factory: MemoryFactory | None = None,
    ) -> None:
        """``app_sensor``: the front-app sensor (macOS by default; tests pass a
        fake). ``feedback_path``: where the opt-in reply counts live; by
        default the data directory for the default config, otherwise beside
        ``config_path``. ``memory_factory``: builds the memory service when
        memory is turned on (the real one by default; tests pass a fake)."""
        self.qt = qt_app
        self.config_path = config_path
        self.config = config_mod.load(config_path)
        if reset_position:
            self.config = self.config.with_position(None)
        self.bus = EventBus()
        self.lifecycle = Lifecycle(self.bus)
        self.model = self._create_model()
        self.renderer = self._create_renderer()

        qt_app.setQuitOnLastWindowClosed(False)
        qt_app.setApplicationName("Moyena")
        make_accessory_app()
        # create_qt_app stops Qt activating Moyena in place of the app it was
        # launched from (e.g. a terminal). Should it happen anyway, hand focus
        # back and check that it stuck, but only until the user acts.
        self.focus_guard = LaunchFocusGuard()
        self.focus_guard.start(qt_app)

        self.overlay = self._create_overlay()
        # Perception: camera -> observations -> presence -> character reactions.
        settings = self.config.perception
        self.perception = PerceptionController(
            self.bus,
            self.lifecycle,
            settings,
            config_mod.model_path(settings),
            camera_factory=camera_factory,
            extractor_factory=extractor_factory,
            absence_confirmed=lambda: self.presence.absence_confirmed,
        )
        self.presence = PresenceTracker(self.bus)
        self.presence.attach()
        # Camera badge only; greetings and break offers come from the policy.
        self.reactions = PerceptionReactions(
            self.bus, self.model, greet=False, on_change=self._sync_overlay
        )
        self.reactions.attach()
        # Milestone 1: the opt-in reply counts, the policy's feedback sink.
        if feedback_path is None and config_path != config_mod.default_config_path():
            feedback_path = config_path.with_name(FEEDBACK_FILENAME)
        self.feedback_store = FeedbackStore(
            feedback_path, enabled=self.config.awareness.feedback_store
        )
        self._prepare_memory(memory_factory)
        # Human state: works with or without the camera.
        self.state = StateController(
            self.bus,
            activity_source=activity_source,
            policy_config=policy_config,
            absence_confirmed=lambda: self.presence.absence_confirmed,
            app_sensor=app_sensor,
            feedback=self.feedback_store,
            camera_present=self._camera_present,
            stint_sink=self._stint_switch,
            # All three None unless memory is on at launch; later changes
            # reach the controller through ``_sync_state_memory``.
            memory_port=self._state_parts[0],
            sitting=self._state_parts[1],
            recall_gate=self._state_parts[2],
        )
        prefs = self.config.companion
        self.state.set_quiet(prefs.quiet_mode)
        self._attach_awareness()
        self.state_reactions, self.speech = self._attach_proactive(prefs)
        self._attach_recall_talk()
        # After the user's preferences: Don't disturb comes back capped at
        # their own setting, not the default.
        self._restore_pacing()
        self._context_unsubscribe = self._attach_character_context()
        self.diagnostics_enabled = settings.diagnostics if diagnostics is None else diagnostics
        self.diagnostics: DiagnosticsPanel | None = None

        self.menu = self._build_menu()
        # The menu bar or right-click menu opening is the user's; so is
        # whatever they pick from it (diagnostics): focus is theirs to give.
        self.menu.menu.aboutToShow.connect(self.focus_guard.user_acted)
        self.menu.menu.aboutToShow.connect(self._refresh_menu)  # tray too: live status
        self.tray = Tray(character_icon(self.renderer), self.menu)

        self.overlay.clicked.connect(self._on_click)
        self.overlay.moved.connect(self._on_moved)
        self.overlay.menu_requested.connect(self._on_menu)

        self.bus.subscribe(PausedChanged, self._on_paused)
        self.bus.subscribe(VisibilityChanged, self._on_visibility)
        self.bus.subscribe(QuitRequested, lambda _e: self.qt.quit())
        self.bus.subscribe(AwarenessChanged, lambda _e: self._sync_overlay())
        self.perception.state_changed.connect(self._refresh_menu)

        self._add_shutdown_hooks(qt_app)
        self._install_signal_handlers()

    def _add_shutdown_hooks(self, qt_app: QApplication) -> None:
        qt_app.aboutToQuit.connect(self.lifecycle.stop)
        self.lifecycle.add_shutdown_hook("close tray", self.tray.close)
        self.lifecycle.add_shutdown_hook("close overlay", self._close_overlay)
        self.lifecycle.add_shutdown_hook("close speech bubble", self.speech.shutdown)
        self.lifecycle.add_shutdown_hook("save config", self._save_config)
        self.lifecycle.add_shutdown_hook("log switch timing", self._log_switch_timing)
        # Hooks run newest first: memory closes after the human state stopped,
        # so the stint and the sitting that end at quit are handed over first.
        self.lifecycle.add_shutdown_hook("close memory", self._close_memory)
        self.lifecycle.add_shutdown_hook("stop human state", self.state.stop)
        self.lifecycle.add_shutdown_hook("close app awareness panel", self._close_knows_panel)
        self.lifecycle.add_shutdown_hook("close memory window", self._close_memory_window)
        self.lifecycle.add_shutdown_hook("detach character context", self._context_unsubscribe)
        # Hooks run newest first: the camera is released before anything else.
        self.lifecycle.add_shutdown_hook("close diagnostics", self._close_diagnostics)
        self.lifecycle.add_shutdown_hook("stop perception", self._stop_perception)

    def _attach_proactive(
        self, prefs: config_mod.CompanionSettings
    ) -> tuple[StateReactions, SpeechController]:
        """Policy decisions -> the character -> (Phase 5C.1) words in a speech
        bubble beside it: predefined lines, no model."""
        policy = self.state.engine.policy
        policy.set_session_reminder(prefs.break_reminder, prefs.break_reminder_minutes)
        policy.set_dialogue_preferences(
            frequency=prefs.check_ins,
            check_in_minutes=prefs.check_in_minutes,
            do_not_disturb_minutes=prefs.do_not_disturb_minutes,
            remind_later_minutes=prefs.remind_later_minutes,
        )
        reactions = StateReactions(
            self.bus, self.model, on_change=self._sync_overlay, policy=policy
        )
        reactions.attach()
        speech = SpeechController(
            self.bus,
            self.model,
            policy,
            self.overlay,
            self.renderer,
            chooser=LineChooser(hour=lambda: time.localtime().tm_hour),
            on_dismiss=self.dismiss_offer,
            calm=lambda: self.config.character.calm_mode,
            reduce_motion=lambda: self._reduce_motion,
        )
        speech.offer_memory = self._offers_memory_now
        speech.attach()
        reactions.on_presented = speech.present
        self.bus.subscribe(OfferWithdrawn, self._on_offer_withdrawn)
        return reactions, speech

    def _attach_awareness(self) -> None:
        """App Awareness as the config has it (off unless the user turned it
        on), and the reply counts kept so far seeding the policy."""
        self.state.policy.seed_preferences(self.feedback_store.positive_counts())
        self.confirm_awareness: Callable[[str], bool] = self._ask_to_turn_on_awareness
        self.tell_user: Callable[[str], None] = self._show_message
        self.knows_panel: KnowsPanel | None = None
        self._counted_before = (0, 0)  # her bubbles and the answers, when last cleared
        self._awareness_pause_timer = QTimer(self.qt)
        self._awareness_pause_timer.setSingleShot(True)
        self._awareness_pause_timer.timeout.connect(self.resume_awareness)
        self._awareness_paused_until: float | None = None
        self._menu_app: AppIdentity | None = None  # the app the menu offers to mark
        # Milestone 2. Memory was handed the private list when it started,
        # before the tracker hears of it here; the stint recorder is attached
        # only after the tracker has named the whole list once, so that is
        # not one delete for each app on it.
        self.state.set_awareness(self.config.awareness)
        self._attach_recorders()
        self.bus.subscribe(QuietAppRequested, self._on_quiet_app_requested)
        self.bus.subscribe(TransparencyRequested, lambda _e: self.show_knows_panel())
        self.bus.subscribe(RecallStopRequested, self._on_recall_stop_requested)
        # After the click was handled: the screen waits for its answer, and
        # her own line about it should be up by then.
        self.bus.subscribe(
            MemoryConsentRequested, lambda _e: QTimer.singleShot(0, self.offer_consent)
        )

    def _restore_pacing(self) -> None:
        """Don't disturb and the mode's pacing hold across a restart. Called
        once the policy has the user's preferences (``_attach_proactive``):
        the time left is capped at their Don't disturb setting. Beside a
        non-default config (tests, a second copy), like the reply counts, so
        one copy never inherits another's pacing."""
        pacing_path = None
        if self.config_path != config_mod.default_config_path():
            pacing_path = self.config_path.with_name(PACING_FILENAME)
        self.pacing_store = PacingStore(pacing_path)
        policy = self.state.policy
        policy.restore_pacing(self.pacing_store.load(), time.monotonic(), time.time())
        policy.on_pacing_change = self._save_pacing
        self.lifecycle.add_shutdown_hook("save pacing", self._save_pacing)

    def _save_pacing(self) -> None:
        self.pacing_store.save(self.state.policy.pacing(time.monotonic(), time.time()))

    def _create_model(self) -> CharacterModel:
        model = CharacterModel(
            self.bus,
            reaction_duration=self.config.reaction_seconds,
            ambient=True,
            personality=self.config.character.personality,
        )
        ch = self.config.character
        model.set_preferences(
            hop_frequency=ch.hop_frequency,
            arrival=ch.arrival_jump,
            activity_frequency=ch.activity_frequency,
        )
        model.set_catalogue(catalogue_for(skin_named(ch.skin)))
        log.info("Character seed %d", model.seed)  # quote it in bug reports
        return model

    def _create_renderer(self) -> CharacterRenderer:
        # The system's Reduce Motion setting, read once here and again when
        # it changes (``refresh_reduce_motion``); never per frame.
        self._reduce_motion = reduce_motion_enabled()
        renderer = CharacterRenderer(skin_named(self.config.character.skin))  # Phase 5A
        renderer.set_motion_preferences(  # Phase 5C.2: Moyena's reactions
            calm=self.config.character.calm_mode,
            reduced=self._reduce_motion,
            quiet=self.config.companion.quiet_mode,
        )
        return renderer

    def _create_overlay(self) -> OverlayWindow:
        overlay = OverlayWindow(
            self.model,
            self.renderer,
            height=self.config.height,
            idle_fps=self.config.idle_fps,
            active_fps=self.config.active_fps,
            window_mode=self.config.window_mode,
        )
        mv = self.config.movement  # Phase 5B: stationary unless the user opted in
        self.model.set_movement(mv.frequency if mv.explores else None)
        overlay.set_movement(mv.explores, mv.range_fraction)
        return overlay

    def _attach_character_context(self) -> Callable[[], None]:
        """The character's ambient behaviour follows the existing human-state
        output (which works with the camera off); it never asks for more sensing."""
        self.model.set_context(
            quiet=self.config.companion.quiet_mode, calm=self.config.character.calm_mode
        )
        return self.bus.subscribe(HumanStateUpdated, self._on_human_state)

    def _build_menu(self) -> ControlMenu:
        prefs = self.config.companion
        menu = ControlMenu(
            on_toggle_visible=self.toggle_visible,
            on_toggle_paused=self.toggle_paused,
            on_quit=lambda: self.lifecycle.request_quit("menu"),
            on_toggle_camera=self.perception.toggle,
            on_diagnostics=self.show_diagnostics if self.diagnostics_enabled else None,
            on_toggle_quiet=self.toggle_quiet,
            on_toggle_break_reminder=self.toggle_break_reminder,
            on_reset_baseline=self.state.reset_baseline,
            on_toggle_calm=self.toggle_calm,
            on_hop_frequency=self.set_hop_frequency,
            on_activity_frequency=self.set_activity_frequency,
            on_toggle_arrival=self.toggle_arrival,
            on_toggle_window_mode=self.toggle_window_mode if IS_MACOS else None,
            on_skin=self.set_skin,  # Phase 5A
            on_movement_mode=self.set_movement_mode,
            on_movement_frequency=self.set_movement_frequency,
            on_return_home=self.return_to_resting_place,
            on_walk=self.take_a_walk,
            on_check_ins=self.set_check_ins,  # Phase 5C.1
            on_end_do_not_disturb=self.end_do_not_disturb,
            on_start_do_not_disturb=self.start_do_not_disturb,
            awareness=AwarenessActions(  # Milestone 1
                on_toggle=self.toggle_awareness,
                on_mode=self.set_interaction_mode,
                on_pause=self.toggle_awareness_pause,
                on_toggle_generic_names=self.toggle_generic_names,
                on_mark_current=self.mark_current_app,
                on_remove_app=self.remove_listed_app,
                on_toggle_feedback_store=self.toggle_feedback_store,
                on_show_knows=self.show_knows_panel,
            ),
            memory=MemoryActions(  # Milestone 2
                on_toggle=self.toggle_memory,
                on_show=self.show_memory_window,
                on_stop_recall=self.stop_looking_back,
            ),
        )
        menu.refresh_quiet(prefs.quiet_mode)
        menu.refresh_calm(self.config.character.calm_mode)
        menu.refresh_animation(
            hop_frequency=self.config.character.hop_frequency,
            activity_frequency=self.config.character.activity_frequency,
            arrival=self.config.character.arrival_jump,
        )
        menu.refresh_window_mode(self.config.window_mode)
        menu.refresh_skin(self.renderer.skin.id)  # Phase 5A
        menu.refresh_movement(
            mode=self.config.movement.mode, frequency=self.config.movement.frequency
        )
        menu.refresh_walk(self.renderer.walks and not self.renderer.stays_put)
        menu.refresh_break_reminder(prefs.break_reminder, prefs.break_reminder_minutes)
        return menu

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        self.lifecycle.start()
        self.state.start()
        self.overlay.place(self.config.position)
        self.overlay.show()
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        self._watch_switches()
        self._watch_display_options()
        # Once, when the start-up is over: the first speech bubble's one-off
        # set-up, so it does not hold up her frames when it appears.
        self.speech.bubble.prewarm_soon()
        log.info("Moyena started at (%d, %d)", self.overlay.x(), self.overlay.y())

    def run(self, on_started: Callable[[], None] | None = None) -> int:
        self.start()
        if on_started is not None:
            # Fires once the event loop has processed the first show/paint.
            QTimer.singleShot(0, on_started)
        try:
            code = self.qt.exec()
        finally:
            self.lifecycle.stop()
        return code

    def _close_overlay(self) -> None:
        self.overlay.shutdown()

    def _save_config(self) -> None:
        # Phase 5B: the resting place (where the user put it), not wherever an
        # exploration happens to have left it.
        pos = self.overlay.resting_position
        self.config = self.config.with_position(pos)
        try:
            config_mod.save(self.config, self.config_path)
        except ValueError:
            log.error("Could not save the config: a setting cannot be written")
            return
        log.info("Saved config to %s", self.config_path)

    def _install_signal_handlers(self) -> None:
        """Route SIGINT/SIGTERM into the Qt loop without a polling timer."""
        self._sig_read, self._sig_write = socket.socketpair()
        self._sig_read.setblocking(False)
        self._sig_write.setblocking(False)
        signal.set_wakeup_fd(self._sig_write.fileno())
        self._sig_notifier = QSocketNotifier(self._sig_read.fileno(), QSocketNotifier.Type.Read)
        self._sig_notifier.activated.connect(self._drain_signal_socket)

        def handler(signum: int, _frame: FrameType | None) -> None:
            self.lifecycle.request_quit(signal.Signals(signum).name)

        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)

        def restore() -> None:
            signal.set_wakeup_fd(-1)
            self._sig_notifier.setEnabled(False)
            self._sig_read.close()
            self._sig_write.close()

        self.lifecycle.add_shutdown_hook("restore signals", restore)

    def _drain_signal_socket(self) -> None:
        try:
            while self._sig_read.recv(64):
                pass
        except (BlockingIOError, OSError):
            pass

    # -- controls --------------------------------------------------------

    def toggle_visible(self) -> None:
        if self.lifecycle.visible and not self.tray.available:
            log.warning("Refusing to hide without a tray icon to bring Moyena back")
            return
        self.lifecycle.set_visible(not self.lifecycle.visible)

    def toggle_paused(self) -> None:
        self.lifecycle.set_paused(not self.lifecycle.paused)

    def toggle_quiet(self) -> None:
        self.state.set_quiet(not self.state.quiet)
        self.menu.refresh_quiet(self.state.quiet)
        # Quiet mode withdraws an offer on screen; that is not the user's "not
        # now", so it ends CANCELLED and no dismissal snooze is applied.
        if self.state.quiet and self.model.withdraw_suggestion():
            self.overlay.sync()
        if self.state.quiet:
            self.speech.hide("quiet mode")  # a greeting's words too
        if self.model.set_context(quiet=self.state.quiet):
            self.overlay.sync()
        self.renderer.set_motion_preferences(quiet=self.state.quiet)
        self._save_preferences(quiet_mode=self.state.quiet)

    def toggle_calm(self) -> None:
        calm = not self.config.character.calm_mode
        if self.model.set_context(calm=calm):
            self.overlay.sync()
        self.renderer.set_motion_preferences(calm=calm)
        self.menu.refresh_calm(calm)
        self.config = self.config.with_character(calm_mode=calm)
        self._save_config_now("calm mode")

    def set_hop_frequency(self, level: str) -> None:
        self.config = self.config.with_character(hop_frequency=level)
        self._apply_animation_preferences()
        self._save_config_now("hop frequency")

    def set_activity_frequency(self, level: str) -> None:
        self.config = self.config.with_character(activity_frequency=level)
        self._apply_animation_preferences()
        self._save_config_now("activity frequency")

    def toggle_arrival(self) -> None:
        self.config = self.config.with_character(
            arrival_jump=not self.config.character.arrival_jump
        )
        self._apply_animation_preferences()
        self._save_config_now("arrival jump")

    def _apply_animation_preferences(self) -> None:
        ch = self.config.character
        self.model.set_preferences(
            hop_frequency=ch.hop_frequency,
            arrival=ch.arrival_jump,
            activity_frequency=ch.activity_frequency,
        )
        self.menu.refresh_animation(
            hop_frequency=ch.hop_frequency,
            activity_frequency=ch.activity_frequency,
            arrival=ch.arrival_jump,
        )
        log.info(
            "Hops %s; activities %s; arrival jump %s",
            ch.hop_frequency,
            ch.activity_frequency,
            "on" if ch.arrival_jump else "off",
        )

    # -- Phase 5A: appearance --------------------------------------------

    def set_skin(self, skin_id: str) -> None:
        """Switch the character's appearance and save it. The state she is in
        carries on; FOLD brings activities and a window size of her own."""
        skin = skin_named(skin_id)
        self.renderer.set_skin(skin)
        self.model.set_catalogue(catalogue_for(skin))
        self.overlay.fit_skin()
        self.config = self.config.with_character(skin=skin.id)
        if self.config.position is not None:  # the saved corner is of the new window
            self.config = self.config.with_position(self.overlay.resting_position)
        self.menu.refresh_skin(skin.id)
        self._refresh_walk()
        self.tray.set_icon(character_icon(self.renderer))
        self._save_config_now("skin")
        log.info("Skin %s", skin.id)

    # --------------------------------------------------------------------
    # -- Phase 5B: autonomous movement ----------------------------------------

    def set_movement_mode(self, mode: str) -> None:
        """ "stationary" (the default), "explore" or "wander"."""
        self.config = self.config.with_movement(mode=mode)
        self._apply_movement()
        self._save_config_now("movement")

    def set_movement_frequency(self, level: str) -> None:
        self.config = self.config.with_movement(frequency=level)
        self._apply_movement()
        self._save_config_now("movement frequency")

    def return_to_resting_place(self) -> None:
        self.overlay.return_home()

    def take_a_walk(self) -> None:
        if not self.overlay.take_a_walk():
            log.info("Movement: no walk now")

    def _refresh_walk(self) -> None:
        self.menu.refresh_walk(self.renderer.walks and not self.renderer.stays_put)

    def _apply_movement(self) -> None:
        mv = self.config.movement
        self.model.set_movement(mv.frequency if mv.explores else None)
        self.overlay.set_movement(mv.explores, mv.reach)
        self.menu.refresh_movement(mode=mv.mode, frequency=mv.frequency)
        log.info("Movement %s (%s, range %.0f%%)", mv.mode, mv.frequency, mv.reach * 100)

    # -------------------------------------------------------------------------

    def toggle_window_mode(self) -> None:
        mode = "floating" if self.config.window_mode == "always_visible" else "always_visible"
        self.config = replace(self.config, window_mode=mode)
        self.overlay.set_window_mode(mode)
        self.speech.set_window_mode(mode)
        self.menu.refresh_window_mode(mode)
        self._save_config_now("window mode")
        log.info("Window mode %s", mode)

    # -- Phase 5C.1: check-ins ----------------------------------------------

    def set_check_ins(self, level: str) -> None:
        """How often Moyena checks in: "off", "fewer" or "normal"."""
        self.state.engine.policy.set_frequency(level)
        if (
            level == "off"
            and self.model.state is CharacterState.CHECKING_IN
            and self.model.withdraw_suggestion()  # not the user's "no": CANCELLED
        ):
            self.overlay.sync()
        self._save_preferences(check_ins=level)
        self._refresh_menu()
        log.info("Check-ins %s", level)

    def start_do_not_disturb(self) -> None:
        """Quiet time from the menu: what the reply does, and an offer on
        screen goes too (withdrawn, which is not a "not now")."""
        self.state.engine.policy.start_do_not_disturb(time.monotonic())
        if self.model.withdraw_suggestion():
            self.overlay.sync()
        self.speech.hide("quiet time")
        self._refresh_menu()
        log.info("Quiet time (Don't disturb) started from the menu")

    def end_do_not_disturb(self) -> None:
        self.state.engine.policy.end_do_not_disturb()
        self._refresh_menu()
        log.info("Quiet time (Don't disturb) ended from the menu")

    def check_in_status(self) -> str:
        """One line for the menu: what Moyena does about check-ins right now."""
        policy = self.state.engine.policy
        left = policy.do_not_disturb_left(time.monotonic())
        level = policy.config.frequency
        if self.state.quiet:
            return "Quiet Mode: no check-ins"
        if left > 0:
            return f"Quiet time: {math.ceil(left / 60)} min left"
        if level == "off":
            return "Check-ins: off"
        minutes = round(policy.config.check_in_after / 60)
        return f"Check-ins: after {minutes} min of activity" + (
            " (fewer)" if level == "fewer" else ""
        )

    def dismiss_offer(self) -> bool:
        """A click on the bubble's words: it closes the break offer, check-in,
        context moment or (M1) conversation. True if one was showing. (A
        click on the character starts the conversation: ``_on_click``.)"""
        offer = self.model.state is CharacterState.SUGGESTING_BREAK
        if not self.model.dismiss_suggestion():
            return False
        if offer:
            self.state.dismiss()  # closing a break offer's words means "not now"
        # Closing a check-in, moment or conversation is no answer: its
        # cooldown already runs, and a conversation has none.
        self.overlay.sync()
        return True

    def toggle_break_reminder(self) -> None:
        prefs = self.config.companion
        enabled = not prefs.break_reminder
        self.state.engine.policy.set_session_reminder(enabled, prefs.break_reminder_minutes)
        if not enabled:
            self._withdraw_break_offer()
        self.menu.refresh_break_reminder(enabled, prefs.break_reminder_minutes)
        self._save_preferences(break_reminder=enabled)

    def _withdraw_break_offer(self) -> None:
        """Break reminders turned off: a break offer on screen goes too. Not
        the user's "not now" (CANCELLED), so no dismissal snooze follows."""
        if self.model.state is not CharacterState.SUGGESTING_BREAK:
            return
        shown = any(
            r.kind is InteractionKind.SUGGEST_BREAK
            for r in self.state.engine.policy.interactions.displayed()
        )
        if shown and self.model.withdraw_suggestion():
            log.info("Break offer withdrawn: break reminders turned off")
            self.overlay.sync()

    def _save_preferences(self, **changes: object) -> None:
        """Persist a preference at once (not only at quit), so a crash keeps it."""
        before = self.config
        self.config = self.config.with_companion(**changes)
        self._save_config_now("preferences")
        self._record_settings_change(before, self.config, "menu")

    def _save_config_now(self, what: str) -> None:
        try:
            config_mod.save(self.config, self.config_path)
        except OSError:
            log.exception("Could not save %s", what)
        except ValueError:
            # A string that cannot be written; the file on disk is unchanged.
            log.error("Could not save %s: a setting cannot be written", what)

    def _refresh_menu(self) -> None:
        self.menu.refresh(
            visible=self.lifecycle.visible,
            paused=self.lifecycle.paused,
            can_hide=self.tray.available,
        )
        p = self.perception
        status = _CAMERA_STATUS[p.camera_state]
        if p.enabled and not p.running and p.camera_state is CameraState.DISABLED:
            status = "released while paused or hidden"
        if p.camera_detail == WORKER_LOST_HELP:
            status = "off (the isolated face tracking stopped)"
        self.menu.refresh_camera(enabled=p.enabled, status=status)
        policy = self.state.engine.policy
        self.menu.refresh_check_ins(
            policy.config.frequency,
            self.check_in_status(),
            do_not_disturb=policy.do_not_disturb_left(time.monotonic()) > 0,
            quiet_for=duration_phrase(policy.config.do_not_disturb / 60),
        )
        self.menu.refresh_awareness(self._awareness_menu_state())
        self.menu.refresh_memory(self._memory_menu_state())

    def _stop_perception(self) -> None:
        if not self.perception.shutdown():
            # The OS releases the device when this process exits; say so plainly.
            log.error("Camera release not confirmed at quit; the OS frees it on exit")

    def show_diagnostics(self) -> None:
        self.focus_guard.user_acted()  # the panel may take focus: the user asked for it
        if self.diagnostics is None:
            self.diagnostics = DiagnosticsPanel(
                self.bus, self.perception, self.model, lambda: self.presence.state, self.state
            )
            self.diagnostics.on_preview = self._sync_overlay  # re-time the overlay after a preview
        self.diagnostics.show()
        self.diagnostics.raise_()  # macOS: also activates Moyena (QCocoaWindow::raise)
        self.diagnostics.activateWindow()

    def _close_diagnostics(self) -> None:
        if self.diagnostics is not None:
            self.diagnostics.close()
            self.diagnostics.detach()

    def _sync_overlay(self) -> None:
        self.overlay.sync()

    def _watch_switches(self) -> None:
        """macOS: a jump the moment the user switches app or desktop. A swipe
        sends a Space change and an app activation close together; the first
        plays the jump at once and later ones in the same burst are dropped."""
        self._last_switch_note = float("-inf")
        # At launch Moyena hands focus back to the app it was started from,
        # which macOS reports as an app switch; that is not the user's.
        self._switch_quiet_until = time.monotonic() + SWITCH_STARTUP_GRACE
        self._arrival_retry = QTimer(self.qt)
        self._arrival_retry.setSingleShot(True)
        self._arrival_retry.setInterval(ARRIVAL_RETRY_MS)
        self._arrival_retry.timeout.connect(self._try_arrival)
        self._arrival_deadline = 0.0
        self.switches = SwitchWatcher(self._on_switched)
        if QGuiApplication.platformName() == "cocoa" and not self.switches.start():
            log.warning("Not watching for app and desktop switches: no arrival jump")
        self.lifecycle.add_shutdown_hook("stop switch watcher", self._stop_switch_watcher)

    def _stop_switch_watcher(self) -> None:
        self._arrival_retry.stop()
        self.switches.stop()

    def _on_switched(self) -> None:
        """The user switched app or desktop: with App Awareness on, the front
        app is read (``StateController.on_app_switched``); the character
        arrives with them. While App Awareness is on, the awareness work and
        the whole handler are timed apart on the UI thread and summarised in
        the log at quit: the arrival jump predates App Awareness, so it is
        not charged to its per-switch budget."""
        started = time.perf_counter()
        read = self.state.on_app_switched()
        read_ms = (time.perf_counter() - started) * 1000.0
        try:
            self._arrive_after_switch()
        finally:
            if read:
                self.state.note_switch_time(
                    read_ms, handler_ms=(time.perf_counter() - started) * 1000.0
                )

    def _arrive_after_switch(self) -> None:
        now = time.monotonic()
        burst = now - self._last_switch_note < SWITCH_BURST
        self._last_switch_note = now
        if burst or now < self._switch_quiet_until or not self.overlay.isVisible():
            return
        if not self.config.character.arrival_jump:
            return  # turned off in the menu; nothing to log on every switch
        self._arrival_deadline = now + ARRIVAL_RETRY_FOR
        self._try_arrival()

    def _try_arrival(self) -> None:
        """Play the arrival as soon as the character is seen on the new screen."""
        if not self.overlay.isVisible():
            return
        self.overlay.sync()  # wakes the ambient director once the window is exposed
        reason = self.model.arrive()
        if reason is None:
            log.info("Arrival jump after an app or desktop switch")
            self.overlay.sync()
        elif reason == ARRIVAL_NOT_SEEN and time.monotonic() < self._arrival_deadline:
            self._arrival_retry.start()  # still mid-swipe: try again in a moment
        else:
            log.info("No arrival jump after a switch: %s", reason)

    def _log_switch_timing(self) -> None:
        """At quit only: how long the switch handler took, and the engagement
        counters: opportunities, conversations she started, what was missed
        or held back and why, and the gaps between her conversations (kinds,
        reasons and numbers; no app, no words)."""
        summary = self.state.switch_timing_summary()
        if summary is not None:
            log.info("%s", summary)
        engagement = self.state.engagement.log_line()
        if engagement is not None:
            log.info("%s", engagement)

    # -- Milestone 1: App Awareness ------------------------------------------

    def _camera_present(self) -> bool | None:
        """A face in view (True) or not (False); None with the camera off or unsure."""
        if not self.perception.enabled:
            return None
        state = self.presence.state
        if state is Presence.PRESENT:
            return True
        if state is Presence.ABSENT:
            return False
        return None

    def _set_awareness(self, what: str, source: str = "menu", /, **changes: object) -> None:
        """Change the App Awareness settings: applied at once (sensor,
        tracker, memory, then policy; an app context that must go is gone
        before this returns) and saved at once. ``source``: how the user
        said it ("menu", or "reply" for an answer on a bubble), for the
        history memory keeps of settings."""
        before = self.config
        self.config = self.config.with_awareness(**changes)
        settings = self.config.awareness
        if settings.private_apps != before.awareness.private_apps:
            # First, so an app made private is out of the memory file before
            # the tracker, which only then tells its sink, hears of it.
            self._sync_private_apps()
        self.state.set_awareness(settings)
        if self.feedback_store.enabled != settings.feedback_store:
            self.feedback_store.set_enabled(settings.feedback_store)
            if settings.feedback_store:
                self.state.policy.seed_preferences(self.feedback_store.positive_counts())
        if not settings.enabled:
            self._end_awareness_pause()
        if not settings.enabled or "private_apps" in changes:
            self._forget_menu_app()
        self._refresh_knows_panel()  # a name it shows goes now, not at its next tick
        self._save_config_now(what)
        self._record_settings_change(before, self.config, source)
        self._refresh_menu()

    def toggle_awareness(self) -> None:
        """Turn App Awareness on or off. The first time it is turned on, a
        short explanation says what is and is not read; Cancel leaves it off."""
        enabled = not self.config.awareness.enabled
        if enabled and self.config.private_apps_damaged:
            # An entry Moyena cannot read may be an app the user made
            # private: nothing is read until they fix or remove it.
            self.focus_guard.user_acted()
            self.tell_user(PRIVATE_LIST_DAMAGED)
            self._refresh_menu()  # the item unchecks again
            return
        if enabled and not self.config.awareness_explained:
            self.focus_guard.user_acted()
            if not self.confirm_awareness(awareness_explanation(self._memory_enabled())):
                self._refresh_menu()  # the item unchecks again
                return
            self.config = replace(self.config, awareness_explained=True)
        self._set_awareness("app awareness", enabled=enabled)

    def _ask_to_turn_on_awareness(self, text: str) -> bool:
        box = QMessageBox()
        box.setWindowTitle("App Awareness")
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        turn_on = box.addButton("Turn On", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is turn_on

    def _show_message(self, text: str, title: str = "App Awareness") -> None:
        box = QMessageBox()
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Information)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.exec()

    def set_interaction_mode(self, mode: InteractionMode) -> None:
        self._set_awareness("interaction mode", mode=mode)
        log.info("Interaction mode %s", mode.value)

    def toggle_generic_names(self) -> None:
        """An explicit preference applies at once: a bubble on screen that
        shows the app's name is taken down (CANCELLED, no snooze) when
        generic names are turned on."""
        generic = not self.config.awareness.generic_names
        before = self._bubble_app_words() if generic else ""
        self._set_awareness("generic names", generic_names=generic)
        if before and before != self._bubble_app_words() and self.model.withdraw_suggestion():
            log.info("Bubble withdrawn: generic app names turned on")  # categorical
            self.overlay.sync()

    def _bubble_app_words(self) -> str:
        """How the bubble on screen names its app ("" when it names none)."""
        spoken = self.speech.spoken
        if spoken is None:
            return ""
        words = self.speech.app_words(spoken.request_id)
        return words if words and words in spoken.text else ""

    def toggle_feedback_store(self) -> None:
        enabled = not self.config.awareness.feedback_store
        self._set_awareness("reply counts", feedback_store=enabled)
        log.info("Reply counts %s", "kept" if enabled else "not kept")

    def toggle_awareness_pause(self) -> None:
        if self._awareness_paused_until is not None:
            self.resume_awareness()
        else:
            self.pause_awareness()

    def pause_awareness(self, seconds: float = AWARENESS_PAUSE_SECONDS) -> None:
        """Hold App Awareness off for ``seconds`` (session only; the setting
        stays on). Everything it knew is dropped now, as when turned off."""
        if not self.config.awareness.enabled:
            return
        self._awareness_paused_until = time.monotonic() + seconds
        self._awareness_pause_timer.start(max(1, round(seconds * 1000)))
        self.state.suspend_awareness("pause_hour", True)
        self._forget_menu_app()
        self._refresh_knows_panel()
        log.info("App Awareness paused for %.0f min", seconds / 60)
        self._refresh_menu()

    def resume_awareness(self) -> None:
        if self._awareness_paused_until is None:
            return
        self._end_awareness_pause()
        log.info("App Awareness resumed")
        self._refresh_menu()

    def _end_awareness_pause(self) -> None:
        self._awareness_paused_until = None
        self._awareness_pause_timer.stop()
        self.state.suspend_awareness("pause_hour", False)

    def _current_app(self) -> AppIdentity | None:
        """The front app the menu may offer to mark: known, not private."""
        if not self.state.awareness_active:
            return None
        app = self.state.memory.front_app(time.monotonic())
        if app is None or app.is_private or app is PRIVATE_APP:
            return None
        return app if config_mod.valid_bundle_id(app.bundle_id) else None

    def mark_current_app(self, kind: str) -> None:
        """Mark the app the menu showed as private or quiet, and save."""
        app = self._menu_app or self._current_app()
        self._menu_app = None
        if app is None:
            return
        self._add_listed_app(kind, app.bundle_id)

    def _add_listed_app(self, kind: str, bundle_id: str, source: str = "menu") -> None:
        if kind not in ("private", "quiet") or not config_mod.valid_bundle_id(bundle_id):
            log.warning("App not added to the %s list: not a storable identifier", kind)
            return
        key = f"{kind}_apps"
        current: frozenset[str] = getattr(self.config.awareness, key)
        if bundle_id.casefold() in {b.casefold() for b in current}:
            return
        if len(current) >= config_mod.MAX_LISTED_APPS:
            # Refuse the new one: never drop an app already on the list.
            log.warning("App not added to the %s list: the list is full", kind)
            self.focus_guard.user_acted()
            self.tell_user(list_full_message(kind, config_mod.MAX_LISTED_APPS))
            return
        self._set_awareness(f"{kind} apps", source, **{key: current | {bundle_id}})
        log.info("An app was added to the %s list", kind)

    def remove_listed_app(self, kind: str, bundle_id: str) -> None:
        if kind not in ("private", "quiet"):
            return
        key = f"{kind}_apps"
        current: frozenset[str] = getattr(self.config.awareness, key)
        kept = frozenset(b for b in current if b.casefold() != bundle_id.casefold())
        if kept != current:
            self._set_awareness(f"{kind} apps", **{key: kept})
            log.info("An app was removed from the %s list", kind)

    def _on_quiet_app_requested(self, event: QuietAppRequested) -> None:
        """ "Not while I'm in this app": the policy keeps her quiet in it for
        this session already; the setting makes it last."""
        app = event.app
        if app.is_private:
            return
        self._add_listed_app("quiet", app.bundle_id, "reply")

    def clear_awareness(self) -> None:
        """ "Clear what Moyena knows": every app record goes, before this returns."""
        self.state.clear_awareness()
        self._counted_before = self._chats_counted()
        self._forget_menu_app()
        self._empty_recalled()  # asked for again once today's delete is answered
        self._refresh_knows_panel()

    def _forget_menu_app(self) -> None:
        """The app the menu offered to mark, and its name in the menu's
        items, go now (cleared, turned off, paused or made private), not when
        the menu next opens. The next refresh offers the front app again."""
        self._menu_app = None
        self.menu.forget_current_app()

    REPLY_COUNTS_DELETING = "Deleting the reply counts…"
    REPLY_COUNTS_NOT_CONFIRMED = (
        "Deleting the reply counts could not be confirmed. It may not have happened: "
        "look in the Memory window, then try once more."
    )

    def delete_reply_counts(self) -> bool | None:
        """Delete the reply counts: the file and, when there is a memory
        service, the counts that were brought along into the memory file.
        True only when all of it is known to be gone. Memory deletes off
        this thread, so with a service this answers None and the panel's
        line follows: "deleted" only once memory has confirmed it."""
        gone = self.feedback_store.clear()
        if self.memory_service is None:
            log.info("Reply counts %s", "deleted" if gone else "could not be deleted")
            return bool(gone)
        self._delete_brought_counts(gone)
        return None

    def _delete_brought_counts(self, file_gone: bool) -> None:
        """The counts in the memory file go too. The panel's line says that
        the delete is under way, and how it ended when memory answers."""
        from moyena.ui.knows_panel import DELETE_FAILED, DELETED  # noqa: PLC0415

        def say(text: str) -> None:
            panel = self.knows_panel
            if panel is not None:
                panel.status.setText(text)

        def done(ok: bool) -> None:
            log.info("Reply counts %s", "deleted" if ok is True and file_gone else "not confirmed")
            if ok is not True:
                say(self.REPLY_COUNTS_NOT_CONFIRMED)
            else:
                say(DELETED if file_gone else DELETE_FAILED)
            self._refresh_knows_panel()

        say(self.REPLY_COUNTS_DELETING)  # before the request: an answer may come at once
        self._memory_forget(ForgetLegacyCounts(), done)

    def _reply_counts(self) -> tuple[FeedbackRow, ...] | None:
        return self.feedback_store.summary() if self.feedback_store.enabled else None

    def _reply_counts_saved(self) -> bool:
        """The reply counts file is still on disk (whether or not counting is on)."""
        try:
            return self.feedback_store.path.is_file()
        except OSError:
            return True  # unsure: never say there is nothing to delete

    def show_knows_panel(self) -> None:
        self.focus_guard.user_acted()  # the user asked for it
        if self.knows_panel is None:
            self.knows_panel = KnowsPanel(
                now=self._known_now,
                today=self._known_today,
                clock=_clock_in,
                reply_counts=self._reply_counts,
                on_clear=self.clear_awareness,
                on_delete_counts=self.delete_reply_counts,
                counts_saved=self._reply_counts_saved,
                on_remember=self.offer_consent,
                on_open_memory=self.show_memory_window,
                memory_settings=self._memory_settings_shown,
                memory_kept=lambda: (
                    not self._memory_enabled() and self.memory.state is MemoryState.PAUSED
                ),
                forget_today=self._forget_today,
                recalled=self._recalled_shown,
                ask_recalled=self._ask_recalled,
                recall_closed=self._drop_recalled,
            )
        self.knows_panel.show()
        self.knows_panel.raise_()
        self.knows_panel.activateWindow()

    def _known_now(self) -> Now:
        """What can be observed this moment, for "Right now". A private app in
        front is passed on as an unknown one: nothing may tell them apart."""
        at = time.monotonic()
        state, seen = self.state, self.state.tracker.activity(at)
        app = state.memory.front_app(at)
        named = app is not None and not app.is_private
        since = seen.current_since if named and seen.current == app else None
        settings = self.config.awareness
        camera = _CAMERA_STATUS[self.perception.camera_state]
        return Now(
            idle_seconds=seen.idle_seconds,
            locked=seen.locked,
            stretch_seconds=state.policy.session_seconds(at),
            awareness="on" if state.awareness_active else "paused" if settings.enabled else "off",
            app=app.display_name if app is not None and named else None,
            app_seconds=None if since is None else at - since,
            kept_awake=self._screen_kept_awake(),
            camera=camera,
            face=self._camera_present(),
        )

    def _screen_kept_awake(self) -> bool | None:
        """Whether the screen is being kept awake with no input, which the
        state calls ``watching``: its own guess at a video, made only while the
        screen was read as kept awake. Otherwise None, not known."""
        last = self.state.last
        return True if getattr(last and last.state, "watching", None) is True else None

    def _chats_counted(self) -> tuple[int, int]:
        """Bubbles of her own and answers clicked since the start. Numbers only."""
        return self.state.engagement.summary().initiated, self.speech.answered

    def _known_today(self) -> Today:
        """What is held only while Moyena runs, for "Today"."""
        at, policy = time.monotonic(), self.state.policy
        waits = policy.cooldowns(at)
        spoke, answered = self._chats_counted()
        return Today(
            active_seconds=self.state.memory.active_today,
            apps=apps_in_front(self.state.tracker.activity(at)),
            spoke=max(0, spoke - self._counted_before[0]),
            answered=max(0, answered - self._counted_before[1]),
            check_back_in=waits.get("follow_up"),
            reminder_in=waits.get("reminder"),
            quiet_for=waits.get("do_not_disturb"),
        )

    def _refresh_knows_panel(self) -> None:
        """An open panel shows what is known now: after App Awareness is
        turned off, paused or cleared, or an app is made private, no name it
        showed waits for the panel's next refresh."""
        if self.knows_panel is not None and self.knows_panel.isVisible():
            self.knows_panel.refresh()

    def _close_knows_panel(self) -> None:
        if self.knows_panel is not None:
            self.knows_panel.close()

    def _awareness_status(self) -> str:
        settings = self.config.awareness
        if not settings.enabled:
            if self.config.private_apps_damaged:
                return PRIVATE_LIST_DAMAGED_STATUS
            return "App Awareness: off"
        suspended = self.state.awareness_suspended
        if "pause_hour" in suspended:
            return "App Awareness: paused"
        if "paused" in suspended:
            return "App Awareness: paused while Moyena is paused"
        if "hidden" in suspended:
            return "App Awareness: paused while Moyena is hidden"
        return "App Awareness: on"

    def _awareness_menu_state(self) -> AwarenessMenuState:
        settings = self.config.awareness
        app = self._current_app()
        self._menu_app = app
        left = None
        if self._awareness_paused_until is not None:
            left = max(1, math.ceil((self._awareness_paused_until - time.monotonic()) / 60))
        quiet = {b.casefold() for b in settings.quiet_apps}
        return AwarenessMenuState(
            enabled=settings.enabled,
            status=self._awareness_status(),
            mode=settings.mode,
            generic_names=settings.generic_names,
            feedback_store=settings.feedback_store,
            pause_left_minutes=left,
            current_app=None if app is None else app.display_name,
            can_mark=app is not None,
            current_is_quiet=app is not None and app.bundle_id.casefold() in quiet,
            private_apps=sorted(settings.private_apps, key=str.casefold),
            quiet_apps=sorted(settings.quiet_apps, key=str.casefold),
        )

    # -- Milestone 2: persistent memory ---------------------------------------

    def _prepare_memory(self, factory: MemoryFactory | None) -> None:
        """Before the behaviour controller is built: the app's port, the
        tracker's sink and the questions tests may answer for the user. With
        memory off that is all: no service, no recorder, no import of either."""
        self._memory_factory: MemoryFactory = factory or _real_memory_service
        self.memory = _MemorySwitch(
            self._memory_emptied,
            self._forget_asked,
            self._forget_answered,
            self._answer_needed,
            self._forget_failed,
        )
        # The policy's learned ordering, seeded from memory's answers while
        # memory is on (see ``_seed_from_memory``).
        self._seeds_from_memory = False  # a read was asked for: the seed is memory's to give
        self._seed_serial = 0  # the read whose answer may still seed
        self._seed_after_forget = False  # read again once every forget is answered
        self.memory.add_forget_listener(self._seed_forgotten)
        # The lines from earlier days in "What Moyena knows": built when the
        # panel first asks with memory on (None: no retriever, no import).
        self._recall_view: _RecallView | None = None
        self._forgets_unanswered = 0  # forgets asked for whose answer is still to come
        self.memory_service: MemoryServiceLike | None = None
        self._memory_poster: UiPoster | None = None
        self._stint_switch = _StintSwitch()
        self._answer_recorder: AnswerRecorder | None = None
        self._preference_recorder: PreferenceRecorder | None = None
        self._recall_talk: RecallTalk | None = None  # Milestone 3A
        self._sitting_recorder: SittingRecorder | None = None
        self._stint_recorder: StintRecorder | None = None
        self._recall_gate: RecallGate | None = None
        # What the behaviour controller holds: the port, the sitting recorder
        # and the recall gate (None: memory is off for it).
        self._state_parts: tuple[
            MemoryServiceLike | None, SittingRecorder | None, RecallGate | None
        ] = (None, None, None)
        self._consent_pending = False  # agreed on the screen; the file has not confirmed yet
        self._recall_wanted = False
        self._memory_held = False  # ``hold_open`` called and not yet ``release``
        self._memory_window_open = False
        self._memory_faults = 0
        self.memory_window: MemoryWindow | None = None
        self.ask_memory_consent: Callable[[], ConsentResult] = self._ask_memory_consent
        self.choose_export_path: Callable[[], Path | None] = self._ask_export_path
        self.tell_memory: Callable[[str], None] = lambda text: self._show_message(text, "Memory")
        # The Memory window's own questions unless set (before it first opens).
        self.confirm_memory_step: Callable[[str], bool] | None = None
        self.ask_memory_turn_off: Callable[[], bool | None] | None = None
        self._launch_memory()

    def _memory_kept(self) -> bool:
        """A memory file, or a delete that a kill cut short, is on disk from
        before: two looks at the folder; nothing is opened or created."""
        folder = config_mod.memory_dir(self.config_path)
        try:
            return (folder / MEMORY_FILENAME).is_file() or (folder / MEMORY_FORGET_MARKER).is_file()
        except OSError:
            return False

    def _launch_memory(self) -> None:
        """At launch: a service only if memory is set on or something is kept
        from before (a kept file still gets its private-app sweep, and the
        Memory window can show, export and delete it)."""
        if self.config.memory.enabled or self._memory_kept():
            self._start_memory_service()
            self._recall_wanted = self.config.memory.enabled
            self._state_parts = self._memory_parts()

    def _start_memory_service(self) -> MemoryServiceLike | None:
        """Build and start the service, and hand it the private list as it
        stands. None if it could not be built: Moyena then runs without
        memory, as if it were off."""
        from moyena.ui.memory_bridge import UiPoster  # noqa: PLC0415 (only with memory)

        poster = UiPoster()
        private = tuple(self.config.awareness.private_apps)
        try:
            service = self._memory_factory(
                config_mod.memory_dir(self.config_path),
                settings=self.config.memory,
                post=poster.post,
                private_apps=private,
            )
            service.start()
            service.sync_private_apps(private)
        except Exception as exc:
            poster.close()
            log.error("Memory could not be started (%s)", _why_not(exc))
            return None
        self._memory_poster = poster
        self.memory_service = service
        self.memory.attach(service)
        self._build_sitting_parts(service)
        self._sync_memory_hold()
        return service

    def _build_sitting_parts(self, service: MemoryServiceLike) -> None:
        """The sitting recorder and the recall gate: the two parts the
        behaviour controller holds. Built with the service, never without."""
        from moyena.memory.activity import SittingRecorder  # noqa: PLC0415 (only with memory)
        from moyena.memory.clock import WallAnchor  # noqa: PLC0415
        from moyena.memory.recall import RecallGate  # noqa: PLC0415

        self._memory_anchor = WallAnchor()  # one for sittings and stints: dated alike
        sitting = SittingRecorder(service, self._memory_anchor, utc_offset_min=_utc_offset_min)
        service.add_forget_listener(sitting.on_forget)
        self._sitting_recorder = sitting
        # The controller runs on time.monotonic, which is the gate's clock too.
        self._recall_gate = RecallGate(service, launched_at=time.monotonic())

    def _memory_parts(
        self,
    ) -> tuple[MemoryServiceLike | None, SittingRecorder | None, RecallGate | None]:
        """What the behaviour controller should hold now. The service is
        ticked whenever there is one, also when memory is turned off and only
        kept (a query of the Memory window needs its deadline). The recorder
        and the gate only while the memory setting is on: turned off, nothing
        is sampled, and Moyena speaks exactly as she does without memory."""
        service = self.memory_service
        if service is None or not self.config.memory.enabled:
            return service, None, None
        return service, self._sitting_recorder, self._recall_gate

    def _sync_state_memory(self) -> None:
        """Memory was turned on or off while Moyena runs: the controller gets
        the parts as they now stand, and the user's Activity and Apps
        choices."""
        parts = self._memory_parts()
        if parts != self._state_parts:
            self._state_parts = parts
            self.state.set_memory(memory_port=parts[0], sitting=parts[1], recall_gate=parts[2])
        self._tell_state_memory_choices()

    def _ensure_memory_service(self) -> MemoryServiceLike | None:
        if self.memory_service is None and self._start_memory_service() is not None:
            self._attach_recorders()
            self._attach_recall_talk()
            self._sync_state_memory()
        return self.memory_service

    def _attach_recorders(self) -> None:
        """The recorders that need the behaviour policy: answers, settings
        and stints. Built only once a service exists; each does nothing
        while memory is not on."""
        service, sitting = self.memory_service, self._sitting_recorder
        if service is None or sitting is None or self._answer_recorder is not None:
            return
        from moyena.memory.activity import (  # noqa: PLC0415 (only with memory)
            StintRecorder,
            front_app_for_answers,
        )
        from moyena.memory.answers import AnswerRecorder, PreferenceRecorder  # noqa: PLC0415

        policy = self.state.policy

        def apps_on() -> bool:
            return self.config.memory.allows(Category.APPS)

        def episode(request_id: int) -> str | None:
            request = policy.interactions.get(request_id)
            return request.episode[0] if request is not None else None

        def front_app() -> tuple[str, str] | None:
            """The app in front at a click; None for no app and a private one."""
            if not self.state.awareness_active:
                return None
            found = front_app_for_answers(
                self.state.tracker.activity(time.monotonic()), canonical_bundle_id
            )
            if found is None or covered_by_private(found[0], self.config.awareness.private_apps):
                return None
            return found

        stints = StintRecorder(
            service,
            self._memory_anchor,
            utc_offset_min=_utc_offset_min,
            apps_on=apps_on,
            sitting=sitting.open_sitting,
            canonical=canonical_bundle_id,
            forget_sitting=sitting.forget,
            sitting_at=sitting.sitting_key_at,
        )
        answers = AnswerRecorder(
            service,
            wall=time.time,
            utc_offset_min=_utc_offset_min,
            mode=lambda: self.config.awareness.mode.value,
            apps_on=apps_on,
            front_app=front_app,
            sitting=sitting.open_sitting,
            policy_version=POLICY_VERSION,
            episode=episode,
        )
        self._answer_recorder = answers
        self._preference_recorder = PreferenceRecorder(service, time.time, _utc_offset_min)
        self._stint_recorder = stints
        # The store stays the policy's constructor argument (its clear
        # listener is registered there); from here on the tee is the sink.
        policy.feedback_sink = _FeedbackTee(
            self.feedback_store,
            answers,
            lambda: service.state is MemoryState.ON,
            self._answer_kept,
        )
        self._stint_switch.target = stints
        self._tell_state_memory_choices()

    def _attach_recall_talk(self) -> None:
        """Milestone 3A: what she may bring up from earlier days. Built with
        the recorders, so never while there is no memory; with memory turned
        off it has nothing to say, and she speaks as she does without it."""
        if self.memory_service is None or self._recall_talk is not None:
            return
        from moyena.dialogue.recall_talk import RecallTalk  # noqa: PLC0415 (only with memory)

        talk = RecallTalk(
            self.memory,
            now=time.monotonic,
            wall=time.time,
            utc_offset_min=_utc_offset_min,
            enabled=self._may_recall,
            allowed=lambda category: self._memory_settings_shown().allows(category),
            deleting=lambda: self._forgets_unanswered > 0,
            keeps_preferences=lambda: bool(
                getattr(self.memory_service, "keeps_preferences", False)
            ),
            on_drop=self._take_back_recollection,
        )
        self._recall_talk = talk
        self.speech.recollect = talk.take
        self.state.policy.set_recall_source(talk)

    def _answer_kept(self) -> None:
        if self._recall_talk is not None:
            self._recall_talk.answered()

    def _take_back_recollection(self) -> None:
        """A recollection on screen goes at once when something is deleted,
        memory or a kind of record is turned off, or its "yesterday" is over.
        It ends CANCELLED: not the user's answer."""
        spoken = self.speech.spoken
        if spoken is None or spoken.topic is not Topic.COMPANION_RECALL or not spoken.replies:
            return  # nothing of the kind, or her thanks for an answer to it
        if self.model.withdraw_suggestion():
            self.overlay.sync()
        self.speech.hide("memory changed")

    def _may_recall(self) -> bool:
        return self._memory_enabled() and not self._consent_pending

    def stop_looking_back(self) -> None:
        """ "No look-backs" from the menu: as the reply."""
        self.bus.publish(RecallStopRequested())
        self._take_back_recollection()
        self._refresh_menu()

    def _on_recall_stop_requested(self, _event: RecallStopRequested) -> None:
        """ "No look-backs": a stated "never" for that topic, in force at once
        and kept in memory, where the Memory window can delete it again."""
        recorder = self._preference_recorder
        kept = False
        try:
            kept = recorder is not None and recorder.state(
                "topic", "frequency", "never", "reply", topic=Topic.COMPANION_RECALL
            )
        except Exception as exc:
            self._memory_fault(exc)
        if not kept and self._recall_talk is not None:
            self._recall_talk.stop()  # it could not be kept: it holds for this run

    def _close_memory(self) -> None:
        """At quit, after the human state stopped: the recorders go, the
        service gets its two seconds, and then nothing it posts runs."""
        service, self.memory_service = self.memory_service, None
        if service is None:
            return
        self._recall_wanted = False
        self._stint_switch.target = None
        self.state.policy.feedback_sink = self.feedback_store
        self.memory.attach(NullMemory())
        try:
            service.close(timeout_s=MEMORY_CLOSE_SECONDS)
        except Exception as exc:
            log.warning("Memory did not close cleanly (%s)", type(exc).__name__)
        if self._memory_poster is not None:
            self._memory_poster.close()

    def _memory_fault(self, exc: Exception) -> None:
        """Memory failed at something the app asked of it. Moyena carries on;
        the kind of error is logged once, never what it was about."""
        self._memory_faults += 1
        if self._memory_faults == 1:
            log.warning("Memory failed at a request (%s)", type(exc).__name__)

    def _memory_enabled(self) -> bool:
        """The user has memory on: the setting says so and the consent is in
        the file (or was just given and is being stored). A setting edited by
        hand without that consent is not on."""
        service = self.memory_service
        if service is None or not self.config.memory.enabled:
            return False
        return self._consent_pending or not service.needs_consent

    def _memory_settings_shown(self) -> MemorySettings:
        """The ``[memory]`` settings as memory runs with them now."""
        memory = self.config.memory
        if memory.enabled and not self._memory_enabled():
            return replace(memory, enabled=False)
        return memory

    def _memory_menu_state(self) -> MemoryMenuState:
        enabled = self._memory_enabled()
        state = self.memory.state
        if not enabled:
            kept = state is MemoryState.PAUSED
            status = MEMORY_STATUS[MemoryState.PAUSED if kept else MemoryState.OFF]
        elif state is MemoryState.ON or self._consent_pending:
            status = MEMORY_STATUS[MemoryState.ON]
        else:
            status = MEMORY_NOT_RECORDING_STATUS
        talk = self._recall_talk
        return MemoryMenuState(
            enabled=enabled, status=status, looks_back=talk is not None and talk.looks_back()
        )

    def _memory_changed(self) -> None:
        """Memory was turned on or off, or a choice changed: everything that
        shows it says so now."""
        self._sync_state_memory()
        self._seed_without_memory()
        if self._memory_enabled():
            self._ask_recalled_if_open()
        else:
            self._empty_recalled()  # off or paused: nothing recalled stays on show
        self._refresh_knows_panel()
        self._refresh_memory_window()
        self._refresh_menu()

    def _tell_state_memory_choices(self) -> None:
        """The user's Activity and Apps choices as memory runs with them:
        the controller passes the first to the sitting recorder with every
        sample. Both are off for it until it is told."""
        memory = self._memory_settings_shown()
        self.state.set_memory_choices(
            memory.allows(Category.ACTIVITY), memory.allows(Category.APPS)
        )

    def _sync_private_apps(self) -> None:
        """The private list changed: memory removes every listed app from its
        file. The whole list in one call, at every change."""
        try:
            self.memory.sync_private_apps(tuple(self.config.awareness.private_apps))
        except Exception as exc:
            self._memory_fault(exc)

    def _record_settings_change(
        self, before: config_mod.Config, after: config_mod.Config, source: str
    ) -> None:
        """A setting changed: its old and new value go into memory's history
        (nothing while memory is not on, and never an app list's contents)."""
        recorder = self._preference_recorder
        if recorder is None:
            return
        try:
            recorder.settings_changed(before, after, source)
        except Exception as exc:
            self._memory_fault(exc)

    # Turning memory on and off.

    def toggle_memory(self) -> None:
        """The menu's Memory switch. On asks first (the consent screen); off
        asks whether to keep or delete what is stored, in the Memory window,
        which also says when a delete has really happened."""
        self.focus_guard.user_acted()
        if not self._memory_enabled():
            self.turn_memory_on()
            return
        self.show_memory_window()
        if self.memory_window is not None:
            self.memory_window.turn_off()
        self._refresh_menu()  # the item shows what is true, whatever was answered

    def _offers_memory_now(self) -> bool:
        """The user opened a conversation. Counts it while there is no memory
        at all, and says whether it is the one in which she offers to
        remember. The count is saved before she speaks, so it is once ever."""
        said = self.config.memory_offer_chats
        if self.memory_service is not None or said >= config_mod.MEMORY_OFFER_AT:
            return False
        self.config = replace(self.config, memory_offer_chats=said + 1)
        self._save_config_now("the count of conversations")
        return said + 1 == config_mod.MEMORY_OFFER_AT

    def offer_consent(self) -> None:
        """ "Let her remember…" and "Show me how": the consent screen, where
        the user decides. Nothing if memory is on already."""
        self.focus_guard.user_acted()
        if not self._memory_enabled():
            self.turn_memory_on()

    def _ask_memory_consent(self) -> ConsentResult:
        from moyena.ui.memory_consent import MemoryConsentDialog  # noqa: PLC0415

        try:
            counts_exist = self.feedback_store.path.is_file()
        except OSError:
            counts_exist = False
        return MemoryConsentDialog(
            file_path=config_mod.memory_dir(self.config_path) / MEMORY_FILENAME,
            awareness_on=self.config.awareness.enabled,
            reply_counts_exist=counts_exist,
            settings=self.config.memory,
        ).ask()

    def turn_memory_on(self) -> None:
        """Show the consent screen; only "Turn memory on" there turns it on,
        with the three choices as ticked. Nothing is built, created or
        recorded before that."""
        result = self.ask_memory_consent()
        if not result.accepted:
            self._refresh_menu()  # the item unchecks again
            return
        service = self._ensure_memory_service()
        if service is None:
            self.tell_memory(MEMORY_UNAVAILABLE)
            self._refresh_menu()
            return
        before = self.config
        self.config = self.config.with_memory(
            enabled=True, answers=result.answers, activity=result.activity, apps=result.apps
        )
        self._save_config_now("memory")
        self._consent_pending = True
        self._recall_wanted = True
        if self._stint_recorder is not None:
            # The stint in progress began before the user agreed: none of it is kept.
            self._stint_recorder.start_after(time.monotonic())
        import_counts = result.import_counts
        try:
            service.grant_consent(
                answers=result.answers,
                activity=result.activity,
                apps=result.apps,
                on_done=lambda ok: self._consent_stored(ok, before, import_counts),
            )
        except Exception as exc:
            self._memory_fault(exc)
            self._consent_stored(False, before, False)
            return
        self._memory_changed()

    def _consent_stored(self, ok: bool, before: config_mod.Config, import_counts: bool) -> None:
        """The service's answer to ``grant_consent``. Only now do the
        settings reach it, the change go into the history and the older
        reply counts come along."""
        self._consent_pending = False
        service = self.memory_service
        if service is None:
            return  # quitting
        if not self.config.memory.enabled:
            return  # turned off again while the file was being made
        if ok is not True:
            # Nothing was stored, so memory is not on, and the setting says so.
            self.config = self.config.with_memory(enabled=False)
            self._save_config_now("memory")
            log.warning("Memory was not turned on: the consent could not be stored")
            try:
                service.set_settings(self.config.memory)
            except Exception as exc:
                self._memory_fault(exc)
            self._memory_changed()
            return
        try:
            service.set_settings(self.config.memory)
        except Exception as exc:
            self._memory_fault(exc)
        self._record_settings_change(before, self.config, "menu")
        log.info("Memory turned on")
        if import_counts:
            self._import_reply_counts(service)
        self._memory_changed()

    def _import_reply_counts(self, service: MemoryServiceLike) -> None:
        """ "Bring my reply counts along": plan the import from feedback.json,
        hand the rows to memory, and remove the file only once memory says
        the copy is on disk."""
        from moyena.memory.legacy import finish_import, legacy_rows  # noqa: PLC0415

        path = self.feedback_store.path
        plan = legacy_rows(path)
        if not plan.importable:
            log.info("Reply counts not brought along (%s)", plan.status)  # a fixed word
            return
        rows = tuple((row.topic, row.outcome, row.count) for row in plan.rows)

        def imported(ok: bool) -> None:
            if ok is not True:
                log.warning("Reply counts not brought along: the copy was not confirmed")
                return
            self._reply_counts_moved(finish_import(path))
            log.info("Reply counts brought along: %d rows", len(rows))

        service.import_legacy_counts(rows, imported)

    def _reply_counts_moved(self, gone: bool) -> None:
        """The older reply counts are in memory and feedback.json was asked
        to go (``gone``: it did)."""
        store = self.feedback_store
        if gone and store.enabled:
            # The counts live in memory now. The store starts again from
            # nothing, without its clear listeners: the user did not ask
            # to forget, so what the counts seeded in the policy stays.
            store.set_enabled(False)
            store.set_enabled(True)
        self._refresh_knows_panel()
        self._refresh_memory_window()

    def _finish_reply_counts_import(self, service: MemoryServiceLike) -> None:
        """At launch, once memory is on: an import that was cut short between
        memory's commit and the removal of feedback.json is finished, so the
        same counts are not kept, shown and counted in two places.

        The file goes only when memory says the import happened and holds
        exactly the counts the file would bring. Any other file is not that
        import's (never brought along, or written since) and is left alone.
        Nothing is asked of memory when there is no file."""
        path = self.feedback_store.path
        try:
            if not path.is_file():
                return
        except OSError:
            return
        from moyena.memory.legacy import finish_import, legacy_rows  # noqa: PLC0415

        answers: dict[str, QueryResult] = {}

        def answered(table: str, result: QueryResult) -> None:
            answers[table] = result
            if len(answers) < 2 or self.memory_service is not service:
                return
            marks, counts = answers["meta"], answers["legacy_reply_count"]
            if not (marks.ok and marks.complete and counts.ok and counts.complete):
                return  # not known: the file stays, and the next launch asks again
            if not any(row.get("key") == "legacy_import" for row in marks.rows):
                return
            plan = legacy_rows(path)
            in_file = {(row.topic, row.outcome): row.count for row in plan.rows}
            in_memory = {
                (row.get("topic"), row.get("outcome")): row.get("count") for row in counts.rows
            }
            if not plan.importable or in_file != in_memory:
                return
            self._reply_counts_moved(finish_import(path))
            log.info("Reply counts: an import that was cut short is finished")

        for table in ("meta", "legacy_reply_count"):
            service.query(TablePageQuery(table), partial(answered, table), deadline_s=5.0)

    def _apply_memory_settings(self, settings: MemorySettings, source: str) -> None:
        """Every change to the ``[memory]`` settings after the consent: a
        choice, a retention limit, turning memory off. Saved and in force at
        once. It cannot turn memory on: only the consent screen does."""
        before = self.config
        if settings.enabled and not self._memory_enabled():
            settings = replace(settings, enabled=False)
        if settings == before.memory:
            return
        self.config = replace(before, memory=settings)
        self._save_config_now("memory")
        service = self.memory_service
        if service is not None:
            apps_turned_on = settings.allows(Category.APPS) and not before.memory.allows(
                Category.APPS
            )
            if apps_turned_on and self._stint_recorder is not None:
                # The stint in progress began before Apps was chosen.
                self._stint_recorder.start_after(time.monotonic())
            if before.memory.enabled and not settings.enabled:
                self._recall_wanted = False
                if self._sitting_recorder is not None:
                    self._sitting_recorder.forget()  # the open sitting is dropped, not stored
            try:
                service.set_settings(settings)
            except Exception as exc:
                self._memory_fault(exc)
            self._record_settings_change(before, self.config, source)
        if any(before.memory.allows(c) and not settings.allows(c) for c in Category):
            self._take_back_recollection()
        if before.memory.enabled and not settings.enabled:
            log.info("Memory turned off")
        self._memory_changed()

    def _turn_memory_off(self, delete: bool) -> None:
        """The Memory window's "turn memory off": recording stops first; then,
        if asked, everything stored is deleted, and the window says so only
        when memory confirms it."""
        self._apply_memory_settings(replace(self.config.memory, enabled=False), "memory_window")
        if delete:
            window = self.memory_window
            self._memory_forget(
                ForgetEverything(), None if window is None else window.turn_off_done
            )

    def _memory_forget(self, scope: ForgetScope, on_done: OnDone | None) -> None:
        """Ask memory to forget. A request it could not even take is answered
        "not confirmed", so nothing ever says a delete happened when it did not."""
        try:
            self.memory.forget(scope, on_done)
        except Exception as exc:
            self._memory_fault(exc)
            if on_done is not None:
                on_done(False)

    def _memory_emptied(self) -> None:
        """A delete of everything was answered. The consent went with the
        file, so memory is off until the user agrees again, and the setting
        and the service are told so (after the delete, never across it)."""
        if self.memory_service is None or not self.config.memory.enabled:
            return
        self._consent_pending = False
        self._apply_memory_settings(replace(self.config.memory, enabled=False), "memory_window")

    def _forget_today(self, on_done: Callable[[bool], None]) -> None:
        """ "Clear what Moyena knows" with memory on: today's stored activity
        goes too, or the next launch would recall what was just cleared."""
        self._memory_forget(ForgetDay(_memory_days()[0]), on_done)

    # Recall at launch.

    def _request_recall(self) -> None:
        """Once the stated preferences are in RAM, ask for the recall
        snapshot. Asked from the once-a-second state event until then; it
        costs a few comparisons and no timer."""
        service = self.memory_service
        if service is None or not self.config.memory.enabled:
            self._recall_wanted = False
            return
        if service.state is not MemoryState.ON or not service.preferences_loaded:
            return  # not yet (or never, without consent): the file decides, not a guess
        self._recall_wanted = False
        from moyena.memory.recall import request_recall  # noqa: PLC0415

        try:
            request_recall(service, self._recalled, yesterday=_memory_days()[1])
            self._finish_reply_counts_import(service)
        except Exception as exc:
            self._memory_fault(exc)
        self._seed_from_memory()  # after the import's questions: its answer comes first
        self._ask_recalled_if_open()  # a panel opened before the file was read

    def _recalled(self, snapshot: RecallSnapshot) -> None:
        if self._recall_gate is not None:
            self._recall_gate.accept(snapshot)  # refused if forgotten since it was read

    # What the policy learned from earlier answers.

    def _seed_from_memory(self) -> None:
        """Ask memory for the accepted and snoozed answers per moment topic,
        and for the reply counts that were brought along: with memory on the
        older reply counts are no longer written, so this is where the
        policy's learned ordering comes from after a restart. Asked once
        when memory can first be read, and once after a forget that could
        have removed an answer. It returns at once; ``_seed_read`` follows."""
        service = self.memory_service
        if service is None or not self._memory_enabled():
            return
        self._seeds_from_memory = True
        self._seed_serial += 1
        # A forget still on its way: what is read now may be about to go.
        self._seed_after_forget = self._forgets_unanswered > 0
        if self._seed_after_forget:
            return
        from moyena.memory.seeding import request_positive_counts  # noqa: PLC0415

        try:
            request_positive_counts(
                service, MOMENT_TOPICS, partial(self._seed_read, self._seed_serial)
            )
        except Exception as exc:
            self._memory_fault(exc)

    def _seed_read(self, serial: int, counts: Mapping[Topic, int] | None) -> None:
        """Memory's answer. One asked for before a forget, or before memory
        was turned off, seeds nothing; nor does a read that failed, was late
        or was cut short. The reply counts still kept in feedback.json are
        other answers than memory's, so the two are added."""
        if serial != self._seed_serial or not self._seeds_from_memory:
            return
        if counts is None:
            log.warning(SEED_NOT_READ)  # fixed words: never what was or was not read
            return
        total = dict(counts)
        if self.feedback_store.enabled:
            for topic, count in self.feedback_store.positive_counts().items():
                total[topic] = total.get(topic, 0) + count
        self.state.policy.seed_preferences(total)

    def _seed_at_stake(self, scope: ForgetScope) -> bool:
        return self._seeds_from_memory and _takes_answers(scope)

    def _answer_needed(self, scope: ForgetScope) -> bool:
        """Recollections wait for the answer to every delete."""
        return self._recall_talk is not None or self._seed_at_stake(scope)

    def _forget_failed(self) -> None:
        if self._recall_talk is not None:
            self._recall_talk.delete_failed()

    def _seed_forgotten(self, scope: ForgetScope) -> None:
        """Called inside a forget, before it is queued. What an answer that
        may be going taught the policy goes now, not when the delete is
        confirmed, and whatever was read before this seeds nothing. It is
        read again, from what is left, once the forget is answered."""
        if not self._seed_at_stake(scope):
            return
        self._seed_serial += 1
        self._seed_after_forget = True
        self.state.policy.forget_preferences()

    def _seed_without_memory(self) -> None:
        """Memory was turned off or paused after it seeded the policy: what
        it gave goes, and the policy is seeded as it is without memory."""
        if not self._seeds_from_memory or self._memory_enabled():
            return
        self._seeds_from_memory = False
        self._seed_after_forget = False
        self._seed_serial += 1
        policy = self.state.policy
        policy.forget_preferences()
        if self.feedback_store.enabled:
            policy.seed_preferences(self.feedback_store.positive_counts())

    # From earlier days, in "What Moyena knows" (Milestone 2C).

    def _recalled_shown(self) -> Recalled | None:
        """What the panel's group from earlier days shows now. None, and so
        no group, unless the user has memory on; what was held then goes."""
        view = self._recall_view
        if not self._memory_enabled():
            if view is not None:
                view.empty()
            return None
        return Recalled() if view is None else view.shown()

    def _ask_recalled(self) -> None:
        """Ask memory for the lines from earlier days: when the panel opens,
        once a minute while it is open, after a memory change and after a
        forget was answered. It returns at once and the lines follow. Not
        while a forget is still unanswered, and not before the consent is in
        the file: what would be read then is about to change."""
        if not self._memory_enabled() or self._consent_pending or self._forgets_unanswered:
            return
        try:
            if self._recall_view is None:
                self._recall_view = _RecallView(
                    self.memory,
                    changed=self._recalled_arrived,
                    emptied=self._recalled_emptied,
                    apps=lambda: self._memory_settings_shown().allows(Category.APPS),
                    app_name=self._memory_app_name,
                )
            self._recall_view.ask()
        except Exception as exc:
            self._memory_fault(exc)

    def _ask_recalled_if_open(self) -> None:
        if self.knows_panel is not None and self.knows_panel.isVisible():
            self._ask_recalled()

    def _recalled_arrived(self) -> None:
        if self.knows_panel is not None:
            self.knows_panel.show_recalled()

    def _recalled_emptied(self) -> None:
        """Called inside a forget, before it is even queued: the panel's
        lines go, and nothing is asked of memory here."""
        if self.knows_panel is not None:
            self.knows_panel.empty_recalled()

    def _empty_recalled(self) -> None:
        """The lines from earlier days go now, from the holder and the panel."""
        self._drop_recalled()
        self._recalled_emptied()

    def _drop_recalled(self) -> None:
        if self._recall_view is not None:
            self._recall_view.empty()

    def _forget_asked(self) -> None:
        self._forgets_unanswered += 1

    def _forget_answered(self) -> None:
        """A forget's ``on_done`` has run. Only now, and only when no other
        forget is still on its way, are the lines asked for again."""
        self._forgets_unanswered = max(0, self._forgets_unanswered - 1)
        if not self._forgets_unanswered:
            if self._seed_after_forget:
                self._seed_from_memory()
            self._ask_recalled_if_open()

    # The Memory window.

    def show_memory_window(self) -> None:
        self.focus_guard.user_acted()  # the user asked for it
        window = self.memory_window
        if window is None:
            window = self.memory_window = self._build_memory_window()
        window.show()
        window.raise_()
        window.activateWindow()

    def _build_memory_window(self) -> MemoryWindow:
        from moyena.ui.memory_window import MemoryWindow  # noqa: PLC0415 (only when asked for)

        questions: dict[str, Any] = {}
        if self.confirm_memory_step is not None:
            questions["confirm"] = self.confirm_memory_step
        if self.ask_memory_turn_off is not None:
            questions["ask_turn_off"] = self.ask_memory_turn_off
        window = MemoryWindow(
            port=self.memory,  # one port for the window's life: see ``_MemorySwitch``
            settings=self._memory_settings_shown,
            on_settings=lambda settings: self._apply_memory_settings(settings, "memory_window"),
            on_turn_off=self._turn_memory_off,
            app_name=self._memory_app_name,
            awareness_on=lambda: self.config.awareness.enabled,
            choose_export_path=self._choose_export_path,
            notices=self._memory_notices,
            on_confirm_clock=self._confirm_memory_clock,
            **questions,
        )
        # The file is kept readable while the window shows, also when memory
        # is turned off and only kept; it is let go when the window closes.
        self._memory_window_watch = _ShownWatch(
            window, lambda: self._memory_window_seen(True), lambda: self._memory_window_seen(False)
        )
        return window

    def _memory_window_seen(self, showing: bool) -> None:
        self._memory_window_open = showing
        self._sync_memory_hold()

    def _sync_memory_hold(self) -> None:
        """``hold_open`` while the Memory window shows and ``release`` when it
        no longer does: one for one, also for a service built while it shows."""
        service = self.memory_service
        if service is None or self._memory_window_open == self._memory_held:
            return
        self._memory_held = self._memory_window_open
        try:
            if self._memory_held:
                service.hold_open()
            else:
                service.release()
        except Exception as exc:
            self._memory_fault(exc)

    def _refresh_memory_window(self) -> None:
        """An open Memory window shows what is true now, after a change made
        elsewhere (the menu, the consent screen, an import)."""
        if self.memory_window is not None and self.memory_window.isVisible():
            self.memory_window.refresh()

    def _close_memory_window(self) -> None:
        if self.memory_window is not None:
            self.memory_window.close()
        self._memory_window_seen(False)

    def _memory_notices(self) -> tuple[str, ...]:
        service = self.memory_service
        if service is None:
            return ()
        try:
            return tuple(service.notices())
        except Exception as exc:
            self._memory_fault(exc)
            return ()

    def _confirm_memory_clock(self) -> None:
        """The Memory window's "The date on this Mac is right": the purge
        that waited for it may run."""
        # ``confirm_clock`` is the service's own addition to its fixed
        # surface (SERVICE_API, DEPARTURES), so it is asked for by name.
        confirm = getattr(self.memory_service, "confirm_clock", None)
        if not callable(confirm):
            return
        try:
            confirm()
        except Exception as exc:
            self._memory_fault(exc)

    def _memory_app_name(self, bundle_id: str) -> str:
        """An app's name for the Memory window, looked up when a row is shown
        and never stored: the name App Awareness has for it right now. "" for
        an app it does not know, and for any app the private list covers."""
        key = canonical_bundle_id(bundle_id)
        if not key or covered_by_private(key, self.config.awareness.private_apps):
            return ""
        if not self.state.awareness_active:
            return ""
        activity = self.state.tracker.activity(time.monotonic())
        for app in (activity.current, *(stint.app for stint in activity.recent)):
            known = app is not None and not app.is_private
            if app is not None and known and canonical_bundle_id(app.bundle_id) == key:
                return app.display_name
        return ""

    def _choose_export_path(self) -> Path | None:
        return self.choose_export_path()  # asked when it is needed: tests replace it

    def _ask_export_path(self) -> Path | None:
        """Where to write the export; None if the user cancelled."""
        name, _kind = QFileDialog.getSaveFileName(
            None, "Export Memory", str(Path.home() / EXPORT_FILENAME), "JSON (*.json)"
        )
        return Path(name) if name else None

    # -- Reduce Motion ---------------------------------------------------

    @property
    def reduce_motion(self) -> bool:
        """The system's Reduce Motion setting (False off macOS). Moyena's
        reactions then change the face only, with no body movement."""
        return self._reduce_motion

    def refresh_reduce_motion(self) -> bool:
        """Read the setting again; on a change apply it and publish
        ``ReduceMotionChanged``. True if it changed."""
        enabled = reduce_motion_enabled()
        if enabled == self._reduce_motion:
            return False
        self._reduce_motion = enabled
        self.renderer.set_motion_preferences(reduced=enabled)
        self._refresh_walk()
        log.info("Reduce Motion %s", "on" if enabled else "off")
        self.bus.publish(ReduceMotionChanged(enabled))
        return True

    def _watch_display_options(self) -> None:
        """Re-read Reduce Motion when macOS says the accessibility display
        options changed and, as a fallback, whenever Moyena becomes active
        (its menu opens)."""
        self.qt.applicationStateChanged.connect(lambda _s: self.refresh_reduce_motion())
        self.display_options = DisplayOptionsWatcher(self.refresh_reduce_motion)
        if QGuiApplication.platformName() == "cocoa" and not self.display_options.start():
            log.warning("Not watching for Reduce Motion changes; read at start and on activation")
        self.lifecycle.add_shutdown_hook("stop display options watcher", self.display_options.stop)

    # -- event handlers --------------------------------------------------

    def _on_human_state(self, event: HumanStateUpdated) -> None:
        """Feed the character's ambient selector from the once-a-second human
        state. Unknown stays unknown: the selector treats it as neutral."""
        s = event.output.state
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        changed = self.model.set_context(
            activity=_enum(ActivityState, s.activity.state, ActivityState.UNKNOWN),
            computer=_enum(ComputerState, computer, ComputerState.UNKNOWN),
            quiet=self.state.quiet,
            surroundings=self._surroundings(event.output),
        )
        if changed:
            self.overlay.sync()
        if self._recall_wanted:
            self._request_recall()
        if self._recall_talk is not None:
            try:
                self._recall_talk.tick()
            except Exception as exc:
                self._memory_fault(exc)

    def _surroundings(self, out: EngineOutput) -> Surroundings:
        """What the ambient character may know of its surroundings: a guess,
        a kind of app, the hour, whether it has been a long stretch, and
        whether she has promised to check back (then she looks at her clock)."""
        due_in = self.state.policy.follow_up_due_in(time.monotonic())
        return Surroundings(
            promise_pending=due_in is not None,
            watching=out.state.watching,
            mic_in_use=out.state.mic_in_use is True,
            category=self.state.front_category,
            hour=dt.datetime.now().hour,
            long_stretch=out.session_seconds >= LONG_STRETCH_SECONDS,
        )

    def _on_click(self) -> None:
        """M1: a click on the character opens the one conversation, at once:
        not held by the proactive gap or hourly cap and not counted in them,
        and also in quiet mode and Don't disturb (which stay on). A proactive
        bubble on screen becomes the conversation (INTERRUPTED, never the
        break offer's "not now" snooze); one still pending is dropped. While
        a conversation is open, more clicks (a double click, a burst) change
        nothing. Paused or hidden: no conversation, a plain reaction."""
        policy = self.state.engine.policy
        now = time.monotonic()
        decision = policy.start_conversation(now)
        if decision is not None:
            log.info("Decision %s: %s", decision.kind.value, decision.reason)  # categorical
            self.bus.publish(BehaviourDecided(decision))
            self.overlay.sync()
        elif policy.in_conversation(now):
            pass  # the conversation on screen is the one
        elif self.model.click():
            self.overlay.sync()

    def _on_offer_withdrawn(self, _event: OfferWithdrawn) -> None:
        """The policy took back the offer on screen (the camera sees nobody,
        or the camera behind a fatigue offer ended). Like quiet mode, it ends
        CANCELLED: not the user's answer, so no snooze follows; the bubble
        goes with it."""
        if self.model.withdraw_suggestion():
            self.overlay.sync()

    def _on_moved(self, pos: QPoint) -> None:
        self.config = self.config.with_position(Point(pos.x(), pos.y()))
        try:
            config_mod.save(self.config, self.config_path)
        except OSError:
            log.exception("Could not save position")

    def _on_menu(self, pos: QPoint) -> None:
        self._refresh_menu()
        self.menu.popup(pos)

    def _on_paused(self, event: PausedChanged) -> None:
        self.model.set_paused(event.paused)
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        log.info("Paused" if event.paused else "Resumed")

    def _on_visibility(self, event: VisibilityChanged) -> None:
        if event.visible:
            self.overlay.show()
            self.overlay.reclamp()
        else:
            # Phase 5C.1: an offer nobody can see is withdrawn (CANCELLED, no
            # snooze), rather than left to run out unseen.
            self.model.withdraw_suggestion()
            self.overlay.hide()
        self.overlay.set_animating(self.lifecycle.is_active)
        self._refresh_menu()
        log.info("Shown" if event.visible else "Hidden")


_E = TypeVar("_E", bound=Enum)


def _enum(kind: type[_E], value: str, default: _E) -> _E:
    try:
        return kind(value)
    except ValueError:
        return default


def create_qt_app(argv: list[str] | None = None) -> QApplication:
    """The one place Moyena's QApplication is made: the app, the packaged
    .app (through ``moyena.__main__``) and the Mac check scripts."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    prepare_qt_environment()  # macOS: before QApplication, or Qt ignores it
    return QApplication(argv if argv is not None else sys.argv[:1])
