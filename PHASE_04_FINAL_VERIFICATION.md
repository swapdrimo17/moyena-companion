# Phase 4 final verification

Branch: `feat/phase-04-character-intelligence`, verified at `cf4694f`.
Brief: ChatGPT's "Phase 4 Final Approval and Phase 5 Preparation", Part A.
Earlier report: [PHASE_04_REPORT.md](PHASE_04_REPORT.md).

## Verdict

All the targeted checks pass, and none of them found a critical regression. The full suite passes on Linux (628 passed, 2 skipped because they only run on macOS) and on the Mac (630 passed). The window and focus check passes on the Mac in both window modes. Phase 4 costs about the same CPU and memory as Phase 3. The unexplained +6.3 MB from the first Mac comparison did not come back on a cleaner run. Phase 4 meets the brief's condition for merging.

Two things are measured less well than the rest. The Mac was not idle during the benchmark: OneDrive used about one core and swap was 1.3 to 2.0 GB. Full-screen apps, modal dialogs and multiple displays were not checked by eye.

## A1. Bounded policy memory (`c4b2eef`)

The set of offered break episodes grew for as long as the app ran. An episode key is (kind, start time), and start times only move forward, so the policy now keeps one entry per kind: the start of the latest episode it offered. That makes at most two entries. Any episode that started at or before that time is never offered again. Nothing is evicted, so forgetting can never cause a repeat.

Tests (`tests/test_policy_memory.py`):
- 5,000 fatigue episodes, each offered exactly once, with the record never larger than two entries;
- 2,000 sessions, each offered once;
- a stale estimate repeating an old episode hours later is not offered again;
- a fatigue offer in the middle of a long session does not reopen that session's offer;
- an offer that expired without being shown still holds its episode.

## A2. Pause during a drag (`7802500`)

This was already the behaviour; it now has tests and a clearer note in the transition table. Pausing stops the camera and blocks proactive offers immediately, because the lifecycle, perception controller and policy all react to `PausedChanged` at once. The drag in progress is never cut off. The character keeps following the pointer, and enters the sleeping state when it is put down.

Tests (`tests/test_pause_drag.py`):
- A real drag on the overlay with the camera on. Pausing mid-drag stops and releases the camera, and the policy reports "app paused" for an offer that was due. The window still moves with the pointer, the character sleeps on release, and resuming restarts the camera.
- Pausing and resuming inside one drag ends awake.
- Every sequence of up to six pause, resume, drag and drop steps (5,460 sequences). The state is DRAGGING while the character is held, and otherwise SLEEPING exactly when paused.

## A3. Quiet mode (`e332e00`)

Quiet mode now allows only breathing and blinking, the same as calm mode. Before, it kept rare look-arounds and allowed dozing. Every flourish is now ruled out: hops, stretches, fidgets, dozing, look-arounds and the arrival jump. Unsolicited greetings and break offers stay suppressed by the policy. Clicks and drags still work. The rule is structural (`flourish and quiet`), not a per-behaviour factor.

## A4. Interaction delivery, end to end (`25d2191`)

Cooldowns still start when an offer is displayed. An offer interrupted after it was shown still counts as delivered.

`tests/test_interaction_end_to_end.py` runs the whole stack on a fake clock with a scripted user and the camera off: human-state engine, policy, ledger, state reactions, and the character model with ambient behaviour. Each case checks the ledger outcome by outcome:

| Case | Ledger | Checked as well |
|---|---|---|
| Held by a drag across every attempt | requested, rejected ×3, expired ("retry budget used up") | exactly 3 attempts; no cooldown, because it was never shown |
| Held through two attempts, then released | requested, rejected, requested, rejected, requested, accepted, displayed, … | cooldown runs from display |
| Rejected, then paused for 700 s | requested, rejected, expired ("not shown in time") | expired after its 600 s time to live |
| Rejected, then hidden for 700 s | requested, rejected, expired | |
| Dragged 5 s after display | requested, accepted, displayed, interrupted | delivered; cooldown from display; no dismissal snooze; not retried |

Each case runs 40 minutes of one session episode and issues exactly one request, which is the duplicate-suppression check.

## A5. Animation preferences (`9115a4a`)

The livelier Phase 4 behaviour is the default and is unchanged.

| Setting | Values | Menu |
|---|---|---|
| `[character] hop_frequency` | `off`, `fewer`, `normal` (default), `more` | Hops submenu |
| `[character] arrival_jump` | `true` (default) / `false` | Jump When Switching Apps |

Hops per ambient hour at each level (default personality, neutral context, 4 seeds × 8 h): off 0, fewer 23, normal 43, more 55.

The arrival jump stays a single, immediate jump with its 1 s burst cooldown; no long forced cooldown was added. When it is turned off, switches are ignored and nothing is logged. A hop that is already running finishes when hops are turned off.

## A6. Window behaviour (`9115a4a`, `7fe965e`, `f3c6685`, `cf4694f`)

The default stays as it was. `always_visible` puts the window on every desktop Space and over full-screen apps, at the status level (25).

The new option is `[window] mode = "floating"`, or Keep Above Everything turned off in the menu (macOS only). The window is still on every Space, but sits at the floating level (3), below other apps' menus, panels, dialogs and alerts, and not over full-screen apps.

The Mac check found two problems in floating mode, both fixed:
1. Qt raised the window back to level 8, which it gives stay-on-top tool windows. Floating mode now drops the stay-on-top hint (`f3c6685`).
2. Qt then dropped the window to level 0 when the app was activated or deactivated. The overlay now re-applies its level after every application state change, at once and again 250 ms later (`cf4694f`).

`scripts/check_overlay_macos.py` now also checks focus and placement. It checks the frontmost app (by process id only, never by name), whether Moyena is active, whether its window is the key window, and whether the window is inside one screen's available area. It hands focus back at launch the same way the app does.

Mac results at `cf4694f`, with one display connected:

| Mode | Runs | Result |
|---|---|---|
| always_visible | 2 × 5 s | PASS: collection behaviour 337, level 25, hidesOnDeactivate false, frontmost app unchanged, Moyena not active, window not key, inside the available area |
| floating | 2 × 5 s, 1 × 20 s | PASS: collection behaviour 81, level 3, the same focus and placement results |

Launch briefly activates Moyena, then hands focus back (`LaunchFocusGuard`, as in Phase 3); every run printed "focus handed back: True". After that, showing and animating the window never took focus.

Not verified:
- by eye, over a full-screen app, a modal dialog, or across several displays (only one was connected);
- the level between the two samples the check takes;
- switching between other apps while the check runs.

The automated tests cover the multi-display geometry; real monitors have not been tested.

## A7. Final benchmark: Phase 3 (`964dbfa`) against Phase 4

### Linux

Offscreen Qt, 4-core container, 16 GB of RAM, no swap. n = 3 runs per side, interleaved. Phase 4 measured at `7fe965e`. Raw logs and the full summary are in the project files under `moyena-phase4/benchmarks/linux-final/`; the script is `scripts/benchmark_phase4_final.py`.

| Metric | Phase 3 | Phase 4 |
|---|---|---|
| idle CPU % | 2.03 [2.00–2.09] | 2.06 [1.96–2.23] |
| animation CPU % | 3.52 [3.32–3.64] | 3.97 [3.74–4.16] |
| paused / hidden CPU % | 0.22 / 0.20 | 0.30 / 0.20 |
| RSS after start, MB | 69.78 | 71.07 |
| peak = settled RSS, MB | 78.51 | 79.83 |
| idle fps / late frames | 23.83 / 0 | 23.83 / 0 |
| animation frame lateness p95, ms | 0.76 | 0.76 |
| frame-timer wake-ups/h, idle | 85,770 | 85,777 |
| deadline-timer wake-ups/h, idle | 0 | 1,496 |
| behaviour selection, mean / max µs | n/a | 79 / 321 |
| app switch → arrival started | n/a | 0.34 ms in-process; first frame of the jump 17.8 ms; 30 of 30 switches |
| threads / file descriptors after shutdown | 4 / 5 | 4 / 5 |
| active timers after shutdown | 0 | 0 |
| RSS growth over 20 min | +1.83 MB/h | +1.78 MB/h |

Animation CPU is up 0.45 points, and the ranges do not overlap: small but real. Paused CPU is up 0.08 points, from the settle repaint after a pause. Everything else is unchanged.

The slow RSS growth is the same on both sides and comes from a Phase 3.1 diagnostics buffer, `deque(maxlen=3600)`, which fills for one hour and then stops at about 1.6 MB.

The app-switch latency on Linux calls the switch handler directly, so it does not include the time macOS takes to deliver the notification.

### Mac

Real window, camera off, `064ac82`. n = 3 valid runs per side. The order was p4, p3, p4, p3, p4, then one Phase 3 run redone at the end.

| Metric | Phase 3 | Phase 4 |
|---|---|---|
| idle CPU % | 4.70 [4.35–5.21] | 4.35 [4.19–4.57] |
| animation CPU % | 8.59 [7.87–9.25] | 9.15 [8.02–10.32] |
| paused CPU % | 1.18 [1.10–1.30] | 1.18 [1.02–1.30] |
| hidden CPU % | 1.21 [1.13–1.33] | 1.12 [0.97–1.22] |
| RSS after start, MB | 99.7 [83.2–110.2] | 105.4 [104.9–105.9] |
| peak RSS, MB | 122.0 [119.0–125.2] | 120.3 [119.4–121.4] |
| idle / animation fps | 23.9 / 57.4 | 25.7 / 57.0 |
| idle / animation frame interval p95, ms | 42.93 / 18.18 | 42.99 / 18.19 |
| idle deadline wake-ups/h | 0 | 1,583 [1,299–1,884] |
| selection latency, idle / animation µs | n/a | 102 / 87 |

Paused and hidden: 0 fps and no deadline wake-ups on either side.

Conditions: freshly restarted, only the Claude app open. Swap was 1.3 to 2.0 GB, memory free 29 to 51 %, and OneDrive used about a full core in most runs. The CPU differences are inside that noise.

Four Phase 3 runs lost window exposure part way through and were thrown out; no Phase 4 run did. The cause is unknown; the same happened in the first Mac comparison.

Not re-measured after `064ac82`. The later commits only change how the window level is applied, which runs only on app state changes.

### The +6.3 MB

It did not come back:
- **Peak RSS:** on the cleaner Mac run Phase 4 was 1.7 MB lower than Phase 3, inside the spread.
- **Physical footprint** (`footprint`, one capture each): Phase 3 51.6 MB, Phase 4 49.2 MB.
- **Switch watcher:** a run with it disabled showed no memory cost; footprint was 47.9 MB without it against 47.4 MB with it, captured back to back.

The earlier figure was most likely an artefact of about 6 GB of swap: macOS leaves compressed pages out of RSS.

On Linux, where memory is cleaner to measure, Phase 4 adds 1.3 MB at start, and that is fully accounted for:
- about 0.9 MB for the seven new character modules (bytecode, dataclass methods, enums);
- about 0.24 MB of their source held in `linecache` by PySide6's import hook;
- about 0.37 MB more of the QtWidgets bindings paged in by the new menus and the Character tab.

The increase is small, fixed at start-up, and does not grow.

### Tests

| Where | Commit | Result |
|---|---|---|
| Linux | `cf4694f` | 628 passed, 2 skipped (macOS-only) |
| Mac | `064ac82` | 627 passed |
| Mac | `cf4694f` | 630 passed |

Ruff and strict mypy are clean. The 247 tests on `main` before Phase 4 are all still there.

## Logs

- Linux: in the project files, `moyena-phase4/benchmarks/linux-final/` (56 files: the JSON and stdout of every run, the driver scripts, and `SUMMARY.md`).
- Mac: in `~/human_detection/moyena-final-logs/` on Rimo's Mac, outside the repository, with a copy in the project files under `moyena-phase4/benchmarks/mac-final/`. It holds the conditions at each run, the test logs, every overlay-check run, the benchmark JSON and stdout of every run (including the ones thrown out), and the `footprint` and `vmmap` captures.

Every log holds machine metrics only.
