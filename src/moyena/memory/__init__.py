"""Persistent local memory (Milestone 2).

Off by default. With memory off nothing in this package runs: no thread, no
queue, no connection, no file, and ``sqlite3`` is not imported. The package
holds one SQLite file and is the only code that touches it; everything else
talks to a :class:`~moyena.memory.contract.MemoryPort`.

The public surface, by module:

* ``moyena.memory.contract`` (no side effects on import): ``MemoryPort`` and
  ``NullMemory`` (the port when memory is off); ``MemoryState`` (off, on,
  paused); ``MemorySettings`` and ``Category`` (answers, activity, apps, and
  the retention of each kind in days); the events ``PreferenceStated``,
  ``SettingChanged``, ``AnswerRecorded``, ``SittingUpdate`` (open, extend,
  close) and ``StintFinished``, each with its observed ``Span``, and
  ``PrivateTime`` (counted time of an app made private while in front: it
  names no app and is only ever taken out of totals); the forget
  scopes ``ForgetEverything``, ``ForgetDay``, ``ForgetRange``,
  ``ForgetCategory``, ``ForgetApp``, ``ForgetRecord``,
  ``ForgetRecentChoices`` and ``ForgetLegacyCounts`` (the reply counts
  brought along from feedback.json); the named queries ``DaySummaryQuery``,
  ``AppUsageQuery``, ``RecentAnswersQuery``, ``PreferencesQuery``,
  ``TablePageQuery``, ``CountsQuery`` and ``RecallQuery``, and the
  ``QueryResult`` they are answered with (it carries the generation).
* ``moyena.memory.clock`` (no side effects): ``memory_day`` (the day starts
  at 04:00 local), ``Span``, and ``WallAnchor``, which dates monotonic times
  correctly across a sleep.
* ``moyena.memory.vocab``: the closed lists of what may be written,
  ``storable_topic`` and ``outcome_of``.
* ``moyena.memory.service``: ``MemoryService``, the port of a running
  Moyena, called from the UI thread.

  - ``MemoryService(folder, *, settings, post, private_apps=(), wall,
    monotonic)``; ``start()``; ``close(timeout_s=2.0)``; ``state``;
    ``generation``. Every result comes back through ``post``, a callable
    that runs a callable on the caller's thread; the package never imports
    Qt.
  - Consent and settings: ``needs_consent``, ``grant_consent(answers=,
    activity=, apps=, on_done=)``, ``set_settings(settings)``,
    ``CONSENT_VERSION``. Consent is stored in the file, not in config.toml.
  - Submitting: ``submit(event)``. The gate checks it on the caller's
    thread; the service stamps the generation.
  - Stated preferences: ``stated_preferences`` (a copy in RAM, updated
    before ``submit`` returns, read synchronously, never a query) and
    ``preferences_loaded`` (False from launch until the copy is loaded;
    hold what a stated preference could forbid while it is False).
  - Forgetting: ``forget(scope, on_done)``; ``sync_private_apps(bundle_ids)``
    at start and at every change of the private list;
    ``add_forget_listener(listener)`` for whoever holds something in RAM.
  - Reading: ``query(query, on_result, deadline_s=)``. A result read before
    the generation moved is never delivered as rows.
  - Export: ``export(path, on_done)`` (streamed, mode 0600, cancelled by any
    forget or by ``cancel_export()``); ``import_export(path, on_done)`` for
    the round-trip test only.
  - From the caller's one-second tick: ``tick(wall, monotonic)`` asks for a
    flush (every 300 s or 50 events), for the day's close and for the purge;
    ``flush()`` when a sitting ends, the screen locks or the app quits. The
    memory thread has no timer of its own.
  - For the Memory window: ``hold_open()`` / ``release()``, ``notices()``,
    ``confirm_clock()``, ``stats()``, ``file_path``, ``settings``; and
    ``import_legacy_counts(rows, on_done)`` for the older reply counts.

* Behind the service, and not to be used from outside: ``gate`` (what may
  enter, decided on the caller's thread), ``writer`` (the memory thread, its
  two bounded lanes and its units of work), ``forgetting`` (the durable
  marker, the tombstones, the orders), ``store`` (the file and its schema)
  and ``export``.

Rules for this package: standard library only; nothing from perception, the
camera, model code or Qt; ``sqlite3`` is imported in ``store.py`` alone, and
only when memory is turned on. Data lives in ``<folder of
config.toml>/memory/memory.sqlite3`` (folder 0700, file 0600) with the
marker ``forget.pending`` beside it and, only while an export is being
written, ``export.pending``: where its partial file is.
"""
