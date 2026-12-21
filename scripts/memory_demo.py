"""Milestone 2: persistent memory, end to end through the real app.

Usage:  uv run python scripts/memory_demo.py

Offscreen, with the real ``MoyenaApp`` and the real memory service writing a
real SQLite file in a temporary folder that is removed at the end. Nothing of
this Mac or its user is read: the apps "in front" are synthetic
(``com.example.…``), input and the lock are scripted, and so is the clock
(``time.time`` and ``time.monotonic`` are the script's own for its whole
run, in a fixed time zone), which is how a morning and the day after fit
into a few seconds. The camera stays off and no model is loaded.

It prints a short transcript: memory off by default; turned on with consent;
a morning of activity and three answers; quit; the next day's launch and what
she recalls (the retriever's rendered lines); one app made private, with the
counts before and after; yesterday deleted; memory turned off and everything
deleted, with no file left. Then the figures measured on this machine: file
size, commits, the longest unit of work on the memory thread, the time a
submit takes on the UI thread, and resident memory before and after memory
was turned on.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import platform
import resource
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TZ"] = "EST5"  # a fixed zone, so the transcript reads the same anywhere
time.tzset()

from PySide6.QtWidgets import QApplication  # noqa: E402

from moyena import config as cfg  # noqa: E402
from moyena.app import MoyenaApp, create_qt_app  # noqa: E402
from moyena.awareness.model import (  # noqa: E402
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
)
from moyena.awareness.webapps import covered_by_private  # noqa: E402
from moyena.character.state import CharacterModel  # noqa: E402
from moyena.character.state_reactions import StateReactions  # noqa: E402
from moyena.memory.clock import Span, memory_day  # noqa: E402
from moyena.memory.contract import (  # noqa: E402
    AnswerRecorded,
    CountsQuery,
    ForgetDay,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    QueryResult,
)
from moyena.state.activity import ActivitySample, SleepDetector  # noqa: E402
from moyena.ui.memory_consent import ConsentResult  # noqa: E402
from moyena.ui.speech import SpeechController  # noqa: E402
from moyena.ui.state_controller import StateController  # noqa: E402

OFFSET = -300  # minutes ahead of UTC in the fixed zone
MORNING = 1_797_440_400 - 3 * 3600  # 2026-12-16 09:00 local
WAIT_S = 20.0
TICK_REST_S = 0.002  # real time the UI thread rests after each scripted second
SUBMITS = 1000
REAL_CLOCK = time.perf_counter  # never scripted

EDITOR = AppIdentity.create("com.example.editor", "Editor", AppCategory.CODE)
NOTES = AppIdentity.create("com.example.notes", "Notes", AppCategory.DOCUMENTS)
MAIL = AppIdentity.create("com.example.mail", "Mail", AppCategory.MESSAGING)
NAMES = {app.bundle_id: app.display_name for app in (EDITOR, NOTES, MAIL)}


class ScriptedClock:
    """The wall clock and the monotonic clock, moved by hand. A night moves
    the wall clock alone, as a sleeping Mac's does."""

    def __init__(self) -> None:
        self.wall = float(MORNING)
        self.mono = 5000.0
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

    def night(self, seconds: float) -> None:
        self.wall += seconds
        self.slept += seconds

    def day(self) -> str:
        return memory_day(round(self.wall), OFFSET)

    def install(self) -> None:
        """For the rest of the process: the two clocks, also where a default
        argument was bound to the real one at import. The memory service is
        imported first, so that its own deadlines (a writer that stops
        answering, a retry) stay on the real monotonic clock, as in the app;
        only its wall clock, which dates what it stores, is the script's."""
        from moyena.memory.service import MemoryService  # noqa: PLC0415

        _defaults(MemoryService)["wall"] = self.time
        time.time = self.time
        time.monotonic = self.monotonic
        for clocked in (StateController, CharacterModel, StateReactions, SpeechController):
            _defaults(clocked)["clock"] = self.monotonic
        sleep = _defaults(SleepDetector)
        sleep["monotonic"] = self.monotonic
        sleep["inclusive"] = self.inclusive


def _stats(service: Any) -> dict[str, float]:
    """The real service's counts and durations (not part of the port)."""
    return dict(service.stats())


def app_name(bundle_id: str) -> str:
    return NAMES.get(bundle_id, "")


def _defaults(cls: type) -> dict[str, Any]:
    found: dict[str, Any] | None = cls.__init__.__kwdefaults__  # type: ignore[misc]
    assert found is not None
    return found


class Sensor:
    """The app in front, as the script says, by the rule of the real sensor:
    an app on the private list is reported without its identity."""

    def __init__(self) -> None:
        self.settings = AwarenessSettings()
        self.app: AppIdentity | None = EDITOR

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        app = self.app
        if app is not None and covered_by_private(app.bundle_id, self.settings.private_apps):
            app = PRIVATE_APP
        return ForegroundObservation(at, app, source)


class Activity:
    """Input all the time, never locked, on the scripted clock."""

    idle_available = True
    lock_available = True

    def __init__(self, clock: ScriptedClock) -> None:
        self._clock = clock

    def sample(self) -> ActivitySample:
        return ActivitySample(self._clock.mono, 0.0, False)


class Demo:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.clock = ScriptedClock()
        self.sensor = Sensor()
        self.activity = Activity(self.clock)
        self.commits: list[int] = []
        self.longest_unit_s = 0.0
        self.submit_longest_s = 0.0
        self.queue_high_water = 0

    @property
    def config_path(self) -> Path:
        return self.folder / "config.toml"

    @property
    def memory_dir(self) -> Path:
        return cfg.memory_dir(self.config_path)

    @property
    def file(self) -> Path:
        return self.memory_dir / "memory.sqlite3"

    # -- the app ---------------------------------------------------------------

    def launch(self) -> MoyenaApp:
        app = MoyenaApp(
            create_qt_app([]),
            self.config_path,
            app_sensor=self.sensor,
            activity_source=self.activity,
        )
        app.confirm_awareness = lambda _text: True
        app.tell_memory = lambda _text: None
        app.confirm_memory_step = lambda _text: True
        app.ask_memory_turn_off = lambda: True  # "delete everything", when asked
        app.start()
        app.state._timer.stop()  # the script ticks
        return app

    def quit(self, app: MoyenaApp) -> None:
        service = app.memory_service
        if service is not None:
            stats = _stats(service)
            self.commits.append(int(stats["commits"]))
            self.longest_unit_s = max(self.longest_unit_s, stats["longest_unit_s"])
            self.submit_longest_s = max(self.submit_longest_s, stats["submit_longest_s"])
            self.queue_high_water = max(self.queue_high_water, int(stats["queue_high_water"]))
        app.lifecycle.stop()
        QApplication.processEvents()

    def use(self, app: MoyenaApp, seconds: int) -> None:
        """``seconds`` one-second ticks. Between two the UI thread rests for
        a moment, as it does in the running app for nearly the whole second:
        ticking back to back would hold Python's lock and make the memory
        thread's units look thirty times as long as they are."""
        for _ in range(seconds):
            self.clock.advance(1.0)
            app.state.tick()
            app.overlay.sync()
            time.sleep(TICK_REST_S)

    def in_front(self, app: MoyenaApp, which: AppIdentity, minutes: float) -> None:
        self.sensor.app = which
        if app.state.awareness_active:
            app.state.on_app_switched()
        self.use(app, round(minutes * 60))

    def answer(self, app: MoyenaApp) -> str:
        """A click on her opens the conversation; its first answer is
        clicked. A bubble of her own that is showing is closed first, with a
        click on its words (which stores nothing)."""
        if app.speech.spoken is not None:
            app.speech.bubble.closed.emit()
        for _ in range(30):
            if app.speech.spoken is None:
                break
            self.use(app, 1)
        app._on_click()
        spoken = app.speech.spoken
        if spoken is None or not spoken.replies:
            raise RuntimeError("no conversation opened")
        reply = spoken.replies[0]
        app.speech.bubble.replied.emit(reply)
        return str(reply.value).replace("_", " ")

    # -- waiting for memory ------------------------------------------------------

    def until(self, done: Callable[[], bool], what: str) -> None:
        deadline = REAL_CLOCK() + WAIT_S
        while not done():
            QApplication.processEvents()
            if REAL_CLOCK() > deadline:
                raise RuntimeError(f"memory did not get there: {what}")
            time.sleep(0.002)

    def ask(self, app: MoyenaApp, query: MemoryQuery) -> QueryResult:
        got: list[QueryResult] = []
        app.memory.query(query, got.append, deadline_s=5.0)
        self.until(lambda: bool(got), "a query")
        return got[0]

    def written(self, app: MoyenaApp) -> None:
        """Flush, and wait until the memory thread has done it: a query is
        answered only after what was handed over before it."""
        if app._sitting_recorder is not None:
            app._sitting_recorder.flush()
        app.memory.flush()
        self.ask(app, CountsQuery())
        QApplication.processEvents()

    def forget(self, app: MoyenaApp, scope: ForgetDay) -> bool:
        done: list[bool] = []
        app.memory.forget(scope, done.append)
        self.until(lambda: bool(done), "a delete")
        return done[0]

    # -- looking at the file -----------------------------------------------------

    def rows(self, sql: str, params: tuple[object, ...] = ()) -> list[tuple[Any, ...]]:
        """Through a read-only connection of the script's own."""
        import sqlite3  # noqa: PLC0415 (not before the app showed it runs without it)

        conn = sqlite3.connect(f"file:{self.file}?mode=ro", uri=True, timeout=10)
        try:
            return [tuple(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def count(self, table: str, where: str = "1", params: tuple[object, ...] = ()) -> int:
        return int(self.rows(f"SELECT COUNT(*) FROM {table} WHERE {where}", params)[0][0])

    def naming(self, bundle_id: str) -> dict[str, int]:
        """Rows that belong to one app, table by table."""
        found = {"app": self.count("app", "bundle_id = ?", (bundle_id,))}
        for table in ("app_stint", "day_app", "sitting_app", "hour_app"):
            found[table] = self.count(
                table, "app_id IN (SELECT app_id FROM app WHERE bundle_id = ?)", (bundle_id,)
            )
        return found

    def dated(self, day: str) -> dict[str, int]:
        tables = ("sitting", "app_stint", "interaction", "day_hour", "day_app", "hour_app")
        return {table: self.count(table, "day = ?", (day,)) for table in tables}

    def recalled(self, app: MoyenaApp) -> tuple[str, ...]:
        """What a conversation would be handed now: the retriever's lines."""
        from moyena.memory.retrieval import (  # noqa: PLC0415
            MemoryContext,
            Purpose,
            RetrievalQuery,
            StructuredRetriever,
            render_lines,
        )

        retriever = StructuredRetriever(app.memory, now=REAL_CLOCK, utc_offset_min=lambda: OFFSET)
        now = dt.datetime.fromtimestamp(self.clock.wall, dt.timezone(dt.timedelta(minutes=OFFSET)))
        got: list[MemoryContext] = []
        retriever.context_for(
            RetrievalQuery(Purpose.CHAT, None, now), deadline_s=5.0, on_context=got.append
        )
        self.until(lambda: bool(got), "the retriever")
        return render_lines(got[0], app_name=app_name)


def say(text: str = "") -> None:
    print(text, flush=True)


def resident_mb() -> float:
    """The most this process has held in RAM so far (the resource module
    gives the peak: kilobytes on Linux, bytes on macOS)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def memory_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if "memory" in t.name.lower()]


def mode(path: Path) -> str:
    return oct(stat.S_IMODE(path.stat().st_mode))[2:]


def clock_time(demo: Demo) -> str:
    local = dt.datetime.fromtimestamp(demo.clock.wall, dt.timezone(dt.timedelta(minutes=OFFSET)))
    return local.strftime("%a %d %b, %H:%M")


def percentiles_us(seconds: list[float]) -> tuple[float, float]:
    """The median and the 99th percentile, in microseconds."""
    ordered = sorted(seconds)
    return ordered[len(ordered) // 2] * 1e6, ordered[int(len(ordered) * 0.99)] * 1e6


def submit_times(folder: Path) -> dict[str, tuple[float, float]]:
    """What a submit costs the caller's thread, measured on a service of its
    own with ``SUBMITS`` answers: handed over one at a time a millisecond
    apart, which is how they come in use (the thread has rested, the memory
    thread is asleep and is woken), by the real clock and in CPU time of
    this thread; and back to back, by the real clock. Median and 99th
    percentile, in microseconds."""
    from moyena.memory.service import MemoryService  # noqa: PLC0415

    posted: list[Callable[[], None]] = []
    service = MemoryService(
        folder,
        settings=MemorySettings(enabled=True, answers=True, activity=True, apps=True),
        post=posted.append,
    )

    def until(done: Callable[[], bool]) -> None:
        deadline = REAL_CLOCK() + WAIT_S
        while not done():
            while posted:
                posted.pop(0)()
            if REAL_CLOCK() > deadline:
                raise RuntimeError("the measuring service did not answer")
            time.sleep(0.002)

    service.start()
    until(lambda: service.needs_consent)
    agreed: list[bool] = []
    service.grant_consent(answers=True, activity=True, apps=True, on_done=agreed.append)
    until(lambda: bool(agreed))
    start = round(time.time())  # the scripted clock: answers a second apart, on one day

    def answer(n: int) -> AnswerRecorded:
        return AnswerRecorded(
            Span(start + n, start + n, OFFSET, memory_day(start + n, OFFSET)),
            thread_id=n,
            kind="suggest_break",
            topic="break",
            started_by="moyena",
            reply="take_break",
            mode="balanced",
            policy_version=1,
        )

    apart: list[float] = []
    cpu: list[float] = []
    for event in [answer(n) for n in range(SUBMITS)]:
        worked, begun = time.thread_time(), REAL_CLOCK()
        service.submit(event)
        apart.append(REAL_CLOCK() - begun)
        cpu.append(time.thread_time() - worked)
        time.sleep(0.001)
    together: list[float] = []
    for event in [answer(n) for n in range(SUBMITS, 2 * SUBMITS)]:
        begun = REAL_CLOCK()
        service.submit(event)
        together.append(REAL_CLOCK() - begun)
    service.close()
    return {
        "apart": percentiles_us(apart),
        "apart_cpu": percentiles_us(cpu),
        "together": percentiles_us(together),
    }


def run(folder: Path) -> None:  # noqa: PLR0915 (one transcript, top to bottom)
    demo = Demo(folder)
    demo.clock.install()
    say("Moyena, Milestone 2: persistent memory, end to end")
    say("(the real app and memory service, offscreen; synthetic apps; a temporary folder;")
    say(" a scripted clock; camera off; no model)")

    say()
    say(f"1. First launch ({clock_time(demo)}). Memory is off by default.")
    app = demo.launch()
    demo.use(app, 5)
    say(f"   state: {app.memory.state.value}; memory folder: {exists(demo.memory_dir)};")
    say(f"   memory thread: {memory_threads() or 'none'}; sqlite3 loaded: {loaded('sqlite3')}")

    say()
    say("2. Memory turned on in the menu; the consent screen answered with all three choices")
    say("   (answers, activity, apps). App Awareness is on.")
    app.toggle_awareness()
    app.ask_memory_consent = lambda: ConsentResult(
        accepted=True, answers=True, activity=True, apps=True, import_counts=False
    )
    switch = app.menu.memory_action
    assert switch is not None
    before_mb = resident_mb()
    switch.trigger()
    demo.until(lambda: app.memory.state is MemoryState.ON, "turning on")
    on_mb = resident_mb()
    empty_size = demo.file.stat().st_size
    say(f"   state: {app.memory.state.value}; file mode {mode(demo.file)}, folder mode")
    say(f"   {mode(demo.memory_dir)}; memory thread: {', '.join(memory_threads())};")
    say(f"   sqlite3 loaded: {loaded('sqlite3')}")

    say()
    say("3. A morning: Editor 25 min, Notes 10 min, Mail 40 s, Editor 12 min; three answers.")
    answers = []
    demo.in_front(app, EDITOR, 25)
    answers.append(demo.answer(app))
    demo.in_front(app, NOTES, 10)
    answers.append(demo.answer(app))
    demo.in_front(app, MAIL, 40 / 60)
    demo.in_front(app, EDITOR, 12)
    answers.append(demo.answer(app))
    demo.written(app)
    say(f"   answers clicked: {', '.join(answers)}")
    say(
        f"   in the file: {demo.count('sitting')} sitting, {demo.count('app_stint')} app stints "
        f"of a minute or more, {demo.count('interaction')} answers, {demo.count('app')} apps"
    )
    totals = demo.rows(
        "SELECT a.bundle_id, d.active_s, d.stints FROM day_app d JOIN app a USING (app_id) "
        "ORDER BY d.active_s DESC"
    )
    for bundle_id, seconds, stints in totals:
        spent = f"{seconds // 60:>3} min {seconds % 60:>2} s"
        say(f"     {NAMES[bundle_id]:<7}{spent} in {stints} stint(s)")

    say()
    say(f"4. Quit ({clock_time(demo)}).")
    demo.quit(app)
    first_day = demo.clock.day()
    size = demo.file.stat().st_size
    after_mb = resident_mb()
    say(f"   memory thread: {memory_threads() or 'none'}; file size {size:,} bytes")
    ended = demo.rows("SELECT end_reason FROM sitting")[0][0]
    say(
        f"   stored and closed: the sitting ended '{ended}', {demo.count('app_stint')} app "
        "stints (the one in progress at quit included)"
    )

    demo.clock.night(22 * 3600)
    say()
    say(f"5. The next day ({clock_time(demo)}), launched again. What she recalls:")
    app = demo.launch()
    service = app.memory_service
    assert service is not None
    demo.until(lambda: service.preferences_loaded, "loading at launch")
    demo.use(app, 2)
    for line in demo.recalled(app):
        say(f"   - {line}")
    gate = app._recall_gate
    demo.until(lambda: gate is not None and gate.snapshot is not None, "the recall snapshot")

    say()
    say(f'6. "Keep this app private" for {NOTES.display_name} ({NOTES.bundle_id}).')
    demo.written(app)
    active = "SELECT active_s FROM sitting WHERE day = ?"
    was = demo.rows(active, (first_day,))[0][0]
    say(f"   before: rows of its own {demo.naming(NOTES.bundle_id)};")
    say(f"           yesterday's sitting {was} s active")
    app._add_listed_app("private", NOTES.bundle_id)
    demo.written(app)
    now_is = demo.rows(active, (first_day,))[0][0]
    raw = demo.file.read_bytes().lower()
    say(f"   after:  rows of its own {demo.naming(NOTES.bundle_id)};")
    say(f"           yesterday's sitting {now_is} s active ({was - now_is} s taken out);")
    found = raw.count(NOTES.bundle_id.encode())
    say(f"           its identifier in the file's bytes: {found} times")
    kept = [NAMES[row[0]] for row in demo.rows("SELECT bundle_id FROM app ORDER BY 1")]
    say(f"   still stored: {', '.join(kept)}")

    say()
    say(f"7. Delete yesterday ({first_day}).")
    say(f"   before: rows dated that day {demo.dated(first_day)}")
    ok = demo.forget(app, ForgetDay(first_day))
    demo.written(app)
    say(f"   confirmed by memory: {'yes' if ok else 'no'}")
    say(f"   after:  rows dated that day {demo.dated(first_day)}")
    lines = demo.recalled(app)
    say(f"   lines about yesterday she can still recall: {sum('esterday' in x for x in lines)}")

    say()
    say('8. Memory turned off in the menu, answered "delete everything".')
    app.toggle_memory()
    demo.until(lambda: app.memory.state is MemoryState.OFF, "the delete of everything")
    QApplication.processEvents()
    window = app.memory_window
    if window is not None:
        say(f'   the Memory window says: "{window.status.text()}"')
        window.close()
    left = sorted(p.name for p in demo.memory_dir.iterdir()) if demo.memory_dir.exists() else []
    say(f"   memory file: {exists(demo.file)}; left in the memory folder: {left or 'nothing'}")
    still_on = "yes" if cfg.load(demo.config_path).memory.enabled else "no"
    say(f"   state: {app.memory.state.value}; memory set on in config.toml: {still_on}")
    demo.use(app, 30)
    demo.quit(app)
    say(f"   after 30 s more and a quit, memory file: {exists(demo.file)}")

    submit = submit_times(folder / "measure" / "memory")
    say()
    say(f"Measured on this machine ({platform.system()} {platform.machine()}, "
        f"Python {platform.python_version()}):")  # fmt: skip
    say(f"   file size                         {empty_size:,} bytes when turned on (the empty")
    say(f"                                     tables), {size:,} bytes after the morning")
    morning, next_day = demo.commits[0], demo.commits[1]
    say(f"   commits                           {morning} in the morning (the turning on and one")
    say(f"                                     asked-for flush included), {next_day} the next day")
    say("                                     (the sweep, two deletes, asked-for flushes)")
    say(f"   longest unit on the memory thread {demo.longest_unit_s * 1000:.1f} ms (budget 30 ms)")
    in_app_us = demo.submit_longest_s * 1e6
    say(f"   submit on the UI thread           in the app: longest {in_app_us:.0f} µs")
    say(f"     {SUBMITS:,} answers a millisecond apart, as in use (budget: p99 50 µs of CPU time):")
    for name, label in (("apart", "by the clock"), ("apart_cpu", "CPU time")):
        median, p99 = submit[name]
        say(f"       {label:<13} median {median:6.1f} µs, p99 {p99:6.1f} µs")
    median, p99 = submit["together"]
    say(f"     {SUBMITS:,} answers back to back, by the clock:")
    say(f"       {'':<13} median {median:6.1f} µs, p99 {p99:6.1f} µs")
    say(f"   most events waiting at once       {demo.queue_high_water}")
    say(f"   resident memory (peak): {before_mb:.1f} MB before memory was turned on,")
    say(f"     {on_mb:.1f} MB once it was on (+{on_mb - before_mb:.1f} MB),")
    say(f"     {after_mb:.1f} MB after the morning and the quit (+{after_mb - before_mb:.1f} MB,")
    say("     everything else the app did that morning included)")


def exists(path: Path) -> str:
    return "exists" if path.exists() else "does not exist"


def loaded(module: str) -> str:
    return "yes" if module in sys.modules else "no"


def main() -> int:
    logging.basicConfig(level=logging.ERROR)  # the transcript is the output
    with tempfile.TemporaryDirectory(prefix="moyena-memory-demo-") as temporary:
        run(Path(temporary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
