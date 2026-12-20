"""Export: one JSON file with exactly what the memory file holds.

The file is written in slices of 1,000 rows by the memory thread, one slice
per unit of work, so an export never keeps a forget or a preference waiting
and never builds the whole document in RAM. It is written beside its final
name, readable by the user alone, and renamed when complete: an export that
is cancelled (any forget cancels it) leaves nothing behind.

``import_export`` puts such a file back into an empty folder. It exists for
the round-trip test and is not offered in the app.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from moyena.memory.store import Store

FORMAT = "moyena-memory-export"
EXPORT_VERSION = 1
SLICE_ROWS = 1000
_PARTIAL = ".part"


class Exporter:
    """Writes the export one slice at a time. Belongs to the memory thread."""

    def __init__(self, store: Store, path: Path, tables: tuple[str, ...]) -> None:
        self._store = store
        self._path = path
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
        """Stop and leave nothing behind."""
        if self._fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._fd)
            self._fd = None
        with contextlib.suppress(OSError):
            self._partial.unlink()

    def _begin(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._partial.unlink()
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
