"""Persistent local memory (Milestone 2).

Off by default. With memory off nothing in this package runs: no thread, no
queue, no connection, no file, and ``sqlite3`` is not imported. The package
holds one SQLite file and is the only code that touches it; everything else
talks to a :class:`~moyena.memory.contract.MemoryPort`.

What may be imported from here without side effects:

* ``moyena.memory.contract``: the events, forget scopes, queries, settings,
  the ``MemoryPort`` protocol and ``NullMemory`` (the port when memory is off).
* ``moyena.memory.clock``: the memory day (it starts at 04:00 local) and the
  anchor that dates monotonic times, also across sleep.

Rules for this package: standard library only; nothing from perception, the
camera, model code or Qt; ``sqlite3`` is imported in ``store.py`` alone, and
only when memory is turned on.
"""
