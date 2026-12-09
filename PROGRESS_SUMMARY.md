# Moyena progress summary

As of Tuesday 8 December 2026, 9:45 PM ET.

## Roles

- Product owner: Rimo
- Architect, researcher, technical decision-maker and reviewer: ChatGPT
- Implementation, debugging, testing and reporting: Claude

## Project identity (decided 7 December 2026)

- Moyena is an independent AI desktop companion that grew out of the Human-Drowsiness-Detection project.
- **It is unrelated to the Android project at `swapdrimo17/moyena`.** Nothing from that project is integrated, referenced or reused. Android sync, shared backends and cross-device work are off the roadmap.
- Code: `~/human_detection/moyena` on Rimo's Mac. GitHub: `swapdrimo17/moyena-companion`, which is **public**. Rimo confirmed this repository; the brief's name "moyena-desktop" was never created.

## 1. Repository audit (done)

- The legacy drowsiness code is a tutorial-level demo: fresh installs fail, there are no tests and no licence, and it ran at 3.8 fps on this Mac.
- It also reused a stale "eyes closed" prediction when no face was visible.
- Report: `audit/REPOSITORY_AUDIT.md`.

## 2. Architecture decision (done)

- Build Moyena as a clean, separate app.
- Copy no upstream code or model.
- Stack: Python 3.11, PySide6, uv, pytest, Ruff, strict mypy, TOML config.

## 3. Phase 1: application foundation (done, on `main`)

- A transparent always-on-top character with click reactions, dragging, a menu, and pause, hide and quit.
- A typed event bus, character state kept separate from the UI, and monotonic timing.
- 55 tests. Paused or hidden CPU is about 0.05% of one core.
- Six commits (`4760274` … `341d2be`), pushed to `main` on moyena-companion.
- Report: `moyena-phase1/PHASE_01_REPORT.md`.

## 4. Phase 2: Human Perception Engine (done; merge held for review)

Branch `feat/phase-02-perception` is pushed and **not merged**. It holds 13 commits after `341d2be`, ending with the report commit `a45d799`.

Full report: `PHASE_02_REPORT.md` in the repo root on that branch (copy in `moyena-phase2/`).

**What it does**
- An optional webcam pipeline: camera → newest-frame buffer → MediaPipe Face Landmarker → eye, mouth and head-pose measurements → reliability status → time-based signals (blinks, closure duration) → typed events → presence with hysteresis → temporary character reactions (greeting, away, camera-unavailable badge).
- An optional diagnostics panel.

**Privacy**
- The camera is off at every launch and turned on only from the menu.
- A green badge shows whenever the camera is in use.
- The camera is released on pause, hide, disable and quit.
- Processing is local only, with no images stored. Blendshape (expression) output is switched off.
- The model is downloaded once by `scripts/fetch_model.py` and verified with SHA-256. It is not in git.

**Legacy bug:** fixed and verified on real camera traces. Losing the face resets eye closure, and missing data never counts as eyes closed.

**Results on the MacBook Pro M3, 8 GB, macOS 26.0.1, all measured:**
- **Tests:** 141 pass, and Ruff and strict mypy are clean on both Mac and Linux.
- **Updates:** 20.8 valid updates per second with the user present, against a target of 15.
- **Model time:** 10.9–12.7 ms mean, 13.3–16.2 ms p95.
- **Dropped frames:** 10 of 41,605 in 30 minutes, with 0 camera failures.
- **Memory:** flat at about 91 MB for 30 minutes.
- **Paused / hidden CPU:** 0.04% / 0.07%, the same as Phase 1.
- **Camera on:** about 32–40% of one core, including benchmark overhead.
- **Network:** no sockets.

**Bugs found on the Mac and fixed**
1. Camera permission couldn't be granted, because OpenCV asked from a worker thread. Moyena now asks from the UI thread.
2. Strict mypy failed on macOS.
3. A closure whose start wasn't seen was counted as a blink.

**Manual tests:** 8 of 10 scenarios were run by Rimo. Glasses and a second person in view are untested.

## 5. Phase 2.1: perception hardening (done; merged into `main` as `303b9dc`)

Same branch, `feat/phase-02-perception`, now ending at `610fccd`. Rimo chose to hold the merge until the architect reviews the report. Report: `PHASE_02_1_REPORT.md` (copy in `moyena-phase3/`).

- **Eye state (A1): fixed with real data.** On Rimo's Mac, looking at the keyboard reads as *positive* pitch (+2° to +12°) with eye opening 0.15–0.20; open is about 0.29 and closed about 0.02. The planned pose gate never fired. The fix lowers the closure threshold to 0.40 × the open-eye baseline. Keyboard false long closures went from 4 to 0, and all 4 deliberate closures were still caught. A fresh session showed no regressions. Exploratory: one person, one camera.
- **Covered camera (A2): safety holds, detection fails.** A hand over the lens gives "low light" and "presence unknown", never "absent". But light leaks around a hand, so the frames overlap with normal ones and `CAMERA_OBSTRUCTED` is not detected. Recorded as a known limitation.
- **Shutdown (A4): pass.** 35 real on/off cycles, release always confirmed, no threads left.
- **App (A6): pass.** `Moyena.app` builds in 19 s, 306 MB, ad-hoc signed, reproducible, camera text present, model not bundled.
- **Performance:** 30 frames/s, 12 ms inference, 44% of one core with the camera on, no network. One 258 ms UI freeze while toggling the camera.
- **Not tested validly:** glasses (sunglasses were used), two people, a truly dark room.
- 177 tests, Ruff and strict mypy clean.

## 6. Phase 3: human-state intelligence (done; pushed, not merged)

Branch `feat/phase-03-human-state`, ending at `ed2469c`. Sits on the Phase 2 branch and includes the Phase 2.1 fixes. Report: `PHASE_03_REPORT.md` (copy in `moyena-phase3/`). Phase 4 has not been started.

- A layered, Qt-free state engine: observations → 15 s / 60 s / 5 min evidence windows → in-memory baseline → presence, activity and fatigue estimates (each with evidence, coverage, reliability and an abstain reason) → a deterministic behaviour policy (greet after a confirmed return, break offers, cooldowns, quiet mode, dismissal).
- Works with the camera off, using macOS idle time, screen lock and sleep. No Accessibility or Input Monitoring permission, no keystrokes, nothing persisted.
- Synthetic evaluation against a fixed-threshold baseline: 0 false fatigue alerts per hour against 20–31, at the cost of detection in about 305 s against 20 s. Unlocked absences under 15 minutes with the camera off are not detected, by design.
- Rimo's 30-minute camera-off session: no false "absent", no proactive messages.
- 212 tests, Ruff and strict mypy clean.

## 6a. Phase 3.1: intelligence hardening (done; pushed, not merged, submitted for review)

Same branch, `feat/phase-03-human-state`. Reports: `PHASE_03_1_REPORT.md` and `PHASE_04_DESIGN.md` (copies in `moyena-phase3/`). Phase 2.1 was merged into `main` with `--no-ff` (`303b9dc`). Phase 3 is not merged, and Phase 4 is not started.

- **Test instability explained and fixed.** One stalled worker and a fixed 3 s wait cascaded into 40 failures. Tests are now failure-isolated. One intermittent single failure remains (once on the Mac, once on Linux); the test is not yet identified.
- **Presence is no longer guessed.** Idle or locked now means *unknown*, never *absent*; only the camera can say "away". On the Mac, a 10-minute lock got exactly one "welcome back" (`session_resumed`), a 2-minute lock none, and an 81 s sleep was measured within 1 s (`time.monotonic` stops during sleep, as assumed).
- **Fatigue:** kept the conservative engine and shortened its hold times. Median detection went from 363 s to 273 s on held-out synthetic data, with no added false alerts in 108 non-fatigue hours. Closures-only fatigue is still mostly missed; catching it would also alert on resting eyes.
- **Camera off no longer freezes the UI:** the disable call blocks for at most 8.5 ms on the Mac (was 258 ms).
- **Frame rate:** the M3 camera delivers 22–23 fps. Short-blink recall drops fast below 15 fps (0.25–0.64 at 5 fps), while long closures survive at any rate. The default stays at every frame. A rate-cap bug found by the benchmark was fixed.
- **160 ms tick not reproduced:** the worst tick in 10 minutes was 7 ms.
- **The Mac is memory-starved:** 8 GB of RAM with about 10 GB of swap in use. One 7.9 s freeze with the camera on is probably paging. Re-measure on a clean Mac before merging.
- Preferences (quiet mode, break reminder, interval) are saved; the camera is still off at every launch. The pitch contradiction in the Phase 3 report is fixed.
- Not tested this phase: prescription glasses, two people, real low light, covered camera.
- 244 tests on Linux; Ruff and strict mypy clean.

## 7. Open items for the architect (from the Phase 2 report)

1. Should 0.5–1 s eye closures count as "slow blinks"?
2. ~~Add a "camera obstructed" status?~~ Added in 2.1. A covered lens never reads as absent, but a hand cover is not detected as obstruction on the Mac.
3. ~~Looking down lowers the eye-opening measure.~~ Fixed in 2.1 with a deeper closure threshold; head-pitch compensation was tested and rejected.
4. ~~When should Moyena become a signed `.app`?~~ An ad-hoc-signed prototype exists (2.1); a paid certificate is out of scope.
5. MediaPipe brings in unused dependencies (+283 MB). Accept that for now?
6. Google has not yet answered whether Apache 2.0 covers the whole `.task` model bundle.
7. The repository is public. Should it stay public now that it contains camera code?

Also open: Phase 2.1 report section 8 (a home-folder path remains in the public history of `main`), the five review questions at the end of the Phase 3 report, and the four at the end of the Phase 3.1 report.

## 8. Other notes

- Rimo's Mac has 8 GB of RAM and was using about 10 GB of swap during the Phase 3.1 runs. Close other apps or restart before any timing measurement.
- Rimo's home folder is itself a git repository with no remote, which looks accidental. `~/human_detection/moyena-src.tar.gz` can be deleted.
- Raw measurement files stay on the Mac in `~/human_detection/moyena/measurements/`, which is untracked. The per-frame manual-test traces are deliberately not committed.

Phase 4 has not started. Its design (`PHASE_04_DESIGN.md`) awaits approval.
