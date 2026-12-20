"""The export: everything the file holds and nothing else, for the user
alone, written in slices that a cancel or a forget stops, and complete
enough that a file built from it equals the one it came from.

Every test runs the real service and the real memory thread on a real
SQLite file in ``tmp_path``.
"""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from moyena.memory import export as ex
from moyena.memory import store as st
from moyena.memory import writer as wr
from moyena.memory.contract import (
    ForgetApp,
    ForgetDay,
    ForgetEverything,
    MemorySettings,
    MemoryState,
)
from tests.memory_rig import (
    ALL_ON,
    NOON,
    TABLES,
    Clock,
    Hook,
    Rig,
    X,
    Y,
    answer,
    count,
    everything,
    rows,
    running,
    stint,
)
from tests.test_memory_forgetting import LATER, YESTERDAY, fill
from tests.test_memory_store import APPROVED

OFF = MemorySettings(enabled=False, answers=True, activity=True, apps=True)


def export(rig: Rig, path: Path) -> bool:
    done: list[bool] = []
    rig.service.export(path, done.append)
    rig.poster.until(lambda: bool(done))
    rig.settle()
    return done[0]


def sequences(file: Path) -> list[tuple[object, ...]]:
    return rows(file, "SELECT name, seq FROM sqlite_sequence ORDER BY name")


def no_memory_thread(rig: Rig) -> None:
    rig.poster.until(
        lambda: not [t for t in threading.enumerate() if t.name == wr.THREAD_NAME and t.is_alive()]
    )
    rig.poster.pump()


@pytest.fixture
def full(tmp_path: Path) -> Iterator[Rig]:
    with running(tmp_path / "memory", ALL_ON, clock=Clock(LATER)) as rig:
        fill(rig)
        rig.service.tick(float(LATER), 1.0)  # the closed days get their summaries
        rig.settle()
        yield rig


@pytest.fixture
def stepping(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], tuple[threading.Event, Hook]]:
    """Make the export stop before its n-th slice until the test lets it go."""

    def arm(at_step: int) -> tuple[threading.Event, Hook]:
        reached, gate = threading.Event(), Hook()
        real = ex.Exporter.step
        calls: list[int] = []

        def step(exporter: ex.Exporter) -> bool:
            calls.append(1)
            if len(calls) == at_step:
                reached.set()
                gate.go.wait(20)
            return real(exporter)

        monkeypatch.setattr(ex, "SLICE_ROWS", 2)
        monkeypatch.setattr(ex.Exporter, "step", step)
        return reached, gate

    return arm


# -- What comes out is what went in ---------------------------------------------------------


def test_a_file_built_from_the_export_equals_the_file_it_came_from(
    full: Rig, tmp_path: Path
) -> None:
    out = tmp_path / "export.json"
    assert export(full, out)
    again = Rig(tmp_path / "again", OFF).start()
    try:
        done: list[bool] = []
        again.service.import_export(out, done.append)
        again.poster.until(lambda: bool(done))
        assert done == [True]
        before, after = everything(full.file, without=()), everything(again.file, without=())
        assert all(before[name] for name in TABLES)  # nothing was compared empty
        assert after == before
        assert sequences(again.file) == sequences(full.file)  # no row id is used twice
        assert stat.S_IMODE(again.file.stat().st_mode) == 0o600
        assert stat.S_IMODE(again.folder.stat().st_mode) == 0o700
        assert again.service.state is MemoryState.PAUSED  # memory is off here: only a file

        # The rebuilt file is a memory file like any other: it exports the same again.
        second = tmp_path / "second.json"
        assert export(again, second)
        assert second.read_bytes() == out.read_bytes()
        again.service.import_export(out, done.append)  # a file is there: not a second time
        again.poster.until(lambda: len(done) == 2)
        assert done == [True, False]
    finally:
        again.close()


def test_the_export_holds_every_table_with_its_approved_columns_and_no_more(
    full: Rig, tmp_path: Path
) -> None:
    out = tmp_path / "export.json"
    assert export(full, out)
    document = json.loads(out.read_text(encoding="utf-8"))
    assert set(document) == {"format", "version", "schema_version", "tables", "sequences"}
    assert document["format"] == ex.FORMAT and document["version"] == ex.EXPORT_VERSION
    assert document["schema_version"] == st.SCHEMA_VERSION
    assert set(document["tables"]) == set(TABLES) == set(APPROVED)
    for name in TABLES:
        content = document["tables"][name]
        assert tuple(content["columns"]) == APPROVED[name], name
        assert len(content["rows"]) == count(full.file, name), name
        assert all(len(row) == len(APPROVED[name]) for row in content["rows"]), name
    apps = [row[1] for row in document["tables"]["app"]["rows"]]
    assert sorted(apps) == sorted([X, Y])


def test_the_export_is_the_users_alone_and_leaves_no_partial_file(
    full: Rig, tmp_path: Path
) -> None:
    out = tmp_path / "export.json"
    out.write_text("an older export")
    out.chmod(0o644)
    assert export(full, out)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["export.json", "memory"]
    assert json.loads(out.read_text(encoding="utf-8"))["format"] == ex.FORMAT


def test_many_rows_are_exported_slice_by_slice_and_none_is_lost_or_doubled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ex, "SLICE_ROWS", 7)
    with running(tmp_path / "memory") as rig:
        for n in range(100):
            rig.service.submit(answer(NOON + n, thread_id=n))
            rig.service.submit(stint((X, Y)[n % 2], NOON + n * 100, 90))
            if n % 20 == 0:
                rig.flush()
        rig.flush()
        out = tmp_path / "export.json"
        assert export(rig, out)
        document = json.loads(out.read_text(encoding="utf-8"))
        answers = document["tables"]["interaction"]["rows"]
        assert [row[0] for row in answers] == list(range(1, 101))
        assert len(document["tables"]["app_stint"]["rows"]) == 100
        assert len(document["tables"]["hour_app"]["rows"]) == count(rig.file, "hour_app")
        assert rig.service.stats()["longest_unit_s"] < 2.0


def test_what_was_forgotten_is_not_in_a_later_export(full: Rig, tmp_path: Path) -> None:
    assert full.forget(ForgetApp(X)) and full.forget(ForgetDay(YESTERDAY))
    out = tmp_path / "export.json"
    assert export(full, out)
    data = out.read_bytes()
    assert X.encode() not in data and YESTERDAY.encode() not in data
    assert Y.encode() in data


# -- Stopping one ---------------------------------------------------------------------------


def test_an_export_can_be_cancelled_and_leaves_nothing_behind(
    full: Rig, tmp_path: Path, stepping: Callable[[int], tuple[threading.Event, Hook]]
) -> None:
    reached, gate = stepping(4)
    out = tmp_path / "export.json"
    done: list[bool] = []
    full.service.export(out, done.append)
    assert reached.wait(10)
    partial = tmp_path / "export.json.part"
    assert partial.exists() and stat.S_IMODE(partial.stat().st_mode) == 0o600
    full.service.cancel_export()
    gate.release()
    full.poster.until(lambda: bool(done))
    full.settle()
    assert done == [False]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["memory"]
    assert full.service.state is MemoryState.ON
    assert export(full, out)  # and the next one works


def test_an_export_cancelled_before_it_began_writes_nothing(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON))
        assert hook.held.wait(10)
        done: list[bool] = []
        rig.service.export(tmp_path / "export.json", done.append)
        rig.service.cancel_export()
        hook.release()
        rig.poster.until(lambda: bool(done))
        assert done == [False]
        assert sorted(p.name for p in tmp_path.iterdir()) == ["memory"]


@pytest.mark.parametrize("everything_goes", [False, True])
def test_any_forget_stops_an_export_so_it_cannot_carry_out_what_is_deleted(
    full: Rig,
    tmp_path: Path,
    stepping: Callable[[int], tuple[threading.Event, Hook]],
    everything_goes: bool,
) -> None:
    reached, gate = stepping(3)
    out = tmp_path / "export.json"
    exported: list[bool] = []
    forgotten: list[bool] = []
    full.service.export(out, exported.append)
    assert reached.wait(10)
    scope = ForgetEverything() if everything_goes else ForgetApp(X)
    full.service.forget(scope, forgotten.append)
    gate.release()
    full.poster.until(lambda: bool(exported) and bool(forgotten))
    full.settle()
    assert exported == [False] and forgotten == [True]
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ([] if everything_goes else ["memory"])


def test_only_one_export_runs_at_a_time(
    full: Rig, tmp_path: Path, stepping: Callable[[int], tuple[threading.Event, Hook]]
) -> None:
    reached, gate = stepping(2)
    first: list[bool] = []
    second: list[bool] = []
    full.service.export(tmp_path / "one.json", first.append)
    assert reached.wait(10)
    full.service.export(tmp_path / "two.json", second.append)
    gate.release()
    full.poster.until(lambda: bool(first) and bool(second))
    assert first == [True] and second == [False]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["memory", "one.json"]


# -- Where it cannot be done ------------------------------------------------------------------


def test_an_export_that_cannot_be_written_fails_and_memory_goes_on(
    full: Rig, tmp_path: Path
) -> None:
    assert not export(full, tmp_path / "no" / "such" / "folder" / "export.json")
    locked = tmp_path / "taken"
    locked.mkdir()
    assert not export(full, locked)  # a folder is in the way
    assert full.service.state is MemoryState.ON and full.service.notices() == ()
    full.service.submit(answer(LATER, thread_id=77))
    full.settle()
    assert count(full.file, "interaction", "thread_id = 77") == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["memory", "taken"]
    assert list(locked.iterdir()) == []


def test_with_memory_off_the_file_can_still_be_exported_and_the_thread_goes_again(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "memory"
    with running(folder, clock=Clock(LATER)) as first:
        fill(first)
    rig = Rig(folder, OFF).start()
    try:
        out = tmp_path / "export.json"
        assert export(rig, out)
        no_memory_thread(rig)
        document = json.loads(out.read_text(encoding="utf-8"))
        assert len(document["tables"]["interaction"]["rows"]) == 6
    finally:
        rig.close()


def test_without_a_file_there_is_nothing_to_export_and_nothing_is_made(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "memory", ALL_ON).start()
    try:
        assert not export(rig, tmp_path / "export.json")
        assert list(tmp_path.iterdir()) == []
    finally:
        rig.close()


def test_only_an_export_of_this_schema_is_taken_in(tmp_path: Path) -> None:
    not_one = tmp_path / "notes.json"
    not_one.write_text(json.dumps({"format": "something else", "version": 1}))
    broken = tmp_path / "broken.json"
    broken.write_text("{ this is not json")
    newer = tmp_path / "newer.json"
    newer.write_text(
        json.dumps({"format": ex.FORMAT, "version": ex.EXPORT_VERSION, "schema_version": 99})
    )
    rig = Rig(tmp_path / "memory", OFF).start()
    try:
        done: list[bool] = []
        for path in (not_one, broken, newer, tmp_path / "missing.json"):
            rig.service.import_export(path, done.append)
            rig.poster.until(lambda: bool(done))
            assert done.pop() is False
        assert not rig.folder.exists() and rig.service.state is MemoryState.OFF
    finally:
        rig.close()
