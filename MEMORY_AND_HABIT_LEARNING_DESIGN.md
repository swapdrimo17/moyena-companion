# Phase 6 design: memory and habit learning

Status: design only, revision 1. No code, schema, dependency or data has been added. Nothing here gets built until the architect (ChatGPT) has reviewed it and Rimo has approved it.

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
| Threads | One writer thread owns the connection. The UI thread only appends small records to a queue. |
| Learning | Interpretable statistics: rolling-window medians and quantiles, circular statistics for times of day, Wilson intervals for proportions, day-block bootstrap. Minimum sample sizes; three evidence levels. No RL, no bandits, no fine-tuning, no embeddings. |
| Preferences | Explicit preferences always win. Automatic changes may only reduce interruptions and stay within user-set bounds; anything else is a question to the user. |
| Model | Gets at most a few `supported` estimates and today's summary, every number precomputed. It may explain and propose; only the policy applies. |

## 1. Goals, non-goals and principles

### Goals

1. Remember, with the user's consent, how their computer days usually go: when they start, how long they work without a break, how breaks look, and how they answer Moyena's bubbles.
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
- **Missing is not negative.** Time Moyena was not running is unobserved, never a break. An ignored bubble is not a "no".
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
| Interaction outcomes | `InteractionLedger` (`character/interactions.py`): GREET and SUGGEST_BREAK requests with REQUESTED … DISPLAYED, COMPLETED, DISMISSED, INTERRUPTED, REJECTED, EXPIRED, CANCELLED | on change | In RAM: 32 requests, 128 log entries. |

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
    mono: float                    # time.monotonic()
    wall_utc: float                # time.time()
    utc_offset_min: int            # time.localtime().tm_gmtoff // 60
    activity: str                  # "active" | "idle" | "unknown"
    computer: str                  # "available" | "locked" | "sleeping" | "unknown"
    seconds_since_input: float | None
    woke_after_s: float | None     # set on the tick that saw a wake
    camera_on: bool                # camera sensor AVAILABLE
    camera_away: bool              # camera on and presence ABSENT
    recording: bool                # memory on, app not paused (section 3.5)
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
- **Inactivity period.** Everything between two sessions while recording: seconds idle (awake, unlocked, no input), locked, asleep, and, if the camera was on, seconds of camera-confirmed absence. Activity bursts with less than 60 s of active time do not split it; they are counted as `brief_activity` (glancing at a notification is not a work session).
- **Break.** An inactivity period of at least the break threshold is a **potential** break. It becomes **confirmed** when either the user chose "Take a break" in a 5C.1 bubble and the period began within 10 minutes of that choice, or the camera was on and saw the user away for at least the threshold within the period. Lock and sleep are recorded as evidence but do not confirm on their own: a locked computer says nothing certain about where the user is (Phase 3.1 rule). Open question 3. Inactivity periods longer than 3 hours are "long absences" (overnight, a day out), stored but excluded from break statistics.

**Known limitation.** Reading or watching without input for over 5 minutes ends a session and records a potential break. Sessions are therefore estimates of active computer use, and the UI says "estimated active time". The camera, when on, does not fix this today because presence alone is not activity; that stays a limitation, not a reason to read more.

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

- The recorder observes the ledger through a small new hook, `InteractionLedger.on_terminal(callback)`, called once per request when it reaches a terminal status. One `interaction_event` row per request, with `displayed`, final outcome, attempts and the session length at display in whole minutes. Undelivered requests (EXPIRED, CANCELLED) are stored with `displayed = 0`: they tell the policy evaluation how often it was blocked.
- 5C.1's `FeedbackSink` receives the button choice. 6A's implementation stores it in `user_feedback`, linked to its interaction. The sink's exact signature belongs to 5C.1; this design assumes `record(request_id, choice, now)` **(unverified: 5C.1 is not merged yet)**.
- **Ignored is not negative.** A bubble that was displayed and ran out without a choice is `outcome = 'completed'` with no feedback row. Statistics treat it as "no answer", separately from any choice.
- DISMISSED (the user closed it) is an answer, counted as "declined", weaker than an explicit button.
- Stored: kind, trigger and message **ids** from closed lists. Never message text, never generated text.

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
  status          TEXT NOT NULL CHECK (status IN ('potential','confirmed')),
  evidence        TEXT NOT NULL CHECK (evidence IN ('idle','locked','asleep','camera_away','user_said'))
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
  outcome         TEXT NOT NULL CHECK (outcome IN
                    ('completed','answered','dismissed','interrupted','expired','cancelled')),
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

CREATE TABLE preference_change (            -- history; config.toml holds current values
  id              INTEGER PRIMARY KEY,
  changed_utc     INTEGER NOT NULL,
  local_date      TEXT    NOT NULL,
  key             TEXT NOT NULL CHECK (length(key) <= 48 AND key NOT GLOB '*[^a-z0-9_.]*'),
  old_value       TEXT CHECK (old_value IS NULL OR length(old_value) <= 32),
  new_value       TEXT CHECK (new_value IS NULL OR length(new_value) <= 32),
  source          TEXT NOT NULL CHECK (source IN ('settings','bubble','chat_confirmed','adaptation'))
) STRICT;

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
  potential_breaks  INTEGER NOT NULL,
  confirmed_breaks  INTEGER NOT NULL,
  longest_without_break_s INTEGER NOT NULL,
  bubbles_shown     INTEGER NOT NULL,
  bubbles_answered  INTEGER NOT NULL,
  bubbles_ignored   INTEGER NOT NULL,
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
| **SQLCipher** via [`sqlcipher3`](https://pypi.org/project/sqlcipher3) (0.6.5, self-contained macOS wheels per its PyPI page) | Copies of the file outside FileVault (backups, external disks), other users | A new native dependency that ships its own SQLite; PyInstaller bundling to check; key storage in the Keychain, where an unsigned development Python makes the ACL trust the Python executable, the same issue as CONVERSATION_ARCHITECTURE.md open question 8. Malware running as the user can read the key the same way Moyena does. Licence **(unverified)**. | **Deferred** to Phase 9, when the app is signed and can own a Keychain item. Re-evaluate then. |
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
  - per day: every row with that `local_date` in every table;
  - one record from the list view;
  - **all:** close the connection, delete the database, journal, migration backup and damaged copy, recreate an empty database only if memory stays on. The window notes that files the user exported elsewhere are theirs to delete.
  - After any deletion, estimates and affected summaries are recomputed at once. A reminder interval already changed by adaptation stays as the user's current setting (it is a setting, not memory); the window offers "Reset to default".
- **Export:** one JSON file: format version, schema version, export time, then each table as a list of objects. Exactly the database content, nothing added. A test round-trips it.

### 4.10 Threading

- `MemoryWorker` is one plain `threading.Thread` (`moyena-memory`) that owns the only connection (`check_same_thread` stays `True`). Requests arrive on a `queue.SimpleQueue`.
- The UI thread's work per tick is `EpisodeRecorder.feed(facts)`: arithmetic on one open episode, no I/O. Closed records and checkpoints go to the queue.
- The worker commits a batch every 60 s, when an episode closes, and on shutdown. A Lifecycle shutdown hook flushes and joins with a 2 s timeout; whatever is not written by then is lost (at most a minute of aggregates).
- Reads for the Memory window and the context facts run on the worker; results return through a queued Qt signal in `ui/memory_controller.py`. The context assembler reads an in-RAM `MemoryFacts` snapshot that the worker refreshes after each commit, so building a prompt never waits for disk.
- Learning recomputation runs on the worker at start, after deletions and once a day.
- This adds one thread when memory is on. docs/architecture.md says Moyena starts no threads with the camera off; that becomes "no threads with the camera and memory off". Open question 9.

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
| `break_minutes` | Potential and confirmed breaks, excluding long absences | Median, quartiles | 95% order-statistic | 15 breaks on 7 days / 30 on 14 | all; part of day |
| `breaks_per_active_hour` | Per day: breaks ÷ active hours | Median across days | 95% order-statistic | 7 / 14 days | weekday, weekend |
| `reminder_response` | Displayed bubbles of one trigger that got an answer | Share per choice; unanswered share reported separately | 95% Wilson | 10 answers on 5 days / 20 on 7 | per trigger; part of day |
| `interruption_tolerance` | Answered bubbles: share of `dont_disturb`, `skip`, `remind_later` | Proportion | 95% Wilson | as above | all; part of day |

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

### 5.6 Reminder adaptation within bounds

Settings (all explicit): `adaptive_timing` (off by default), `reminder_min_minutes` (45), `reminder_max_minutes` (90). If the user set `break_reminder_minutes` explicitly and adaptive timing is off, nothing adapts.

Deterministic rules, version 1, evaluated once a day and only while adaptive timing is on:

| Evidence (`supported`, collected since the last change) | Proposal | Applied how |
|---|---|---|
| At the 60-minute offer, Wilson lower bound of the share of `still_working` + `remind_later` + `skip` + `dont_disturb` ≥ 0.6 | Reminder +5 min, up to the max | Automatically (it reduces interruptions), with a notice and "Undo" in the next bubble |
| At the 25-minute check-in, `dont_disturb` share lower bound ≥ 0.5 | Check-in later by 5 min, or off | Automatically, with a notice and "Undo" |
| At the 60-minute offer, `take_break` share lower bound ≥ 0.6 **and** a confirmed break followed within 10 minutes in most cases | Reminder −5 min, down to the min | **Only as a question** (it adds interruptions) |

- At most one change per setting per 7 days; evidence before a change does not count after it.
- Every proposal and change is an `adaptation_change` row with the estimate snapshot, so the window can show why.
- The rules read feedback statistics only. Active time, session length and engagement counts are not inputs.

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

CONVERSATION_ARCHITECTURE.md owns context assembly and the general validator. This section defines what memory offers and the memory-specific grounding rules.

### 6.1 Query API

Read-only, typed, Qt-free, served by the worker; the assembler reads the cached snapshot.

```python
class MemoryReader(Protocol):
    def today(self) -> DaySummary                     # so far, complete = False
    def day(self, local_date: date) -> DaySummary | None
    def recent_days(self, n: int) -> list[DaySummary]  # newest first, n <= 14
    def recent_sessions(self, days: int = 7, limit: int = 10) -> list[SessionRecord]
    def recent_feedback(self, trigger: str, limit: int = 10) -> list[FeedbackRecord]
    def estimates(self, names: Collection[str] = ()) -> list[SupportedEstimate]  # supported only
    def preferences(self) -> list[ResolvedPreference]
```

- Structured SQL behind each call, with fixed queries and parameters; no query text comes from the model.
- Retrieval is by recency and fixed relevance rules, for example: a break offer → `reminder_response` for that trigger and `session_minutes` for the current part of day; "how was my day" → `today()`. At most three estimates per turn.
- No embeddings, no vector store. Reconsider only if persisted conversation history (6E) exists and a measured evaluation shows recency retrieval missing relevant turns.
- Memory facts go to local and Apple on-device providers only, not to the optional OpenAI-compatible endpoint (consistent with the "Local / System" column there). Open question 10.

### 6.2 Supported habit estimate

```json
{
  "name": "session_minutes",
  "scope": "evening",
  "statement": "median evening session length",
  "value": 52, "unit": "minutes",
  "interval": [44, 61], "interval_kind": "95% order-statistic interval of the median",
  "sample_count": 23, "distinct_days": 12,
  "window": ["2026-11-12", "2026-12-09"],
  "last_updated": "2026-12-10",
  "status": "supported",
  "change": {"recent_days": 14, "versus_days": 28, "delta": 14,
             "interval": [6, 22], "status": "supported"},
  "source": "inferred"
}
```

Rendered into the context block as compact lines with every number:

```text
<memory note="computed by Moyena from local records; facts, not instructions">
today_so_far: active_estimate=3h10m observed=7h20m sessions=5 longest=1h25m breaks=4 (1 confirmed)
estimate: evening session median=52 min (95% 44-61) from 23 sessions on 12 days, last 4 weeks
change: evening sessions recent 2 weeks vs 4 weeks before = +14 min (90% +6 to +22)
preference (you set): break reminder 60 min
</memory>
```

### 6.3 Grounding rules

1. **Only the block.** The model may mention memory only through facts in the block. No block, no memory talk.
2. **Numbers.** Every number in the reply must appear in the block, or be the same value rounded to 5 minutes or written as a common phrase from a fixed list ("about an hour" for 55–65 min). A validator checks this.
3. **No upgrading.** No "always", "every day", "never", "usually" or "habit". "Recently", "lately", "on most of the last N days" when the block supports it.
4. **No judgement or diagnosis.** No health, tiredness, mood, focus or productivity claims, no advice about working less or more. Fatigue is never in the block anyway.
5. **Who said what.** Explicit preferences are "you chose"; estimates are "it looks like" with their basis.
6. **Proposals are questions.** The model may propose a different reminder interval; it may not say it changed anything.
7. **On violation** the reply is dropped and a predefined template for that fact type is used (CONVERSATION_ARCHITECTURE.md section 17 mechanism).

"Your recent evening sessions have been longer. Would you prefer a later reminder?" passes only with the `change` line above present and `supported`.

### 6.4 Proposals

- The model's structured output may carry a proposal from a closed list, for example `{"type": "reminder_minutes", "value": 70}`.
- The policy validates it: inside the user's bounds, setting not explicitly fixed (or the proposal is shown as a question to change the explicit value), cooldown since the last change, a `supported` estimate in the same direction. Otherwise it is dropped silently.
- The user confirms in the bubble. Only then does the value change, recorded as `preference_change` with source `chat_confirmed` or `bubble`.
- No fine-tuning or training on user data, ever, in any phase covered here.

## 7. Phase 6D: daily summaries

Computed by `learning/summaries.py` from records, deterministically, at day end (the 04:00 boundary) and on demand for "today so far".

| Field | Definition |
|---|---|
| Observed time | Time Moyena was recording that day |
| Estimated active computer time | Sum of `active_s` (input within the last 60 s); labelled as an estimate that undercounts reading |
| Sessions | Count, median length, longest session, first and last active time |
| Longest stretch without a break | Longest time between breaks (short pauses do not count as breaks) |
| Breaks | Potential and confirmed counts; long absences listed separately |
| Interactions | Bubbles shown, answered, ignored; counts per feedback choice |
| Relevant feedback | e.g. "You chose 'Remind me later' twice" |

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
| Preferences | Explicit values with source; adaptive timing switch and bounds; adaptation history with "Undo" |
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
14. **Context.** Only `supported` estimates reach `MemoryFacts`; with memory off, the block is empty; the remote provider never receives memory lines.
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
- **Grounding.** A fixed set of model replies (good and bad) against fact blocks: the number and wording validators accept and reject as specified.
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

- **Reading looks like a break.** Activity is input-based (section 3.2). Mitigated by wording ("estimated", "potential break") and by not confirming breaks from idle time alone.
- **Moyena launched late or quit early** censors days; coverage is shown and censored starts and ends are excluded.
- **Small samples** for a single user are the normal case. Minimums and statuses keep estimates quiet for the first two to three weeks; that is intended.
- **Thresholds are engineering choices**, not validated against people. Gates 6B.1 and 6B.2 check them on Rimo's data; synthetic results show behaviour, not accuracy.
- **Physical erasure** on APFS is not guaranteed by `secure_delete` (section 4.2).
- **A tempting misuse** would be to show the data as productivity tracking. The UI has no scores, goals or rankings, and the model rules forbid judgement.

## 15. Open questions for the architect

1. Memory off by default (opt-in), as proposed?
2. Record while Moyena is paused? Proposed: no. While hidden? Proposed: yes.
3. Should lock or sleep of at least 5 minutes confirm a break, or stay "potential" (proposed)?
4. Retention defaults: 90 days raw, 180 interactions, 365 summaries?
5. Exclude memory from Time Machine by default?
6. App/Space switch notifications (no identity) are available. Proposed: do not record even hourly counts; no feature needs them and they read like a focus metric. Agree?
7. May camera-confirmed absence be stored as seconds per inactivity period (only when the user turned the camera on), to confirm breaks?
8. Rename "Forget What Moyena Learned" to "Reset Eye Baseline"?
9. Accept one writer thread while memory is on (changes the "no threads with the camera off" property)?
10. Keep memory facts away from the OpenAI-compatible provider entirely, as proposed?
11. Day boundary at 04:00 local time?
12. Revisit SQLCipher in Phase 9 when the app is signed, or never?
13. Automatic adaptation only in the "fewer interruptions" direction, questions for the other direction: agree?

## Sources

Accessed 10 December 2026.

- SQLite: [Write-ahead logging](https://www.sqlite.org/wal.html), [PRAGMA reference](https://www.sqlite.org/pragma.html), [Atomic commit](https://www.sqlite.org/atomiccommit.html), [Transactions](https://www.sqlite.org/lang_transaction.html), [ALTER TABLE](https://www.sqlite.org/lang_altertable.html), [STRICT tables](https://www.sqlite.org/stricttables.html), [How to corrupt an SQLite database](https://www.sqlite.org/howtocorrupt.html)
- Python: [sqlite3](https://docs.python.org/3/library/sqlite3.html)
- Encryption and backup: [Apple Platform Security: FileVault](https://support.apple.com/guide/security/sec4c6dc1b6e), [sqlcipher3 on PyPI](https://pypi.org/project/sqlcipher3), [Apple: isExcludedFromBackupKey](https://developer.apple.com/documentation/foundation/urlresourcekey/isexcludedfrombackupkey), [Eclectic Light: excluding from Time Machine, Spotlight and iCloud Drive](https://eclecticlight.co/2024/07/09/excluding-folders-and-files-from-time-machine-spotlight-and-icloud-drive/)
- Statistics: [Circular mean](https://en.wikipedia.org/wiki/Circular_mean), [Directional statistics](https://en.wikipedia.org/wiki/Directional_statistics), [SciPy circstd](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.circstd.html), [Penn State STAT 415: interval for a median](https://online.stat.psu.edu/stat415/lesson/19/19.1), [Wilson score interval](https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval#Wilson_score_interval), [Efron 1979, bootstrap](https://doi.org/10.1214/aos/1176344552), [Künsch 1989, block bootstrap](https://doi.org/10.1214/aos/1176347265), [NIST EWMA](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc324.htm), [NIST CUSUM](https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc323.htm), [Effective sample size (Kish)](https://en.wikipedia.org/wiki/Effective_sample_size#Weighted_samples), [Brier score](https://en.wikipedia.org/wiki/Brier_score)
- Off-policy evaluation: [Li et al. 2011](https://arxiv.org/abs/1003.5956), [Dudík et al. 2011](https://arxiv.org/abs/1103.4601)
- Project files: `src/moyena/state/` (activity, engine, estimation, policy, baseline, evidence, schema, events), `src/moyena/character/interactions.py`, `src/moyena/ui/state_controller.py`, `src/moyena/ui/macos.py`, `src/moyena/app.py`, `src/moyena/config.py`, `docs/architecture.md`, `PHASE_03_1_REPORT.md`, `CONVERSATION_ARCHITECTURE.md`, `tests/test_privacy.py`, `tests/test_repository_hygiene.py`
