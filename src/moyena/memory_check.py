"""The memory half of ``moyena --self-check``.

A packaged app holds only what its build found. Memory is loaded late, on
the first consent, so a build that left part of it out starts and looks well
until somebody turns memory on. This check does what that person would do,
with the app's own loader and in a temporary folder that is removed at the
end: memory on, one answer stored, closed, opened again, the answer read
back, everything deleted, no file left. The user's own memory is never
opened, and nothing here is written to it.
"""

from __future__ import annotations

import queue
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    ForgetEverything,
    MemorySettings,
    MemoryState,
    QueryResult,
    RecentAnswersQuery,
)

if TYPE_CHECKING:
    from moyena.app import MemoryServiceLike

WAIT_S = 10.0
_ON = MemorySettings(enabled=True, answers=True, activity=True, apps=True)
_Factory = Callable[..., "MemoryServiceLike"]


class _CheckError(Exception):
    """One step did not do what it should; the text is a fixed phrase."""


class _Loop:
    """Stands in for the UI thread: what the memory thread posts runs here."""

    def __init__(self) -> None:
        self._posted: queue.Queue[Callable[[], None]] = queue.Queue()
        self.post = self._posted.put

    def until(self, done: Callable[[], bool], what: str) -> None:
        end = time.monotonic() + WAIT_S
        while not done():
            left = end - time.monotonic()
            if left <= 0:
                raise _CheckError(what)
            try:
                self._posted.get(timeout=min(left, 0.05))()
            except queue.Empty:
                continue


def _answer(at: int) -> AnswerRecorded:
    return AnswerRecorded(
        Span(at, at, 0, memory_day(at, 0)),
        thread_id=1,
        kind="suggest_break",
        topic="break",
        started_by="moyena",
        reply="take_break",
        mode="balanced",
        policy_version=1,
    )


def _round_trip(factory: _Factory, folder: Path) -> None:
    loop = _Loop()
    at = int(time.time())

    def build(settings: MemorySettings) -> MemoryServiceLike:
        return factory(folder, settings=settings, post=loop.post, private_apps=())

    first = build(MemorySettings())
    try:
        first.start()
        agreed: list[bool] = []
        first.grant_consent(answers=True, activity=True, apps=True, on_done=agreed.append)
        loop.until(lambda: bool(agreed), "turning on was not answered")
        if not agreed[0] or first.state is not MemoryState.ON:
            raise _CheckError("memory did not turn on")
        first.submit(_answer(at))
    finally:
        first.close()

    second = build(_ON)
    try:
        second.start()
        loop.until(lambda: second.state is MemoryState.ON, "the file did not open again")
        read: list[QueryResult] = []
        second.query(RecentAnswersQuery(at - 60), read.append, deadline_s=WAIT_S)
        loop.until(lambda: bool(read), "the read was not answered")
        if not read[0].ok or len(read[0].rows) != 1:
            raise _CheckError("the stored answer was not read back")
        gone: list[bool] = []
        second.forget(ForgetEverything(), gone.append)
        loop.until(lambda: bool(gone), "the delete was not answered")
        if not gone[0]:
            raise _CheckError("the delete was not confirmed")
    finally:
        second.close()
    if any(folder.glob("*.sqlite3*")):
        raise _CheckError("a file was left after the delete")


def run(factory: _Factory) -> tuple[bool, str]:
    """Whether memory works in this build, and one line to print. ``factory``
    is the app's own loader."""
    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="moyena-selfcheck-") as folder:
            _round_trip(factory, Path(folder) / "memory")
    except _CheckError as exc:
        return False, f"FAILED ({exc})"
    except ModuleNotFoundError as exc:
        return False, f"FAILED (this build has no module {exc.name})"
    except Exception as exc:
        return False, f"FAILED ({type(exc).__name__})"
    took = 1000 * (time.perf_counter() - started)
    return True, f"stored, reopened, read back and deleted in {took:.0f} ms"
