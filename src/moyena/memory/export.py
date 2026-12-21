"""Export: one JSON file with exactly what the memory file holds.

The file is written in slices of 1,000 rows by the memory thread, one slice
per unit of work, so an export never keeps a forget or a preference waiting
and never builds the whole document in RAM. It is written beside its final
name, readable by the user alone, and renamed when complete: an export that
is cancelled (any forget cancels it) leaves nothing behind.

A kill of the app in the middle of an export would leave the partial file,
with rows in it, where the user chose to export. So its path is noted in
``export.pending`` in memory's own folder before it is made, and the note
is taken out when the export is finished or abandoned. ``remove_stale``
unlinks every partial file still noted: the memory thread calls it when it
opens and before every export. It only ever unlinks a regular file that has
our partial name and starts as our export starts.

``import_export`` puts such a file back into an empty folder. It exists for
the round-trip test and is not offered in the app.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from moyena.memory.store import Store

FORMAT = "moyena-memory-export"
EXPORT_VERSION = 1
SLICE_ROWS = 1000
_PARTIAL = ".part"
NOTE_NAME = "export.pending"
_NOTE_MAX = 16  # partial files that could not be removed yet (their disk is away)
_HEAD = ('{"format": "' + FORMAT + '"').encode()


def _noted(folder: Path) -> list[str]:
    try:
        with open(folder / NOTE_NAME, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return []
    return [name for name in raw if isinstance(name, str)] if isinstance(raw, list) else []


def _write_note(folder: Path, names: list[str]) -> None:
    path = folder / NOTE_NAME
    if not names:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    tmp = folder / (NOTE_NAME + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(names[-_NOTE_MAX:]).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _note(folder: Path, partial: Path) -> None:
    names = [name for name in _noted(folder) if name != str(partial)]
    _write_note(folder, [*names, str(partial)])


def _unnote(folder: Path, partial: Path) -> None:
    names = _noted(folder)
    if str(partial) in names:
        with contextlib.suppress(OSError):
            _write_note(folder, [name for name in names if name != str(partial)])


def _settled(path: Path) -> bool:
    """Unlink a partial export that was left behind. True when nothing more
    is to be done about ``path``: it is gone, or it is not one of ours and
    is left alone. False when it could not be reached and is tried again."""
    if not path.name.endswith(_PARTIAL):
        return True
    try:
        if not path.parent.is_dir():
            return False  # the disk it is on is away: tried again later
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return True
        with open(path, "rb") as handle:
            head = handle.read(len(_HEAD))
        if head in (b"", _HEAD):
            path.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def remove_stale(folder: Path) -> int:
    """Unlink the partial exports a run that was killed left behind, as
    noted in ``folder``. Returns how many are still to be removed."""
    names = _noted(folder)
    left = [name for name in names if not _settled(Path(name))]
    if left != names or not names:
        with contextlib.suppress(OSError):
            _write_note(folder, left)
            (folder / (NOTE_NAME + ".tmp")).unlink(missing_ok=True)
    return len(left)


def forget_note(folder: Path) -> None:
    """Everything is being deleted: what can be removed is, and the note goes."""
    remove_stale(folder)
    for name in (NOTE_NAME, NOTE_NAME + ".tmp"):
        with contextlib.suppress(OSError):
            (folder / name).unlink()


class Exporter:
    """Writes the export one slice at a time. Belongs to the memory thread.
    ``folder`` is memory's own folder, where the partial file is noted."""

    def __init__(
        self, store: Store, path: Path, tables: tuple[str, ...], folder: Path | None = None
    ) -> None:
        self._store = store
        self._path = path
        self._folder = folder
        self._finished = False
        self._partial = path.with_name(path.name + _PARTIAL)
        self._tables = tables
        self._table = 0
        self._after: tuple[object, ...] | None = None
        self._first_row = True
        self._fd: int | None = None
        self.rows_written = 0

    def step(self) -> bool:
        """Write the next slice. True while there is more to write."""
        if self._fd is None:
            self._begin()
            return True
        if self._table >= len(self._tables):
            self._finish()
            return False
        table = self._tables[self._table]
        rows = self._store.slice_after(table, self._after, SLICE_ROWS)
        lines = [json.dumps(list(row), separators=(",", ":")) for row in rows]
        if lines:
            lead = "\n" if self._first_row else ",\n"
            self._write(lead + ",\n".join(lines))
            self._first_row = False
            self._after = self._store.key_of(table, rows[-1])
            self.rows_written += len(rows)
        if len(rows) < SLICE_ROWS:
            self._table += 1
            self._after = None
            self._first_row = True
            self._write("\n]}" + ("," if self._table < len(self._tables) else "") + "\n")
            if self._table < len(self._tables):
                self._open_table()
        return True

    def abandon(self) -> None:
        """Stop and leave nothing behind: not the partial file, and not the
        finished one if this export had just completed it."""
        if self._fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._fd)
            self._fd = None
        gone = True
        for path in (self._partial, *((self._path,) if self._finished else ())):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                gone = False
        self._finished = False
        if gone and self._folder is not None:
            _unnote(self._folder, self._partial)

    def _begin(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._partial.unlink()
        if self._folder is not None:
            _note(self._folder, self._partial)  # before the file: a kill leaves it findable
        self._fd = os.open(self._partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        meta = self._store.meta()
        head = {
            "format": FORMAT,
            "version": EXPORT_VERSION,
            "schema_version": int(meta.get("schema_version", "0")),
        }
        self._write(json.dumps(head)[:-1] + ',\n"tables": {\n')
        if self._tables:
            self._open_table()

    def _open_table(self) -> None:
        table = self._tables[self._table]
        columns = json.dumps(list(self._store.columns(table)))
        self._write(f'{json.dumps(table)}: {{"columns": {columns}, "rows": [')

    def _finish(self) -> None:
        assert self._fd is not None
        self._write('},\n"sequences": ' + json.dumps(self._store.sequences()) + "\n}\n")
        os.fsync(self._fd)
        os.close(self._fd)
        self._fd = None
        os.replace(self._partial, self._path)
        self._finished = True
        if self._folder is not None:
            _unnote(self._folder, self._partial)

    def _write(self, text: str) -> None:
        assert self._fd is not None
        data = text.encode("utf-8")
        while data:
            data = data[os.write(self._fd, data) :]


def import_export(path: Path, folder: Path) -> None:
    """Build a memory file in the empty ``folder`` from an export. For the
    round-trip test: what comes out must equal what went in."""
    from moyena.memory import store as store_module  # noqa: PLC0415 (brings in sqlite3)

    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("format") != FORMAT or document.get("version") != EXPORT_VERSION:
        raise ValueError("not a memory export")
    if document.get("schema_version") != store_module.SCHEMA_VERSION:
        raise ValueError("an export of another schema version")
    if store_module.exists(folder):
        raise ValueError("the folder already holds a memory file")
    store = store_module.Store.open(folder, now=0)
    try:
        with store.write(bump=False):
            for table in store_module.TABLES:
                content = document["tables"][table]
                store.load_table(table, content["columns"], content["rows"])
            store.load_sequences(document["sequences"])
    finally:
        store.close()
