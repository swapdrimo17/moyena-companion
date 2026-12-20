"""Shared pieces for the memory tests: a poster the test pumps, events with
real values, and a second read-only look at the file.

Nothing here is a mock. The service, the writer thread and the SQLite file
are the real ones; the file lives in the test's ``tmp_path``.
"""

from __future__ import annotations

import os
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from pathlib import Path

from moyena.memory import forgetting as fg
from moyena.memory import writer as wr
from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    HourDelta,
    MemoryQuery,
    MemorySettings,
    MemoryState,
    PreferenceStated,
    QueryResult,
    SettingChanged,
    SittingUpdate,
    StintFinished,
)
from moyena.memory.service import MemoryService

OFFSET = -300  # minutes ahead of UTC: Eastern time
NOON = 1_797_440_400  # 2026-12-16 12:00 local with OFFSET
DAY = "2026-12-16"
HOUR_S = 3600
DAY_S = 86400
ALL_ON = MemorySettings(enabled=True, answers=True, activity=True, apps=True)
WAIT_S = 20.0

X = "com.example.xcanary"  # the app that gets forgotten
Y = "com.example.editor"  # the app that stays

TABLES: tuple[str, ...] = (
    "meta",
    "app",
    "sitting",
    "app_stint",
    "interaction",
    "preference",
    "preference_event",
    "day_summary",
    "day_hour",
    "day_app",
    "sitting_app",
    "hour_app",
    "legacy_reply_count",
)


class Poster:
    """Runs what memory posts on the thread that pumps it: the test's."""

    def __init__(self) -> None:
        self._calls: queue.Queue[Callable[[], None]] = queue.Queue()
        self.thread = threading.get_ident()
        self.posted = 0

    def post(self, call: Callable[[], None]) -> None:
        self.posted += 1
        self._calls.put(call)

    def pump(self) -> int:
        ran = 0
        while True:
            try:
                call = self._calls.get_nowait()
            except queue.Empty:
                return ran
            call()
            ran += 1

    def until(self, done: Callable[[], bool], timeout_s: float = WAIT_S) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            self.pump()
            if done():
                return
            if time.monotonic() > deadline:
                raise AssertionError("memory did not get there in time")
            try:
                self._calls.get(timeout=0.005)()
            except queue.Empty:
                continue


class Clock:
    """A wall clock the test moves by hand."""

    def __init__(self, now: float = NOON) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now


class Killed(BaseException):
    """Raised from the hook to end the memory thread where it stands, as a
    kill of the app would: nothing more is written, nothing is tidied up."""


class Hook:
    """The writer's step hook: sees every step, and can hold the memory
    thread at one, slow it down, make a step fail, or kill the thread."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.threads: set[int] = set()
        self.hold_at: set[str] = set()
        self.held = threading.Event()  # set while the thread waits at a held step
        self.go = threading.Event()
        self.sleep: dict[str, float] = {}
        self.fail: dict[str, int] = {}  # step -> how many more times it raises
        self.error: Callable[[], BaseException] = lambda: RuntimeError("the step failed")
        self.kill_at: str | None = None
        self.jitter: Callable[[], float] | None = None

    def __call__(self, name: str) -> None:
        self.seen.append(name)
        self.threads.add(threading.get_ident())
        if self.jitter is not None:
            time.sleep(self.jitter())
        if name in self.hold_at:
            self.held.set()
            self.go.wait(WAIT_S)
            self.held.clear()
        if name in self.sleep:
            time.sleep(self.sleep[name])
        if self.kill_at == name:
            self.kill_at = None
            raise Killed
        if self.fail.get(name, 0) > 0:
            self.fail[name] -= 1
            raise self.error()

    def hold(self, name: str) -> None:
        self.go.clear()
        self.hold_at.add(name)

    def release(self) -> None:
        self.hold_at.clear()
        self.go.set()


class Rig:
    """One service on one folder, with the poster and clock it was given."""

    def __init__(
        self,
        folder: Path,
        settings: MemorySettings = ALL_ON,
        *,
        private: Collection[str] = (),
        clock: Clock | None = None,
        limits: wr.Limits | None = None,
        step: fg.Step | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.folder = folder
        self.poster = Poster()
        self.clock = clock or Clock()
        self.service = MemoryService(
            folder,
            settings=settings,
            post=self.poster.post,
            private_apps=private,
            wall=self.clock,
            monotonic=monotonic,
            utc_offset_min=lambda: OFFSET,
            limits=limits,
            step=step,
        )

    @property
    def file(self) -> Path:
        return self.folder / "memory.sqlite3"

    def start(self) -> Rig:
        self.service.start()
        self.settle()
        return self

    def consent(self, *, answers: bool = True, activity: bool = True, apps: bool = True) -> Rig:
        done: list[bool] = []
        self.service.grant_consent(
            answers=answers, activity=activity, apps=apps, on_done=done.append
        )
        self.poster.until(lambda: bool(done))
        assert done == [True]
        assert self.service.state is MemoryState.ON
        return self

    def settle(self) -> None:
        """Wait until the memory thread has nothing left to do and every
        report it made has been delivered."""
        deadline = time.monotonic() + WAIT_S
        quiet = 0
        while quiet < 3:
            ran = self.poster.pump()
            writer = self.service._writer
            busy = writer is not None and writer.is_alive() and not _at_rest(writer)
            previous = self.service._previous
            busy = busy or (previous is not None and previous.is_alive())
            quiet = 0 if (ran or busy) else quiet + 1
            if time.monotonic() > deadline:
                raise AssertionError("memory did not settle")
            time.sleep(0.002)

    def flush(self) -> None:
        self.service.flush()
        self.settle()

    def forget(self, scope: object) -> bool:
        done: list[bool] = []
        self.service.forget(scope, done.append)  # type: ignore[arg-type]
        self.poster.until(lambda: bool(done))
        self.settle()
        return done[0]

    def ask(self, query: MemoryQuery, deadline_s: float = 5.0) -> QueryResult:
        got: list[QueryResult] = []
        self.service.query(query, got.append, deadline_s=deadline_s)
        self.poster.until(lambda: bool(got))
        return got[0]

    def close(self) -> None:
        self.service.close()
        self.poster.pump()


def _at_rest(writer: wr.Writer) -> bool:
    return writer.idle and not writer.lanes.has_control() and not writer._jobs


@contextmanager
def running(folder: Path, settings: MemorySettings = ALL_ON, **more: object) -> Iterator[Rig]:
    """A started service that has the user's agreement, closed afterwards."""
    rig = Rig(folder, settings, **more)  # type: ignore[arg-type]
    try:
        rig.start()
        if settings.enabled and rig.service.needs_consent:
            rig.consent(answers=settings.answers, activity=settings.activity, apps=settings.apps)
        yield rig
    finally:
        rig.close()


# -- Events -----------------------------------------------------------------------


def at(start: int, length: int = 0) -> Span:
    return Span(start, start + length, OFFSET, memory_day(start, OFFSET))


def answer(when: int = NOON, **more: object) -> AnswerRecorded:
    values: dict[str, object] = {
        "thread_id": 7,
        "kind": "suggest_break",
        "topic": "break",
        "started_by": "moyena",
        "reply": "take_break",
        "mode": "balanced",
        "policy_version": 1,
    }
    values.update(more)
    return AnswerRecorded(at(when), **values)  # type: ignore[arg-type]


def preference(
    when: int = NOON, value: str = "never", topic: str | None = "break", **more: object
) -> PreferenceStated:
    kind = "app" if more.get("bundle_id") else ("topic" if topic else "global")
    return PreferenceStated(
        at(when),
        kind,
        "frequency",
        value,
        str(more.pop("source", "reply")),
        topic=None if kind == "app" else topic,
        **more,  # type: ignore[arg-type]
    )


def setting(when: int = NOON, new: str = "quiet", **more: object) -> SettingChanged:
    return SettingChanged(at(when), "interaction_mode", new, "menu", **more)  # type: ignore[arg-type]


def hours_of(start: int, length: int, active: int) -> tuple[HourDelta, ...]:
    """Hourly figures for a stretch, split as the store splits a stint."""
    span = at(start, length)
    seen = fg.hour_shares(span, length)
    return tuple(
        HourDelta(day, hour, part, watched)
        for (day, hour, part), (_, _, watched) in zip(
            fg.hour_shares(span, active), seen, strict=True
        )
    )


def sitting(
    key: int,
    start: int = NOON,
    length: int = 1800,
    *,
    active: int | None = None,
    end_reason: str = "idle",
    start_kind: str = "return",
    hours: tuple[HourDelta, ...] | None = None,
) -> SittingUpdate:
    seconds = length if active is None else active
    return SittingUpdate(
        at(start, length),
        key,
        seconds,
        start_kind,
        end_reason,
        hours_of(start, length, seconds) if hours is None else hours,
    )


def stint(
    bundle_id: str = Y,
    start: int = NOON,
    length: int = 300,
    *,
    active: int | None = None,
    sitting_key: int | None = None,
    category: str = "code",
) -> StintFinished:
    return StintFinished(
        at(start, length),
        bundle_id,
        category,
        length if active is None else active,
        sitting_key,
    )


# -- Looking at the file ------------------------------------------------------------


def rows(file: Path, sql: str, params: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    """Read the file through a connection of the test's own, read-only."""
    conn = sqlite3.connect(f"file:{file}?mode=ro", uri=True, timeout=10)
    try:
        return [tuple(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def count(file: Path, table: str, where: str = "1", params: tuple[object, ...] = ()) -> int:
    found = rows(file, f"SELECT COUNT(*) FROM {table} WHERE {where}", params)[0][0]
    assert isinstance(found, int)
    return found


def table(file: Path, name: str) -> list[tuple[object, ...]]:
    return rows(file, f"SELECT * FROM {name} ORDER BY 1, 2")


def everything(
    file: Path, *, without: Collection[str] = ("meta",)
) -> dict[str, list[tuple[object, ...]]]:
    """Every table's rows, for comparing two files."""
    return {name: table(file, name) for name in TABLES if name not in without}


def profile_bytes(folder: Path) -> bytes:
    """Every byte of every file under ``folder``."""
    out = bytearray()
    for root, _dirs, files in os.walk(folder):
        for name in files:
            out += Path(root, name).read_bytes()
    return bytes(out)
