"""Turning memory off ends the agreement, also while the file cannot be told.

The agreement is stored in the memory file. A file that cannot be opened
when memory is turned off is told the next time it can be, before anything
in it is taken to be agreed to."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

import moyena.memory.store as st
from moyena.memory import forgetting as fg
from moyena.memory.contract import ForgetEverything, MemorySettings, MemoryState
from tests import memory_rig as mr
from tests.memory_rig import ALL_ON, Rig, running

OFF = MemorySettings()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A memory folder with an agreement and one answer in it."""
    folder = tmp_path / "m"
    with running(folder) as rig:
        rig.service.submit(mr.answer())
        rig.flush()
    return folder


@contextmanager
def cannot_open(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*_a: object, **_k: object) -> st.Store:
        raise OSError("no")

    with monkeypatch.context() as patched:
        patched.setattr(st.Store, "open", refuse)
        yield


def turned_off_blind(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with cannot_open(monkeypatch):
        rig = Rig(folder, ALL_ON).start()
        rig.settle()
        assert rig.service.state is not MemoryState.ON
        rig.service.set_settings(OFF)
        rig.settle()
        rig.close()


def test_the_agreement_ends_when_the_file_could_not_be_opened(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turned_off_blind(folder, monkeypatch)
    assert fg.withdrawal_noted(folder)
    edited = Rig(folder, ALL_ON).start()  # enabled = true, written by hand
    try:
        edited.settle()
        assert edited.service.needs_consent and edited.service.state is not MemoryState.ON
        edited.service.submit(mr.answer())
        edited.settle()
        assert mr.count(edited.file, "interaction") == 1  # what was there, and nothing new
        assert not fg.withdrawal_noted(folder)  # the file knows now
    finally:
        edited.close()


def test_a_new_agreement_after_that_holds(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    turned_off_blind(folder, monkeypatch)
    Rig(folder, OFF).start().close()
    with running(folder) as rig:
        assert rig.service.state is MemoryState.ON
    again = Rig(folder, ALL_ON).start()
    try:
        again.settle()
        assert again.service.state is MemoryState.ON and not again.service.needs_consent
    finally:
        again.close()


def test_a_new_agreement_given_at_once_replaces_the_note(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turned_off_blind(folder, monkeypatch)
    rig = Rig(folder, OFF).start().consent()
    try:
        assert rig.service.state is MemoryState.ON and not fg.withdrawal_noted(folder)
    finally:
        rig.close()
    again = Rig(folder, ALL_ON).start()
    try:
        again.settle()
        assert again.service.state is MemoryState.ON
    finally:
        again.close()


def test_the_note_stays_while_the_file_still_cannot_be_opened(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turned_off_blind(folder, monkeypatch)
    with cannot_open(monkeypatch):
        Rig(folder, ALL_ON).start().close()
    assert fg.withdrawal_noted(folder)


def test_a_write_that_fails_leaves_the_note(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(folder, ALL_ON).start()
    rig.settle()

    def refuse(*_a: object) -> None:
        raise OSError("full")

    with monkeypatch.context() as patched:
        patched.setattr(st.Store, "set_consent", refuse)
        rig.service.set_settings(OFF)
        rig.settle()
        rig.close()
    assert fg.withdrawal_noted(folder)
    edited = Rig(folder, ALL_ON).start()
    try:
        edited.settle()
        assert edited.service.needs_consent
    finally:
        edited.close()


def test_deleting_everything_takes_the_note_and_the_folder(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turned_off_blind(folder, monkeypatch)
    rig = Rig(folder, OFF).start()
    try:
        assert rig.forget(ForgetEverything())
    finally:
        rig.close()
    assert not folder.exists()


def test_no_note_is_made_without_a_file_or_when_the_file_was_told(
    tmp_path: Path, folder: Path
) -> None:
    empty = Rig(tmp_path / "none", ALL_ON).start()
    empty.service.set_settings(OFF)
    empty.close()
    assert not (tmp_path / "none").exists()
    rig = Rig(folder, ALL_ON).start()
    rig.settle()
    rig.service.set_settings(OFF)
    rig.settle()
    rig.close()
    assert not fg.withdrawal_noted(folder)
