"""The bridge that carries memory's results onto the UI thread.

The memory service calls ``post`` from its own thread. Whatever it posts
must run on the UI thread, later, and a callable that fails must neither
stop the next one nor put its message in the log.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QCoreApplication

from moyena.app import create_qt_app
from moyena.ui import memory_bridge
from moyena.ui.memory_bridge import UiPoster

CANARY = "com.zzcanary.app"


def pump(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    """Run the Qt event loop until ``cond`` holds. The timeout only bounds a
    failure; a passing test returns as soon as the condition is met."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


@pytest.fixture
def poster() -> UiPoster:
    create_qt_app([])
    return UiPoster()


def test_a_callable_posted_from_another_thread_runs_on_the_ui_thread(poster: UiPoster) -> None:
    ran_on: list[int] = []
    worker = threading.Thread(
        target=lambda: poster.post(lambda: ran_on.append(threading.get_ident()))
    )
    worker.start()
    worker.join()
    assert ran_on == []  # not on the worker's thread, and not before the event loop runs
    pump(lambda: bool(ran_on))
    assert ran_on == [threading.get_ident()]
    assert worker.ident != threading.get_ident()


def test_a_callable_posted_from_the_ui_thread_runs_later_not_inside_post(poster: UiPoster) -> None:
    ran: list[str] = []
    poster.post(lambda: ran.append("ran"))
    assert ran == [] and poster.waiting == 1
    pump(lambda: bool(ran))
    assert ran == ["ran"] and poster.waiting == 0


def test_callables_run_in_the_order_they_were_posted(poster: UiPoster) -> None:
    ran: list[int] = []

    def post_all() -> None:
        for n in range(50):
            poster.post(lambda n=n: ran.append(n))  # type: ignore[misc]

    worker = threading.Thread(target=post_all)
    worker.start()
    worker.join()
    pump(lambda: len(ran) == 50)
    assert ran == list(range(50))


def test_a_callable_that_raises_is_logged_by_type_only_and_the_next_one_runs(
    poster: UiPoster, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[str] = []

    def broken() -> None:
        raise ValueError(f"could not show {CANARY}")

    with caplog.at_level(logging.DEBUG):
        poster.post(broken)
        poster.post(lambda: ran.append("after"))
        pump(lambda: bool(ran))
    assert ran == ["after"]
    assert "ValueError" in caplog.text
    assert CANARY not in caplog.text and "could not show" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)  # no traceback either


def test_after_close_nothing_runs_also_what_was_waiting(poster: UiPoster) -> None:
    ran: list[str] = []
    poster.post(lambda: ran.append("waiting when closed"))
    poster.close()
    assert poster.closed
    poster.post(lambda: ran.append("posted after close"))
    live = UiPoster()
    live.post(lambda: ran.append("another poster"))
    pump(lambda: "another poster" in ran)
    assert ran == ["another poster"]


def test_posting_from_a_thread_after_close_is_harmless(poster: UiPoster) -> None:
    poster.close()
    worker = threading.Thread(target=lambda: poster.post(lambda: None))
    worker.start()
    worker.join()
    QCoreApplication.processEvents()
    assert poster.waiting == 0


def test_a_ui_thread_that_stopped_answering_cannot_grow_the_queue_without_end(
    poster: UiPoster, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(memory_bridge, "MAX_WAITING", 3)
    ran: list[int] = []
    for n in range(5):
        poster.post(lambda n=n: ran.append(n))  # type: ignore[misc]
    assert poster.waiting == 3 and poster.dropped == 2
    pump(lambda: len(ran) == 3)
    assert ran == [0, 1, 2]
    poster.post(lambda: ran.append(9))  # room again once the queue has drained
    pump(lambda: 9 in ran)
    with caplog.at_level(logging.DEBUG):
        poster.close()
    assert "2" in caplog.text  # a count, nothing else
