"""What memory may cost a running Moyena: a submit takes microseconds and
never touches the file, the memory thread works in short units, quitting
takes less than two seconds however much waits, an hour of use is a handful
of commits, and what waits in RAM is bounded.

Every test runs the real service and the real memory thread on a real
SQLite file in ``tmp_path``. The bounds are loose on purpose: they fail on a
design that is wrong, not on a busy test machine.
"""

from __future__ import annotations

import threading
import time
import tracemalloc
from pathlib import Path

import pytest

from moyena.memory import store as st
from moyena.memory import writer as wr
from moyena.memory.contract import (
    AppUsageQuery,
    CountsQuery,
    ForgetApp,
    ForgetDay,
    MemoryEvent,
    MemorySettings,
    RecallQuery,
    StintFinished,
    TablePageQuery,
)
from tests.memory_rig import (
    DAY_S,
    NOON,
    Clock,
    Hook,
    Rig,
    X,
    Y,
    answer,
    count,
    preference,
    rows,
    running,
    setting,
    sitting,
    stint,
)
from tests.test_memory_forgetting import LATER, fill

UNIT_BOUND_S = 0.5  # the design's unit of work is about 30 ms


def mixed(n: int) -> MemoryEvent:
    """The n-th event of a busy stretch: mostly stints, a sitting's update
    now and then, sometimes an answer or a changed setting."""
    when = NOON + n * 20
    if n % 50 == 0:
        return answer(when, thread_id=n, sitting_key=1, bundle_id=Y, app_category="code")
    if n % 97 == 0:
        return setting(when, ("quiet", "balanced")[n % 2])
    if n % 211 == 0:
        return preference(when, ("never", "less")[n % 2])
    if n % 10 == 0:
        length = min(n * 20 + 60, 4 * 3600)
        return sitting(1, NOON, length, active=length - 60)
    return stint((X, Y)[n % 3 == 0], when, 20, sitting_key=1)


# -- A submit -------------------------------------------------------------------------------


def test_a_submit_takes_well_under_a_millisecond(tmp_path: Path) -> None:
    with running(tmp_path / "memory") as rig:
        events = [mixed(n) for n in range(1, 6001)]
        submit, clock = rig.service.submit, time.perf_counter
        took: list[float] = []
        for n, event in enumerate(events):
            started = clock()
            submit(event)
            took.append(clock() - started)
            if n % 500 == 499:
                rig.service.tick(float(NOON), float(n))  # flushes go on meanwhile
                rig.poster.pump()
        took.sort()
        p99 = took[int(len(took) * 0.99)]
        median = took[len(took) // 2]
        assert p99 < 0.001, f"p99 {p99 * 1e6:.0f} µs"
        assert median < 0.0002, f"median {median * 1e6:.0f} µs"
        rig.flush()
        assert count(rig.file, "app_stint") == 0  # 20 s each: only their totals are kept
        stints = sum(isinstance(event, StintFinished) for event in events)
        assert stints > 5000  # every one of them is in the totals: none was dropped
        assert rows(rig.file, "SELECT SUM(stints) FROM day_app") == [(stints,)]
        assert rig.service.stats()["submit_longest_s"] >= took[-1] * 0.5


def test_a_submit_does_not_wait_for_a_writer_that_is_stuck(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON))
        assert hook.held.wait(10)  # the memory thread holds a write transaction
        started = time.perf_counter()
        for n in range(1, 2001):
            rig.service.submit(mixed(n))
        rig.service.flush()
        rig.service.tick(float(NOON), 1.0)
        rig.service.forget(ForgetDay("2026-01-01"))
        rig.service.query(CountsQuery(), lambda _: None)
        took = time.perf_counter() - started
        assert took < 1.0, f"{took:.3f} s for 2,000 submits and five calls"
        hook.release()
        rig.settle()


# -- The file is touched by the memory thread only ---------------------------------------------


def test_no_statement_ever_runs_on_the_callers_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran_on: set[int] = set()
    opened_on: set[int] = set()
    real_x, real_open = st.Store._x, st.Store.open

    def x(store: st.Store, *args: object, **more: object) -> object:
        ran_on.add(threading.get_ident())
        return real_x(store, *args, **more)  # type: ignore[arg-type]

    def opening(*args: object, **more: object) -> st.Store:
        opened_on.add(threading.get_ident())
        return real_open(*args, **more)  # type: ignore[arg-type]

    monkeypatch.setattr(st.Store, "_x", x)
    monkeypatch.setattr(st.Store, "open", staticmethod(opening))
    hook = Hook()
    me = threading.get_ident()
    writers: set[int | None] = set()
    with running(tmp_path / "memory", clock=Clock(LATER), step=hook) as rig:
        service = rig.service
        assert service._writer is not None
        writers.add(service._writer.ident)
        fill(rig)
        service.tick(float(LATER), 1.0)
        for query in (CountsQuery(), RecallQuery(), AppUsageQuery("2026-01-01"),
                      TablePageQuery("sitting")):  # fmt: skip
            assert rig.ask(query).ok
        done: list[bool] = []
        service.export(tmp_path / "export.json", done.append)
        rig.poster.until(lambda: bool(done))
        service.sync_private_apps([X])
        assert rig.forget(ForgetApp(Y)) and rig.forget(ForgetDay("2026-12-15"))
        service.set_settings(MemorySettings(enabled=False))
        service.hold_open()
        rig.settle()
        assert rig.ask(CountsQuery()).ok
        if service._writer is not None:
            writers.add(service._writer.ident)
        service.release()
        rig.settle()
    assert ran_on and opened_on and len(ran_on) >= 1
    assert me not in ran_on and me not in opened_on and me not in hook.threads
    assert ran_on <= writers and opened_on <= writers and hook.threads <= writers
    assert rig.poster.thread == me  # and every callback ran here


# -- Units of work -----------------------------------------------------------------------------


def test_the_memory_thread_works_in_short_units_even_on_a_full_file(tmp_path: Path) -> None:
    clock = Clock(NOON)
    with running(tmp_path / "memory", clock=clock) as rig:
        # Sixty days of activity, written as it would have been.
        key = 0
        for day in range(60, 0, -1):
            start = NOON - day * DAY_S
            for part in range(3):
                key += 1
                at_ = start + part * 7200
                rig.service.submit(sitting(key, at_, 3600))
                for n in range(12):
                    app = (X, Y)[n % 2]
                    rig.service.submit(stint(app, at_ + n * 300, 300, sitting_key=key))
            rig.service.submit(answer(start + 100, thread_id=day))
            if day % 5 == 0:
                rig.flush()
        rig.flush()
        assert count(rig.file, "app_stint") == 60 * 36
        rig.service.tick(clock.now, 1.0)  # summarise sixty days, purge, give pages back
        rig.settle()
        assert count(rig.file, "day_summary", "dirty = 0") == 60
        done: list[bool] = []
        rig.service.export(tmp_path / "export.json", done.append)
        rig.poster.until(lambda: bool(done))
        assert done == [True]
        assert rig.ask(AppUsageQuery("2026-01-01", limit=999)).ok
        assert rig.forget(ForgetApp(X))  # the largest delete there is, but everything
        rig.settle()
        stats = rig.service.stats()
        assert stats["longest_unit_s"] < UNIT_BOUND_S, stats["longest_unit_s"]
        assert stats["dropped"] == 0 and stats["refused"] == 0


# -- Quitting ----------------------------------------------------------------------------------


def test_quitting_with_full_lanes_takes_less_than_two_seconds_and_writes_them(
    tmp_path: Path,
) -> None:
    hook = Hook()
    rig = Rig(tmp_path / "memory", step=hook).start()
    rig.consent()
    hook.hold("group_before_commit")
    rig.service.submit(answer(NOON, thread_id=0))
    assert hook.held.wait(10)
    for n in range(wr.OBSERVATION_CAP):  # over two days: a day keeps 500 rows at most
        rig.service.submit(stint(Y, NOON - (n % 2) * DAY_S + n * 60, 60))
    for n in range(1, wr.CONTROL_CAP + 1):
        rig.service.submit(answer(NOON + n, thread_id=n))
    writer = rig.service._writer
    assert writer is not None and writer.lanes.observation_count() == wr.OBSERVATION_CAP
    hook.release()
    started = time.monotonic()
    rig.service.close()
    took = time.monotonic() - started
    assert took < 2.0, took
    assert not writer.is_alive()
    assert count(rig.file, "app_stint") == wr.OBSERVATION_CAP
    assert count(rig.file, "interaction") == wr.CONTROL_CAP + 1


def test_quitting_is_not_held_up_by_a_disk_that_has_become_slow(tmp_path: Path) -> None:
    hook = Hook()
    rig = Rig(tmp_path / "memory", step=hook).start()
    rig.consent()
    for n in range(wr.OBSERVATION_CAP):
        rig.service.submit(stint(Y, NOON - (n % 2) * DAY_S + n * 60, 60))
    hook.sleep["batch_before_commit"] = 0.25  # each of the eight batches now takes this long
    started = time.monotonic()
    rig.service.close()
    took = time.monotonic() - started
    assert took < 2.0, took
    written = count(rig.file, "app_stint")
    assert 0 < written <= wr.OBSERVATION_CAP and written % wr.BATCH == 0  # whole batches only
    assert rows(rig.file, "PRAGMA integrity_check") == [("ok",)]


def test_quitting_does_not_wait_for_a_writer_that_is_stuck(tmp_path: Path) -> None:
    hook = Hook()
    rig = Rig(tmp_path / "memory", step=hook).start()
    rig.consent()
    hook.hold("group_before_commit")
    rig.service.submit(answer(NOON))
    assert hook.held.wait(10)
    started = time.monotonic()
    rig.service.close(timeout_s=0.3)
    assert time.monotonic() - started < 1.0
    hook.release()  # it finds itself given up, and ends without writing
    writer_gone = time.monotonic() + 10
    while time.monotonic() < writer_gone and any(
        t.name == wr.THREAD_NAME and t.is_alive() for t in threading.enumerate()
    ):
        time.sleep(0.01)
    assert not [t for t in threading.enumerate() if t.name == wr.THREAD_NAME and t.is_alive()]


# -- An hour of use -----------------------------------------------------------------------------


def test_an_hour_of_use_is_at_most_twenty_commits(tmp_path: Path) -> None:
    clock = Clock(NOON)
    with running(tmp_path / "memory", clock=clock) as rig:
        service = rig.service
        service.tick(clock.now, 0.0)  # the launch: its housekeeping is not the hour's
        rig.settle()
        before = service.stats()["commits"]
        stints = 0
        for second in range(1, 3601):
            now = NOON + second
            clock.now = float(now)
            if second % 40 == 0:  # another app every forty seconds
                service.submit(stint((X, Y)[stints % 2], now - 40, 40, sitting_key=1))
                stints += 1
            if second % 60 == 0:  # the sitting, once a minute
                service.submit(sitting(1, NOON, second, active=second - second // 10))
            if second in (900, 2400):  # two bubbles answered
                service.submit(answer(now, thread_id=second, sitting_key=1))
            if second == 1800:
                service.submit(setting(now, "quiet"))
            service.tick(float(now), float(second))
            if second % 60 == 0:
                rig.settle()
        rig.settle()
        commits = service.stats()["commits"] - before
        assert 10 <= commits <= 20, commits
        # Nothing is more than five minutes from the disk.
        assert count(rig.file, "interaction") == 2 and count(rig.file, "sitting") == 1
        stored = rows(rig.file, "SELECT SUM(stints) FROM day_app")[0][0]
        assert isinstance(stored, int) and stints - 8 <= stored <= stints


# -- What waits in RAM ---------------------------------------------------------------------------


def test_what_waits_for_a_stuck_writer_is_bounded_in_number_and_in_bytes(
    tmp_path: Path,
) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        service = rig.service
        hook.hold("group_before_commit")
        service.submit(answer(NOON))
        assert hook.held.wait(10)
        writer = service._writer
        assert writer is not None

        def burst(first: int, many: int) -> None:
            for n in range(first, first + many):
                service.submit(mixed(n))
                if n % 100 == 0:
                    service.query(CountsQuery(), lambda _: None, deadline_s=60.0)
                    service.tick(float(NOON), float(n))

        burst(1, 4000)  # everything is full now
        tracemalloc.start()
        try:
            start, _ = tracemalloc.get_traced_memory()
            burst(4001, 8000)
            grown = tracemalloc.get_traced_memory()[0] - start
        finally:
            tracemalloc.stop()
        assert writer.lanes.observation_count() <= wr.OBSERVATION_CAP
        # The cap, and the one flush and the day's housekeeping that are always let in.
        assert len(writer.lanes._control) <= wr.CONTROL_CAP + 2
        assert len(service._waiting) <= wr.CONTROL_CAP
        assert service.stats()["queue_high_water"] <= wr.OBSERVATION_CAP + wr.CONTROL_CAP + 2
        assert grown < 1024 * 1024, f"{grown} bytes for 8,000 more events"
        assert service.stats()["dropped"] > 0  # counted, never silent
        hook.release()
        rig.settle()
