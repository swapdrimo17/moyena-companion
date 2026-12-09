# Phase 3.1 report: intelligence hardening

Branch `feat/phase-03-human-state`, not merged. Phase 2.1 is merged into `main` (`303b9dc`, `--no-ff`). Phase 4 is not started; its design is in `PHASE_04_DESIGN.md`.

Every number below is labelled as one of four kinds, because the brief asked for them to be kept apart:

- **Measured (Mac)**: run on Rimo's MacBook Air M3, macOS 26.0.1, Python 3.11.18.
- **Measured (Linux)**: run in the development container. Useful for logic and relative cost, not for Mac timing.
- **Synthetic**: produced by the simulator in `state/simulation.py`. It tells us how the rules behave on data we designed, not how they behave on people.
- **Hypothesis**: an explanation I think is likely but have not proven.

> Sections marked **PENDING** wait for the hands-on Mac session (sensors with lock and sleep, frame rates, the async-stop benchmark and the camera scenarios). They will be filled in from the measurement files, or marked untested.

## 1. Summary

| Item | Outcome |
|---|---|
| Branch check, Phase 2.1 merge | Done. `610fccd` and `ed2469c` verified, no extra commits; merged with `--no-ff`. |
| Test instability (14 failed, 27 errors) | Root cause found and reproduced: one stalled worker plus a fixed 3 s wait cascaded into every later leak check. Fixed. One unexplained single failure on the Mac remains open (section 3). |
| Presence semantics | Rewritten. Inactivity and lock now give *unknown*, never *absent*. Computer state (available, locked, sleeping) is separate. Greetings carry a trigger. |
| Fatigue | Kept the conservative multi-indicator engine. Shortened its hold times, which cuts median detection delay from 363 s to 273 s on held-out synthetic data with no added false alerts. |
| Frame rates | Tooling done (`process_fps` cap, Mac benchmark, offline replay). **PENDING** Mac numbers; default stays 30 fps until then. |
| Camera shutdown stall | Asynchronous now. The UI never waits for the camera thread; the badge stays on until the device is released. **PENDING** before/after on the Mac. |
| 160 ms tick | Not reproduced. Ten minutes on the Mac: p99 6.5 ms, max 7.0 ms. One tick *started* 293 ms late, which is scheduling, not computation. |
| Preferences | Quiet mode, break reminder on/off and its interval are saved in TOML. The camera is still off at every launch. |
| Pitch contradiction | The code was right (+5°, positive is head down). Section 5 of the Phase 3 report said −12°; fixed and pinned by a test. |
| Phase 4 design | `PHASE_04_DESIGN.md`: hierarchical state machine for modes, utility selection inside the ambient mode. |

## 2. Bugs fixed

1. **Camera shutdown blocked the UI (Phase 2.1, 258 ms on the Mac).** `PerceptionController` joined the capture and inference threads on the UI thread. Section 6.
2. **Cascading test failures.** Section 3.
3. **Idle or locked meant "absent".** With the camera off, 30 s without input moved presence to ABSENT, and a lock did the same. A person reading was "away", and could then be greeted for coming back from nowhere. Section 4.
4. **A break offer the character could not show was still counted as delivered.** Found while writing the Phase 4 design; not fixed in this phase (it changes policy semantics and belongs with Phase 4 step 5).
5. **Strict mypy failed on macOS** because `time.CLOCK_BOOTTIME` is missing from the macOS stubs. Now read with `getattr`.
6. **Ruff failed on the Mac** because of the second build folder `dist2/`. Ignored in Git and Ruff.
7. **Stale pitch text** in the Phase 3 report (section 10 below).

## 3. Test stability

**What happened.** The first Mac run of Phase 3 gave 14 failed and 27 errors. The earlier explanation was "environmental". That was not good enough.

**Root cause (measured, Linux).** I reproduced the pattern by stalling the first call of the fake face extractor for 3.5 s. That produced 12 failed and 27 errors, the same shape. The chain was:

1. one test waited for a result with a fixed 3 s `wait_for`, and timed out;
2. the failed test never stopped its engine, so its worker threads kept running;
3. every later test has a fixture that fails if worker threads are left over, so each one errored.

One slow inference on a busy Mac was enough to make 40 tests fail.

**Fix.**

- Every engine and Qt rig a test creates is tracked and stopped in teardown, pass or fail, and its threads are joined before the leak check.
- Waits poll for a condition with a 10 s bound that only matters on failure, instead of fixed sleeps.
- The fake camera has a `blocked` event, so tests that need "the worker is inside read()" wait for that event rather than sleeping.
- One assertion that depended on frame timing (a MISSING_FRAME count) was removed; the behaviour is covered by a deterministic test.

With the same 3.5 s stall injected, all 42 engine and controller tests pass. With a 12 s stall, exactly one test fails and nothing cascades.

**Repeated runs.**

| Where | Runs | Result |
|---|---|---|
| Linux, 3 busy loops on 4 cores | 10× engine and controller tests, 5× full suite | all passed |
| Mac, no load | 1 + 3 back to back | 234 passed ×3; **1 failed, 233 passed ×1** (run took 77.8 s against ~44 s normally) |
| Mac, no load, `-rf` | 4 | 234 passed ×4 |
| Mac, 6 busy loops on 8 cores | 15 | 234 passed ×15 (45–47 s each) |

**Remaining flaky test: one, unidentified.** The failing run's output was cut to its last line, so I don't know which test it was. It has not come back in 19 later runs, including 15 under CPU load. That run and the one before it were much slower than normal (77.8 s and 64.6 s), and six busy loops only slowed the suite to 47 s, so the cause was probably heavier pressure than CPU alone: memory, I/O, or another app (hypothesis). I am reporting it as open, not fixed. Next step: run the suite with full output under memory pressure (`memory_pressure`) and with `taskpolicy -b` until it fails.

Current totals: 237 tests on Linux, all passing; Ruff and strict mypy clean on 79 files, including `mypy --platform darwin`.

## 4. Presence semantics

**Rules now.**

- Only the camera can conclude ABSENT. It needs no face for 5 s *and* no input for 30 s, so someone typing with their face out of frame is not away.
- Without the camera, recent input (5 s) gives PRESENT. No input for 120 s gives UNKNOWN. Nothing gives ABSENT.
- A locked screen gives UNKNOWN with the reason "screen locked". Locked is not absent.
- Computer state is its own estimate: `available`, `locked`, `sleeping` (recorded at wake, with the sleep length), `unknown`.
- A greeting needs PRESENT again and carries a trigger: `visual_return` (camera saw absence for ≥ 60 s, then a face) or `session_resumed` (locked or asleep for ≥ 5 min, then unlocked and active). One greeting covers both, preferring the visual one. Cooldown 10 min.
- A reader who is not typing never gets a greeting, because they never left. With the camera off they go to UNKNOWN, and UNKNOWN does not start an absence. Tested in `test_reading_without_typing_is_never_greeted`.

**Churn (synthetic, held-out seeds 101–103, old Phase 3 code `ed2469c` against this branch).**

| Scenario | Code | Presence changes per h | Absent share | Greetings per h | Visible reactions per h |
|---|---|---|---|---|---|
| Work day, camera on | old | 3.5 | 7.1% | 1.16 | 1.74 |
| | new | 3.5 | 7.1% | 1.16 (all `visual_return`) | 1.74 |
| Work day, camera off | old | 8.1 | 0% | 0 | 0.58 |
| | new, 30 s dwell | 8.1 | 0% | 0 | 0.58 |
| | **new, 120 s dwell** | **3.9** | 0% | 0 | 0.58 |
| Reading day, camera off (includes a 15 min lock) | old | 29.8 | **16.7%** | 0.67 | 1.33 |
| | new, 30 s dwell | 29.3 | 0% | 0.67 (`session_resumed`) | 1.33 |
| | **new, 120 s dwell** | **13.3** | 0% | 0.67 | 1.33 |
| Reading day, camera on | old | 1.3 | 16.7% | 0.67 | 1.11 |
| | new | 1.3 | 16.4% | 0.67 (`visual_return`) | 1.11 |

What this says:

- The old code reported the person as absent for 17% of a camera-off reading day. That was the lock. The new code reports 0%.
- Visible reactions did not change in any scenario. The flips are internal state, shown only in diagnostics.
- Raising the PRESENT → UNKNOWN dwell from 30 s to 120 s halves the flips with the camera off and changes nothing visible, so I made 120 s the default. A 300 s dwell cuts flips further (0.8 and 2.7 per h), but then the engine claims "present" for five minutes after the last input with no other evidence, which I think overstates what it knows.
- Results files: `docs/phase3_1/evaluation/phase31-presence-*.json`.

**On the Mac: PENDING.** Idle counts correctly (measured: 210.6 s then 215.7 s five seconds later, matching `ioreg`). Lock, unlock, sleep and wake wait for `scripts/verify_sensors.py`.

## 5. Fatigue review

Constraint kept: no deep learning, no fatigue estimate with the camera off, and the time-on-task reminder is separate from fatigue (it has its own on/off switch).

**Method.** 144 synthetic cases: 5 person profiles (typical, narrow eyes, low blinker, high blinker, keyboard-heavy) × 8 behaviour styles × 3 seeds (101–103, never used for tuning), plus the typical profile at 25% frame dropout. Four styles are fatigue with different signatures (the Phase 3 style, mild, closures only, blinks only). Four are not fatigue but look a bit like it (dry eyes, video call with lots of talking, resting eyes, normal work). Then a second false-alert check on 120 more non-fatigue cases with seeds 201–206. Each case is 30 min: 10 min warm-up, 20 min of the style.

Methods compared:

| Method | What it is |
|---|---|
| engine | Phase 3 multi-indicator engine: ≥ 2 indicators held 60 s, policy waits 120 s |
| engine_fast | the same, indicators held 30 s, policy waits 60 s |
| engine_w180 | indicators over a 3 min window instead of 5 |
| engine_strong1 | the engine, plus "≥ 3 prolonged closures" counts as enough on its own |
| closure_rule | Phase 2.1 adaptive threshold (0.40 × personal open EAR) with hysteresis, alerting on prolonged closures only |
| fixed_strict | raw EAR < 0.15 for ≥ 2 s, three times within 5 min |
| fixed_naive | raw EAR < 0.20 for ≥ 1 s (Phase 3's comparison baseline) |

**Results (synthetic).**

| Method | False alerts per h (48 h) | False alerts per h (60 more h, seeds 201–206) | Fatigue detected | Median delay | p90 delay |
|---|---|---|---|---|---|
| engine | 0.13 | 0.15 | 38/72 | 363 s | 452 s |
| **engine_fast** | **0.13** | **0.15** | **38/72** | **273 s** | **362 s** |
| engine_w180 | 0.13 | 0.20 | 31/72 | 284 s | 603 s |
| engine_strong1 | 0.38 | 0.58 | 50/72 | 330 s | 405 s |
| closure_rule | 0.31 | 0.50 | 45/72 | 165 s | 470 s |
| fixed_strict | 0.31 | 0.50 | 32/72 | 319 s | 867 s |
| fixed_naive | 28.9 | 30.3 | 47/72 | 21 s | 104 s |

By style, for the engine: Phase 3 style 15/18, mild 15/18, closures only 3/18, blinks only 5/18. With 25% frame dropout, no method except fixed_naive detected anything (0/12): the engine abstains when eye-known time is short, which is what it is designed to do, but it also means fatigue is invisible on a poor camera.

**Decision: adopt engine_fast's timing, keep everything else.** It detects the same cases with the same false alerts on 108 non-fatigue hours, and it is 90 s faster at the median. Shorter hold times are the only change; the indicator set and thresholds stay. This is a synthetic result. On real people the shorter hold could let a brief burst of indicators through that the 60 s hold would have filtered, so this needs watching in real use.

Why not the others:

- **closure_rule** is the fastest serious option (165 s) and catches closures-only fatigue (15/18 against 3/18), but it never sees blink-only fatigue and it triples false alerts, almost all from "resting eyes" (deliberate eye closures of 1.5–4 s). A break offer while someone rests their eyes is exactly the intrusion the brief wants to avoid.
- **engine_strong1** fixes the closures-only gap but has the same resting-eyes problem (2.0 false alerts per h in that style).
- **engine_w180** is faster but misses more (31/72) and has more false alerts in video calls.
- **fixed_strict** is slower and misses mild fatigue.

So the 305 s delay from Phase 3 goes down, not to the 20 s of a naive rule, and I don't think it should. The real gap the comparison shows is *closures-only fatigue*: the engine needs two indicators, and that style mostly produces one. I don't have a way to close it that doesn't also alert on resting eyes. I would rather leave it open than add a false-alert source; it is a question for review.

**Correlated indicators (synthetic).** During fatigue, the indicators are strongly correlated: phi 0.67 between blink duration and mouth openings, 0.56 between mouth openings and prolonged closures. During non-fatigue they are nearly independent (|phi| ≤ 0.18) and two or more are active together in only 4% of ticks (41% during fatigue). So "two indicators" is a real filter against noise. But the strong correlation during fatigue is partly built into the simulator, which moves those signals together by design, so I would not read it as evidence that they co-occur in people.

Results files: `docs/phase3_1/evaluation/phase31-fatigue-*.json`. Note that "engine" in those files means the *old* Phase 3 timing; the new default equals "engine_fast".

## 6. Asynchronous camera shutdown

**Design.** Each camera start creates a `_Run` object holding that session's stop event, release event and worker count. Disabling, pausing or hiding now:

1. moves the camera to a new state, STOPPING. The badge stays on, the status reads "turning off", and presence is UNKNOWN;
2. signals the run to stop and returns immediately;
3. when the last worker exits, it releases the device and a queued Qt signal moves the camera to DISABLED. Only then does the badge go off.

What is preserved from Phase 2.1:

- If the workers have not finished within the join timeout, a single-shot deadline moves the camera to RELEASE_UNCONFIRMED, as before. The badge never shows "off" early.
- Generation checks: results from an old run are ignored.
- No overlapping sessions: enabling while a run is retiring waits for it to finish. Rapid toggles collapse into one pending start.
- Quit still waits for release, bounded by the remaining timeout.
- A 500 ms reaper joins finished threads so none are left behind.

**Tests (Linux):** `test_turning_off_does_not_block_and_never_claims_off_early` and `test_request_stop_returns_while_a_worker_is_still_blocked` (the call returns while a fake camera is stuck in `read()`), rapid on/off toggles, pause, hide, quit during STOPPING, delayed thread termination reaching RELEASE_UNCONFIRMED, and no worker leaks.

**On the Mac: PENDING** (`benchmark_perception.py --prefix phase31` separates "how long the disable call blocks the UI" from "how long until release is confirmed").

## 7. Frame rates

**Tooling.**

- `EngineConfig.process_fps` caps how often the model runs. The camera still captures at its own rate. Frames skipped by the cap are counted separately from frames dropped because inference was busy. `0` means capture only, which separates capture cost from inference cost.
- `scripts/benchmark_fps.py` measures CPU, RSS, model time, capture-to-result latency, captured/processed/skipped/dropped frames, valid observations and UI timer lateness, at 0, 5, 10, 15, 20 and 30 fps.
- `scripts/replay_frame_rates.py` thins a 30 fps labelled trace to each rate and replays it through the real temporal processor, reporting blink recall against the 30 fps reference and prolonged-closure duration error. This is how blink reliability is measured without recording the same person five times.

**Smoke test (synthetic trace, Linux):** blink recall 1.0 at 30, 20, 15, 10 and 7.5 fps, 0.83 at 5 fps; every prolonged closure matched. This only proves the tool works.

**On the Mac: PENDING.** The default stays 30 fps until the Mac numbers say otherwise. Adaptive rates are not evaluated yet, as the brief says, because they depend on this baseline. The app never turns the camera on by itself; the benchmark does so only because the person started it.

## 8. The 160 ms tick

**Measured (Mac), 10 minutes, diagnostics panel open, idle and lock sensors on, 601 ticks:**

| Stage | Mean | Median | p95 | p99 | Max (ms) |
|---|---|---|---|---|---|
| whole tick (wall) | 2.46 | 2.14 | 4.69 | 6.54 | 6.96 |
| whole tick (CPU) | 1.87 | 1.73 | 3.38 | 3.83 | 5.21 |
| sensor poll (IOKit idle + lock) | 0.96 | 0.81 | 2.35 | 3.69 | 4.79 |
| evidence windows | 1.23 | 1.16 | 2.84 | 3.06 | 4.47 |
| baseline, presence, activity, fatigue, computer, policy (each) | ≤ 0.04 | | | ≤ 0.11 | ≤ 0.31 |
| event publication | 0.04 | 0.04 | 0.06 | 0.18 | 2.16 |
| diagnostics refresh (separate timer, n = 2399) | 0.26 | 0.23 | 0.40 | 0.54 | 5.49 |
| timer lateness | 0.08 | 0.00 | 1.86 | 2.45 | **292.6** |

Garbage collection: four pauses in ten minutes, the longest 1.13 ms, none in generation 2.

**What it is.** No tick took longer than 7 ms. The ten slowest ticks were half CPU and half waiting, split between the sensor poll and the evidence windows. The one large number is a tick that *started* 293 ms late. It did not overlap a GC pause or a slow stage, so the delay came from the event loop or the OS, not from the engine.

**Uncertainty.** I could not reproduce 160 ms. The earlier 160 ms came from the Phase 3 `state_session` run, which measured wall time around the tick. My best explanation is that the same kind of scheduling delay landed inside the measured interval (hypothesis). A Qt `CoarseTimer` allows 5% slack (50 ms on 1 s) and macOS can delay timers further for an app that isn't in front (App Nap and timer coalescing), but I have not proven either one is the cause. The profiler now records when late starts happen and how many exceed 50 ms, so the next run can line them up with what the Mac was doing. Linux, for comparison: about 0.27 ms per tick.

**Does it matter?** A 1 s state tick that starts 300 ms late once in ten minutes has no visible effect: all timing inside the engine uses timestamps, not tick counts. I don't recommend changing the timer type without evidence.

## 9. Preferences

Saved in the existing TOML file under `[companion]`: `quiet_mode` (default off), `break_reminder` (on), `break_reminder_minutes` (60, accepted range 15–240). Invalid values fall back to the default with a warning. The tray menu has a "Break Reminders" toggle. The camera is not a saved preference and is off at every launch; a test checks that. No biometric value is saved. `test_preferences_store_nothing_about_the_user` checks the saved file, and the Phase 3 test that scans `moyena/state` for file writes still passes.

Also saved: `[perception] process_fps` (default 30, range 5–60), so the frame-rate choice can be changed without code.

## 10. Pitch contradiction

The Phase 3 report's introduction said looking down is positive pitch above +5°. Section 5 said "pitch below −12°". The code has used +5° since `b107854` (`LOOKING_DOWN_PITCH = 5.0`, compared with `pose.pitch > 5`), which matches the Mac measurement (looking down reads +2° to +12°). Section 5 was stale. It now says +5°, and a new test checks that +8° counts as looking down while −20° and +3° don't. A test comment that called −45° "looking down" now says "steep head tilt"; that test uses |pitch| for tracking quality, so the sign does not matter there.

The eye-state pose gate is separate: it marks eye state unknown above +15° and releases at +12°.

## 11. Real-camera scenarios

**PENDING.** Planned with `scripts/labelled_session.py`: normal reading, looking down at the keyboard, cued blinks and closures, prescription glasses, a second person, covered lens, a genuinely dark room. No video is recorded. Per-frame numbers go to the private folder outside the repository; only aggregates are committed. Anything not done will be listed as untested. Nobody is asked to be tired.

## 12. Mac and Linux checks

| Check | Linux | Mac (M3) |
|---|---|---|
| pytest | 237 passed | 234 passed at `21cafe6` (before the last three test additions); stability in section 3 |
| Ruff | clean | clean |
| strict mypy | clean (79 files, also `--platform darwin`) | clean (77 files at `21cafe6`) |
| idle sensor | n/a | counts up correctly, matches `ioreg` |
| lock, sleep, pause, camera | n/a | **PENDING** |

Side note: `uv sync` on the Mac removed PyInstaller from the environment because packaging is an optional group. Building the app bundle needs `uv sync --group packaging` first.

## 13. Limitations

- Every fatigue and presence comparison is synthetic. The simulator was written by the same person who wrote the rules, so it shares their assumptions.
- Closures-only fatigue is mostly missed (3/18), and nothing detects fatigue with 25% frame dropout.
- One Mac test failure is unexplained.
- The 160 ms tick was not reproduced, so its cause is a hypothesis.
- The break offer is marked delivered even if the character was too busy to show it (Phase 4).

## 14. Recommendations

1. Merge Phase 3 only after the PENDING Mac sections are filled and reviewed.
2. Keep the conservative engine with the shorter hold. Do not add a closures-only shortcut until there is real data on resting eyes against tired eyes.
3. Choose the default frame rate from the Mac benchmark and the replay together: the lowest rate whose blink recall stays at or above 0.95 against 30 fps, and whose CPU saving is real.
4. Hunt the remaining flake with memory pressure and full logs before calling the suite stable.
5. Start Phase 4 with step 1 of the design (interruption table), which changes no behaviour.

## 15. Commits (Phase 3.1, on `feat/phase-03-human-state`)

```
COMMITS
```

`main`: `303b9dc` Merge Phase 2 and 2.1 (`--no-ff`).

## 16. Questions for review

1. Is a 90 s faster but still ~4.5 min median fatigue response acceptable, given the false-alert result? Or does Rimo want closures-only fatigue caught, accepting break offers while resting eyes?
2. Is 120 s the right camera-off "still here" dwell, or should it follow the break-reminder logic instead?
3. Should the character tell the policy when it could not show a break offer (Phase 4), so that the offer can come back later?
