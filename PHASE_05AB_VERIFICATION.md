# Phase 5A/5B: essential macOS verification

Date: 9 December 2026. Mac: MacBook Air M3, 8 GB, macOS 26.0.1. Branch
`feat/phase-05-expressive-intelligence` at `d4ff242` (tests, overlay check,
benchmark) and `cded8ab` (tests, movement check; it adds only docs, a script
and tests). Phase 4 comparison: `main` at `5937369`.

## Verdict

Phase 5A/5B can be merged. No critical bug and no privacy problem was found.
Two results were not clean, and neither is new in Phase 5:

- The focus check failed in some runs. Most failures happened while the Mac
  was in use, when an app switch or a click on the window changes the
  frontmost app. Phase 4 also failed 1 of 6 hands-off overlay runs, so the
  launch activation is not new. It goes to the polish backlog with a
  candidate fix.
- One of six movement-check runs reported +5.4 MB after cleanup, with
  10 to 15 GB of swap in use; the other five went down 5 to 13 MB. Backlog,
  re-check on a quiet Mac.

Animation CPU is about 2.2 times Phase 4 on the Mac, but under 6 % of one
core. Judged not a blocker; it is in the backlog with the likely fix.

## Results

| Check | Result |
|---|---|
| Full test suite, Mac | 810 passed at `d4ff242`; 812 passed at `cded8ab`; 0 failed, 0 skipped |
| Full test suite, Linux | 810 passed, 2 skipped (macOS only) |
| `tests/test_privacy.py` | passed |
| Overlay check, always visible | 2 of 2 PASS; level 25; focus handed back |
| Overlay check, floating | 5 of 7 PASS; level 3. Both failures: frontmost app changed while Moyena was not active; the Mac was in use around then |
| Movement boundaries (`scripts/check_movement_macos.py`) | PASS in all 6 runs: up to 6 trips and 2,279 frames per run, 0 frames outside the screen's available area, native window frame deviation 0.0 px |
| Drag interrupts a roll | PASS in all runs: the press cancels the trip at once, DRAGGING, then back to idle at the drop point |
| Pause, hide, quiet, calm | PASS in all runs: each stops a trip; pause and hide stop the frame timer and refuse new trips |
| All 12 expressions, Jelly Mochi | PASS in all runs: 12 of 12 painted, each differs from neutral |
| Focus during movement | PASS in the hands-off runs (one plain, one with the Qt launch setting). FAIL in the 3 runs while the Mac was in use (the frontmost app changed, or the window was clicked) |
| Resource cleanup | PASS in 5 of 6 runs: timers 0 of 4 active, no extra threads. One run +5.4 MB (see above) |
| Camera privacy | PASS: the refusing camera and landmark-model factories were called 0 times in every movement check and all 7 benchmark runs |

## Resources (Mac, median of 3 runs, 25 s per phase, % of one core)

| | Phase 4 CPU | Phase 5 CPU | Phase 4 RSS | Phase 5 RSS |
|---|---|---|---|---|
| Idle | 1.78 | 2.56 | 33.0 MB | 37.7 MB |
| Animation | 2.51 | 5.60 | 34.6 MB | 33.8 MB |
| Paused | 0.66 | 0.63 | 21.3 MB | 22.7 MB |
| Hidden | 0.48 | 0.62 | 23.0 MB | 20.7 MB |

- Movement on but left alone: 2.25 % (no trip started in the window).
  Moving nearly all the time: 7.16 %, about 36 MB, 58 fps.
- Frame timers stopped while paused and hidden in all runs.
- A frame takes about 0.6 ms to paint instead of 0.2 ms. That is the
  animation cost. The Linux comparison shows the same cause
  (`docs/phase5/BENCHMARK_P4_VS_P5.md`).
- Conditions were poor: 10 to 15 GB of swap, file syncing at 30 to 99 % CPU
  and another long job running. The CPU gap held in every run; the RSS
  figures are not reliable.

## Code review findings (minor, in POLISH_BACKLOG.md)

- Rolling home can show the eyes facing the wrong way when a trip started
  away from the resting place.
- Possible, not reproduced: a right-click during a drag might leave the
  character "held" until the next drag.
- Explore waits for about 2 minutes without input, so it can look inactive
  while the Mac is in use.
- A config that already says `skin = "classic"` keeps Classic. A new config
  starts with Jelly Mochi.

## Not tested

A second display, full-screen apps and Spaces with movement, the packaged
app with Phase 5, and the real camera.
