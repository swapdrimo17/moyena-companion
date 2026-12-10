# Phase 6 design: memory and habit learning

Status: design only, revision 2 (corrections after Rimo's 5C.1 review, 10 December 2026). No code, schema, dependency or data has been added. Nothing here gets built until the architect (ChatGPT) has reviewed it and Rimo has approved it.

## Changes in revision 2

From Rimo's 5C.1 review (sections 4 and 5 of the review).

1. **Grounding rules in one place.** CONVERSATION_ARCHITECTURE.md section 11 is the only statement of what may be said; section 6.3 here now refers to it instead of keeping a different list (the two disagreed about "usually" and about rounding).
2. **Supported-estimate example fixed** (section 6.2). It claimed `supported` with 23 sessions on 12 days, under the minimum of 40 on 14. It now has 44 on 17, a change block whose two sides meet the tentative minimum, and a check of every rule. The architecture's context example had the same fault (9 days) and is fixed too.
3. **`still_working` removed from break-offer statistics** (sections 5.3, 5.6). Break offers use `take_break`, `remind_later` and `skip`; `still_working` is a check-in answer.
4. **Camera-observed absence is not a break** (section 3.2). A pause is a quiet computer, a confirmed break needs the user's Take a break choice, and camera absence is an observation for the Memory window only.
5. **Bounded memory-worker queue** with lanes, capacities, drop and coalesce rules, counters, a 2 s shutdown cap and crash behaviour (section 4.10).
6. **ANSWERED and COMPLETED** follow the 5C.1 code and the one state machine in CONVERSATION_ARCHITECTURE.md section 5 (section 3.6, schema).
7. **Numbers bound to metric, period and entity:** the validator is CONVERSATION_ARCHITECTURE.md section 11.3; memory facts carry those fields (section 6.1).
8. **Ignored and dismissed bubbles are never explicit preference changes** (the review's rule). Applied strictly: they are also never a refusal or habit evidence, and are left out of every estimate (sections 1, 3.6, 5.3, 5.6, 7; open question 14).
9. **Personalization Level A and Level B** (section 6.5). Level B keeps every threshold.
10. **Operational settings are kept apart from inferred habits** (section 5.5). `config.toml` holds only what the user set; adapted values live in memory, are labelled as adapted, and disappear with it. Revision 1 let an adapted reminder interval become "the user's current setting"; that is withdrawn.
11. **Explicit preferences win over inferred ones** at every step of the resolver (section 5.5), and nothing inferred ever writes an explicit value.
12. **Opt-in, inspection, export, deletion and retention** (sections 4.8 and 4.9) are part of the 6A foundation and its gate, not later polish.
13. **Scope kept:** SQLite and interpretable statistics only. No vector database, no embeddings, no reinforcement learning, no bandits, no fine-tuning.

Scope: persistent local memory (6A), adaptive statistical learning (6B), the interface the conversation context assembler may query (6C) and daily summaries (6D). [CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md) owns the context assembler, the response contract and the general grounding validator; it refers to this document for storage and learning. 5C.1 (proactive bubbles with predefined messages and feedback buttons) records nothing and exposes a no-op `FeedbackSink`; 6A replaces that sink.

Research date: 10 December 2026. External facts have a link. Anything I could not confirm is marked **(unverified)**. Figures I worked out but did not measure are marked **(estimate)**.

## 0. Decisions at a glance

| Topic | Decision |
|---|---|
| Default | Memory is **off** until the user turns it on. Everything else in Moyena works without it. |
| What is stored | Aggregated episodes (activity sessions, inactivity periods, breaks), interaction outcomes, feedback choices from a closed list, preference changes, derived daily summaries and habit estimates. No raw per-second traces. |
| Never stored | Camera images, landmarks, any biometric value (eye opening, blink rate, head pose, fatigue evidence), keystrokes or typing rate, screenshots, app names, bundle ids, window titles, document names, any free text except optional conversation history (6E, separate approval). |
| Storage | One SQLite file, `~/Library/Application Support/Moyena/memory/memory.sqlite3`, folder `0700`, file `0600`. Never inside `private/`. |
| Journal mode | Rollback journal (`DELETE`), `synchronous=FULL`, `fullfsync=ON`, `secure_delete=ON`. Not WAL (section 4.2). |
| Migrations | Forward-only, numbered, plain SQL, each in one transaction, tracked by `PRAGMA user_version`, with a pre-migration backup. A newer schema than the app knows is never written to. |
| Encryption | FileVault is the baseline. SQLCipher is evaluated and deferred to packaging (Phase 9), not adopted now. |
| Backups | Excluded from Time Machine by default, so a deletion really removes the data. |
| Threads | One writer thread owns the connection. The UI thread only appends small records to a bounded queue that never blocks it (section 4.10). |
| Learning | Interpretable statistics: rolling-window medians and quantiles, circular statistics for times of day, Wilson intervals for proportions, day-block bootstrap. Minimum sample sizes; three estimate statuses (insufficient, tentative, supported). No RL, no bandits, no fine-tuning, no embeddings. |
| Preferences | Explicit preferences always win. Automatic changes may only reduce interruptions and stay within user-set bounds; anything else is a question to the user. |
| Model | Gets facts at three evidence levels (CONVERSATION_ARCHITECTURE.md section 11): recorded explicit choices (Level A), counts of recorded events (Level B, early) and at most three `supported` estimates, plus today's summary; every number precomputed. It may explain and propose; only the policy applies. |

## 1. Goals, non-goals and principles

### Goals

1. Remember, with the user's consent, how their computer days usually go: when they start, how long they are active without a pause, how their pauses and breaks look, and how they answer Moyena's bubbles.
2. Use that to make proactive bubbles better timed and rarer when unwanted, within bounds the user sets.
3. Let the user see, export and delete everything, by type, by day or all at once, and turn memory off.
4. Give the conversation layer a small, verifiable set of facts so the model never has to guess.

### Non-goals

- No judgement of productivity, focus, health or mood. No goals, scores or streaks.
- No reward for longer computer use, more interactions or more chat.
- No cloud sync, no telemetry, no sharing. Nothing leaves the Mac.
- No reading of what the user does on the computer (section 2.2).

### Principles

- **Aggregates, not traces.** The recorder folds per-second signals into episodes in RAM and writes only the episode.
- **Missing is not negative.** Time Moyena was not running is unobserved, never a break. An ignored or dismissed bubble is not a "no", not a preference and not habit evidence (section 3.6).
- **Only the user confirms a break.** A quiet computer is a pause, and the camera seeing no one is an observation; neither is a break (section 3.2).
- **Few observations are not a habit.** Every estimate carries its sample count, distinct days, interval and status; below the minimum it says "not enough data".
- **The user decides.** Explicit preference beats inference; adaptation stays inside user-approved bounds.

## 2. What exists today

### 2.1 Signals available

Read from the code on branch `main` at the start of this design.

| Signal | Source | Rate | Notes |
|---|---|---|---|
| Seconds since last input | `MacActivitySource._idle()`: IOKit `IOHIDSystem` `HIDIdleTime` (`state/activity.py`) | ~1 s poll | One system-wide number. No keys, positions or events. No permission needed. Excludes sleep (measured in Phase 3.1). `None` off macOS. |
| Screen locked | `CGSessionCopyCurrentDictionary` `CGSSessionScreenIsLocked` | ~1 s poll | `None` without a GUI session. |
| Sleep and wake | `SleepDetector`: sleep-inclusive clock vs `time.monotonic()` (which stops during macOS sleep, measured) | on wake | `WOKE` event with seconds asleep, known only after wake. The engine also synthesises `WOKE` for a tick gap over 10 s (`MAX_TICK_GAP`). |
| App lifecycle | `SystemEventKind.APP_STARTED`, `APP_PAUSED/RESUMED`, `APP_HIDDEN/SHOWN` | on change | Moyena's own state. |
| Activity state | `ActivityEstimator`: ACTIVE if input < 60 s ago, IDLE at ≥ 120 s (hysteresis), IDLE when locked, UNKNOWN without the sensor | per tick | Coarse; already the context item in CONVERSATION_ARCHITECTURE.md. |
| Computer state | `ComputerEstimator`: AVAILABLE, LOCKED, SLEEPING (after the fact), UNKNOWN | per tick | |
| Continuous-activity session | `BehaviourPolicy.session_seconds()`; a pause of `break_resets_session` (300 s) ends it | per tick | Drives the 60-minute break reminder. |
| Camera presence | `PresenceTracker` → engine `PresenceState`: PRESENT, ABSENT, UNKNOWN | per tick | ABSENT only from the camera, only when the user turned the camera on. Lock, sleep or inactivity give UNKNOWN, never ABSENT. |
| App or Space switch | `SwitchWatcher` (`ui/macos.py`): `NSWorkspaceDidActivateApplicationNotification` and `NSWorkspaceActiveSpaceDidChangeNotification` | on switch | Only the fact of a switch; the frontmost pid is compared with Moyena's own pid and nothing else is read. Used only for the arrival jump in `app.py`; not fed to the engine. `tests/test_privacy.py` forbids the names that would read app identity. |
| Interaction outcomes | `InteractionLedger` (`character/interactions.py`): GREET, SUGGEST_BREAK and CHECK_IN (5C.1) requests with REQUESTED … DISPLAYED, then ANSWERED (an option clicked, 5C.1), COMPLETED, DISMISSED, INTERRUPTED, CANCELLED; or REJECTED, EXPIRED, CANCELLED before display. The state machine is CONVERSATION_ARCHITECTURE.md section 5. | on change | In RAM: 32 requests, 128 log entries. |

### 2.2 Signals not available, and kept that way

- Keystrokes, key counts, typing rate, mouse positions or clicks. Only the idle number exists.
- App names, bundle ids, window titles, URLs, document names, screen contents, clipboard. The privacy scan forbids the APIs.
- Which display is in use. Idle and lock are system-wide, so multiple displays do not matter.
- Wall-clock time and time zone: the engine uses `time.monotonic()` only. Memory adds wall-clock UTC and the local UTC offset (section 3.4). It does not store the zone name.
- Biometric values exist in RAM while the camera is on (`PersonalBaseline`: open-eye EAR, blink rate and duration, pitch and yaw; `EvidenceAggregator` windows; fatigue evidence). They are reset on stop and **must never reach memory**. The recorder's input type cannot carry them (section 3.1) and an import test enforces it (section 10).

### 2.3 What is kept in RAM today

- `EvidenceAggregator`: one-second buckets, at most 5 minutes.
- `PersonalBaseline`: bounded deques (3,000 EAR samples, 30 blink minutes, 200 blink durations, 3,000 pose samples). Reset on stop and by "Forget What Moyena Learned".
- `InteractionLedger`: 32 requests, 128 log entries.
- `StateController.tick_stages`: `deque(maxlen=3600)` of per-tick **stage timings** for profiling, and `tick_seconds` (60 tick costs). Timing data only, nothing about the user.
- `HumanStateEngine.events`: the last 20 system events.

Nothing about the user is written to disk today. `config.toml` holds settings and says so in its comments.

## 3. Event pipeline: from signals to records

### 3.1 Recorder input

`StateController` already ticks the engine once a second on the UI thread. When memory is on, it builds a narrow `TickFacts` from the `EngineOutput` and hands it to a Qt-free `EpisodeRecorder`:

```python
@dataclass(frozen=True, slots=True)
class TickFacts:
    mono: float  # time.monotonic()
    wall_utc: float  # time.time()
    utc_offset_min: int  # time.localtime().tm_gmtoff // 60
    activity: str  # "active" | "idle" | "unknown"
    computer: str  # "available" | "locked" | "sleeping" | "unknown"
    seconds_since_input: float | None
    woke_after_s: float | None  # set on the tick that saw a wake
    camera_on: bool  # camera sensor AVAILABLE
    camera_away: bool  # camera on and presence ABSENT
    recording: bool  # memory on, app not paused (section 3.5)
```

That is the whole input. No fatigue, baseline, evidence window or observation can pass through it; a test pins the field set.

### 3.2 Episodes

The recorder keeps one open episode in RAM and closes it into a record.

```
            first ACTIVE tick (start backdated to the last input)
 (inactivity) ─────────────────────────────────────────────▶ provisional session
       ▲                                                           │ active_s ≥ 60 s
       │ < 60 s active: counted as brief activity,                 ▼
       │   the inactivity period continues                    activity session
       │                                                           │ IDLE < 300 s: short pause, counted
       │                                                           │ IDLE reaches 300 s, lock, sleep,
       └───────────────────────────────────────────────────────────┘ app stop, recording paused, clock change
                    session end = time of last input
```

- **Activity session.** Starts at the first ACTIVE tick, backdated to `wall_utc − seconds_since_input`. Ends when the inactivity reaches the break threshold, the screen locks, the computer sleeps, Moyena stops or stops recording, or the clock jumps. Its end time is the last input, not the moment the end was detected.
- **Short pause.** An IDLE stretch inside a session that ends before the threshold. Counted (`short_pauses`, `short_pause_s`), not stored separately.
- **Inactivity period.** Everything between two sessions while recording: seconds idle (awake, unlocked, no input), locked, asleep, and, if the user had turned the camera on, seconds in which the camera saw no one (`camera_away_s`, an observation; see "Camera-observed absence" below). Activity bursts with less than 60 s of active time do not split it; they are counted as `brief_activity` (glancing at a notification is not a work session).
- **Pause (potential break).** An inactivity period of at least the break threshold. It says only that the computer was quiet. In user-facing words it is "a pause" or "the computer was quiet for 20 minutes", never "a break", "away" or "you left". Inactivity periods longer than 3 hours are "long absences" in storage (overnight, a day out) and are excluded from pause statistics; the words for them are the same.
- **Confirmed break.** A pause the user said was a break: the user clicked **Take a break** on a break offer (ledger ANSWERED, reply `take_break`) and an inactivity period of at least the break threshold began within 10 minutes of that click. That is the only confirmation. No combination of idle time, lock, sleep and camera observations confirms a break on its own (open question 3). If no such period follows, the choice is still stored as a choice (`user_feedback`), and no break is recorded.
- **Camera-observed absence.** Only while the user has turned the camera on: seconds in an inactivity period in which presence was ABSENT (`TickFacts.camera_away`). It is an observation that the camera saw no one, not a break and not a reason to confirm one. Idle time, lock and sleep never produce it: absence is never inferred from a quiet computer alone (presence is UNKNOWN then, section 2.1).

| Record | Source | May feed | Never feeds |
|---|---|---|---|
| Pause (potential break) | idle, lock and sleep time between sessions | `pause_minutes`, `pauses_per_active_hour` (section 5.3); daily summary pause counts; the "longest stretch without a pause" | anything worded as a break; adaptation rules |
| Confirmed break | the user's Take a break choice plus the following pause | daily summary confirmed-break count; adaptation rule 3 (section 5.6); `RECORDED` facts ("On Monday you took a break after my reminder"); `OBSERVED` counts ("on two days this week") | – |
| Camera-observed absence | the camera, only when the user turned it on | the Memory window's per-period and per-day "camera saw no one" minutes, for the user's own view | the model's context (CONVERSATION_ARCHITECTURE.md section 10 sends no camera-derived facts), every estimate, break confirmation, adaptation, any sentence saying the user was away |

**Known limitation.** Reading or watching without input for over 5 minutes ends a session and records a pause. Sessions are therefore estimates of active computer use, and the UI says "estimated active time". The camera, when on, does not fix this today because presence alone is not activity; that stays a limitation, not a reason to read more.

### 3.3 Thresholds

| Name | Value | Source |
|---|---|---|
| Active / idle | input < 60 s / ≥ 120 s | `ActivityConfig` (reused, not copied) |
| Break threshold | 300 s | `PolicyConfig.break_resets_session` (reused, so reminders and records agree) |
| Minimum session | 60 s of active time | new |
| Break confirmation window after "Take a break" | 10 min | new |
| Long absence | 3 h | new |
| Wall-clock jump | > 5 s unexplained | new |
| Open-session checkpoint | every 60 s | new |

All new values live in one `RecorderConfig` dataclass and are versioned with the algorithm (`algo_version` on derived rows).

### 3.4 Time: clocks, sleep, clock changes, DST and time zones

- **Durations** come only from `time.monotonic()` differences plus the sleep seconds reported on wake. Wall-clock subtraction is never used for durations.
- **Anchoring.** Each record's start is the wall-clock UTC at the tick (Unix seconds, integer); its end is start plus the monotonic duration.
- **Sleep.** `time.monotonic()` stops during sleep. A `WOKE` event with *s* seconds closes the open session at its last input before the sleep and adds *s* to the inactivity period's `asleep_s`. The engine's synthetic `WOKE` (tick gap over 10 s) is treated the same way.
- **Clock changes.** On every tick the recorder compares Δwall with Δmono + sleep seconds. A difference over 5 s that sleep does not explain is a clock change (manual change, large NTP step): the open episode closes with `end_reason = 'clock_changed'` at the pre-jump time and a new one starts after it. Small NTP slews are under the threshold and ignored.
- **Local time.** Each record stores the UTC offset in minutes at its start, read from `time.localtime().tm_gmtoff`. Local time of day is `utc + offset`. No zone name is stored: "Europe/…" would add location information that no feature needs.
- **DST.** A session that crosses a DST change keeps its start offset; its duration is monotonic and therefore correct. Days with 23 or 25 hours are summarised as they are; per-hour statistics use each record's own offset.
- **Travel.** An offset change without a wall-clock jump sets a `tz_changed` flag on the open episode and on the day. Habits are learned in local time, so a trip shifts times of day; days with an offset different from the user's usual one are excluded from time-of-day estimates by default.
- **Day boundary.** A "Moyena day" starts at 04:00 local time, so a session from 23:00 to 01:30 belongs to one day. A record belongs to the day of its start. Configurable (open question 11).

### 3.5 Unobserved time

- **Moyena not running.** No record. Gaps between runs are unobserved: never a break, never inactivity. Daily summaries report observed time (coverage).
- **Crash or power loss.** The open session is checkpointed every 60 s with `end_reason = 'open'`. On the next start, open rows become `'recovered'` with their last checkpointed end, at most 60 s short.
- **Paused.** Moyena's Pause stops recording (`recording = False`): the user asked Moyena to step back. Hidden does not; it is a display choice. Open question 2.
- **First session of a run.** If a session begins at app start (the user may have been working before), its start is censored: `start_kind = 'at_app_start'`. Such sessions are excluded from start-time and duration estimates.
- **No idle sensor** (not macOS, or IOKit failed): activity is UNKNOWN, nothing is recorded, and the Memory window says why.

### 3.6 Interactions and feedback

The ledger's outcomes are defined once, in CONVERSATION_ARCHITECTURE.md section 5 ("Proactive request state machine"), which matches the 5C.1 code. Memory stores them as they are and adds no meaning of its own.

- The recorder observes the ledger through a small new hook, `InteractionLedger.on_terminal(callback)`, called once per request when it reaches a terminal status. One `interaction_event` row per request, with `displayed`, `had_options`, the final outcome, attempts and the session length at display in whole minutes. Undelivered requests (EXPIRED, CANCELLED before display) are stored with `displayed = 0`: they tell the policy evaluation how often it was blocked.
- 5C.1's `FeedbackSink` receives every explicit answer as a `FeedbackRecord` (monotonic time, request id, kind, topic, reply; `dialogue/feedback.py`). 6A's implementation stores it in `user_feedback`, linked to its interaction, with the wall-clock time taken when it arrives.
- Stored: kind, topic and message **ids** from closed lists. Never message text, never generated text.

How each terminal outcome is stored and used:

| Ledger outcome | Meaning | `user_feedback` row | Used by |
|---|---|---|---|
| ANSWERED | the user clicked an option | yes, the reply | Level A recall (section 6.5); `reminder_response`, `interruption_tolerance`; adaptation (section 5.6); summary counts per choice |
| COMPLETED, `had_options = 1` | ignored: the offer ran its time | no | the Memory window's "shown, not answered" count, for the user's own view only |
| COMPLETED, `had_options = 0` | a greeting or a hello that asked nothing | no | "bubbles shown" only |
| DISMISSED | closed with a click | no | the Memory window's "closed" count, for the user's own view only |
| INTERRUPTED, CANCELLED, EXPIRED | cut off, withdrawn or never shown | no | delivery statistics for the policy evaluation only |

**Ignored and dismissed are never explicit preference changes, and never refusals.** Rimo's review: "Do not treat ignored or dismissed bubbles as explicit preference changes." This design applies it strictly (CONVERSATION_ARCHITECTURE.md section 11.4). An ignored or dismissed bubble is never stored as a refusal, a negative answer or a preference, is never habit evidence, and is never recalled or passed to the model. It is excluded from the numerator **and** the denominator of every estimate and every adaptation rule. The only thing it may affect is the current session's interruption limits, which the policy already applies (the cooldown from display, and for a dismissed break offer the session's dismiss snooze). Revision 1 counted DISMISSED as "declined"; that is withdrawn.

## 4. Phase 6A: persistent local memory

### 4.1 Location, files and permissions

```
~/Library/Application Support/Moyena/      (default_data_dir(), already used)
├── config.toml                             settings (existing)
├── models/                                 downloaded models (existing)
├── private/                                private recordings: never read, written or listed by memory
└── memory/                                 0700
    ├── memory.sqlite3                      0600
    ├── memory.sqlite3-journal              0600, exists only during a transaction
    ├── memory.pre-v<N>.sqlite3             0600, migration backup, removed after the next clean start
    └── memory.corrupt-<utc>.sqlite3        0600, at most one, kept for the user to delete
```

- The path comes from `default_data_dir() / "memory"`, injectable for tests. `private/` is a sibling and is never touched; a test plants files there and checks they are untouched after a full lifecycle including "Delete all" (section 10).
- The folder is created with mode `0700` and the files with `0600` (`os.open` with explicit mode under a `0o077` umask). On each open, wider permissions are tightened and logged.
- Exports are written where the user chooses in a save dialog, mode `0600`.

### 4.2 SQLite configuration and the journal mode

**Decision: rollback journal (`journal_mode=DELETE`), not WAL.**

- WAL's advantages are concurrent readers and writers and fewer syncs ([SQLite WAL](https://www.sqlite.org/wal.html)). Moyena has one writer thread that also serves reads, and writes a few rows a minute, so neither matters.
- WAL adds `-wal` and `-shm` files that are part of the database state; separating the database from its WAL can lose committed data or corrupt it ([SQLite WAL](https://www.sqlite.org/wal.html)). Export, deletion and permission handling are simpler with one file.
- Deleted rows can linger in the WAL until a checkpoint. With a rollback journal and `secure_delete`, deleted content is overwritten in the database file when the transaction commits ([PRAGMA secure_delete](https://www.sqlite.org/pragma.html#pragma_secure_delete)).
- WAL with `synchronous=NORMAL` gives up durability: committed transactions "might rollback following a power failure" ([SQLite WAL](https://www.sqlite.org/wal.html)). With about one commit per minute, `synchronous=FULL` costs little.
- Atomicity holds in both modes ([Atomic commit](https://www.sqlite.org/atomiccommit.html)). If measurements ever show the writer blocking reads in a way that matters, switching to WAL is a one-line pragma, not a schema migration.

Pragmas on every open:

| Pragma | Value | Why |
|---|---|---|
| `journal_mode` | `DELETE` | above |
| `synchronous` | `FULL` | durable commits ([pragma](https://www.sqlite.org/pragma.html#pragma_synchronous)) |
| `fullfsync` | `ON` | on macOS, plain `fsync` does not flush the drive cache; this uses `F_FULLFSYNC` ([pragma](https://www.sqlite.org/pragma.html#pragma_fullfsync)). Cost measured in gate 6A.1. |
| `foreign_keys` | `ON` | off by default per connection |
| `secure_delete` | `ON` | deleted content is overwritten in the file |
| `auto_vacuum` | `INCREMENTAL`, set before the first table | the file shrinks after deletions ([pragma](https://www.sqlite.org/pragma.html#pragma_auto_vacuum)) |
| `trusted_schema` | `OFF` | hardening against a tampered file ([pragma](https://www.sqlite.org/pragma.html#pragma_trusted_schema)) |
| `cache_size` | `-2000` (2 MB) | RAM bound |
| `max_page_count` | 50 MB worth of pages | hard size backstop (section 4.8) |
| `application_id` | a fixed Moyena constant | recognise our own file ([pragma](https://www.sqlite.org/pragma.html#pragma_application_id)) |
| `user_version` | schema version | migrations ([pragma](https://www.sqlite.org/pragma.html#pragma_user_version)) |

Honest limit: `secure_delete` cleans the live file, so a later copy, export or reader does not see deleted rows. It does not guarantee physical erasure on an SSD with APFS copy-on-write; the old blocks are protected by FileVault, not by SQLite **(unverified for APFS block reuse)**.

Python: the project supports 3.11, where `Connection.autocommit` does not exist yet (added in 3.12, [sqlite3 docs](https://docs.python.org/3/library/sqlite3.html)). The store opens with `isolation_level=None` and issues `BEGIN IMMEDIATE` / `COMMIT` itself. STRICT tables need SQLite 3.37.0 or later ([STRICT tables](https://www.sqlite.org/stricttables.html)); the store checks `sqlite3.sqlite_version_info` at open and reports memory as unavailable below that. The SQLite version bundled with the uv-managed CPython on Rimo's Mac is **(unverified)**; gate 6A.1 records it.

### 4.3 Data model (schema version 1)

All timestamps are integer Unix seconds UTC. `local_date` is the Moyena day (`YYYY-MM-DD`). Enumerated text columns have `CHECK` constraints, so free text cannot be stored in them. There are no BLOB columns.

```sql
CREATE TABLE activity_session (
  id              INTEGER PRIMARY KEY,
  start_utc       INTEGER NOT NULL,
  end_utc         INTEGER NOT NULL,          -- last input; updated while open
  utc_offset_min  INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  start_minute    INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1439),
  duration_s      INTEGER NOT NULL,
  active_s        INTEGER NOT NULL,
  short_pauses    INTEGER NOT NULL DEFAULT 0,
  short_pause_s   INTEGER NOT NULL DEFAULT 0,
  start_kind      TEXT NOT NULL CHECK (start_kind IN
                    ('after_inactivity','after_wake','after_unlock','at_app_start','after_clock_change')),
  end_reason      TEXT NOT NULL CHECK (end_reason IN
                    ('inactive','locked','asleep','app_stopped','recording_stopped',
                     'clock_changed','recovered','open')),
  flags           INTEGER NOT NULL DEFAULT 0, -- 1 tz_changed, 2 camera on during part
  CHECK (end_utc >= start_utc AND active_s <= duration_s + 1)
) STRICT;

CREATE TABLE inactivity_period (
  id              INTEGER PRIMARY KEY,
  start_utc       INTEGER NOT NULL,
  end_utc         INTEGER NOT NULL,
  utc_offset_min  INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  start_minute    INTEGER NOT NULL CHECK (start_minute BETWEEN 0 AND 1439),
  duration_s      INTEGER NOT NULL,
  idle_s          INTEGER NOT NULL,
  locked_s        INTEGER NOT NULL,
  asleep_s        INTEGER NOT NULL,
  camera_on_s     INTEGER NOT NULL DEFAULT 0,
  camera_away_s   INTEGER NOT NULL DEFAULT 0,
  brief_activity  INTEGER NOT NULL DEFAULT 0,
  ended_by        TEXT NOT NULL CHECK (ended_by IN
                    ('activity','app_stopped','recording_stopped','clock_changed','recovered','open')),
  before_session  INTEGER REFERENCES activity_session(id) ON DELETE SET NULL,
  after_session   INTEGER REFERENCES activity_session(id) ON DELETE SET NULL,
  flags           INTEGER NOT NULL DEFAULT 0, -- 1 tz_changed, 2 long_absence
  CHECK (end_utc >= start_utc AND idle_s + locked_s + asleep_s <= duration_s + 2)
) STRICT;

CREATE TABLE break_episode (
  id              INTEGER PRIMARY KEY,
  inactivity_id   INTEGER NOT NULL UNIQUE REFERENCES inactivity_period(id) ON DELETE CASCADE,
  local_date      TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('potential','confirmed')),  -- potential = a pause
  evidence        TEXT NOT NULL CHECK (evidence IN ('idle','locked','asleep','user_chose_break')),
  feedback_id     INTEGER REFERENCES user_feedback(id) ON DELETE SET NULL,  -- the Take a break click
  CHECK ((status = 'confirmed') = (evidence = 'user_chose_break'))
) STRICT;

CREATE TABLE interaction_event (
  id              INTEGER PRIMARY KEY,
  created_utc     INTEGER NOT NULL,
  utc_offset_min  INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  local_minute    INTEGER NOT NULL CHECK (local_minute BETWEEN 0 AND 1439),
  kind            TEXT NOT NULL CHECK (length(kind) <= 32 AND kind NOT GLOB '*[^a-z0-9_]*'),
  trigger         TEXT NOT NULL CHECK (length(trigger) <= 32 AND trigger NOT GLOB '*[^a-z0-9_]*'),
  message_id      TEXT     CHECK (message_id IS NULL OR
                    (length(message_id) <= 48 AND message_id NOT GLOB '*[^a-z0-9_.]*')),
  displayed       INTEGER NOT NULL CHECK (displayed IN (0,1)),
  had_options     INTEGER NOT NULL CHECK (had_options IN (0,1)),  -- from the topic's closed list
  outcome         TEXT NOT NULL CHECK (outcome IN   -- the ledger's terminal outcomes
                    ('answered','completed','dismissed','interrupted','expired','cancelled')),
  attempts        INTEGER NOT NULL,
  session_minutes INTEGER,
  session_id      INTEGER REFERENCES activity_session(id) ON DELETE SET NULL,
  policy_version  TEXT NOT NULL CHECK (length(policy_version) <= 16)
) STRICT;

CREATE TABLE user_feedback (
  id              INTEGER PRIMARY KEY,
  interaction_id  INTEGER NOT NULL REFERENCES interaction_event(id) ON DELETE CASCADE,
  created_utc     INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  choice          TEXT NOT NULL CHECK (choice IN
                    ('still_working','just_browsing','dont_disturb','take_break','remind_later','skip')),
  response_s      INTEGER                     -- display to choice
) STRICT;

CREATE TABLE preference_change (            -- explicit choices only; config.toml holds current values
  id              INTEGER PRIMARY KEY,
  changed_utc     INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  key             TEXT NOT NULL CHECK (length(key) <= 48 AND key NOT GLOB '*[^a-z0-9_.]*'),
  old_value       TEXT CHECK (old_value IS NULL OR length(old_value) <= 32),
  new_value       TEXT CHECK (new_value IS NULL OR length(new_value) <= 32),
  source          TEXT NOT NULL CHECK (source IN ('settings','bubble','chat_confirmed'))
) STRICT;                                   -- adapted values live in adaptation_change, never here

CREATE TABLE adaptation_change (
  id              INTEGER PRIMARY KEY,
  changed_utc     INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  setting         TEXT NOT NULL CHECK (setting IN ('break_reminder_minutes','check_in_minutes','check_in_enabled')),
  old_value       INTEGER NOT NULL,
  new_value       INTEGER NOT NULL,
  bound_low       INTEGER NOT NULL,
  bound_high      INTEGER NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('proposed','applied','declined','undone')),
  estimate_name   TEXT NOT NULL,
  sample_count    INTEGER NOT NULL,
  evidence_json   TEXT NOT NULL CHECK (length(evidence_json) <= 1024)  -- the estimate as shown
) STRICT;

CREATE TABLE daily_summary (                -- derived; recomputable while raw records exist
  local_date        TEXT PRIMARY KEY,
  algo_version      TEXT NOT NULL,
  computed_utc      INTEGER NOT NULL,
  complete          INTEGER NOT NULL CHECK (complete IN (0,1)),
  observed_s        INTEGER NOT NULL,
  active_s          INTEGER NOT NULL,
  sessions          INTEGER NOT NULL,
  longest_session_s INTEGER NOT NULL,
  median_session_s  INTEGER,
  first_active_minute INTEGER,
  last_active_minute  INTEGER,
  potential_breaks  INTEGER NOT NULL,          -- pauses
  confirmed_breaks  INTEGER NOT NULL,
  longest_without_break_s INTEGER NOT NULL,   -- longest stretch without a pause
  camera_away_s     INTEGER NOT NULL DEFAULT 0, -- camera-observed absence; the window only
  bubbles_shown     INTEGER NOT NULL,
  bubbles_answered  INTEGER NOT NULL,
  bubbles_ignored   INTEGER NOT NULL,           -- COMPLETED with options; the window only
  bubbles_dismissed INTEGER NOT NULL,           -- the window only
  feedback_json     TEXT NOT NULL CHECK (length(feedback_json) <= 512),  -- counts per choice
  flags             INTEGER NOT NULL DEFAULT 0  -- 1 tz_changed, 2 clock_changed, 4 recovered
) STRICT;

CREATE TABLE habit_estimate (               -- derived cache; recomputed, never edited
  name            TEXT NOT NULL,
  scope           TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('insufficient','tentative','supported')),
  value           REAL,
  unit            TEXT NOT NULL CHECK (unit IN ('minute_of_day','minutes','per_active_hour','fraction')),
  low             REAL,
  high            REAL,
  interval_kind   TEXT NOT NULL,
  spread          REAL,
  sample_count    INTEGER NOT NULL,
  distinct_days   INTEGER NOT NULL,
  window_start    TEXT NOT NULL,
  window_end      TEXT NOT NULL,
  source_table    TEXT NOT NULL,              -- with the window and filter, lists the support
  filter          TEXT NOT NULL,
  last_observation_utc INTEGER,
  updated_utc     INTEGER NOT NULL,
  change_delta    REAL, change_low REAL, change_high REAL, change_status TEXT,
  algo_version    TEXT NOT NULL,
  PRIMARY KEY (name, scope)
) STRICT, WITHOUT ROWID;

CREATE TABLE schema_migration (
  version         INTEGER PRIMARY KEY,
  applied_utc     INTEGER NOT NULL,
  app_version     TEXT NOT NULL,
  sql_sha256      TEXT NOT NULL
) STRICT;

CREATE INDEX session_by_date      ON activity_session(local_date);
CREATE INDEX session_by_start     ON activity_session(start_utc);
CREATE INDEX inactivity_by_date   ON inactivity_period(local_date);
CREATE INDEX inactivity_by_start  ON inactivity_period(start_utc);
CREATE INDEX break_by_date        ON break_episode(local_date);
CREATE INDEX interaction_by_date  ON interaction_event(local_date);
CREATE INDEX interaction_by_kind  ON interaction_event(kind, trigger, created_utc);
CREATE INDEX feedback_by_interaction ON user_feedback(interaction_id);
CREATE INDEX feedback_by_date     ON user_feedback(local_date);
```

Notes:

- **Explicit preferences vs inferred habits** are kept apart by construction. Current explicit values live in `config.toml` under a new `[preferences]` table where an absent key means "not set by the user" (today `save()` writes every key, so set and default cannot be told apart). `preference_change` is the history, kept only while memory is on. Inferred values live only in `habit_estimate`.
- **Supporting observations** for an estimate are the rows of `source_table` matching `filter` between `window_start` and `window_end`, which the Memory window lists on "Why?". Storing the query rather than a link table keeps estimates consistent after any deletion: every deletion recomputes them.
- **Conversation history** is not in schema 1. If approved (6E), migration 2 adds a `conversation_turn` table with its own setting (off by default) and a short retention.
- `interaction_event.kind`, `trigger` and `message_id` are also checked against closed lists in Python; the SQL pattern check is a backstop against free text.
- **A break is confirmed only by the user** (section 3.2): the `CHECK` ties `confirmed` to `user_chose_break`, so no other evidence can confirm one. Deleting the Take a break feedback row turns that break back into a pause in the recomputation after the deletion (section 4.9). Camera-observed absence lives only in `inactivity_period.camera_away_s` and `daily_summary.camera_away_s`, never in `break_episode`.
- `interaction_event.trigger` holds the request's dialogue topic (`state.schema.Topic`). `had_options` comes from a closed table in code of which topics show options (in 5C.1 every topic either always or never does), so "ignored" (COMPLETED with options) can be told from a greeting that ran its time.

### 4.4 Migrations

- Migrations are numbered SQL files in `src/moyena/memory/migrations/` (`0001_initial.sql`, …). They are forward-only: there are no down migrations. A released migration is never edited; a manifest of SHA-256 hashes is pinned in a test.
- Each migration runs in its own `BEGIN IMMEDIATE … COMMIT` and sets `PRAGMA user_version` inside the same transaction. SQLite DDL is transactional, so a crash leaves either the old or the new version, never half ([transactions](https://www.sqlite.org/lang_transaction.html), [atomic commit](https://www.sqlite.org/atomiccommit.html)).
- Before the first pending migration, the store copies the database with `Connection.backup()` ([sqlite3 docs](https://docs.python.org/3/library/sqlite3.html)) to `memory.pre-v<N>.sqlite3` (`0600`). The copy is deleted after the next clean start and by "Delete all".
- Changes beyond `ADD COLUMN` use SQLite's documented table-rebuild procedure ([ALTER TABLE](https://www.sqlite.org/lang_altertable.html)).
- Migrations depend only on SQL, never on Python model classes, so old migrations stay valid when the code changes.
- After migrating, `PRAGMA foreign_key_check` and `PRAGMA quick_check` must pass; otherwise the backup is restored and memory reports the failure.

### 4.5 Opening, schema mismatch and corruption

On the writer thread, never the UI thread:

| Finding | Action |
|---|---|
| File missing, memory on | Create folder and file with permissions, set `auto_vacuum`, apply migrations. |
| `application_id` not Moyena's | Do not touch the file. Memory unavailable; the window shows the path. |
| `user_version` < current | Back up, migrate (section 4.4). |
| `user_version` > current (a newer Moyena wrote it) | Open read-only. Inspection, export and "Delete all" work; recording is off and the window says "created by a newer Moyena". Never write. |
| SQLite older than 3.37 | Memory unavailable, with the reason. |
| `quick_check` fails, or `SQLITE_CORRUPT` / `SQLITE_NOTADB` at any time | Close, rename to `memory.corrupt-<utc>.sqlite3` (replacing an older one), start a fresh database, show a notice in the Memory window (no bubble) with "Delete damaged copy". Never repaired silently, never sent anywhere. |
| Disk full, I/O error | Drop the batch, log the error class (no values), retry next minute; after 3 failures pause recording and show it. |

`PRAGMA integrity_check` (slower than `quick_check`) runs weekly on the writer thread ([pragma](https://www.sqlite.org/pragma.html#pragma_integrity_check)). [How to corrupt an SQLite database](https://www.sqlite.org/howtocorrupt.html) lists the causes the design avoids: one connection, no file copying while open, no network volumes, `fullfsync`.

### 4.6 Encryption at rest

| Option | Protects against | Costs | Verdict |
|---|---|---|---|
| **FileVault** (system volume encryption, [Apple Platform Security](https://support.apple.com/guide/security/sec4c6dc1b6e)) | A lost or stolen Mac that is off or locked at boot | Nothing for Moyena | **Baseline.** The Memory window shows whether FileVault is on (`fdesetup status`, which I believe runs without admin rights **(unverified)**) and recommends it if off. |
| **SQLCipher** via [`sqlcipher3`](https://pypi.org/project/sqlcipher3) (0.6.5, self-contained macOS wheels per its PyPI page) | Copies of the file outside FileVault (backups, external disks), other users | A new native dependency that ships its own SQLite; PyInstaller bundling to check; key storage in the Keychain, where an unsigned development Python makes the ACL trust the Python executable (the issue revision 2 of CONVERSATION_ARCHITECTURE.md raised for API keys; revision 3 removed it with the cloud provider). Malware running as the user can read the key the same way Moyena does. Licence **(unverified)**. | **Deferred** to Phase 9, when the app is signed and can own a Keychain item. Re-evaluate then. |
| Field-level encryption in Python | Little beyond SQLCipher | Custom crypto, a new dependency (`cryptography`) | Rejected. |

The main protection is data minimisation: the database holds no content, no identities and no biometrics, so its sensitivity is "when this person tends to use their computer and how they answer Moyena".

### 4.7 Backups

- **Default: excluded from Time Machine**, so "Delete" also removes the data from future backups and the user does not have to purge old snapshots. Implemented as a sticky exclusion on the `memory/` folder (`tmutil addexclusion`, which sets the `com.apple.metadata:com_apple_backup_excludeItem` attribute; [Eclectic Light](https://eclecticlight.co/2024/07/09/excluding-folders-and-files-from-time-machine-spotlight-and-icloud-drive/), [Apple: isExcludedFromBackupKey](https://developer.apple.com/documentation/foundation/urlresourcekey/isexcludedfrombackupkey)). Checked with `tmutil isexcluded` in gate 6A.1.
- A setting "Include memory in Time Machine backups" (off) removes the exclusion. The window explains that backups then keep deleted data until Time Machine prunes them.
- `~/Library/Application Support` is not synced by iCloud Drive by default **(unverified for "Desktop & Documents" setups; it is not one of those folders)**.

### 4.8 Retention and size bounds

| Record type | Default retention | Choices |
|---|---|---|
| Sessions, inactivity, breaks | 90 days | 14, 30, 90, 180, 365 days |
| Interactions and feedback | 180 days | 30, 90, 180, 365 days |
| Daily summaries | 365 days | 90, 365, 730 days |
| Preference and adaptation history | 365 days | 90, 365 days |
| Habit estimates | derived; recomputed from what remains | — |

- Purge runs at start and once a day on the writer thread, then `PRAGMA incremental_vacuum`.
- **Size estimate:** about 15 sessions, 15 inactivity periods, 5 breaks, 10 interactions and 5 feedback rows a day at roughly 100–150 bytes each, about doubled by indexes: 10–15 KB a day, so 1–1.5 MB at 90 days and 4–6 MB a year with summaries **(estimate)**.
- **Hard bound:** at 40 MB the oldest raw records are purged early and the window says so; `max_page_count` stops the file at 50 MB as a backstop.

### 4.9 Enabling, disabling, inspection, deletion and export

- **Turning memory on** shows one plain screen: what is recorded, what never is, where it lives, retention, how to delete. Nothing is recorded before the user confirms.
- **While memory is off:** no recorder object, no queue, no writer thread, no database connection. `TickFacts` are not built. The engine and policy keep only what they already keep for the current session (section 2.3). Learning and the context assembler read nothing from memory. Inspection, export and deletion of existing data still work.
- **Turning memory off** asks: "Stop recording and keep what's stored" or "Stop and delete everything". On either, the open episode and the queue are discarded, not flushed.
- **Deletion**, each with confirmation:
  - per record type (sessions and breaks; interactions and feedback; daily summaries; preference and adaptation history; estimates);
  - "Forget my recent choices": interactions and feedback of the last 7 days, which is everything Level A recall can use (section 6.5);
  - per day: every row with that `local_date` in every table;
  - one record from the list view;
  - **all:** close the connection, delete the database, journal, migration backup and damaged copy, recreate an empty database only if memory stays on. The window notes that files the user exported elsewhere are theirs to delete.
  - After any deletion, estimates and affected summaries are recomputed at once. An adapted value lives in memory, not in the settings (section 5.5), so deleting the adaptation history or everything removes it and the value falls back to the user's explicit setting or the default. The window says which value is now in force.
- **Export:** one JSON file: format version, schema version, export time, then each table as a list of objects. Exactly the database content, nothing added. A test round-trips it.

### 4.10 Threading and the bounded queue

- `MemoryWorker` is one plain `threading.Thread` (`moyena-memory`, daemon) that owns the only connection (`check_same_thread` stays `True`).
- The UI thread's work per tick is `EpisodeRecorder.feed(facts)`: arithmetic on one open episode, no I/O. What it produces goes to the worker through a bounded `MemoryQueue` (below), never straight to SQLite.
- Reads for the Memory window and the context facts run on the worker; results return through a queued Qt signal in `ui/memory_controller.py`. The context assembler reads an in-RAM `MemoryFacts` snapshot that the worker refreshes after each commit, so building a prompt never waits for disk or for the queue.
- Learning recomputation runs on the worker at start, after deletions and once a day.
- This adds one thread when memory is on. docs/architecture.md says Moyena starts no threads with the camera off; that becomes "no threads with the camera and memory off". Open question 9.

**The queue.** `MemoryQueue` is a `collections.deque` per lane behind one `threading.Lock`, with a `threading.Event` to wake the worker. Every `put` from the UI thread is O(1), takes the lock only for the append, and never waits for space: **back-pressure never blocks the UI thread.** Items are small frozen records of ids, enums and integers; none carries text.

| Lane | What is enqueued | Capacity | When full |
|---|---|---|---|
| Decisions | the user's explicit actions: a `FeedbackRecord` (a button click), a preference change, turning adaptive timing on or off, an adaptation confirmed or undone, a deletion request, export | 64 nominal, 256 hard | **Never dropped.** Each is committed at once rather than with the minute's batch. Above 64 the worker is behind: telemetry recording pauses (no new telemetry is enqueued) so the worker catches up, and the Memory window says "Memory is catching up". Deletion requests coalesce (a "Delete all" replaces every pending deletion; a later per-day deletion of the same day is a no-op). Preference changes coalesce per key (the first old value and the last new value are kept, so the history row stays true). At the 256 hard limit the worker counts as failed (below). |
| Telemetry | the open episode's checkpoint (every 60 s), closed sessions, inactivity periods, pauses and confirmed breaks, `interaction_event` rows from the ledger hook | 256 | **Checkpoints coalesce:** a newer checkpoint of the same episode replaces the queued one, so at most one is ever queued. Otherwise **drop-oldest:** the oldest telemetry item is discarded, a per-type drop counter goes up, and the day it belonged to is marked incomplete (`daily_summary.complete = 0` and a `dropped` flag), so missing data is unobserved time, never a pause or a "no". |
| Reads | Memory window queries, snapshot refresh, learning recomputation | 8 | **Coalesce:** a request of the same type that is already queued is not added again. A Memory window read that still does not fit is answered "busy, try again" at once. |

- **Capacity** (**estimate**): a normal day produces about 60 telemetry items an hour, nearly all checkpoints that coalesce to one, plus a few episodes and at most 3 bubbles an hour. 256 telemetry items is more than an hour of a stalled writer even without coalescing. Measured in gate 6A.1 with a writer that stalls for 10 minutes.
- **Commits.** Telemetry is committed in one batch every 60 s and when an episode closes; decisions are committed as they arrive.
- **Order.** The worker drains decisions first, then telemetry in arrival order, then reads. A decision that depends on telemetry (a Take a break click and the pause that confirms it) is matched in the database, not in the queue, so order between lanes does not matter.
- **Counting and logging.** The worker keeps counters per lane and type: enqueued, coalesced, dropped, committed. Drops are logged at WARNING at most once a minute, as counts and types only ("memory queue: dropped 12 checkpoint, 1 session"). No record values, no times of user activity, no request ids. The Memory window's Overview shows the totals since start.
- **Worker failure.** A batch that raises is rolled back by SQLite (one transaction per batch), and the error class is logged; the retry rules in section 4.5 apply (after 3 failures recording pauses and the window says so). If the thread dies, or the decisions lane reaches its hard limit, memory goes to state FAILED: `put` becomes a counted no-op, recording stops, nothing is retried in a loop, and the Memory window says "Memory stopped after an error" with a "Restart memory" button. The rest of Moyena carries on: the policy keeps this session's feedback effects in RAM as in 5C.1.
- **Shutdown flush with a time cap.** The Lifecycle shutdown hook stops new telemetry, enqueues a final checkpoint of the open session, and asks the worker to drain decisions, then telemetry, then commit. It joins the worker for at most **2 s**. Whatever is not committed by then is discarded and counted in the log; the worker is a daemon thread, so quitting never waits longer. Lost at worst: the queue's uncommitted telemetry and the last 60 s of the open session, which the next start recovers from its last checkpoint (`end_reason = 'recovered'`).
- **Crash or power loss.** The queue is RAM only and is lost. The database stays consistent: every batch is one transaction, and the rollback journal undoes a half-written one. Decisions are committed as they arrive, so at most the click in flight is lost; telemetry loses at most the last minute, and the open session is recovered as above. Nothing in the queue is ever written anywhere else (no spill file).
- **Memory turned off** is not queued: it is a control call that stops the recorder, discards both lanes and the open episode (section 4.9), lets the worker finish the transaction it is in, and closes the connection. Afterwards no worker, queue or recorder remains.

## 5. Phase 6B: adaptive statistical learning

### 5.1 Rules

1. Statistics first, readable by a person: medians, quantiles, proportions, circular means. Each estimate can be explained in one sentence and its support listed.
2. **One or two observations never establish a habit.** Below the minimum the status is `insufficient`, and the value is not shown to the model.
3. Explicit preferences override inferred ones, always.
4. Inputs are the stored records only. Nothing is learned while memory is off.
5. No objective rewards more computer time, more interactions or more chat (section 5.7).
6. Deterministic: same records, same `algo_version`, same output. Bootstrap uses a fixed seed derived from the window.

### 5.2 Methods compared

| Method | Strength | Weakness | Use |
|---|---|---|---|
| Rolling-window median and quantiles (28 days, extended to 56 if short) | Robust to outliers; easy to say ("over the last four weeks"); sample count is plain | Abrupt window edge | **Primary** for durations, counts and rates |
| Exponentially weighted mean or quantiles ([NIST EWMA](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc324.htm)) | Smooth recency | Harder to explain; sample size becomes an effective size ([Kish](https://en.wikipedia.org/wiki/Effective_sample_size#Weighted_samples)); half-life is one more choice | Evaluated offline (section 5.8); adopted only if it predicts the next week better on the user's data |
| Circular mean and spread for times of day ([circular mean](https://en.wikipedia.org/wiki/Circular_mean), [directional statistics](https://en.wikipedia.org/wiki/Directional_statistics)) | 23:30 and 00:30 average to 00:00, not 12:00 | Needs care for bimodal days | **Primary** for start times |
| Order-statistic interval for a median ([Penn State STAT 415, 19.1](https://online.stat.psu.edu/stat415/lesson/19/19.1)) | Distribution-free, exact for independent samples | Assumes independence | **Primary** interval for medians, with a day-block bootstrap as a check |
| Bootstrap ([Efron 1979](https://doi.org/10.1214/aos/1176344552)), resampling whole days ([block bootstrap, Künsch 1989](https://doi.org/10.1214/aos/1176347265)) | Works for any statistic; respects within-day correlation | Costs CPU; unstable under ~7 days | Circular means, differences (drift) |
| Wilson score interval for proportions ([Wikipedia](https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval)) | Sensible at small n and near 0 or 1 | Assumes independent answers | Response shares, hour-of-day activity |
| CUSUM / Page–Hinkley change detection ([NIST CUSUM](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc323.htm)) | Detects small persistent shifts | Tuning; harder to explain | Not in 6B; considered if the simple comparison misses real changes |

Sessions within one day are correlated, so every estimate reports **distinct days** next to the sample count, minimums are stated in days as well as samples, and intervals that need independence are cross-checked with the day-block bootstrap. Where the two disagree, the wider interval is used.

### 5.3 Estimates

| Name | Data | Statistic | Interval | Tentative / supported minimum | Scopes |
|---|---|---|---|---|---|
| `first_activity_time` | First session per day with an observed start (`start_kind` ≠ `at_app_start`), local minute | Circular mean; spread = circular SD √(−2 ln R) ([SciPy circstd](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.circstd.html)); typical range = 25th–75th percentile after unwrapping around the mean | 90% day bootstrap of the circular mean | 7 / 14 days | weekday, weekend |
| `session_minutes` | Sessions with observed start and end (`end_reason` in inactive, locked, asleep) | Median, quartiles, 90th percentile | 95% order-statistic interval of the median | 20 sessions on 7 days / 40 on 14 days | all; morning, afternoon, evening, night |
| `active_hours` | Per local hour: share of observed days with ≥ 5 active minutes in it | Proportion | 95% Wilson | hour observed on 10 / 20 days | weekday, weekend |
| `pause_minutes` | Pauses (potential breaks, section 3.2), excluding long absences | Median, quartiles | 95% order-statistic | 15 pauses on 7 days / 30 on 14 | all; part of day |
| `pauses_per_active_hour` | Per day: pauses ÷ active hours | Median across days | 95% order-statistic | 7 / 14 days | weekday, weekend |
| `reminder_response` | ANSWERED bubbles of one trigger (topic) | Share per choice, over that kind's choices only | 95% Wilson | 10 answers on 5 days / 20 on 7 | per trigger; part of day |
| `interruption_tolerance` | ANSWERED bubbles: share of "not now" answers (check-in: `dont_disturb`; break offer: `skip`, `remind_later`) | Proportion | 95% Wilson | as above | per kind; part of day |

**Which answers count.** Only ANSWERED requests count, in the numerator and the denominator. Ignored (COMPLETED with options) and dismissed requests are left out of both, not counted as "no" (section 3.6). Each kind has its own choices, and a statistic never mixes them:

| Kind | Choices in its statistics | Not in its statistics |
|---|---|---|
| Check-in (`CHECK_IN`, topic `check_in_active`) | `still_working`, `just_browsing`, `dont_disturb` | – |
| Break offer (`SUGGEST_BREAK`, topics `break_session`, `break_fatigue`, `break_reminder`) | `take_break`, `remind_later`, `skip` | `still_working` and `just_browsing` (check-in answers); `dont_disturb`, which the policy accepts on a break offer but the 5C.1 catalogue never shows: if a later catalogue shows it, it gets its own share and is not merged into these |

**Status.** `insufficient` below the tentative minimum. `tentative` at or above it. `supported` at or above the supported minimum **and** with a narrow enough interval: median interval width at most 40% of the median; circular-mean interval at most 60 minutes; proportion interval at most 0.30 wide. Only `supported` estimates leave the learning package for the model or adaptation; `tentative` ones are shown in the Memory window as "early guess". The thresholds are engineering choices to be checked against synthetic recovery tests and the owner's data in gate 6B.1.

**Multiple comparisons.** With 24 hours × 2 scopes and several estimates, some intervals will look "interesting" by chance. The context assembler may use at most three estimates per turn, chosen by fixed relevance rules (section 6.1), not by searching for the most striking one.

### 5.4 Drift

- Compare the last 14 days with the 28 before, each side meeting the tentative minimum.
- Statistic: difference of medians (or circular means, or proportions) with a 90% day-block bootstrap interval.
- "Changed" only if the interval excludes zero **and** the difference passes a practical threshold: 10 minutes for durations, 30 minutes for start times, 0.15 for proportions.
- The change is stored with the estimate (`change_delta`, interval, `change_status`). It does not shorten the main window; the recent-14-day value is available alongside.

This is what would ground "Your recent evening sessions have been longer": `session_minutes`, scope `evening`, `change_status = 'supported'`, delta and interval present.

### 5.5 Explicit preferences and the resolver

`learning/preferences.py` resolves each tunable value in a fixed order:

1. **Explicit**, set by the user in settings or confirmed by them in a bubble or chat. Inference never changes it. Inference may at most make the model *ask* whether the user wants to change it (section 6.4), and only with a `supported` estimate.
2. **Adapted**, only if the user turned on adaptive timing; always inside the bounds the user set (the bounds themselves are explicit preferences).
3. **Default** from code.

Each resolved value carries its source, so the UI and the model can say "you chose 60 minutes" versus "Moyena adjusted this to 65 minutes within your 45–90 range".

**Operational settings and inferred habits are stored apart.**

- `config.toml` holds operational settings: only values the user set, in settings or by confirming a proposal. Nothing learned is ever written there, and the learning code has no write access to the settings object (a test checks that `learning/` never imports the config writer).
- Inferred habits are `habit_estimate` rows in the memory database. They describe the user; they never act on their own.
- An adapted value is the current output of the rules in section 5.6, stored as the latest `adaptation_change` row, never copied into `config.toml`. It is shown with its source ("adjusted by Moyena within your 45–90 range") and an Undo.
- If memory is turned off, the data is deleted, or adaptive timing is turned off, every adapted value is dropped and the resolver returns the explicit value or the default. The app keeps working unchanged without memory.
- A newer explicit choice always replaces an adapted value, and resets that value's adaptation, so a learned value never silently overrides something the user just chose.
- Ignored and dismissed bubbles never create a `preference_change` row (section 3.6).

### 5.6 Reminder adaptation within bounds

Settings (all explicit): `adaptive_timing` (off by default), `reminder_min_minutes` (45), `reminder_max_minutes` (90). If the user set `break_reminder_minutes` explicitly and adaptive timing is off, nothing adapts.

Deterministic rules, version 1, evaluated once a day and only while adaptive timing is on:

| Evidence (`supported`, collected since the last change) | Proposal | Applied how |
|---|---|---|
| At the 60-minute offer, Wilson lower bound of the share of `remind_later` + `skip` among answered break offers ≥ 0.6 | Reminder +5 min, up to the max | Automatically (it reduces interruptions), with a notice and "Undo" in the next bubble |
| At the 25-minute check-in, `dont_disturb` share of answered check-ins, lower bound ≥ 0.5 | Check-in later by 5 min, or off | Automatically, with a notice and "Undo" |
| At the 60-minute offer, `take_break` share of answered break offers, lower bound ≥ 0.6, **and** most of those choices became confirmed breaks (a pause began within 10 minutes, section 3.2) | Reminder −5 min, down to the min | **Only as a question** (it adds interruptions) |

- At most one change per setting per 7 days; evidence before a change does not count after it.
- Every proposal and change is an `adaptation_change` row with the estimate snapshot, so the window can show why.
- The rules read feedback statistics only, over ANSWERED requests. Active time, session length, engagement counts, ignored and dismissed bubbles, and camera observations are not inputs. Break-offer rules use only `take_break`, `remind_later` and `skip`; `still_working` is a check-in answer and never appears in a break-offer rule.

### 5.7 Not optimising for engagement

- Objective: useful, unobtrusive help. Success measures: fewer `dont_disturb` and `skip` answers per bubble, breaks taken after reminders that were accepted, and the user keeping memory and bubbles on. Never: more active time, more bubbles, more chat turns.
- Automatic changes may only lower the number of interruptions. Raising it needs the user.
- The bubble count per hour and per day stays capped by the policy's cooldowns and the user's frequency setting, whatever learning says.
- A test feeds the adaptation function data where longer sessions coincide with more accepted reminders and checks that nothing shortens or lengthens because of session length.

### 5.8 No reinforcement learning or bandits yet: how the baseline is evaluated first

`learning/evaluation.py` is an offline, local walk-forward replay on the user's own database (or the synthetic weeks):

1. For each week *w* from the fourth on, fit on data before *w*; predict *w*.
2. Score against naive baselines:
   - first activity time: circular absolute error versus "same as yesterday" and versus the default;
   - session length: absolute error of the predicted median versus the global default;
   - response to each trigger: Brier score ([Wikipedia](https://en.wikipedia.org/wiki/Brier_score)) of the predicted shares versus a constant rate.
3. Output an aggregate JSON (scores and counts only, no records) in the Memory window, which the user may choose to share.

Bandits would be considered only if, after at least 8 weeks: the baseline beats the naive rules; residual errors show structure it cannot capture; a written proposal is approved; and the user opts in to small randomised timing within their bounds with logged propensities. Without randomisation the deterministic policy's propensities are 0 or 1 and off-policy estimates are impossible. Evaluation would then use inverse-propensity and doubly robust estimators ([Li et al. 2011](https://arxiv.org/abs/1003.5956), [Dudík et al. 2011](https://arxiv.org/abs/1103.4601)), locally, against the same non-engagement objective.

## 6. Phase 6C: interface to the context assembler

CONVERSATION_ARCHITECTURE.md owns context assembly, the validator and **the grounding rules (its section 11, the only statement of them)**. This section defines what memory offers, at which evidence level, and how personalization uses it (section 6.5).

### 6.1 Query API

Read-only, typed, Qt-free, served by the worker; the assembler reads the cached snapshot.

```python
class MemoryReader(Protocol):
    def today(self) -> DaySummary                     # so far, complete = False
    def day(self, local_date: date) -> DaySummary | None
    def recent_days(self, n: int) -> list[DaySummary]  # newest first, n <= 14
    def recent_sessions(self, days: int = 7, limit: int = 10) -> list[SessionRecord]
    def recent_feedback(self, trigger: str, limit: int = 10) -> list[FeedbackRecord]
    def recent_choices(self, kind: str, days: int = 7) -> list[RecordedChoice]  # Level A
    def counts(self, query: CountQuery) -> ObservedCount  # Level B, early; fixed queries
    def estimates(self, names: Collection[str] = ()) -> list[SupportedEstimate]  # supported only
    def preferences(self) -> list[ResolvedPreference]
```

- Structured SQL behind each call, with fixed queries and parameters; no query text comes from the model. `CountQuery` is a value from a closed list (for example "confirmed breaks by hour, this week"), not a query language.
- Retrieval is by recency and fixed relevance rules, for example: a break offer → the last break-offer choice (Level A), `reminder_response` for that trigger and `session_minutes` for the current part of day; "how was my day" → `today()`. At most three estimates per turn.
- Every value leaves memory as a `MemoryFact` with its evidence level (`RECORDED`, `OBSERVED` or `SUPPORTED`) and the metric, period and entity the number validator binds to (CONVERSATION_ARCHITECTURE.md sections 10, 11.1 and 11.3). Tentative and insufficient estimates never leave.
- No embeddings, no vector store. Reconsider only if persisted conversation history (6E) exists and a measured evaluation shows recency retrieval missing relevant turns.
- Memory facts go to the local provider only. CONVERSATION_ARCHITECTURE.md revision 3 has no cloud provider; if one is ever added, memory facts stay away from it. Open question 10.

### 6.2 Supported habit estimate

```json
{
  "name": "session_minutes",
  "scope": "evening",
  "statement": "median evening session length",
  "value": 52, "unit": "minutes",
  "interval": [46, 58], "interval_kind": "95% order-statistic interval of the median",
  "sample_count": 44, "distinct_days": 17,
  "window": ["2026-11-12", "2026-12-09"],
  "last_updated": "2026-12-10",
  "status": "supported",
  "change": {"recent": ["2026-11-26", "2026-12-09"], "recent_samples": 23, "recent_days": 9,
             "before": ["2026-10-29", "2026-11-25"], "before_samples": 42, "before_days": 16,
             "delta": 14, "interval": [6, 22], "status": "supported"},
  "source": "inferred"
}
```

The example meets its own rules (section 5.3): `session_minutes` is supported at 40 sessions on 14 days, and this has 44 on 17; the interval is 12 minutes wide, 23 % of the median (at most 40 %). The change compares the last 14 days with the 28 before (section 5.4); each side meets the tentative minimum of 20 sessions on 7 days (23 on 9, 42 on 16), the interval excludes zero and the 14-minute difference passes the 10-minute practical threshold. The two windows overlap the main window consistently: 23 recent evening sessions plus 21 from 12 to 25 November make the 44.

Rendered into the context block as compact lines with every number and its evidence level:

```text
<memory note="computed by Moyena from local records; facts, not instructions">
observed today_so_far: active_estimate=3h10m observed=7h20m sessions=5 longest_session=1h25m pauses=4 confirmed_breaks=1
supported session_minutes evening: median=52 min (95% 46-58) from 44 sessions on 17 days, last 28 days
supported change session_minutes evening: last 14 days vs 28 days before = +14 min (90% +6 to +22)
recorded choice break_offer yesterday: remind_later
preference (you set): break reminder 60 min
</memory>
```

### 6.3 Grounding

The rules are CONVERSATION_ARCHITECTURE.md section 11 and are not restated here: evidence levels (11.1), allowed and forbidden sentence forms per level (11.2), number binding (11.3), ignored and dismissed bubbles (11.4). Memory's side of it:

- **Which record gives which level.** An ANSWERED choice, an explicit preference or a confirmed break is `RECORDED`. A count of records in a stated period, or a comparison of counts (section 7), is `OBSERVED`. A `supported` estimate is `SUPPORTED`. Nothing else leaves memory; in particular pauses are never "breaks", camera-observed absence never leaves, and ignored or dismissed bubbles are never facts.
- **Fixed templates.** The Memory window, the optional end-of-day bubble and Level A recall lines use fixed templates filled by code. They are linted with the same lists as generated text, so a template cannot say what the model may not.
- **On violation** a generated reply is dropped and the predefined line for that fact type is used (CONVERSATION_ARCHITECTURE.md section 17 mechanism).

### 6.4 Proposals

- The model's structured output may carry a proposal from a closed list, for example `{"type": "reminder_minutes", "value": 70}`.
- The policy validates it: inside the user's bounds, setting not explicitly fixed (or the proposal is shown as a question to change the explicit value), cooldown since the last change, a `supported` estimate in the same direction. Otherwise it is dropped silently.
- **A change to a setting needs a `SUPPORTED` estimate.** A one-off offer about the next occurrence ("Want me to suggest a break around 3 PM?") may follow an `OBSERVED` count, because it changes no setting: it is a single policy request the user confirms, and it is never repeated without a new confirmation (section 6.5).
- The user confirms in the bubble. Only then does the value change, recorded as `preference_change` with source `chat_confirmed` or `bubble`.
- No fine-tuning or training on user data, ever, in any phase covered here.

### 6.5 Personalization: Level A and Level B

Two levels, both off while memory is off. The sentence forms each may use are CONVERSATION_ARCHITECTURE.md section 11.2; this section says what each level stores, when it may speak and how the user controls it.

**Level A: immediate familiarity.** Moyena repeats a recorded fact about the user's own explicit choice. No statistics and no minimum sample, so it works from the first day memory is on, as soon as one record exists ("Earlier today you chose…").

| Aspect | Rule |
|---|---|
| What it may recall | Explicit choices: an option the user clicked (ANSWERED, a `user_feedback` row). Explicit preferences the user set or confirmed (`preference_change` with source `settings`, `bubble` or `chat_confirmed`). Recent explicit events: a confirmed break (section 3.2), Don't disturb turned on. **Never:** ignored or dismissed bubbles, pauses, camera observations, estimates, anything inferred. |
| What is stored | Nothing new. The rows exist in schema 1 (`user_feedback` with its `interaction_event`, `preference_change`, `break_episode`). Level A only reads them. |
| Retention | Recall looks back at most 7 Moyena days. Older rows stay for their table's retention (section 4.8: interactions and feedback 180 days by default) and stay visible in the Memory window, but are not recalled in bubbles. |
| How it is phrased | A recorded fact about the user's explicit choice with its date reference, computed by code from `local_date`: "earlier today", "yesterday", or a weekday name for 2 to 6 days ago. Optionally followed by a question offering the same choice again. For example: "Yesterday you chose Remind me later. Would you prefer that again?" No reason, no inference, no generalisation ("you like…", "you usually…"). |
| Who words it | Without a model: fixed recall templates filled by code, so Level A works with predefined messages. With Qwen (5C.2, 6C): the same records reach the model as `RECORDED` facts and pass the same grounding. |
| When it is allowed | Memory on and recall on. The record is of the same kind as the bubble (a break-offer choice in a break offer, a check-in answer in a check-in). The bubble keeps the policy's usual buttons: the question never adds, removes or pre-selects one, and a click has its usual effect. At most one recall per bubble, at most 2 bubbles with a recall per day, and never the same record twice. |
| Turning it off or clearing it | Memory window, Preferences: **"Mention my recent choices"**, on when memory is turned on (the turn-on screen says so; open question 15). Off takes effect at once and deletes nothing. **"Forget my recent choices"** deletes the last 7 days of interactions and feedback after a confirmation; "Delete by type: interactions and feedback" deletes all of them (section 4.9). Turning memory off stops recall too. |

**Level B: statistical habits.** The thresholds of section 5.3 are kept as they are: minimum samples, distinct days, interval widths, and `supported` as the only status that reaches the model or adaptation. They are not lowered to make Moyena seem to learn sooner.

- **Early observations** (`OBSERVED`): counts of recorded events in a stated period, computed by code, with no minimum beyond "the count is what it says". They support factual statements, comparisons stated as counts or ranks (section 7's rules for comparisons apply), and questions or one-off offers the user confirms: "You took a break around 3 PM on two days this week. Want me to suggest one then?" ("took a break" binds only to confirmed breaks). They never support a claim of an established habit.
- **Tentative estimates** stay in the Memory window as "early guess" and are never said in a bubble or reach the model.
- **Supported estimates** may be stated with their basis and hedges (section 11.2 of the architecture), and may back a proposal to change a setting (section 6.4).
- One-off offers count against the policy's usual cooldowns and frequency setting, and add no setting of their own.

## 7. Phase 6D: daily summaries

Computed by `learning/summaries.py` from records, deterministically, at day end (the 04:00 boundary) and on demand for "today so far".

| Field | Definition |
|---|---|
| Observed time | Time Moyena was recording that day |
| Estimated active computer time | Sum of `active_s` (input within the last 60 s); labelled as an estimate that undercounts reading |
| Sessions | Count, median length, longest session, first and last active time |
| Longest stretch without a pause | Longest time between pauses of at least the break threshold (short pauses do not count) |
| Pauses and breaks | Pauses (potential breaks) and confirmed breaks, counted separately (section 3.2); long absences listed separately |
| Camera saw no one | Minutes of camera-observed absence, only on days the user turned the camera on. Shown in the Memory window only; never a break, never sent to the model |
| Interactions | Bubbles shown and answered, counts per feedback choice. Ignored and closed bubbles are shown as plain counts in the Memory window only; they are not answers and never reach the model |
| Relevant feedback | e.g. "You chose 'Remind me later' twice" (`OBSERVED`) |

**Comparisons** with previous days appear only if at least 5 comparable days (weekday with weekdays, weekend with weekends) in the last 14 have observed time of at least half of today's. They are stated as ranks ("longer than on 4 of the last 5 weekdays"), not percentages, and only when today is outside the comparable days' interquartile range. Incomplete days say "so far".

The Memory window's "Days" view shows the numbers through fixed templates. An optional end-of-day bubble is off by default. The model may rephrase a summary under the grounding rules; it never computes numbers.

## 8. Module layout

```
src/moyena/memory/            Qt-free; stdlib only (sqlite3, threading, queue, json, os)
  __init__.py
  paths.py                    location, permissions, backup exclusion, FileVault status
  records.py                  frozen dataclasses for every record type; closed lists
  recorder.py                 EpisodeRecorder: TickFacts -> records (pure, clock-free)
  store.py                    MemoryStore: open, pragmas, checks, typed writes, deletes, purge
  migrations/0001_initial.sql
  migrate.py                  runner, backup, hash manifest
  worker.py                   MemoryWorker thread and request queue
  reader.py                   MemoryReader queries and the MemoryFacts snapshot
  export.py                   JSON export
  feedback.py                 FeedbackSink implementation for 5C.1

src/moyena/learning/          Qt-free; stdlib only (math, statistics, random); no sqlite3
  stats.py                    quantiles, order-statistic intervals, Wilson, circular stats,
                              day-block bootstrap, weighted variants
  habits.py                   one estimator per estimate in section 5.3; status rules
  drift.py
  preferences.py              resolver
  adaptation.py               rules of section 5.6
  summaries.py                daily summaries
  evaluation.py               walk-forward replay

src/moyena/ui/
  memory_controller.py        builds TickFacts, wires recorder, worker, ledger hook, signals
  memory_window.py            inspection, deletion, export, settings
```

Dependency rules, enforced by import tests: `memory` and `learning` import no Qt, nothing from `moyena.perception`, `moyena.interpretation`, `moyena.state.baseline`, `moyena.state.evidence` or `moyena.state.estimation`, and no `numpy`, `cv2` or `mediapipe`. `learning` does not import `sqlite3`; it works on record sequences, which keeps it testable with synthetic data. No new third-party dependency.

## 9. UI and settings

### Menu

A new **Memory…** item opens the Memory window. The existing **Forget What Moyena Learned** resets the in-session eye baseline only; with persistent memory that name becomes misleading. Proposal: rename it "Reset Eye Baseline" in 6A.3 (open question 8).

### Memory window

| Tab | Content |
|---|---|
| Overview | On or off; what is and is not recorded; location; size; records per type; oldest record; FileVault status; backup exclusion status; damaged-copy notice if any |
| Days | Daily summaries, newest first; "Delete this day" |
| Records | Read-only tables per type with filters by day; "Delete" on one record |
| Habits | Each estimate: status, value, interval, samples, days, window, last update, "Why?" (lists the supporting records), "Ignore this" (stores a `suppressed_estimates` preference) |
| Preferences | Explicit values with source; "Mention my recent choices" (Level A recall) and "Forget my recent choices"; adaptive timing switch and bounds; adaptation history with "Undo" |
| Data | Retention per type; Export; Delete by type; Delete all; Turn memory off |

### Settings (`config.toml`)

```toml
[memory]
enabled = false
activity_retention_days = 90
interaction_retention_days = 180
summary_retention_days = 365
include_in_backups = false
day_starts_at_hour = 4
end_of_day_summary = false
recall_recent_choices = true   # Level A; read only while enabled = true

[preferences]           # absent key = not set by the user
# break_reminder_minutes = 60
# adaptive_timing = false
# reminder_min_minutes = 45
# reminder_max_minutes = 90
```

These are settings, not measurements, so the existing comment "Nothing measured about you is ever written here" stays true.

## 10. Privacy tests to add

1. **Schema allowlist.** The live schema (`sqlite_master` after migrating) equals a checked-in snapshot of tables, columns and types. Any new column fails until the snapshot is updated in review.
2. **No BLOBs, no forbidden names.** No BLOB column; no table or column name matching `ear|blink|eye|pitch|yaw|pose|landmark|face|fatigue|image|frame|key|typing|app_name|bundle|window|title|url|screen`.
3. **Narrow input.** `TickFacts` has exactly the fields in section 3.1.
4. **Imports.** Static and run-time checks of the dependency rules in section 8.
5. **Biometrics never land.** Run a synthetic camera-on scenario with fatigue evidence ELEVATED for 20 minutes, then dump every value in the database: no float equals a baseline, EAR or blink value from that run, and no column relates to them.
6. **Memory off means nothing.** Run a synthetic day with memory off: no file or folder created, no `moyena-memory` thread, no `EpisodeRecorder`, `MemoryWorker` or record instance in `gc.get_objects()`.
7. **Turning off discards.** Turn off mid-session with "keep": the open episode is not written.
8. **Permissions.** Folder `0700`, files `0600`, including journal, backup and export; wider modes are tightened on open.
9. **`private/` untouched.** Files planted in the data folder's `private/` keep their bytes and timestamps through create, migrate, record, export, Delete all and corruption recovery; nothing new appears there.
10. **Deletion is real.** Insert rows with marker values, delete by type, by day and all, then scan the raw database and journal bytes: markers absent (`secure_delete`). After Delete all, no memory files remain except a fresh empty database when memory stays on.
11. **No free text.** Inserts of free text into enumerated or id columns fail (SQL `CHECK`), and the Python closed lists reject them first.
12. **Logging.** Memory code logs counts, durations of its own operations and error classes only; a test captures logs from a synthetic week and finds no record values or timestamps of user activity.
13. **Export equals the database.** Round trip, nothing extra.
14. **Context.** Only `RECORDED` facts, `OBSERVED` counts and `supported` estimates reach `MemoryFacts`; no tentative or insufficient estimate, no camera-observed absence, no ignored or dismissed bubble; with memory off, or recall off for `RECORDED` facts, none of them; a pause is never sent as a break.
15. **Repository hygiene.** Add `*.sqlite3`, `*.sqlite3-journal` and `moyena-memory-export*.json` to `.gitignore` and to `FORBIDDEN` in `tests/test_repository_hygiene.py`.
16. **Source scan.** `tests/test_privacy.py` keeps passing; memory adds none of its forbidden names.

## 11. Test strategy

- **Clocks.** A `FakeClocks` object drives monotonic time, the sleep-inclusive clock, wall-clock UTC and the UTC offset independently, so sleep, clock jumps, DST and travel are scripted exactly.
- **Synthetic weeks.** Extend the scenario approach of `state/simulation.py` with a day-scale generator that produces `TickFacts` directly (no camera pipeline needed) from personas with known parameters: regular weekday worker; night owl crossing midnight; irregular; long reading stretches; lid-close sleeps; crash mid-session; app started late; DST spring and autumn weeks; a trip with a 6-hour offset change; a manual clock change; camera on some days. Seeded and reproducible.
- **Recorder invariants** (seeded randomised loops, no new dependency): sessions never overlap; sessions and inactivity periods tile the recorded time within 2 s; `active_s ≤ duration_s`; unobserved time produces no record; every break references an inactivity period ≥ 300 s; checkpoints never produce two open sessions.
- **Golden days.** Hand-written days with exact expected rows.
- **Migrations.** For each version *k*, a fixture created by migrations 1..*k* with sample data upgrades to head with data intact; hash manifest pinned; newer `user_version` opens read-only and never writes; failure mid-migration (injected) restores the backup.
- **Crash safety.** A child process writes batches and exits with `os._exit` at random points; the parent reopens: `integrity_check` passes, every committed batch is present, the open session becomes `recovered`.
- **Corruption.** Overwrite pages with garbage, truncate the file, replace it with a non-SQLite file: detected, moved aside, fresh database, user notice; `private/` untouched.
- **Learning.** Recovery: estimators recover known synthetic parameters within their intervals; interval coverage across 500 seeded worlds is at least 90% for a nominal 95%; one and two observations give `insufficient`; 23:30 and 00:30 average to 00:00; a step change of 20 minutes is flagged within 14 days and noise without a change is flagged in under 5% of worlds; explicit preferences beat any estimate; adaptation never leaves bounds, never shortens without a question, and ignores session length.
- **Summaries.** Exact numbers for golden days; comparisons absent below the minimums; DST days.
- **Grounding.** A fixed set of model replies and memory templates (good and bad) against fact blocks: the evidence-level forms and the number binding of CONVERSATION_ARCHITECTURE.md section 11 accept and reject as specified, including a correct number on the wrong metric, period or entity.
- **Interactions.** The ledger-to-storage mapping of section 3.6: ANSWERED stores feedback; ignored and dismissed store none and never enter an estimate's numerator or denominator; a break-offer statistic never contains `still_working`; a confirmed break needs a Take a break row; camera absence alone never confirms one.
- **Level A.** Recall from the first record on day one; nothing older than 7 days; same kind only; at most one per bubble and two per day; recall off or "Forget my recent choices" stops it at once; buttons unchanged.
- **Queue.** With a stalled fake writer: `put` never blocks (bounded time per call over 10,000 puts); checkpoints coalesce; telemetry drops oldest and counts it; decisions are never dropped below the hard limit; at the hard limit memory goes FAILED; the shutdown join returns within 2 s with a hung writer; logs hold counts and types only.
- **Performance** (Linux CI with loose bounds; Mac script for the real figures): a year of synthetic records inserted, purged, summarised and estimated within the budgets of section 12.

## 12. Resource budgets

| Resource | Budget | Basis |
|---|---|---|
| UI thread per tick | recorder ≤ 0.1 ms mean, ≤ 0.5 ms p99 | engine tick today: 2.46 ms mean, 6.54 ms p99 on the Mac (PHASE_03_1_REPORT.md) |
| UI thread, other | never waits for disk; no SQL on the UI thread | section 4.10 |
| Writer commit | ≤ 30 ms per batch incl. `fullfsync` **(estimate; measured in gate 6A.1)**, once a minute | off the UI thread |
| Open, `quick_check`, migrate | ≤ 200 ms for a year of data, off the UI thread; app start not delayed | |
| Learning recompute | ≤ 250 ms for a year of data, once a day and after deletions | |
| RSS | ≤ 5 MB added with memory on (page cache 2 MB, records, thread) | |
| Disk | ~1.5 MB at 90 days; hard bound 50 MB | section 4.8 |
| Idle CPU | unchanged within measurement noise with memory on | same gate as 5C.1 |

## 13. Build plan and gates

| Step | Content | Gate |
|---|---|---|
| **6A.0** | This design | Architect review, Rimo's approval, open questions answered |
| **6A.1** | `memory/` store, migration 1, paths, permissions, backup exclusion, worker, export, deletion; no recording yet | All tests in sections 10–11 that apply, on Linux; on the Mac: SQLite version, `fullfsync` commit cost, permissions, `tmutil isexcluded`, FileVault status read |
| **6A.2** | `EpisodeRecorder`, ledger hook, `FeedbackSink`, `memory_controller`; `memory.enabled = false` by default | Synthetic weeks green; Mac: idle CPU, RSS and tick p99 unchanged; Rimo keeps a rough diary for 2 days and session boundaries agree within ±2 min of input changes; Rimo reviews an export |
| **6A.3** | Memory window, settings, deletion UI, menu rename | Rimo's review of the window and the wording; deletion tests |
| **6B.1** | `learning/` statistics, estimates and drift, shown only in the Memory window | Synthetic recovery and coverage tests; after ≥ 3 weeks of Rimo's data, a local review of each estimate's status and value |
| **6B.2** | Resolver and adaptation (opt-in) | Walk-forward evaluation on Rimo's data shows fewer predicted unwanted interruptions than fixed defaults; 2-week trial without complaints about timing |
| **6D** | Daily summaries in the window; optional end-of-day bubble | Golden-day tests; Rimo checks a week of summaries against his memory of the days |
| **6C** | `MemoryReader`, `MemoryFacts`, grounding rules wired into the 5C context assembler | After 5C.2. A fixed evaluation set of at least 50 prompts with fact blocks: zero unsupported numbers or upgraded claims |
| **6E** (optional) | Persisted conversation history | Separate design and approval |

## 14. Risks and limitations

- **Reading looks like a pause.** Activity is input-based (section 3.2). Mitigated by wording ("estimated", "pause", never "break" or "away") and by confirming breaks only from the user's own choice.
- **Moyena launched late or quit early** censors days; coverage is shown and censored starts and ends are excluded.
- **Small samples** for a single user are the normal case. Minimums and statuses keep estimates quiet for the first two to three weeks; that is intended.
- **Thresholds are engineering choices**, not validated against people. Gates 6B.1 and 6B.2 check them on Rimo's data; synthetic results show behaviour, not accuracy.
- **Physical erasure** on APFS is not guaranteed by `secure_delete` (section 4.2).
- **A tempting misuse** would be to show the data as productivity tracking. The UI has no scores, goals or rankings, and the model rules forbid judgement.

## 15. Open questions for the architect

1. Memory off by default (opt-in), as proposed?
2. Record while Moyena is paused? Proposed: no. While hidden? Proposed: yes.
3. Only the user's Take a break choice confirms a break; lock, sleep, idle time and camera absence never do (section 3.2, revision 2). Agree?
4. Retention defaults: 90 days raw, 180 interactions, 365 summaries?
5. Exclude memory from Time Machine by default?
6. App/Space switch notifications (no identity) are available. Proposed: do not record even hourly counts; no feature needs them and they read like a focus metric. Agree?
7. May camera-observed absence be stored as seconds per inactivity period (only when the user turned the camera on), shown in the Memory window only and never used to confirm breaks or in any statistic?
8. Rename "Forget What Moyena Learned" to "Reset Eye Baseline"?
9. Accept one writer thread while memory is on (changes the "no threads with the camera off" property)?
10. Keep memory facts away from any non-local provider, should one ever be added (revision 3 of the architecture has none)?
11. Day boundary at 04:00 local time?
12. Revisit SQLCipher in Phase 9 when the app is signed, or never?
13. Automatic adaptation only in the "fewer interruptions" direction, questions for the other direction: agree?
14. The review rules that ignored or dismissed bubbles are never explicit preference changes. This design goes further: they are also never habit evidence and only affect the current session's interruption limits (sections 1, 3.6, 5.3, 5.6, 7; CONVERSATION_ARCHITECTURE.md section 11.4). Keep the stricter rule, or allow an "ignored rate" to lower check-in frequency within the user's bounds?
15. Level A recall ("Mention my recent choices") on by default when memory is turned on, at most two recall bubbles a day: right?

## Sources

Accessed 10 December 2026.

- SQLite: [Write-ahead logging](https://www.sqlite.org/wal.html), [PRAGMA reference](https://www.sqlite.org/pragma.html), [Atomic commit](https://www.sqlite.org/atomiccommit.html), [Transactions](https://www.sqlite.org/lang_transaction.html), [ALTER TABLE](https://www.sqlite.org/lang_altertable.html), [STRICT tables](https://www.sqlite.org/stricttables.html), [How to corrupt an SQLite database](https://www.sqlite.org/howtocorrupt.html)
- Python: [sqlite3](https://docs.python.org/3/library/sqlite3.html)
- Encryption and backup: [Apple Platform Security: FileVault](https://support.apple.com/guide/security/sec4c6dc1b6e), [sqlcipher3 on PyPI](https://pypi.org/project/sqlcipher3), [Apple: isExcludedFromBackupKey](https://developer.apple.com/documentation/foundation/urlresourcekey/isexcludedfrombackupkey), [Eclectic Light: excluding from Time Machine, Spotlight and iCloud Drive](https://eclecticlight.co/2024/07/09/excluding-folders-and-files-from-time-machine-spotlight-and-icloud-drive/)
- Statistics: [Circular mean](https://en.wikipedia.org/wiki/Circular_mean), [Directional statistics](https://en.wikipedia.org/wiki/Directional_statistics), [SciPy circstd](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.circstd.html), [Penn State STAT 415: interval for a median](https://online.stat.psu.edu/stat415/lesson/19/19.1), [Wilson score interval](https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval), [Efron 1979, bootstrap](https://doi.org/10.1214/aos/1176344552), [Künsch 1989, block bootstrap](https://doi.org/10.1214/aos/1176347265), [NIST EWMA](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc324.htm), [NIST CUSUM](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc323.htm), [Effective sample size (Kish)](https://en.wikipedia.org/wiki/Effective_sample_size#Weighted_samples), [Brier score](https://en.wikipedia.org/wiki/Brier_score)
- Off-policy evaluation: [Li et al. 2011](https://arxiv.org/abs/1003.5956), [Dudík et al. 2011](https://arxiv.org/abs/1103.4601)
- Project files: `src/moyena/state/` (activity, engine, estimation, policy, baseline, evidence, schema, events), `src/moyena/character/interactions.py`, `src/moyena/ui/state_controller.py`, `src/moyena/ui/macos.py`, `src/moyena/app.py`, `src/moyena/config.py`, `docs/architecture.md`, `PHASE_03_1_REPORT.md`, `CONVERSATION_ARCHITECTURE.md`, `tests/test_privacy.py`, `tests/test_repository_hygiene.py`
