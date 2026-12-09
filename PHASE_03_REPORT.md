# Phase 3 report: human-state intelligence

Branch `feat/phase-03-human-state`, pushed and not merged. Phase 4 has not been started.

**Status: complete, awaiting architectural review.** The engine, app integration, diagnostics, tests, the synthetic evaluation and one voluntary 30-minute session on the Mac (camera off) are done. Every evaluation number below is **exploratory**; none is validated.

**Branch base.** Phase 2 is **not yet merged into `main`**: Rimo chose to hold the merge for review of `PHASE_02_1_REPORT.md`. This branch therefore sits on `feat/phase-02-perception` and includes the Phase 2.1 fixes through a merge commit (`6002ef4`). When Phase 2 is merged into `main` with `--no-ff`, its commits stay identical and this branch needs no rebase.

**Effect of the Phase 2.1 real-camera findings on this phase.** On the Mac, looking down reads as positive pitch (+2° to +12°), not the large negative pitch assumed here. Phase 2.1 fixed eye state by lowering the closure threshold (0.40 × the open-eye baseline) instead of relying on the pose gate. In this branch, the "looking down" diagnostic share now counts pitch above +5°, the simulator's keyboard glances now use +7° pitch, and two tests that assumed negative pitch were corrected. The synthetic evaluation was re-run: every number is unchanged, but the protection against keyboard glances now comes from the threshold rather than the pose gate.

## 1. Architecture decisions

| Decision | Why |
|---|---|
| New package `moyena.state`, containing no Qt. A test checks in a fresh interpreter that importing it loads no PySide6. | The brief requires an estimation engine free of Qt. It also makes the engine deterministic to replay in tests and evaluation. |
| Five separate layers: raw observations → evidence windows → personal baseline → estimation → policy. Rendering is a sixth layer outside the package. | Each layer can be tested and swapped on its own, and diagnostics can show every intermediate value. |
| One engine, `HumanStateEngine`, driven by the clock: you call `on_*()` for inputs and `tick(now)` once a second. | No threads and no hidden timers. The Qt `StateController` owns the 1 s timer and calls the engine only on the UI thread. |
| Camera-free operation is the normal case, not a fallback. | Presence and activity come from idle time, the lock flag and sleep detection whenever the camera is off, blocked or missing. |
| Separate dimensions: presence, activity and fatigue evidence. | One person can be present, idle and have insufficient fatigue evidence all at once. Nothing is forced into a single label. |
| Rule-based estimation. No learned model. | No labelled data exists yet (B9). The rules are readable, and every estimate carries its evidence as text. |
| Greetings moved from the Phase 2 presence reaction into the policy. | Phase 2 greeted whenever the camera saw a face, including when the camera was just switched on. Now the greeting comes only after a confirmed return. The Phase 2 test was updated to match. |

## 2. Files

**New:**

- `src/moyena/state/`
  - `schema.py`: estimate types
  - `activity.py`: sensors
  - `evidence.py`: evidence windows
  - `baseline.py`: personal baseline
  - `estimation.py`: the estimators
  - `policy.py`: the behaviour policy
  - `engine.py`: wiring
  - `events.py`: bus events
  - `simulation.py`: synthetic scenarios
- `src/moyena/ui/state_controller.py`
- `src/moyena/character/state_reactions.py`
- `scripts/evaluate_state.py`
- `scripts/state_session.py`
- `tests/test_state.py` (31 tests)
- `docs/phase3/evaluation/phase3-synthetic-*.json`

**Modified:**

- `app.py`: wiring, quiet mode, and click-to-dismiss.
- `character/state.py`: adds `SUGGESTING_BREAK`, `suggest_break()` and `dismiss_suggestion()`.
- `core/events.py`.
- `character/perception_reactions.py`: `greet=False`, so it now only sets the badge.
- `ui/tray.py`: adds Quiet Mode, "Forget What Moyena Learned" and "Diagnostics…".
- `ui/diagnostics.py`: adds the Human state tab.
- `ui/renderer.py`: draws the "break?" bubble.
- `ui/overlay.py`.
- `tests/test_perception_qt.py`: 4 new tests and 1 adapted test.

## 3. Human-state schemas

`Estimate` (one per dimension, on every tick) contains:

- `state`
- `evidence`: tuple of readable facts
- `coverage`: 0–1, the share of the relevant window actually observed
- `reliability`: the label LOW, MEDIUM or HIGH (heuristic, **not a probability**)
- `timestamp`
- `since`: when the current state began
- `abstain_reason`
- `transition_reason`

`HumanState` holds presence, activity and fatigue estimates, plus a `SensorReport`. The report gives the camera, activity and lock sensors, each as available, disabled, unavailable or obstructed.

| Dimension | States |
|---|---|
| Presence | present, absent, unknown |
| Activity | active, idle, unknown |
| Fatigue evidence | insufficient, low, elevated |

`BehaviourDecision` contains:

- `kind`: none, greet, stay_quiet or suggest_break
- `reason`
- `suppressed`: the behaviours that were warranted but held back, each with why
- `cooldowns`

## 4. Non-camera awareness (B2)

| Signal | Source | Permission |
|---|---|---|
| Seconds since last input | IOKit `IOHIDSystem` → `HIDIdleTime`: one number kept by the system | None. No events, keys or positions are read, and neither Accessibility nor Input Monitoring is involved. |
| Screen locked | `CGSessionCopyCurrentDictionary()` → `CGSSessionScreenIsLocked` | None |
| Sleep and wake | Compares a clock that runs during sleep (`CLOCK_MONOTONIC` on macOS) with `time.monotonic()`, which stops during sleep in Python 3.11 on macOS | None |
| App lifecycle | Moyena's own events: start, pause, resume, hide, show | None |

All of these are polled once a second, and each poll takes microseconds. On other platforms the source reports "unknown", and activity then abstains rather than reading as idle.

**Verified on the Mac** (M3, macOS 26.0.1; `docs/phase3/evaluation/phase3-session-20261208-023902.json`). In a 30-minute camera-off session, both idle sensing and lock sensing reported available, and they drove the presence and activity estimates. No permission prompt appeared.

## 5. Temporal feature definitions (B3)

Observations are folded into 1-second buckets, keeping at most 300 of them, so memory stays fixed. The summaries cover 15 s, 60 s and 5 min.

| Feature | Definition |
|---|---|
| camera / visual / face-seen coverage | Seconds with camera observations, or with a VALID face, or with any face, divided by the window span. Frame steps over 0.3 s are not counted. |
| eye-known seconds | Seconds whose eye state was OPEN or CLOSED. Pose-gated, missing, blocked or no-face time is excluded. |
| eye-closed share | Closed seconds divided by eye-known seconds. |
| blink rate | Completed blinks per minute **of eye-known time**. It is `None` unless eye-known time reaches max(10 s, half the window). |
| mean blink duration | Average of completed BLINK events. |
| slow / prolonged / unknown closures | Counts of the Phase 2.1 closure categories. Unknown closures never feed any rule. |
| long mouth openings | Mouth open for 1.5 s or more, counted once per opening. It is not interpreted as a yawn. |
| mean pitch and yaw, looking-down share | From valid frames. Looking down means pitch above +5° (`LOOKING_DOWN_PITCH`; positive pitch is head down on the measured Mac camera). This share is diagnostic only and feeds no rule. |
| activity coverage, input-active share | Seconds with an idle reading, and the share of those with input in the last 5 s. Unknown idle time is excluded. |
| seconds since input | The latest idle reading plus its age. It is `None` if the reading is more than 5 s old. |

Missing information adds nothing to either side of a ratio, so it can never lower a rate or count against the user. All times use `time.monotonic()`.

## 6. Baseline adaptation (B4)

`PersonalBaseline` is held in memory only. A test checks that the package contains no file, pickle or database writes.

| Baseline | Learns from | Ready after |
|---|---|---|
| Open-eye EAR (median) | VALID frames with quality ≥ 0.7, eye state OPEN (so not pose-gated), at most 5 per second, kept for about 10 minutes | 300 samples, about 60 s |
| Blink rate (median of per-minute rates) | Complete minutes with ≥ 45 s eye-known time and no slow or prolonged closure; the last 30 kept | 3 minutes |
| Blink duration (median) | Completed blinks; the last 200 kept | 10 blinks |
| Pitch and yaw (median) | The same samples as the EAR | 300 samples |

Learning pauses in three cases:

- for 10 s after any slow or prolonged closure;
- while a closure over 0.5 s is in progress;
- while fatigue evidence is ELEVATED, so the baseline cannot drift toward the very behaviour it is compared with.

The baseline can be reset from the menu ("Forget What Moyena Learned") and from the diagnostics window. It is also cleared when the app quits.

## 7. Estimation rules (B5)

**Presence.** The first rule that applies wins:

1. The screen is locked: **absent** (high reliability).
2. There was input ≤ 5 s ago: **present** (high).
3. The camera tracker says present: **present**.
4. The camera says absent and there has been no input for ≥ 30 s, or idle time is unknown: **absent** (medium).
5. There has been no input for ≥ 15 min and there is no camera evidence: **absent** (low).
6. Otherwise: **unknown**, with a reason. For example: "no input for 90 s (could be reading or away)".

Transition timing:

- Present to absent needs the absent verdict to hold for 5 s, except after a lock, which applies at once.
- A change to unknown needs 30 s.
- Arriving is immediate.

An obstructed or low-light camera never produces absent. That rule comes from Phase 2.1 and is tested again here.

**Activity:**

- Locked: idle.
- Idle under 60 s: **active**.
- Idle of 120 s or more: **idle**.
- Between those two, the previous state is kept (hysteresis).
- No sensor: **unknown**, with the reason.

**Fatigue evidence** is **insufficient** unless all three hold:

- the camera is available;
- eyes were measurable for ≥ 120 s of the last 5 min;
- the personal baseline is READY.

There are five independent indicators, each measured over 5 min:

- ≥ 2 closures longer than 1 s;
- ≥ 3 slow closures;
- a blink rate ≥ 1.5× the personal rate and at least 6 per minute higher;
- a mean blink duration ≥ 1.3× the personal duration, over ≥ 10 blinks;
- ≥ 2 long mouth openings.

**Elevated** needs at least 2 indicators continuously for 60 s. The state goes back to **low** only after 120 s without them. So a single blink, closure, mouth opening or idle period can never raise it. No emotion or medical label exists anywhere in the code.

## 8. Behaviour policy (B6)

| Behaviour | Trigger | Guards |
|---|---|---|
| Greet | Absent for ≥ 60 s, then present. Sleep time is credited to the absence. | One greeting per absence episode; 10 min cooldown; quiet mode; app paused |
| Stay quiet | Presence absent or activity idle | None needed; the character just idles |
| Suggest a break (optional) | Fatigue ELEVATED for ≥ 120 s, **or** ≥ 60 min of continuous activity. A pause of 5 min or more counts as a break and resets the session. | Once per episode; 30 min cooldown; dismissal snoozes for 60 min; quiet mode; app paused; presence must be confirmed |

Presentation:

- The break offer is a small "break?" bubble with a slow sway.
- Clicking the character dismisses it.
- If it isn't clicked, it ends by itself after 45 s, and that does not count as a dismissal.

The character model only acts from plain IDLE. It never interrupts a click reaction, a drag, a greeting or sleep. Quiet mode is in the menu; for now it lasts only for the session.

## 9. Diagnostics (B7)

The diagnostics window now has two tabs: **Perception** (from Phase 2) and **Human state**. The Human state tab shows:

- sensor availability;
- whether the app is running without the camera;
- seconds since input and the active-session length;
- coverage at 15 s, 60 s and 5 min;
- eye-measurable seconds and input-active share;
- blink rates and the 5 min closure, mouth and pose evidence;
- baseline status, sample counts and any pause reason, labelled "in memory only";
- baseline values;
- each estimate with its reliability label, coverage and evidence or abstention reason;
- the last transition and its reason;
- the current decision, the behaviours held back, cooldowns and quiet mode;
- the engine tick cost;
- a "Forget personal baseline" button.

As in Phase 2, the window subscribes to updates only while it is open.

## 10. Test results

- 212 tests pass on Linux: 177 from Phase 2.1 and 35 new.
- Ruff and strict mypy are clean (73 files).
- Three consecutive full runs passed.
- New coverage includes:
  - missing frames add no eye evidence;
  - blink rate uses only eye-measurable time;
  - windows stay bounded;
  - unknown activity is not treated as inactivity;
  - baseline gating, freeze and reset;
  - no file writes in the package;
  - every presence, activity and fatigue rule, including abstentions;
  - greeting once per return, short-absence and cooldown suppression;
  - quiet mode, dismissal snooze and duplicate suppression;
  - session break and its reset;
  - camera-off operation;
  - dropouts cause no transitions;
  - a missing activity sensor gives unknown;
  - a sustained fatigue-like sequence gives one break offer, with at least 2 indicators;
  - a single 3 s closure does not raise fatigue evidence;
  - sleep, wake and greeting;
  - no Qt in the package;
  - in Qt: greeting after a confirmed return, click-to-dismiss, the quiet-mode menu, and ticks with the camera off.

Tests have **not been run on the Mac** for this branch; the Phase 2.1 tests were. The first full run in a freshly started container had timing-related failures (14 failed, 27 errors, 157 s run time under load); every later run passed. This is recorded as a flakiness risk of the camera-thread tests, not a Phase 3 defect.

## 11. Comparative evaluation (B8): synthetic, exploratory

Source: `docs/phase3/evaluation/phase3-synthetic-20261208-230851.json` (re-run after the Phase 2.1 fixes; identical to the earlier `phase3-synthetic-20261208-043850.json`). It covers 7 scenarios × 3 seeds, about 7.8 simulated hours per seed. Both methods saw identical input streams.

The **fixed-threshold baseline** works as follows:

- presence comes only from the camera tracker;
- it greets on every PRESENT, with a 30 s cooldown;
- it raises a fatigue alert when mean raw EAR stays below 0.20 for at least 1 s, with a 30 s cooldown and no pose gate.

| Scenario (hours) | Method | False fatigue alerts/h | False greetings/h | Missed returns | Presence flips/h | Presence known | Detection delay |
|---|---|---|---|---|---|---|---|
| Work day, camera on (1.73) | fixed | 28.4 | 1.16 | 0 of 2 | 3.5 | 100% | n/a |
| | engine | **0** | **0** | 0 of 2 | 3.5 | 100% | n/a |
| Work day, camera off (1.73) | fixed | 0 | 0 | 2 of 2 | 0 | **0%** | n/a |
| | engine | 0 | 0 | 2 of 2 | 9.7 | 87% | n/a |
| Heavy dropouts, 30% (1.0) | fixed | 0.33 | 1.0 | – | 0.33 | 100% | n/a |
| | engine | 0 | 0 | – | **0** | 100% | n/a |
| Fatigue onset at 30 min (1.0) | fixed | 20.3 before onset | 1.0 | – | 0 | 100% | 20 s |
| | engine | **0** | 0 | – | 0 | 100% | **305 s** |
| No activity sensor (0.97) | fixed | 21.4 | 1.04 | 0 of 1 | 2.1 | 100% | n/a |
| | engine | 0 | 0 | 0 of 1 | 2.1 | 100% | n/a |
| Camera covered for 10 min (0.67) | fixed | 31.0 | 3.0 | – | 3.0 | 75% | n/a |
| | engine | 0 | 0 | – | 0 | 100% | n/a |
| Lock + 30 min sleep, camera off (0.68) | fixed | 0 | 0 | 1 of 1 | 0 | 0% | n/a |
| | engine | 0 | 0 | **0 of 1** | 2.9 | 100% | n/a |

The engine also makes **0.58 time-on-task break offers per hour** in the two long work-day scenarios. That is one offer after 60 minutes of continuous activity, which is by design and is not counted as a false alert.

**Engine cost** in this container, which is slower than the M3:

- 13–16 µs of CPU per camera observation;
- 2.3–3.8 ms per 1 s tick, about 0.4% of one core;
- tracemalloc peak of 0.25–0.72 MB.

Mac numbers will come from `state_session.py`.

What this shows, and what it doesn't:

- **What it shows.** The fixed rule's false alerts come from the synthetic keyboard glances, where EAR falls to about 0.19 at +7° pitch, which mirrors the Phase 2.1 Mac finding. The 0.40 closure threshold, the "≥ 2 indicators for 60 s" rule and the abstention rules remove them, at the cost of a **much slower detection: 305 s against 20 s**. That trade is deliberate, because the brief says to prioritise being unobtrusive.
- **Camera off.** The engine still knows presence 87% of the time. It **misses returns from 3- and 5-minute unlocked absences**, because without a camera or a lock it treats up to 15 minutes without input as "could be reading", not "away". A return after a lock or sleep is caught.
- **What it doesn't show.** The simulator encodes my own assumptions about behaviour: blink rates, keyboard glances, and fatigue as more and longer blinks plus prolonged closures. Agreement on synthetic data says nothing about accuracy on people. None of these numbers is validated.

**Voluntary local observation:** one session from Rimo on the Mac, 30 minutes of normal work, camera off. This is n = 1 and exploratory.

| Measure | Result |
|---|---|
| Presence | present 72%, unknown 28% (no false "absent") |
| Activity | active 83%, idle 17% |
| Fatigue evidence | insufficient 100%, as expected with the camera off |
| Transitions | presence present↔unknown 3 each way; activity active↔idle 2 each way |
| Proactive decisions | **none**: no greeting and no break offer |
| Engine tick | 5.0 ms mean, 160 ms max (one outlier; the cause is not yet investigated) |

## 12. Performance benchmarks

On the Mac, camera off, from `state_session.py`: the engine tick averaged 5.0 ms (max 160 ms) at 1 Hz, which is about 0.5% of one core. The perception side, measured in Phase 2.1 (`PHASE_02_1_REPORT.md` section 6): 44% of one core with the camera on at 30 frames/s, UI tick lag max 100 ms with the camera on and 258 ms while toggling it. The state engine adds about 14 µs per observation on top.

## 13. Privacy considerations

- No new permission is used. Idle time, the lock flag and sleep detection need neither Accessibility nor Input Monitoring.
- No keystrokes, key codes, pointer positions, window titles, app names, screenshots, documents or browser history are read.
- The baseline lives only in memory. It is cleared on quit and on demand, and a test checks that the package has no persistence code.
- `state_session.py` saves only counts of transitions and decisions with their text reasons. It saves no measurements.
- No network access was added.

## 14. Known limitations

1. The single 160 ms tick on the Mac is not yet explained.
2. **Unlocked absences under 15 minutes with the camera off are not detected.** This is by design, to avoid mistaking reading for absence, so returns from them are not greeted.
3. Fatigue thresholds are engineering guesses, tuned only against the simulator. Detection takes about 5 minutes when it happens at all.
4. Presence flips between present and unknown about 10 times an hour with the camera off, during reading. The estimate is honest, but it shows up as churn in diagnostics.
5. Quiet mode is not persisted.
6. The break bubble is a placeholder visual.
7. The time-on-task break (60 minutes) uses a fixed constant, not the personal baseline.
8. No Mac test run yet for this branch.
9. The fatigue indicators depend on eye closures whose threshold was tuned on one person in Phase 2.1. A covered camera is reported as low light, not obstruction, on the Mac (safe: never absent).

## 15. Git commit history (Phase 3)

```
6002ef4 Merge Phase 2.1 fixes (eye threshold, report) into Phase 3
b107854 Phase 3: follow the real pitch direction; finalize the report
0dcf4a5 Phase 3 report: add Rimo's 30-minute camera-off session on the Mac
6789e67 Add the Phase 3 report draft and synthetic evaluation results
2513110 Add the Phase 3 synthetic evaluation and a voluntary local session script
e7938c2 Wire the human-state engine into the app
9870fac Add the human-state engine: evidence windows, baseline, estimates, policy
```

These sit on top of the Phase 2.1 commits listed in `PHASE_02_1_REPORT.md`.

## 16. Questions for architectural review

1. **Camera-off absence.** Should 5–15 minutes without input and without a camera read as absent, with low reliability? That would let returns be greeted. The cost is greeting people who were only reading.
2. **Fatigue latency against false alerts.** Is a delay of about 5 minutes with zero false alerts the right balance? Or should a single strong indicator (≥ 3 prolonged closures) be allowed after a shorter dwell?
3. **The time-on-task break** uses a fixed 60 minutes. Should it be configurable, or adapt to the user's own pattern?
4. **Quiet mode persistence.** Can it be saved in `config.toml`? It is a preference, not biometric data.
5. **Greeting rule change.** Greetings now come only after a confirmed return; switching the camera on no longer causes one. Please confirm this matches the product intent.
