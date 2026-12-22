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
    Killed,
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


_AGREEMENT = ("consent_version", "consent_at", "revision")


def _but_the_agreement(path: Path) -> object:
    """An export without the user's agreement, which ends in a file opened
    while memory is off, and without the count of changes that ending it adds to."""
    document = json.loads(path.read_text(encoding="utf-8"))
    meta = document["tables"]["meta"]
    meta["rows"] = [row for row in meta["rows"] if row[0] not in _AGREEMENT]
    return document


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
        assert _but_the_agreement(second) == _but_the_agreement(out)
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


def test_a_forget_during_the_last_step_of_an_export_leaves_no_finished_file(
    full: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The export completes its file, and a forget arrives before the memory
    thread looks again: "not exported" must not leave the export behind."""
    finished, go = threading.Event(), threading.Event()
    real = ex.Exporter._finish

    def finish(exporter: ex.Exporter) -> None:
        real(exporter)
        finished.set()
        go.wait(20)

    monkeypatch.setattr(ex.Exporter, "_finish", finish)
    out = tmp_path / "export.json"
    exported: list[bool] = []
    forgotten: list[bool] = []
    full.service.export(out, exported.append)
    assert finished.wait(10) and out.exists()  # complete, under its final name
    full.service.forget(ForgetApp(X), forgotten.append)
    go.set()
    full.poster.until(lambda: bool(exported) and bool(forgotten))
    full.settle()
    assert exported == [False] and forgotten == [True]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["memory"]
    assert ex.NOTE_NAME not in {p.name for p in full.folder.iterdir()}
    monkeypatch.setattr(ex.Exporter, "_finish", real)
    assert export(full, out) and X not in out.read_text(encoding="utf-8")


# -- A kill in the middle of one --------------------------------------------------------------


def killed_export(folder: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fill ``folder``, start an export to ``out`` and kill the app in the
    middle of it. Returns the partial file the kill left."""
    out.parent.mkdir(exist_ok=True)
    calls: list[int] = []
    real_step, real_abandon = ex.Exporter.step, ex.Exporter.abandon

    def step(exporter: ex.Exporter) -> bool:
        calls.append(1)
        if len(calls) == 4:
            raise Killed
        return real_step(exporter)

    with monkeypatch.context() as patch:
        patch.setattr(ex, "SLICE_ROWS", 2)
        patch.setattr(ex.Exporter, "step", step)
        patch.setattr(ex.Exporter, "abandon", lambda exporter: None)  # a kill tidies nothing
        rig = Rig(folder, ALL_ON, clock=Clock(LATER)).start()
        try:
            rig.consent()
            fill(rig)
            done: list[bool] = []
            rig.service.export(out, done.append)
            no_memory_thread(rig)
        finally:
            rig.close()
    assert real_abandon is ex.Exporter.abandon
    partial = out.with_name(out.name + ".part")
    assert partial.exists() and b"rows" in partial.read_bytes() and not out.exists()
    return partial


@pytest.mark.parametrize("memory", ["on", "off"])
def test_the_partial_file_of_a_killed_export_is_removed_at_the_next_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory: str
) -> None:
    folder = tmp_path / "memory"
    partial = killed_export(folder, tmp_path / "out" / "export.json", monkeypatch)
    rig = Rig(folder, ALL_ON if memory == "on" else OFF, clock=Clock(LATER)).start()
    try:
        rig.settle()
        if memory == "off":
            no_memory_thread(rig)
        assert not partial.exists() and list(partial.parent.iterdir()) == []
        assert not (folder / ex.NOTE_NAME).exists()
    finally:
        rig.close()


def test_a_partial_file_that_could_not_be_reached_is_removed_at_the_next_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, away = tmp_path / "memory", tmp_path / "away"
    partial = killed_export(folder, tmp_path / "out" / "export.json", monkeypatch)
    (tmp_path / "out").rename(away)  # the disk it is on is not there at the next launch
    with running(folder, clock=Clock(LATER)) as rig:
        rig.settle()
        assert json.loads((folder / ex.NOTE_NAME).read_text()) == [str(partial)]
        away.rename(tmp_path / "out")
        assert export(rig, tmp_path / "out" / "other.json")
        assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["other.json"]
        assert not (folder / ex.NOTE_NAME).exists()


def test_only_a_partial_export_of_ours_is_ever_removed(tmp_path: Path) -> None:
    folder, out = tmp_path / "memory", tmp_path / "out"
    folder.mkdir()
    out.mkdir()
    ours = out / "export.json.part"
    ours.write_text('{"format": "moyena-memory-export", "version": 1,\n"tables": {')
    empty = out / "empty.json.part"
    empty.write_bytes(b"")
    download = out / "film.mkv.part"  # another program's partial file: never touched
    download.write_bytes(b"\x1a\x45\xdf\xa3 not ours")
    report = out / "report.json"  # named in the note by mistake or by someone else
    report.write_text('{"format": "moyena-memory-export"}')
    link = out / "link.json.part"
    link.symlink_to(report)
    gone = out / "gone.json.part"
    unmounted = tmp_path / "no-such-disk" / "export.json.part"
    names = [str(p) for p in (ours, empty, download, report, link, gone, unmounted)]
    (folder / ex.NOTE_NAME).write_text(json.dumps(names))
    assert ex.remove_stale(folder) == 1
    assert sorted(p.name for p in out.iterdir()) == [
        "film.mkv.part",
        "link.json.part",
        "report.json",
    ]
    assert json.loads((folder / ex.NOTE_NAME).read_text()) == [str(unmounted)]
    (folder / ex.NOTE_NAME).write_text("not a note")
    assert ex.remove_stale(folder) == 0 and list(folder.iterdir()) == []


def test_deleting_everything_takes_the_note_of_an_unreachable_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "memory"
    killed_export(folder, tmp_path / "out" / "export.json", monkeypatch)
    (tmp_path / "out").rename(tmp_path / "away")
    with running(folder, clock=Clock(LATER)) as rig:
        rig.settle()
        assert (folder / ex.NOTE_NAME).exists()
        assert rig.forget(ForgetEverything()) is True
        assert not folder.exists()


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
