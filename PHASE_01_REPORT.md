# Moyena Phase 1 report

Date: 7 December 2026. Status: Phase 1 complete. Active-rendering CPU on the Mac was measured only with 20 s phases (run C, section 5).

## 1. Files created or modified

All files are new, in `~/human_detection/moyena/` (its own git repository, no remote). No existing file in `~/human_detection` was modified. The legacy drowsiness code and model were not copied or referenced.

| Path | Purpose |
|---|---|
| `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore` | Project, pinned dependencies, Python 3.11 |
| `README.md` | Launch and usage instructions |
| `docs/architecture.md` | Architecture |
| `PHASE_01_REPORT.md` | This report |
| `src/moyena/__init__.py`, `__main__.py` | Version, CLI entry point, logging, exception hooks |
| `src/moyena/app.py` | Wiring, event loop, signal handling, shutdown hooks |
| `src/moyena/config.py` | TOML load/validate/atomic save |
| `src/moyena/core/events.py`, `event_bus.py`, `lifecycle.py` | Typed events, pub/sub, lifecycle |
| `src/moyena/character/state.py`, `movement.py` | Behaviour state machine, screen geometry |
| `src/moyena/ui/overlay.py`, `renderer.py`, `tray.py` | Window and input, placeholder drawing, menu and menu bar icon |
| `src/moyena/ui/macos.py` | *Added:* macOS accessory-app policy and launch focus hand-back (see section 7) |
| `src/moyena/assets/.gitkeep` | Empty; the placeholder is drawn in code |
| `tests/` (7 files) | 55 tests |
| `scripts/measure.py` | Reproducible performance measurement |
| `measurements/` (on the Mac only, untracked) | `results.json` and 4 pose PNGs from the last Mac run |

Stray file: `~/human_detection/moyena-src.tar.gz` is the archive I used to copy the project onto the Mac. Deleting files is disabled for my folder access, so it's still there. You can delete it.

## 2. Implemented functionality

- **Overlay:** frameless, translucent, always on top, 120 px tall (about 102 px wide). No rectangular background: the corners are fully transparent, which a test checks. The window never takes keyboard focus (`WindowDoesNotAcceptFocus`, `WA_ShowWithoutActivating`, `NoFocus`). On macOS it runs as an accessory app with no Dock icon. Qt on macOS activates a process in place of the frontmost app that launched it (seen in Qt's log: "Launched with ... as frontmost application. Activating ... instead"), so starting Moyena from Terminal took focus from Terminal. Moyena now remembers the frontmost app before the event loop starts and reactivates it the first time Moyena becomes active. Verified on the Mac: the frontmost app stays the launching app throughout.
- **Character:** an original vector placeholder (a rounded "pebble" with eyes). Idle has breathing and blinking. A click gives a hop with happy eyes. Dragging shows wide eyes. Paused shows it asleep with a "z". It is drawn in logical pixels, so Retina rendering is sharp: the Mac run reported a device pixel ratio of 2.0.
- **Screens:** the window is clamped to the available geometry (menu bar and Dock excluded) of the screen holding its centre, or the nearest screen. It re-clamps on screen add/remove, primary change and geometry change.
- **Interaction:** a click on the body triggers a 1.2 s reaction. Dragging past the system drag threshold moves the window, and the position is saved on drop and on exit and restored at launch. The right-click menu and the menu bar icon offer Hide/Show, Pause/Resume and Quit.
- **Lifecycle:** quitting from the menu, SIGINT or SIGTERM leads to one ordered shutdown (save config, close window, remove tray icon, restore signal handlers). There are no threads and no child processes. No timers run while paused, hidden or occluded.
- **Logging:** stderr plus a rotating file at `~/Library/Logs/Moyena/moyena.log`. Unhandled exceptions in the main thread, other threads and handlers are logged.
- **Privacy:** no camera, microphone, screen recording, accessibility or network APIs are used, and nothing requests those permissions. There is no telemetry. The only dependency is PySide6-Essentials.

## 3. Architecture decisions

See `docs/architecture.md`. The main ones:

1. **The core has no Qt imports.** Events, bus, lifecycle, character state, geometry and config are plain Python and unit-tested without a display.
2. **Synchronous typed event bus.** Handlers subscribe to an exact event class. A failing handler is logged and the others still run. The bus is deliberately single-threaded: future background workers must hand results to the UI thread first (for example through a queued Qt signal).
3. **No polling.** The state machine exposes `next_deadline()`, and the UI arms a single-shot timer for it. The frame timer runs only when something is visibly animating (idle 24 fps, reaction/drag 60 fps). Signals reach the Qt loop through `set_wakeup_fd` and a `QSocketNotifier`, so no wake-up timer is needed.
4. **Monotonic time** (`time.monotonic`) for all durations, with an injectable clock for tests.
5. **Atomic config writes** (temp file, fsync, rename). Corrupt files are moved aside instead of overwritten. A 20-line TOML writer avoids a dependency.
6. **The occlusion-aware frame timer** came from the Mac measurements: macOS stops painting covered windows, but the timer kept firing. The timer now also stops when the window is not exposed, and restarts on the next expose event.

## 4. Test results

| Check | Linux container (Python 3.11.15) | Mac (Python 3.11.18) |
|---|---|---|
| `pytest` | 54 passed (before the focus fix) | 55 passed |
| `ruff check` | clean | clean |
| `ruff format --check` | clean | clean |
| `mypy` (strict; src, tests, scripts) | clean | clean |

The first Mac run found one macOS-only mypy error, 8 ruff findings in `scripts/measure.py` and a Qt warning at shutdown (`QBackingStore::flush() called ... which does not have a handle`). All of them are fixed, and the second Mac run confirmed the fixes.

Test coverage by area: event dispatch (6), character state transitions (9), movement boundaries (13 including parametrised cases), configuration persistence (9), lifecycle (10), and Qt integration on the offscreen platform (8). The Qt tests cover window flags, transparent corners, timers stopping when paused/hidden/not exposed, the reaction deadline timer, quit saving the position, and SIGTERM quitting the event loop.

## 5. Performance measurements

**Machine:** MacBook Pro 14-inch (Mac15,3), Apple M3, 8 cores, 8 GB RAM, macOS 26.0.1 (25A362), Python 3.11.18, PySide6 6.12.1, built-in display at device pixel ratio 2.0. Other apps (ChatGPT, Claude) were running.

**Method:** `scripts/measure.py`, run from Terminal by Claude through Remote Control.
- *Startup/shutdown:* 5 runs of `python -m moyena` as a child process. "Spawn to ready" is the time from process spawn until the app logs its first event-loop turn after showing the window. After 1 s the script sends SIGTERM and records exit code, shutdown time, child processes, and whether the process is gone.
- *Steady state:* the app runs in-process for four phases of 60 s each after a 5 s warm-up: idle, active (a click every 1 s, so it reacts continuously), paused, hidden. CPU is `time.process_time()` delta divided by wall time (percent of one core). The script also records paint events, frame-timer ticks, window exposure, `ps` RSS and `getrusage` peak RSS.
- Two runs: run A at 22:30 UTC, and run B at 22:41 UTC under `caffeinate -dimsu`.

### Startup and shutdown (Mac)

| | Run A (5 launches) | Run B (5 launches) |
|---|---|---|
| Spawn to ready, ms | 1669, 1156, 564, 471, 382 | 2166, 1825, 2509, 1099, 546 |
| RSS 1 s after start, MB | 76.7–101.1 | 60.8–78.1 |
| SIGTERM exit code | 0 in all 5 | 0 in all 5 |
| Shutdown time, ms | 18.8–75.8 | 36.2–176.5 |
| Child processes / process gone / config saved / clean log | 0 / yes / yes / yes in all 5 | 0 / yes / yes / yes in all 5 |

Startup varies from 0.38 s to 2.5 s. The first launches in each batch are slowest, which suggests cold caches and memory pressure on an 8 GB machine with other apps open. I haven't verified that cause. One separate direct launch logged 3.4 s.

### Steady state (Mac)

| Phase | Run A CPU % (paints/s) | Run B CPU % (paints/s, timer ticks/s, exposed start→end) |
|---|---|---|
| Idle | 4.47 (27.4) | 1.43 (12.3, 23.8, yes→**no**) |
| Active | 0.54 (0.6) | 0.79 (0.0, 58.8, no→no) |
| Paused | 0.02 (0.0) | 0.05 (0.0, 0.0) |
| Hidden | 0.05 (0.0) | 0.03 (0.0, 0.0) |

Resident memory (Mac): peak 90.2 MB (`getrusage`). The current RSS that `ps` reported fell to 17–33 MB during the phases, because macOS compresses idle pages and `ps` RSS excludes them. Treat the peak as the realistic footprint.

What the numbers support:

- **Paused and hidden: measured, and essentially zero** (0.02–0.05% of one core, no paints, no timer ticks).
- **Clean shutdown: measured.** 10 out of 10 runs exited with code 0 on SIGTERM, left no child processes, and saved the config.
- **Active-rendering CPU on the Mac: measured in run C only (7.24%, 20 s).** In runs A and B the window stopped being exposed during or before the active phase. Run B's exposure fields show this. In run A, the Mac had likely locked or slept (it went offline shortly after). macOS draws nothing for an unexposed window, so those "active" figures measure timer overhead only. That overhead is now removed (decision 6).
- **Idle CPU on the Mac: partly measured.** Run A's 4.47% at about 27 paints/s is the only idle figure with continuous painting. Its exposure was not recorded, and it has not been repeated.

**Run C (Mac, 22:54 UTC, after the exposure and focus fixes):** `caffeinate -dimsu`, 3 s warm-up, 20 s per phase, window exposed throughout idle, active and paused.

| Phase | CPU % of one core | Paints/s | Timer ticks/s |
|---|---|---|---|
| Idle | 3.28 | 23.8 | 23.8 |
| Active | 7.24 | 59.7 | 58.8 |
| Paused | 0.08 | 0.1 | 0.0 |
| Hidden | 0.05 | 0.0 | 0.0 |

Peak RSS 98.9 MB. This is the first Mac run with continuous painting in the active phase, so it is the active-rendering figure, but from 20 s phases only. A 60 s repeat would firm it up.

For reference only (not the Mac): in the Linux container on Qt's offscreen platform (software rendering, x86-64), idle used 1.6–1.8% of one core at 24 paints/s and active used 2.7–3.2% at about 60 paints/s.

**Visual output:** `measurements/pose-*.png` on the Mac shows the four poses as rendered at 2x. There is no desktop screenshot or screen recording, because capturing one would require Screen Recording permission.

## 6. Known bugs and platform limitations

- **Requires macOS 14+.** That is the minimum for PySide6 6.12 wheels.
- **Other Spaces and full-screen apps:** the overlay stays on the Space it was shown on and does not float above full-screen apps. Fixing this needs `NSWindowCollectionBehavior` changes through the Objective-C runtime. Deferred.
- **The context menu may briefly activate Moyena** (a macOS menu behaviour). The character window itself never takes focus.
- **Drag between monitors** clamps to the screen under the window's centre. Moving across a gap between misaligned monitors is not possible mid-drag. Drop on the current screen, then drag again.
- **Click-through on transparent areas** depends on the OS. macOS passes clicks on fully transparent pixels to the window below. On Linux/Windows, the transparent margin of the 102×120 window may absorb clicks.
- **Without a system tray** (some Linux desktops), Hide is disabled so the app can't become unreachable.
- **Running from Terminal:** macOS shows "python" as the process name. A proper `.app` bundle (name, icon, `LSUIElement`) is packaging work for a later phase.
- **The position is saved in absolute logical coordinates.** If a monitor is disconnected, the window is pulled onto the nearest remaining screen rather than back to a per-monitor position.

## 7. Deviations from the requirements

| Requirement | Deviation | Reason |
|---|---|---|
| "PySide6" | `PySide6-Essentials==6.12.1` | Same Qt modules this app uses (Core, Gui, Widgets), roughly a third of the full PySide6 download. Switching back is a one-line change. |
| Proposed structure | Added `ui/macos.py`, `tests/__init__.py`, `tests/conftest.py`, `PHASE_01_REPORT.md` | No Dock icon, and handing focus back after launch, need Objective-C runtime calls (ctypes, no extra dependency). `tests/__init__.py` lets strict mypy check tests. |
| `assets/` | Empty | The placeholder is drawn in vector code, which gives Retina sharpness with no image assets. |
| Target repository verified before committing | No GitHub repository could be verified (no GitHub account linked to this session). I committed only to a **new local repo** in `moyena/` with no remote. Nothing was pushed. | See open question 1. |
| Screenshot or recording | Window renders (PNG) only | No Screen Recording permission was requested. |
| Active CPU measured on the Mac | Measured with 20 s phases, not the planned 60 s | See section 5, run C. |

## 8. Open technical questions

1. **Which GitHub repository is the target?** I need its name and access to verify its identity and push. Note: your home folder `/Users/swapnanildas` is itself a git repository with no remote, and almost everything in it is untracked. `moyena/` is a separate nested repo, so it is unaffected. That home-level repo looks accidental and is worth checking.
2. **Python 3.11 or newer?** Everything works on 3.11. PySide6 6.12 also supports 3.12–3.15. 3.11 security support ends in October 2027.
3. **Packaging:** when should Moyena become a signed `.app`? That would give it a proper name in Activity Monitor, an `LSUIElement` Info.plist and login-item support.
4. **Idle animation budget:** is 24 fps breathing and blinking acceptable, or should idle animate in short bursts (for example a blink every few seconds with no frames in between)? The second option cuts idle CPU to near zero.
5. **Behaviour across Spaces and full screen:** should the companion follow the user to every Space?
