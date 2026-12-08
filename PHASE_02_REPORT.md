# Moyena Phase 2 report: Human Perception Engine

Date: 7–8 December 2026. Branch: `feat/phase-02-perception` on `swapdrimo17/moyena-companion` (not merged). Status: ready for architectural review, with the open items in sections 13 and 16.

## 1. Executive summary

Moyena can now watch its user through the MacBook camera, entirely on the device. When the user turns the camera on from the menu, two worker threads capture frames and run Google's MediaPipe Face Landmarker. From the landmarks Moyena measures eye opening, blinks, continuous eye closure, mouth opening and head orientation. Every update carries an explicit validity status, and the character reacts to presence: a short greeting when the user arrives, idle when they leave, and a badge when the camera is unavailable.

What was verified, and where:

- **Automated:** 141 tests pass (55 from Phase 1, 86 new), and Ruff and strict mypy are clean on Linux and on the Mac. The tests use fake cameras and synthetic landmarks, so no webcam is needed.
- **Real camera, manual (Rimo at the Mac):** 8 of 10 scenarios were run and recorded. Glasses and a second person were not tested. Frame-by-frame traces confirmed that a lost face resets eye closure, which is the legacy bug, fixed. They also confirmed that blinks and closures are separated cleanly.
- **Real camera, benchmark and 30-minute stability run:** see section 11.

Three bugs were found on the Mac and fixed: camera permission could never be granted, strict mypy failed on macOS, and a closure whose start was not seen counted as a blink. Two known limitations remain. Looking down lowers the eye-opening measure. A covered camera reads as "no face" rather than as its own state.

## 2. Architecture and component responsibilities

The perception, interpretation and character layers import no Qt. Only `ui/` does.

| Layer | Module | Responsibility |
|---|---|---|
| Perception | `perception/schema.py` | Value types: frames, landmarks, features, `CameraState`, `ObservationStatus` |
| | `perception/camera.py` | `CameraSource` protocol; `OpenCVCamera` (AVFoundation on macOS) |
| | `perception/macos_camera.py` | Reads and requests macOS camera permission through the Objective-C runtime (ctypes, no new dependency) |
| | `perception/frame_buffer.py` | One-slot, newest-wins hand-off between threads, with a dropped-frame count and a sticky "camera lost" flag |
| | `perception/landmarks.py` | `LandmarkExtractor` protocol; `MediaPipeFaceLandmarker` (VIDEO mode, CPU, up to 2 faces, blendshapes off) |
| | `perception/features.py` | Pure measurements: eye aspect ratio, mouth opening, head pose, tracking quality |
| | `perception/reliability.py` | Classifies each frame: valid, no face, multiple faces, poor tracking, stale |
| | `perception/temporal.py` | Blinks, blink rate, continuous closure and mouth-open durations, with resets on any interruption |
| | `perception/pipeline.py` | One frame → one `PerceptionObservation` |
| | `perception/engine.py` | Capture and inference threads, reconnects, deterministic stop |
| | `perception/events.py` | `PerceptionObservation`, `CameraStateChanged` |
| Interpretation | `interpretation/presence.py` | Debounced presence: present, absent, unknown, unavailable, disabled |
| Character | `character/perception_reactions.py` | Temporary reactions: greet with a cooldown, set awareness |
| | `character/state.py` (modified) | New `GREETING` state and `awareness` attribute |
| UI | `ui/perception_controller.py` | Owns the engine, applies user and lifecycle rules, moves results to the UI thread, runs a stale watchdog |
| | `ui/diagnostics.py` | Optional developer panel |
| | `ui/renderer.py`, `ui/overlay.py`, `ui/tray.py`, `app.py` (modified) | Camera badge, greeting pose, menu items, wiring |

## 3. Architecture diagram

```
                 ┌──────────── worker threads ────────────┐
 MacBook camera ─▶ capture thread ──▶ LatestFrameBuffer ──▶ inference thread
                 │  (open, read,       (1 slot, newest       PerceptionPipeline:
                 │   reconnect,         wins, counts          MediaPipe landmarks
                 │   release)           drops)                → features
                 │                                            → reliability
                 │                                            → temporal
                 └───────────────────────────────┬───────────────────┘
                                                 │ sink (worker thread)
                                                 ▼
 UI thread:  PerceptionController ── queued signal, newest only, session generation check,
                 │                    stale watchdog, start/stop on user choice, pause, hide, quit
                 ▼
             EventBus ── PerceptionObservation, CameraStateChanged
                 │
                 ├──▶ PresenceTracker (hysteresis) ── PresenceChanged ──▶ PerceptionReactions
                 │                                                          │
                 │                                                          ▼
                 │                                                   CharacterModel
                 │                                                   (GREETING, awareness)
                 │                                                          │
                 └──▶ DiagnosticsPanel (only while open)                   ▼
                                                                  overlay: pose + camera badge
```

## 4. Files created and modified

New (perception, interpretation, UI): `src/moyena/perception/{__init__,schema,camera,macos_camera,frame_buffer,landmarks,features,reliability,temporal,pipeline,engine,events}.py`, `src/moyena/interpretation/{__init__,presence}.py`, `src/moyena/character/perception_reactions.py`, `src/moyena/ui/{perception_controller,diagnostics}.py`.

New scripts: `scripts/fetch_model.py` (verified model download), `scripts/benchmark_perception.py` (real-camera performance), `scripts/manual_check.py` (guided manual scenarios, optional per-frame trace).

New tests: `tests/synthetic.py` (fake camera, fake extractor, synthetic 478-point faces), `tests/test_{features,temporal,frame_buffer,pipeline,engine,presence,perception_qt,mediapipe_model}.py`.

New records: `docs/phase2/screenshots/` (4 diagnostics PNGs) and `docs/phase2/measurements/` (3 benchmark JSONs and the first manual-test summary). There are no camera images anywhere.

Modified: `src/moyena/{app,config,__main__}.py`, `src/moyena/core/events.py`, `src/moyena/character/state.py`, `src/moyena/ui/{overlay,renderer,tray}.py`, `tests/test_config.py`, `pyproject.toml`, `uv.lock`, `.gitignore`, `README.md`, `docs/architecture.md`.

In total, 43 files changed: about 5,000 lines added and 33 removed, of which about 585 lines are `uv.lock`. Phase 1 behaviour is unchanged when the camera is off. All 55 Phase 1 tests pass unmodified.

## 5. Dependency selection and licensing

| Package | Version | Licence | Why |
|---|---|---|---|
| `mediapipe` | 1.3.0 (3 Dec 2026) | Apache 2.0 | Face Landmarker task API. Ships a `py3-none-macosx_11_0_arm64` wheel and supports Python 3.9–3.14. |
| `opencv-contrib-python` | 5.1.0.95 | Apache 2.0 | Camera capture (AVFoundation backend). MediaPipe already depends on this package, so plain `opencv-python` would install a second, conflicting `cv2`. |
| `numpy` | 2.4.6 (locked, `>=2,<3`) | BSD-3-Clause and others | Landmark arrays and measurements |

Checks made before adoption:

- **Apple Silicon and Python 3.11:** wheels exist for macOS arm64. Installed and run on the M3 (macOS 26.0.1, Python 3.11.18): `uv sync` took 5.9 s, and the MediaPipe smoke test passed on the Mac with the real model.
- **Conflicts:** none in resolution. MediaPipe also pulls in `matplotlib`, `sounddevice` and `absl-py`, which Moyena never uses. `sounddevice` is an audio library, but Moyena never imports it and never opens the microphone. The virtual environment grew from 449 MB to 732 MB.
- **Offline:** the app never downloads anything. I checked the MediaPipe Python sources for network code (none). On the Mac, `lsof -i` against the running process during the benchmarks listed no sockets.
- **Model:** `face_landmarker.task` (float16, version 1, 3,758,596 bytes, SHA-256 `64184e22…bc9ff`). Its model card (Google; mirrored at `litert-community/MediaPipe-FaceLandmarker` on Hugging Face) states Apache 2.0, and lists surveillance and identity recognition as out of scope. It is not committed to git. `scripts/fetch_model.py` downloads it from Google's versioned URL and checks the hash. At the time of writing, the "latest" URL served the identical file. Redistribution: Apache 2.0 permits it with the licence and NOTICE. Open question: a public forum thread (Nov 2026) asks Google whether Apache 2.0 covers every file inside the `.task` bundle, and no official answer has been posted. Not redistributing the file, and having users download it, avoids that question for now.
- **CPU and memory:** see section 11.

The legacy Keras model and all upstream drowsiness code were not used.

## 6. Perception event schemas

```python
class CameraState(Enum):
    DISABLED, AWAITING_PERMISSION, STARTING, ACTIVE, RECONNECTING, UNAVAILABLE, PERMISSION_DENIED

class ObservationStatus(Enum):
    VALID, NO_FACE, MULTIPLE_FACES, POOR_TRACKING, MISSING_FRAME, STALE,
    CAMERA_UNAVAILABLE, CAMERA_DISABLED

@dataclass(frozen=True)
class PerceptionObservation(Event):
    status: ObservationStatus
    timestamp: float                  # monotonic capture time
    face_count: int = 0
    features: FaceFeatures | None     # set exactly when status is VALID (enforced)
    temporal: TemporalSnapshot | None # set exactly when status is VALID (enforced)
    quality: float | None             # tracking quality 0..1
    latency: float | None             # capture → end of processing, s
    inference_time: float | None      # model only, s
    sequence: int | None              # frame number in this camera session

@dataclass(frozen=True)
class FaceFeatures:
    left_eye_openness, right_eye_openness: float   # eye aspect ratio
    mouth_openness: float                          # inner-lip gap / mouth width
    head_pose: HeadPose | None                     # yaw, pitch, roll in degrees
    face_width: float                              # fraction of frame width
    tracking_quality: float                        # 0..1 heuristic

@dataclass(frozen=True)
class TemporalSnapshot:
    eyes_closed: bool
    eye_closure_duration: float       # continuous, s; 0 when open
    blink_count: int                  # this camera session only
    blinks_per_minute: float | None   # None until 10 s of valid observation in the last 60 s
    last_blink_duration: float | None
    blink_completed: bool
    mouth_open: bool
    mouth_open_duration: float
    eye_baseline: float               # in-memory open-eye reference

@dataclass(frozen=True)
class CameraStateChanged(Event):
    previous, current: CameraState
    detail: str
    init_seconds: float | None        # camera open → first frame

class Presence(Enum): DISABLED, UNAVAILABLE, UNKNOWN, PRESENT, ABSENT
@dataclass(frozen=True)
class PresenceChanged(Event): previous, current: Presence
class Awareness(Enum): OFF, WATCHING, USER_AWAY, UNAVAILABLE
@dataclass(frozen=True)
class AwarenessChanged(Event): previous, current: Awareness
```

How the measurements are defined:

- **Eye opening** is the six-point eye aspect ratio (EAR) on MediaPipe indices. Right eye: 33, 133, 160, 144, 158, 153. Left eye: 263, 362, 387, 373, 385, 380. Distances are computed in pixels.
- **Closure** uses hysteresis against an in-memory baseline, which is the 90th percentile of open-eye EAR over the last 30 s. Closed means EAR ≤ 0.65 × baseline; open again means EAR ≥ 0.80 × baseline.
- **A blink** is a closure of at most 0.5 s whose start and end were both observed.
- **Mouth** opening uses inner lips 13 and 14 over corners 61 and 291. Open above 0.30, closed below 0.20.
- **Head pose** is the Euler angles from MediaPipe's facial transformation matrix.
- **Tracking quality** is the minimum of four ramps: face width (8%→15% of the frame), landmarks inside the frame (85%→100%), yaw (50°→30°) and pitch (40°→25°). An observation is POOR_TRACKING when quality is below 0.5.

All of these thresholds are engineering defaults, not tuned values.

## 7. Threading and camera lifecycle design

- **Threads:** the UI thread, plus two workers that exist only while the camera is on. `moyena-capture` owns the camera from open to release. `moyena-inference` owns the model and the temporal state.
- **Bounded latency:** the capture thread never waits for inference. The buffer holds one frame, and a newer frame replaces an older one, which is counted as dropped. No frames are queued, so latency is at most one frame plus one inference.
- **No overlapping inference:** there is one inference thread, it holds one frame at a time, and MediaPipe runs in synchronous VIDEO mode. A test confirms a maximum concurrency of 1 even with a slow model.
- **Frame copies:** the camera frame goes from OpenCV to the buffer by reference. Exactly one conversion (BGR→RGB) happens, and only for frames that are actually processed.
- **UI-thread delivery:** workers call a sink, and the controller posts a queued Qt signal. If results arrive faster than the UI drains them, only the newest is kept.
- **Late results:** each camera session has a generation number. Anything a stopped session sends afterwards is dropped.
- **Staleness:** a frame older than 0.25 s when inference starts is reported as STALE and skipped. A UI-side watchdog publishes STALE if no result arrives for 1 s while the camera is active.
- **Deterministic shutdown:** `stop()` sets the stop event, closes the buffer to wake the inference thread, joins both threads with a 3 s timeout, and then reports DISABLED. The camera is released in the capture thread's `finally`. The "stop perception" shutdown hook runs first.
- **Lifecycle rules:** the camera runs only while the user has turned it on and the app is visible and not paused. Pause and hide release it, and resume reopens it. The user's choice survives pause and hide. It is never persisted, so every launch starts with the camera off.
- **Recovery:** if opening fails, Moyena retries after 1, 2, 4, 8 and then every 15 s. Ten consecutive failed reads count as a disconnection: observations are invalidated (CAMERA_UNAVAILABLE), the camera is released and then reopened.
- **Permission:** before any worker starts, Moyena reads the macOS authorisation status.
  - *Denied or restricted:* PERMISSION_DENIED with instructions, and no retries.
  - *Not yet asked:* it requests access from the UI thread through `AVCaptureDevice requestAccessForMediaType:` and starts only once access is granted.
  - OpenCV's own request is disabled with `OPENCV_AVFOUNDATION_SKIP_AUTH`, because on the first Mac run it ran on the capture thread, could not show a prompt, and the camera never opened.
- **Duplicate subscriptions:** `attach()` on the presence tracker, the reactions and the diagnostics panel is idempotent, and tests check the handler counts.

## 8. Privacy and security measures

| Requirement | How it is met | Verified by |
|---|---|---|
| Camera off by default | No config key can enable it; it starts only from **Turn Camera On** | `test_camera_is_off_by_default`, `test_camera_is_never_enabled_from_config` |
| Visible indicator | Green badge on the character while the camera is in use, amber "!" when it is on but not working, menu status line; macOS also lights its camera indicator | `test_camera_indicator_is_drawn_while_camera_is_on` (checks the pixel) |
| Local inference only | MediaPipe on the CPU, model loaded from disk | `lsof -i` on the Mac: no sockets (section 11) |
| No image storage or recording | Frames live only in memory, one at a time; no code writes images; the diagnostics panel shows numbers only | Code review; `measurements/` holds only JSON and panel PNGs |
| No identification or emotion inference | Landmarks and head pose only; blendshapes (expression scores) are switched off | `output_face_blendshapes=False` in `landmarks.py` |
| No background camera after disabling | Disabling joins the workers before returning; late results are dropped | `test_disabling_publishes_disabled_and_stops_everything`, `test_late_results_from_an_old_session_are_dropped` |
| No persistent biometric profile | The eye baseline and counters are in memory and reset on every camera stop | `test_baseline_adapts_and_reset_forgets_it` |
| Release on pause, hide, disable, close | Controller rules and the shutdown hook | `test_pause_and_hide_release…`, `test_quit_releases_camera…`; on the Mac, `camera_released: true` with no threads after pause and hide |
| macOS denial handled | PERMISSION_DENIED with instructions; no retry loop | `test_denied_permission_never_opens_the_camera`, plus the Mac run (section 11) |

## 9. Automated test results

| Where | pytest | Ruff check / format | mypy (strict) |
|---|---|---|---|
| Linux container, Python 3.11.15 | 141 passed. Earlier, 136 passed 5 times in a row | clean | clean, also with `--platform darwin` |
| Mac (M3), Python 3.11.18, at 88ab762 | 136 passed twice (30.5 s, 13.3 s); MediaPipe smoke test ran with the real model | clean | 1 error, fixed in aa00c6b |
| Mac, Phase 1 baseline on `main` | 55 passed | clean | clean |
| Mac, 228b11d (final code) | 141 passed (12.6 s) | clean (57 files formatted) | clean (54 files) |

New tests by area:
- features (13)
- temporal (11)
- frame buffer (5)
- pipeline and reliability (10)
- engine threads and lifecycle (10)
- presence and reactions (12)
- Qt integration (19)
- config (4 new)
- MediaPipe adapter (2)

They cover every area the brief listed: camera lifecycle, permission denial, missing frames, normal blinking, sustained closure, tracking loss, multiple faces, stale observations, disconnection, recovery, pause and resume, event bus integration, worker shutdown, repeated activation, application shutdown and character transitions.

## 10. Manual test results

Run by Rimo on the MacBook Pro M3 camera using `scripts/manual_check.py`. Each scenario recorded for 12 s. Files: `docs/phase2/measurements/phase2-manual-20261207-190551.json` (all scenarios). The re-run with per-frame traces (`phase2-manual-20261207-191227.json`) stays on the Mac and is deliberately not committed, because the repository is public and the traces are per-frame facial measurements. The first run used commit 88ab762, from before the permission and blink fixes; the perception logic it exercised was otherwise the same.

| Scenario | Result (measured) | Assessment |
|---|---|---|
| Normal lighting | 277 observations, 100% valid; EAR 0.017–0.362; yaw −3.0° to 3.7° | Works |
| Low lighting (room light dimmed) | 358 observations, 100% valid; 4 blinks | Works at the darkness tested; true darkness not tested |
| Glasses | Skipped | **Untested** |
| Partial obstruction (hand over mouth and chin) | Re-run: 98.6% valid, 4 frames with no face; 9 eye-closure events, all visible in the trace as real EAR dips | Works. First run showed a 24.4 s "closure", caused by the test script crediting a closure that began before the recording window; the script was fixed |
| Head rotation | 81% valid, 19% poor tracking; yaw −39.2° to 36.4°, pitch −32.2° to 11.3° | Extreme angles are correctly marked poor tracking. Eye opening falls when the head is turned |
| Normal blinking | Re-run trace: 6 closures detected; EAR about 0.03–0.06 closed and 0.28–0.31 open. The 5 deliberate slow blinks lasted 0.56–0.73 s and were classified as closures; the one natural blink (0.17 s) was counted | Detection is clean. Deliberate slow blinks are longer than the 0.5 s blink limit by design |
| Sustained eye closure | One continuous 11.3 s closure, no blinks counted | Works |
| Leaving and returning | Trace: valid → closing while turning away (pitch −22.5°) → 157 frames of no face → 3 poor-tracking frames → valid with eyes open. Presence went absent, then present | **Legacy bug confirmed fixed on real data:** the closure in progress when the face was lost was dropped, and did not continue after the return |
| Multiple people | Skipped | **Untested**; covered by automated tests only |
| Covering the camera | 360 observations, all no face | Works, but is reported as no face (see section 13) |
| Permission denial | Mac session without camera access: PERMISSION_DENIED with instructions, 0 of 10 cycles opened the camera, no threads left, shutdown clean | Works (after the fix in aa00c6b) |
| Repeated activation | 15 of 15 on/off cycles reached the camera and released it, with no leftover threads (section 11) | Works |

Update rate seen in the traces: about 23 updates/s (frames about 43 ms apart), and about 30/s in two scenarios.

## 11. Performance benchmarks

Raw JSON: `docs/phase2/measurements/`. Machine: MacBook Pro 14-inch (Mac15,3), Apple M3, 8 GB, macOS 26.0.1 (25A362), Python 3.11.18, MediaPipe 1.3.0, OpenCV 5.1.0, numpy 2.4.6. Tool: `scripts/benchmark_perception.py`. CPU is the percentage of one core.

Two runs, both started by Rimo from Terminal, which holds the camera permission:

- **Run S** (`phase2-benchmark-20261207-192053.json`, commit 2eeaa70): 120 s with the camera on, with Rimo at the desk.
- **Run L** (`phase2-benchmark-20261207-192454.json`, commit 2eeaa70): the 30-minute stability run. Rimo was present for part of it; 19% of its frames had no face.

Camera: `camera 0: 640x480 @ 30 fps` as reported by OpenCV. Delivered rate: about 23 frames/s, measured.

| Metric | Run S (120 s) | Run L (1,800 s) |
|---|---|---|
| Updates/s (all / valid) | 22.75 / 20.76 | 23.09 / 17.07 |
| Observations | 2,730: 2,491 valid, 216 poor tracking, 21 no face, 2 multiple faces | 41,558: 30,730 valid, 2,944 poor tracking, 7,882 no face, 2 multiple faces |
| Inference (model only) mean / p95 / max | 10.87 / 13.27 / 580.46 ms | 12.74 / 16.20 / 147.67 ms |
| Capture → result mean / p95 / max | 11.29 / 13.70 / 580.87 ms | 13.03 / 16.52 / 153.42 ms |
| Frames captured / processed / dropped | 2,762 / 2,749 / 13 | 41,605 / 41,595 / 10 |
| Read failures / reconnects | 0 / 0 | 0 / 0 |
| CPU, camera on (% of one core) | 31.77 | 39.83 |
| CPU, camera off before enabling | 4.72 | 5.93 |
| CPU, paused (camera released, threads none) | 2.93 | 2.19 |
| CPU, hidden (camera released, threads none) | 3.41 | 3.74 |
| Enable → camera active (first enable) | 3.93 s (open → first frame 3.80 s) | 2.16 s (2.10 s) |
| On/off cycles reaching active | 10 / 10 | 5 / 5 |
| Enable → active, mean / p95 / max | 451.9 / 459.8 / 462.9 ms | 451.5 / 459.1 / 460.2 ms |
| Disable incl. thread join, mean / p95 / max | 119.4 / 145.7 / 166.9 ms | 101.7 / 119.1 / 119.4 ms |
| Threads before / after cycles | 1 / 1 | 1 / 1 |
| Full shutdown with camera on | 0.154 s | 0.141 s |
| Peak RSS (getrusage) | 250.2 MB | 266.1 MB |
| Network sockets (`lsof -i`) | none | none |

**Memory over the 30 minutes (run L, `ps` RSS every 5 s, 360 samples):**
- After warm-up it sat at 67–78 MB until about 9 minutes, then settled at 88–95 MB: 91.8, 90.3, 92.1, 93.1 and 91.4 MB at 10, 15, 20, 25 and 30 minutes.
- The fitted slope from 9 minutes on is +0.003 MB/min, so there is no sign of continuous growth.
- Three brief peaks of 155–174 MB (at about 14, 20 and 27 minutes) each lasted about 10 s and returned to about 90 MB. Their cause was not investigated.
- macOS compresses idle pages, so `ps` RSS understates the footprint; the getrusage peak (266 MB) is the conservative figure.

**How to read the CPU figures:**
- The benchmark keeps the Qt event loop running by polling it about every 2 ms. That loop itself costs CPU, so every phase includes some overhead from the harness.
- The camera-off baseline (4.7–5.9%) is therefore higher than Phase 1's idle figure (3.3%), and the paused and hidden figures (2.2–3.7%) are not comparable with Phase 1's 0.02–0.08%.
- To compare fairly with Phase 1, the Phase 1 script (`scripts/measure.py`) was re-run on the Phase 2 code (228b11d) with the camera off, 30 s phases and 3 launches:
  - **Paused: 0.04%, hidden: 0.07%**, with 0 paints and 0 timer ticks. Phase 1 measured 0.02–0.08%.
  - Idle: 4.63% at 23.8 paints/s.
  - Startup: 329–829 ms. Shutdown: 37–74 ms, exit code 0 in all 3 runs.
  - The window stopped being exposed during that run's active phase, so its 1.35% active figure is not meaningful.
- Within a run the comparison is valid. Turning the camera on adds about 27–34 percentage points of one core. Pausing or hiding drops CPU below the camera-off baseline.
- The first inference of a session took about 580 ms (model warm-up). It appears in run S's maximum.


Engineering targets (from the brief) against the measurements:

| Target | Measured |
|---|---|
| ≥ 15 valid updates/s | **Met:** 20.8 valid/s with the user present (run S); 17.1/s over 30 min including absences (run L); 23/s total updates |
| Responsive UI | **Not measured directly.** All inference is off the UI thread and deliveries are coalesced. No UI stalls were reported in the manual session, but no input-latency figure was recorded |
| Bounded latency | **Met:** capture→result p95 13.7 / 16.5 ms; worst case 153 ms in 30 min after warm-up; 10–13 frames dropped instead of queued |
| No continuous memory growth | **Met over 30 min:** flat at about 91 MB after minute 9 (slope +0.003 MB/min); three unexplained 10 s peaks to ≤174 MB |
| No camera or thread leaks | **Met:** 15 on/off cycles on the Mac, threads 1 → 1, no perception threads after pause, hide, cycles or shutdown |
| Paused or hidden CPU near the Phase 1 baseline | **Met:** 0.04% paused and 0.07% hidden with the Phase 1 script, against Phase 1's 0.02–0.08%; the camera is released in both |

## 12. Screenshots of the diagnostics panel

Captured by `benchmark_perception.py` with `QWidget.grab()` on the Mac (the window's own pixels, no screen recording), in `docs/phase2/screenshots/`:

| File | What it shows |
|---|---|
| `diagnostics-1-reconnecting-185428.png` | The first Mac run, before the permission fix: camera stuck "reconnecting", every measurement unknown or n/a, presence unavailable. This is the explicit unknown state, with no stale values |
| `diagnostics-2-permission-denied-190730.png` | A launcher without camera access: `permission_denied` with instructions, presence unavailable |
| `diagnostics-3-active-run-S-192053.png` | Run S: active, 1 face, valid, EAR 0.241 / 0.267 against a baseline of 0.315, 7 blinks at 21.0 per minute, last blink 129.8 ms, yaw −1.9° and pitch −12.6°, quality 1.00, 22 updates/s, inference 9.8 / 12.9 ms, 4 dropped frames |
| `diagnostics-4-active-run-L-192454.png` | Run L: valid, eyes "closed, 0.09 s" with EAR 0.185 / 0.206 at pitch −20.3°. This is the looking-down limitation in section 13 caught in a single frame |

In these captures, the camera description, the head roll and one latency unit are cut off at the right edge. The panel was widened in `228b11d`, after the captures were taken.

The panel shows numbers only. It is created on first open and subscribes only while open: closing it removes its bus subscription and stops its 4 Hz refresh timer (tested).

## 13. Known bugs and limitations

1. **Looking down reads as lower eye opening.** Lowered eyelids make EAR fall. In the traces, glancing down (pitch about −20°) produced brief "closed" readings. Quality stays high at that pitch, so these are VALID. A Phase 3 fatigue model must not treat them as eye closure without accounting for pitch.
2. **A covered or black camera is reported as NO_FACE,** so presence becomes ABSENT after 3 s. The brief's reliability list has no "camera obstructed" state. Detecting a near-black frame would be cheap. See question 2.
3. **Slow deliberate blinks (over 0.5 s) are not blinks.** They appear as eye closures with a duration. This matches typical spontaneous-blink definitions (about 0.1–0.4 s), but it needs an architectural decision.
4. **Closure durations include a reopening lag of about 0.1 s,** because the eye must reach 80% of the baseline to count as open.
5. **Tracking quality is a heuristic.** MediaPipe's tasks API exposes no per-face confidence, so quality comes from face size, in-frame fraction and pose.
6. **The first eye-opening baseline needs about 0.5 s of open eyes** (15 samples). Until then a default of 0.28 is used.
7. **MediaPipe logs** `Failed to register engine: ALREADY_EXISTS` when the model is created a second time in one process. It is harmless (inference worked), but it is noisy.
8. **Install size:** MediaPipe brings in unused matplotlib and sounddevice (+283 MB in the virtual environment).
9. **Camera permission belongs to the launching app.** When run from Terminal, Terminal holds the permission; a packaged `.app` would hold its own. A Claude-driven session on the Mac had no camera access and could not be granted it, because Claude did not appear in the Camera list. The real-camera benchmarks were therefore run by Rimo from Terminal.
10. **Untested on real hardware:** glasses, a second person in view, unplugging an external camera (the built-in camera cannot be unplugged; covered by fakes only), and true darkness.
11. **If the camera driver ever blocks inside `read()` indefinitely,** the join timeout (3 s) logs an error and the daemon thread is abandoned. This has not been observed.

## 14. Rejected approaches and reasons

| Option | Why not |
|---|---|
| Legacy Keras eye model or upstream code | Licence unresolved and known bugs (audit) |
| MediaPipe blendshapes (`eyeBlinkLeft`, etc.) for eye state | These are expression scores, which conflicts with "no emotion inference"; they cost an extra model run; geometric EAR is transparent and testable |
| Qt Multimedia (`QCamera`) for capture | Needs PySide6-Addons (large). Frames arrive on the UI thread. OpenCV is already required by MediaPipe |
| Qt `QCameraPermission` | Checks the Info.plist of the running binary, which uv's Python does not have; the direct AVFoundation call works for any launcher |
| `opencv-python` alongside MediaPipe | Conflicts with `opencv-contrib-python`, which MediaPipe requires |
| LIVE_STREAM mode with callbacks | Results arrive on MediaPipe's thread with no back-pressure. VIDEO mode is synchronous and keeps one job at a time |
| A frame queue | Latency grows under load; one newest-wins slot keeps it bounded |
| Committing the model to git | Not needed. A verified download keeps the repository free of third-party binaries |
| Remembering "camera on" between launches | Conflicts with "explicit user activation" every session |
| Thread-safe event bus | Kept single-threaded as in Phase 1; workers hand off to the UI thread |

## 15. Git commit history

Phase 1 (unchanged): `4760274`, `a4d00b6`, `b5b6104`, `d79d9a3`, `51f8faa`, `341d2be`.

Phase 2 on `feat/phase-02-perception`:

| Commit | Message |
|---|---|
| `a3fe2f6` | Add perception dependencies, settings and a verified model download |
| `a957597` | Perception core: facial measurements, timing and reliability |
| `f6e13df` | Perception workers: camera, latest-frame buffer and engine |
| `6c51b74` | Presence interpretation and temporary character reactions |
| `48a0fc6` | Wire perception into the app: controller, menu, badge, diagnostics |
| `c5ad3f9` | Add a perception benchmark script for the real camera |
| `88ab762` | Add a guided manual camera check that records measured outcomes |
| `059d377` | Document the perception architecture, privacy controls and model |
| `aa00c6b` | Ask for macOS camera permission on the UI thread; fix macOS mypy |
| `68ff540` | manual_check: measure closures within each recording; optional trace |
| `2eeaa70` | Count a blink only when its start and end were both observed |
| `228b11d` | Widen the diagnostics panel so long values are not cut off |
| (this commit) | Add the Phase 2 report and measurement records |

## 16. Outstanding architectural questions

1. **Definition of a blink:** should closures of 0.5–1 s count as "slow blinks", or stay plain closures as now?
2. **Camera obstructed:** should a near-black or uniform frame become its own status (for example CAMERA_OBSTRUCTED), so that a covered lens does not read as "user absent"?
3. **Gaze and pitch:** should Phase 3 discount eye closure when the head is pitched down, or should perception add a gaze or pitch-compensated eye measure?
4. **Packaging:** a signed `.app` with `NSCameraUsageDescription` would give Moyena its own camera permission entry, instead of borrowing Terminal's. When should that happen?
5. **Dependency weight:** accept MediaPipe's unused dependencies (+283 MB), or vendor a slimmer runtime later?
6. **Model licence:** is the absence of an official answer about the `.task` bundle's licence acceptable while users download the model themselves?

## 17. Recommendations for Phase 3

- Keep interpretation separate: consume only VALID observations, and treat every other status as "unknown", never as evidence.
- Collect a small labelled set on the actual MacBook before choosing thresholds (normal, looking down, glasses, low light); the trace option in `manual_check.py` already records the needed numbers without images.
- Decide questions 1–3 above before any closure-based state is defined.
- Add a camera-obstructed status if question 2 is accepted; it is a small change in the reliability assessor.
- Plan packaging (question 4) before wider testing, so camera permission is predictable.

Phase 3 has not been started.
