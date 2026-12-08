# Moyena Phase 2.1 report: Perception hardening

Branch: `feat/phase-02-perception`. Machine for all real-camera results: MacBook Pro 14-inch (Mac15,3), Apple M3, 8 GB, macOS 26.0.1, Python 3.11.18. Every real-camera run was done by Rimo at his desk. Aggregate results are in `docs/phase2_1/measurements/`; the per-frame traces they come from stay in `~/Library/Application Support/Moyena/private/` and are not in the repository.

## 1. Verdict

| Item | Result | Critical? |
|---|---|---|
| A1 Looking down is not read as closed eyes | **Pass after a fix found with real data** (exploratory: tuned on one person) | Yes |
| A2 Covered camera: never read as absence | **Pass** | Yes |
| A2 Covered camera: detected as `CAMERA_OBSTRUCTED` | **Fail on this Mac** (known limitation, section 3) | No |
| A3 Closure categories, interrupted never counted as blink | Pass | Yes |
| A4 Shutdown safety, explicit failure state | Pass (20/20 + 15/15 real cycles, release always confirmed) | Yes |
| A5 Real-camera tests | Partly done: glasses, two people and a dark room not yet tested validly | No |
| A5 UI responsiveness | Mostly pass; one 258 ms freeze while toggling the camera (section 6) | No |
| A6 macOS .app prototype | Pass: builds, reproducible, ad-hoc signed, model not bundled | No |
| A7 Privacy and hygiene | Pass, with one open question about public history (section 8) | Yes |
| A8 Tests, Ruff, strict mypy | Pass: 177 tests, Ruff clean, mypy strict clean | Yes |

## 2. A1: head pose and eye measurement

### What the first real session showed

The Phase 2.1 design assumed that looking down shows up as a large negative pitch, and gated eye state to UNKNOWN below −12°. The first labelled session (`phase21-labelled-20261208-112257.json`) disproved that on this camera:

| Segment | Pitch (p5 to p95) | EAR median | Frames read "closed" | False closures > 0.5 s |
|---|---|---|---|---|
| Normal, eyes open | −3.4° to −0.4° | 0.285 | 70 / 1,189 | 0 |
| Keyboard, eyes open | **+2.7° to +10.4°** | **0.201** | **735 / 1,199** | **4** |
| Deliberate closures | +1.6° to +7.9° | 0.02 when closed | — | (4 real) |

Looking at the keyboard changes the measured pitch by only about 9°, and in the positive direction. Most of the downward look is done with the eyes, not the head. The shipped gate never fired.

### Methods compared (replay of the same trace, `phase21-eye-methods-20261208-113953.json`)

All methods were replayed through the real `TemporalProcessor`. "False" = a slow, prolonged or unknown closure over 0.5 s in a segment where the eyes were open.

| Method | Keyboard false | Keyboard "closed" time | Real closures kept (of 4) | Blinks (12 cued) | "Dark" segment false |
|---|---|---|---|---|---|
| Phase 2 (0.65 × baseline, no gate) | 4 | 69% | 4 | 15 | 6 |
| Pose gate −12° (first 2.1 design) | 4 | 69% | 4 | 15 | 6 |
| Pitch-conditioned baseline | 6 | 45% | 4 | 15 | 6 |
| Pose-compensated EAR | 7 | 56% | 4 | 3 prolonged (broken) | 5 |
| Gate at +5° (flipped direction) | 0 | 2% (85% unknown) | **0** (became unknown) | 14 | 4 |
| Gate ±6° around own neutral | 0 | 1% (86% unknown) | **0** | 14 | 3 |
| Threshold 0.50 × baseline | 4 | 39% | 4 | 15 | 5 |
| **Threshold 0.40 × baseline (chosen)** | **0** | **3%** | **4** | **15** | **0** |
| Threshold 0.30 × baseline | 0 | 2% | 4 | 15 | 0 (fewer normal blinks: 3 of 8) |

Pose gating in either direction fails for a basic reason: on this desk the deliberate closures were also done with the head slightly down, so any gate tight enough to catch the keyboard also hides real closures. What does separate the cases is eye openness: open ≈ 0.29, looking down ≈ 0.15–0.20, closed ≈ 0.02. The Phase 2 cut-off (0.65 × baseline ≈ 0.19) sat inside the looking-down range.

### Shipped change (commit `ed0258a`)

- `close_fraction` 0.65 → **0.40**, `open_fraction` 0.80 → **0.55** (hysteresis kept).
- The pitch gate now treats **positive** pitch as looking down, at +15° (release +12°). It is a safety net for steep tilts only; it did not fire in any real segment.
- Raw EAR stays available separately from eye state; UNKNOWN is never shown as closed (unchanged).
- New tests: keyboard-like EAR at +8° stays OPEN; negative pitch does not gate.

### Confirmation run (fresh session, `phase21-labelled-20261208-160106.json`, `phase21-eye-methods-20261208-175318.json`)

| Segment | Eye state "closed" frames | Closures |
|---|---|---|
| Normal | 61 / 1,184 | 14 blinks, 0 false |
| Keyboard | 41 / 924 | 13 blinks, 0 false |
| Blinks (12 cued) | 46 / 762 | 20 blinks |
| Closures (4 cued) | 284 / 691 | 3 prolonged + 2 unknown (25 frames of poor tracking with the head at up to −32°) + 3 blinks |

**Honest limits.** In this second run Rimo looked down less (keyboard EAR median 0.31, pitch median −0.2°), so it confirms there are no regressions but does not re-test the hard case as strongly as the first run. The threshold was chosen and scored on the same first session. Treat it as **exploratory, one person, one camera**. Blink counts run above the cued count (15 and 20 for 12 cues); natural blinks between cues explain some of it but over-counting cannot be ruled out without a ground-truth video, which this phase does not record.

## 3. A2: covered camera

Covered-camera segments from two runs (`phase21-eye-methods-20261208-114758.json`):

- While covered, statuses were 465 `low_light`, 90 `no_face`, 0 `camera_obstructed`. Presence went to **unknown, never absent**. This was also true in the first run. The safety requirement holds.
- Detection did not work. A hand lets light in: covered frames reached contrast 21 and detail 6.5, while normal uncovered frames went as low as contrast 7.4 and detail 3.3. The ranges overlap.

Seven rules were replayed on every segment. The best (contrast ≤ 15 and detail ≤ 2.5) took 5.7 s to confirm a cover and fired for 1.4 s after uncovering. The others never confirmed. None is good enough to ship, so the shipped rule (contrast ≤ 6, detail ≤ 3, confirmed after 1 s) is unchanged. It will catch a fully opaque cover (tape, a shutter) but not a hand. Distinguishing a covered lens from a dark room was **not tested**: both "dark" runs were in daylight and the camera's auto-exposure kept brightness at 127–167.

## 4. A3: closure categories

Blink ≤ 0.5 s, slow ≤ 1 s, prolonged > 1 s, unknown when the closure is interrupted (face lost, head turned, gap) or its start was not seen. Interrupted closures never count as blinks (tests `test_turning_away_mid_closure_ends_it_as_unknown`, `test_blink_after_looking_back_up_needs_an_open_sample_first`). Real data: the second closures run produced 2 `unknown` events exactly where tracking was lost.

## 5. A4: shutdown safety

`stop()` joins both workers within 3 s; if a worker lingers or the capture thread did not confirm release, the state becomes `RELEASE_UNCONFIRMED`, the app refuses to start a new session, and a 500 ms reaper clears the state once the thread exits. No multiprocessing: OpenCV's AVFoundation read is bounded at 1 s internally, so a thread join is sufficient.

| Real-camera cycles | Count | Reached active | Stop mean / max | Release unconfirmed | Threads left |
|---|---|---|---|---|---|
| Labelled session | 20 | 20 | 84.6 / 102.1 ms | 0 | none |
| Benchmark | 15 | 15 | 95.1 / 175.5 ms | 0 | none |

App quit: 132 ms, no perception threads left.

## 6. A5: performance and UI responsiveness (`phase21-benchmark-20261208-113224.json`)

| Metric | Phase 2 (run S) | Phase 2.1 |
|---|---|---|
| Valid updates/s | 20.8 | 29.9 |
| Inference mean / p95 | 10.9 / 13.3 ms | 11.9 / 12.8 ms |
| CPU, camera on (% of one core) | 31.8 | **44.3** |
| CPU, paused | 2.9 | 2.2 |
| UI tick lag, camera on: mean / max | — | 0.57 / 99.9 ms (2 ticks over 50 ms in 120 s) |
| UI tick lag while toggling the camera 15 times: max | — | **257.9 ms** (14 ticks over 50 ms) |
| Network sockets | none | none |
| Peak memory | — | 335 MB |

CPU rose because the camera now delivers a full 30 frames/s (Phase 2 got 21–23) and every frame is processed. The freeze while toggling comes from `stop()` joining the workers on the UI thread. Both are recorded as known issues (section 10) rather than fixed in this phase, because the fixes (frame-rate cap; asynchronous stop) touch the shutdown path that A4 just made safe.

Not yet tested validly: glasses (the run used sunglasses, so the face was lost), two people (skipped), a truly dark room (section 3).

## 7. A6: macOS .app prototype (`phase21-app-20261208-113739.txt`)

`scripts/build_macos_app.sh --twice` with PyInstaller 6.22.3 (dependency group `packaging`).

| Check | Result |
|---|---|
| Build time | 19 s |
| Bundle | 306 MB, 598 files |
| `NSCameraUsageDescription` | Present, plain-language |
| Signature | Ad hoc, `codesign --verify --deep --strict` ok |
| Gatekeeper (`spctl`) | Rejected, as expected without a paid certificate |
| Model bundled | No (fetched and hash-verified on first run) |
| Reproducibility | Two builds: 0 differing files |

No certificate was bought and nothing was notarised.

## 8. A7: privacy and hygiene

- Per-frame traces are written only to `~/Library/Application Support/Moyena/private/`; `.gitignore` also blocks `private/`, `*.private.json`, `*.trace.json` and `recordings/`.
- Everything in `docs/phase2_1/measurements/` is aggregate (counts, percentiles, ranges); checked for home-folder paths before commit.
- The diagnostics screenshot shows numbers only, no camera image.
- No network sockets while the camera is on (`lsof`).
- **Open question:** commit `730c8dc` removed a home-folder path from `PHASE_01_REPORT.md`, but the path is still in the public history of `main`. Removing it needs a history rewrite of a public branch; that is Rimo's decision, not something to do inside a merge.

## 9. A8: automated checks

177 tests pass; Ruff check and format clean; mypy strict clean (58 source files). Two engine tests failed once each in the first full run on a freshly started container and passed in every later run (3 full runs, 4 engine-only runs); they are timing-sensitive under load and are noted as a flakiness risk.

## 10. Known issues carried forward

1. Covered-by-hand is reported as low light, not obstruction (safe, but less informative).
2. Dark room vs covered lens not tested.
3. Glasses and two-people not tested.
4. CPU 44% of one core with the camera on.
5. Up to 258 ms UI freeze when the camera is switched off.
6. Eye threshold tuned on one person; blink counts may run high.
7. Two timing-sensitive engine tests.

## 11. Commits

```
91e18f8 Gate eye state on head pose and categorise closure events
e1a0a3e Detect a covered camera and never read it as user absence
685223a Report RELEASE_UNCONFIRMED when a camera worker misses the stop deadline
5717e6b Diagnostics: frame statistics, eye-state reason and closure categories
730c8dc Keep private recordings out of the repo; remove a home-folder path from a report
f195b41 Add the labelled real-camera session, eye-method replay and a UI-lag probe
8bc048a Add a macOS .app prototype (PyInstaller, ad-hoc signed) and --self-check
a872bc4 Replay: sweep gates in both pitch directions, relative gate, signed compensation, distributions
57f9267 Replay: sweep closure thresholds and a tilt-dependent deeper threshold
ed0258a Eye closure: deeper threshold and correct pitch direction, from real data
c878978 Replay: sweep obstruction rules on every segment
```
