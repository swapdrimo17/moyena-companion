# Moyena architecture

The desktop companion is made up of a Qt interface, a Qt-independent state and dialogue layer, opt-in desktop awareness, and an optional camera pipeline. This document covers those boundaries and describes the camera subsystem in more detail. For permission and storage behavior, see [privacy and local data](privacy.md).

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="media/architecture-dark.svg">
  <img src="media/architecture-light.svg" width="100%" alt="Moyena runtime: the capture thread fills a one-frame buffer; the inference thread runs frame quality, sends each frame over a pipe to MediaPipe in a separate App Sandbox helper process with no network access, then runs reliability and temporal stages; results cross to the Qt UI thread, where an event bus connects presence, the 1 s state controller and the character.">
</picture>
</p>

## Packages

| Package | Qt? | Responsibility |
|---|---|---|
| `core/` | no | typed immutable events, synchronous event bus, lifecycle (running, paused, hidden), single-instance guard |
| `config.py` | no | TOML load, validation and atomic save |
| `perception/` | no | camera capture, MediaPipe face landmarks (in a network-isolated worker process), frame quality, reliability and temporal features (eyes, blinks, mouth, head pose) on two worker threads |
| `interpretation/` | no | presence: here, away, just came back |
| `state/` | no | computer activity (system idle time, lock, sleep, display kept awake, microphone in use), fatigue evidence, and policies governing breaks and proactive interactions |
| `awareness/` | no | opt-in foreground application observation, app stints, estimated active time, and transient session context |
| `dialogue/` | no | contextual dialogue catalogue, selection, interaction feedback and pacing |
| `character/` | no | behaviour state machine, personality and utility-based choice, ambient life, optional movement, reactions to state and presence |
| `appearance/` | no | Qt-free skin and expression schema: twelve expressions, the skins, a separate blink layer |
| `ui/` | yes | the overlay window, renderer and skin painter, menu bar and context menu, diagnostics, and the controllers that bring perception and state results onto the UI thread |
| `app.py` | yes | wires everything and owns the event loop |

The core, awareness, state, dialogue, perception and character logic are kept separate from Qt so they can be tested without a display. The UI layer coordinates rendering and delivers observations to the core.

## Desktop awareness and engagement

App Awareness is independent of camera perception. With permission, the tracker observes the foreground application and measures time in front separately from estimated active use. Session observations are kept in working memory; private apps are excluded from tracking. The context and policy layers use this information to decide whether to offer a break, ask a question or wait. Explicit user requests and interaction modes control pacing. The current conversation path selects predefined lines rather than relying on a language model. See [`awareness/`](../src/moyena/awareness/) and [`dialogue/`](../src/moyena/dialogue/).

A bubble the user asked for ("Ask me in a bit", "Remind me later") is a promise, and the policy treats it apart from everything Moyena starts herself: it shows when it is due by the wall clock, time asleep included, without waiting for input, a face, a break point, spacing or room under the hourly cap. Quiet, meeting and private apps, a microphone in use, a pause, a locked screen or a dark display only delay it, for four hours at most. A break reminder also goes once the screen was locked or dark, or the camera saw nobody, for as long as a break takes. While the display is kept awake with no input, a guess at a video, she may also say one short thing about every twenty minutes in a media, browser or uncategorised app, inside the mode's limits and never in Quiet.

Persistent memory is opt-in: recorders hand events to a gate and a bounded queue, and one background thread owns the SQLite file, so the interface thread never touches the database. Forgetting is checked inside every write, so a queued event cannot bring back what was deleted. A structured retriever returns dated facts with their evidence level.

With memory on, those facts also ground some of her companion bubbles. `dialogue/recall_talk.py` picks one fact by fixed rules (nothing of today, no app, no refusal, no category that is off, nothing said before in this run or answered before in an earlier one, at most two a day) and hands it to a reviewed line in `dialogue/recollections.py` as ready phrases: an answer is quoted as an answer, an estimate is rounded and said as her count. The policy treats it as one more companion topic, so modes, caps and silences apply unchanged. A delete drops the picked facts, and a recollection on screen, before it is even queued. No model is involved: this deterministic path is the baseline a language model would later have to match, and the fallback when one is absent. See [`memory/`](../src/moyena/memory/). The [local LLM spike](../spike/llm/) remains a separate experimental environment.

## Event flow

The `EventBus` dispatches synchronously to handlers registered for an exact
event class. A failing handler is logged and does not stop the others.

| Event | Published by | Handled by |
|---|---|---|
| `PausedChanged` | `Lifecycle.set_paused` | app: character sleeps, timers stop |
| `VisibilityChanged` | `Lifecycle.set_visible` | app: window shown/hidden, timers stop |
| `QuitRequested` | `Lifecycle.request_quit` (menu, SIGINT, SIGTERM) | app: `QApplication.quit()` |
| `CharacterStateChanged` | `CharacterModel` | nothing yet; hook for later features |

Later background components (for example a sensor worker) must deliver results
to the UI thread first, such as through a queued Qt signal, and then publish.
The bus is deliberately not thread-safe, which keeps it simple.

## Character state

```
          click                  deadline reached
  IDLE ───────────▶ REACTING ──────────────────────▶ IDLE
   ▲  │ drag            │ drag
   │  ▼                 ▼
   │ DRAGGING ◀─────────┘      pause ⇄ resume: IDLE ⇄ SLEEPING
   └──── drop (or SLEEPING if paused during the drag)
```

`CharacterModel` takes an injectable clock (default `time.monotonic`). It never
polls. It exposes `next_deadline()`, and the overlay arms one single-shot timer
for it.

### Her own activities

While the state is IDLE, an ambient director plays one clip after another: breathing and blinking, small flourishes (a glance, a stretch, a hop), and sixteen longer activities with a prop, such as reading a newspaper, a phone call, a handheld game or a nap in a nightcap. Every clip is a record in `character/behaviours.py`: how long it lasts, how soon it may return (a quarter of an hour at least for an activity), a pose curve (`character/activity_curves.py`) and a `Fit`, which holds one multiplier for each fact that may make it suit the moment: the kind of app in front, the hour, a long stretch, or a screen kept awake with no input. A fact that is not known changes nothing. An activity that suits the moment badly is left out, a meeting app in front leaves only breathing and blinking, and the clock comes out only while she has promised to check back.

`appearance/expressions.py` lists which face an activity shows from which point on, and `ui/props.py` draws its prop behind and in front of her. A clip that is interrupted leaves its prop to fade out within 0.2 s. With the system's Reduce Motion setting an activity is a still prop and a changing face over plain breathing. The menu's **Her Activities** (Off, Now and then, Often) sets how often they come; Quiet Mode and Calm Mode stop them. `scripts/simulate_character_day.py --mix` prints what she spends her time on in typical moments.

### FOLD

FOLD, the character a new configuration starts with, is a jointed paper figure rather than one body with a face. Her skin sets `rig="fold"`; `CharacterRenderer` then hands each frame to `ui/fold_figure.py`, and the overlay, the speech bubble and the menu carry on as with any other skin. Jelly Mochi and the others stay in the Appearance menu.

- `character/fold/` decides, without Qt. `life.py` is how she stands by herself: breath, gaze, weight, blinks and small moments, each on its own clock. `performances.py` and the four `scenes_*.py` hold the activities, written as functions of time that move a pose. `springs.py` makes one movement of it: joints trail their targets on damped springs, solved exactly so any frame rate traces the same motion, and a jump is ballistic. `actor.py` puts the layers together for one frame.
- `ui/fold_painter.py` only draws. Each rigid piece of paper is rendered once per size into a small image with its texture and shadow; a frame places those images and draws the eyes.
- `character/fold/activities.py` lists the 36 activities of her reference sheet (natural idle is `life.py`) and one of ours, the tablet. They are ordinary ambient records, so cooldowns, the hour, the app in front, Quiet Mode, Calm Mode and calls decide about them exactly as they do about every other skin's. Two of them are company: she sits down with a laptop while the user works and with a tablet while a film may be playing, for minutes at a time, and packs up when that changes. That she does so is guessed from the same few facts as everything else; she knows nothing about the work or the film. `ui/fold_props/` draws what she holds, cut from paper when it is first needed.

She has bones. `skeleton.py` solves limbs of fixed length from where hands and feet are wanted (two-bone inverse kinematics in three dimensions, drawn without perspective), so she can turn all the way round; `scripts/render_fold_sheet.py` draws her from sixteen sides. Her drawn poses go through the same skeleton and look as they did.

How she walks is worked out backwards from her feet. `gait.py` first plans every footstep in place and time, each a little different, then carries the pelvis over them, low enough for both legs to reach, and lets arms, chest and head follow late. A foot on the ground cannot slide, because its print is what everything else is computed from. A walk is a function of time, so the frame rate changes nothing. Called at any moment, it is planned again from where the feet are, and what was still moving dies away. The table of pelvis heights is filled as she walks, which makes a new plan cost about a millisecond.

`stroll.py` decides where to: walks with pauses between them, in which she looks round or, at the edge of the screen, leans on it and thinks (`pauses.py`). It takes the place of the roll that `locomotion.py` plans for the round characters. *Movement* in the menu has *Roam the Whole Screen* and *Take a Walk Now*.

A window moves by whole pixels, which would make planted feet shiver. While she walks she is therefore drawn in `ui/stage.py`, a transparent strip as wide as the walk that stays still, and her own window goes along empty so that the bubble and the saved corner stay right. The strip exists only for the walk. With Reduce Motion she does not walk.

A press on her shows in the next frame, before it is known to be a click or a drag. In Quiet Mode, Calm Mode or a call she only breathes and blinks. With Reduce Motion each activity is one still picture that fades in. `scripts/render_fold_previews.py` films them all, and `scripts/benchmark_fold_scenes.py` measures what each one costs.

## Timers and resource use

| Situation | Frame timer | Deadline timer |
|---|---|---|
| Idle, visible, activities included | `idle_fps` (24) | one shot at the end of the current clip |
| Idle as FOLD | 24, 60 while a gesture is quick, 12 while she only breathes or sleeps | as above |
| Walking, rolling | `active_fps` (60) | one shot at the end of the current clip; none during a walk that was asked for |
| Reacting or dragging | `active_fps` (60) | one shot at reaction end |
| Paused | off (one static repaint) | off |
| Hidden | off | off |

These are the character rendering timers; state collection and engagement have their own scheduling. SIGINT/SIGTERM reach the Qt loop through
`signal.set_wakeup_fd` and a `QSocketNotifier`, so no polling timer is needed
to let Python see signals.

## Window behaviour

- Flags: frameless, stays on top, `Tool`, `WindowDoesNotAcceptFocus`, no shadow.
- Attributes: translucent background, show without activating,
  `WA_MacAlwaysShowToolWindow` (otherwise macOS hides tool windows when another
  app is active).
- macOS: the process sets `NSApplicationActivationPolicyAccessory` at start, so
  there is no Dock icon and launching does not take focus from your current app.
- Drawing is vector-based in logical pixels with antialiasing. Qt scales to the
  device pixel ratio, so Retina output is sharp without separate assets.
- Clicks only count on the character's body. Transparent pixels pass clicks
  through to the window below on macOS.
- Position: logical coordinates of the window's top-left. On drag, on start
  and on any screen add/remove/geometry change (debounced by 50 ms), the
  position is clamped into the *available* geometry (excluding menu bar and
  Dock) of the screen holding the window's centre, or the nearest screen.

## Lifecycle

1. `MoyenaApp.__init__` loads config, builds objects, registers shutdown hooks.
2. `start()` moves the lifecycle to RUNNING, places and shows the window.
3. Quit from the menu, SIGINT or SIGTERM publishes `QuitRequested`, which ends
   the Qt loop.
4. `Lifecycle.stop()` (also connected to `aboutToQuit`) runs hooks once,
   newest first: save config, close overlay, remove tray icon, restore signal
   handlers. A failing hook is logged and the rest still run.

With the camera off, the perception engine starts no threads or child processes. With the
camera on, the perception engine runs two worker threads (see Perception below). The
"stop perception" hook is registered last, so it runs first and the camera is
released before anything else shuts down.

## Configuration

`config.toml` is read with `tomllib`. Out-of-range or wrongly typed values
fall back to defaults with a warning. A file that is not valid TOML is renamed
to `config.toml.corrupt` and defaults are used. Saving writes a temp file,
fsyncs and renames it, so a crash cannot leave a half-written file. The
writer is about 20 lines, which avoided adding a TOML-writing dependency.

## Perception

Four layers with one-way dependencies. Only the bottom of the left column
touches the camera or the model.

```
 perception/ (no Qt)           interpretation/ (no Qt)    character/ (no Qt)        ui/ (Qt)
 ──────────────────────        ───────────────────────    ──────────────────        ────────
 camera.OpenCVCamera ─┐
 landmarks.MediaPipe ─┤
                      ▼
 engine.PerceptionEngine
   capture thread ─▶ frame_buffer (1 slot, newest wins)
   inference thread ─▶ pipeline: landmarks → features → reliability → temporal
                      │ sink (worker thread)
                      ▼
                                                                                   perception_controller
                                                                                   (queued signal, newest
                                                                                    only, generation check,
                                                                                    stale watchdog)
                                                                                        │ EventBus (UI thread)
                      ┌─────────────────────────────────────────────────────────────────┘
                      ▼
   PerceptionObservation, CameraStateChanged ─▶ presence.PresenceTracker
                                                     │ PresenceChanged
                                                     ▼
                                               perception_reactions ─▶ CharacterModel
                                                                       (GREETING, awareness)
                                                                            │
                                                                            ▼
                                                                    overlay + renderer badge,
                                                                    tray menu, diagnostics
```

### Threads

| Thread | Owns | Does |
|---|---|---|
| UI (main) | everything Qt, the event bus, presence, character | starts/stops the engine, publishes results |
| `moyena-capture` | the camera handle | open, read, reconnect with backoff, release |
| `moyena-inference` | the isolated landmarker client, the pipeline's temporal state | one frame at a time |

* The capture thread never waits for inference. `LatestFrameBuffer` holds at
  most one frame; a newer frame replaces it and the old one counts as dropped.
  Latency is bounded by one frame plus one inference.
* Only one inference thread exists and it holds one frame, so inference jobs
  cannot overlap. MediaPipe runs in VIDEO mode, which is synchronous.
* Results cross to the UI thread through a queued Qt signal. If several
  arrive while the UI is busy, only the newest is delivered.
* Each camera session has a generation number. Results from an earlier
  session are dropped on arrival, so nothing from a stopped session can reach
  the character.
* `PerceptionEngine.stop()` sets a stop event, closes the buffer (waking the
  inference thread), joins both threads with a 3 s timeout, and only then
  reports DISABLED. The capture thread releases the camera in a `finally`.

### Camera lifecycle

```
 DISABLED ──user turns camera on (and app visible, not paused)──▶ STARTING
 STARTING ──first frame──▶ ACTIVE
 STARTING ──open fails──▶ UNAVAILABLE ──retry 1,2,4,8,15 s──▶ STARTING
 STARTING ──macOS prompt pending──▶ RECONNECTING ──retry──▶ STARTING
 STARTING ──macOS access denied──▶ PERMISSION_DENIED (no retry; workers exit)
 ACTIVE ──10 failed reads──▶ RECONNECTING (observations invalidated) ──▶ STARTING
 STARTING/ACTIVE ──isolated worker cannot be set up or fails──▶ ISOLATION_UNAVAILABLE
 any ──user turns camera off, pause, hide, quit──▶ DISABLED (workers joined)
```

The user's on/off choice is kept across pause and hide; the camera itself is
always released while paused or hidden and reopened on resume. The camera is
never turned on from the config file.

### Fewer frames while nobody is there

The model normally sees up to `process_fps` (30) frames per second. Once the
presence logic has confirmed an absence (no face for 3 s in a row), it sees only
`away_fps` (5); the camera keeps capturing and the frames in between are counted
as skipped. The first result with a face, or any other result than "no face",
restores the full rate on the inference thread itself, before the next frame. It
stays there until the absence is confirmed again. The model is never slowed at
start-up, while presence is unknown or while a face is visible: blinks come
without warning. A return is noticed up to about 0.2 s later than at the full
rate, plus 0.2 s for every look in which the model misses the face.

### MediaPipe runs in a network-isolated process

MediaPipe's wheel uploads usage metrics and has no switch to stop it, so the
app process never runs it. `perception/isolation/` runs it in a worker
process instead; the inference thread holds an `IsolatedFaceLandmarker`,
which talks to the worker over its stdin and stdout pipes with
length-prefixed binary messages (the model and frames in, landmarks out).

1. A launcher starts the worker with the operating system's network
   restriction already in force: `unshare --user --net` on Linux (development
   and CI), Apple's App Sandbox without a network entitlement on macOS. The
   sandbox is part of the helper app's code signature, so the kernel applies it
   before the helper runs any code, and to anything the helper starts. The app
   first checks that the signature is intact and grants exactly that.
2. Before importing MediaPipe, the worker tries outgoing TCP and UDP over IPv4
   and IPv6, DNS, a connection to a listener the app opens on its own
   loopback, and listening for connections. It lists its open descriptors:
   only stdin, stdout and stderr, and no sockets (a connection opened earlier
   would survive the sandbox). On macOS it must be in a sandbox container, and
   every connection attempt must be refused: "no route" may just mean offline. It reports the outcome of
   every attempt in its handshake and exits if any got through.
3. The app checks the handshake (the pid must be the process it started),
   that nothing reached its loopback listener, and that it cannot connect to
   any listener the worker managed to open. Only then does it tell the
   worker to load the model. After loading, the worker gives up ordinary
   file writes and, on macOS, starting processes, as a second line of defence.
4. Every wait is bounded: handshake, model load, 2 s per frame, 1 s to quit
   before the worker's process group is killed and reaped.

The camera is opened only after the worker is ready. Any failure kills the
worker and moves the camera to ISOLATION_UNAVAILABLE ("Camera perception is
off: privacy isolation could not be set up"). It is not retried on resume or
show, only when the user turns the camera off and on again, and nothing falls
back to MediaPipe in the app process: `MediaPipeFaceLandmarker` refuses to
start outside the worker. The rest of the companion runs as with the camera
off. `moyena --self-check` runs the whole sequence and prints each probe's
outcome. It also turns memory on in a temporary folder, stores one answer,
reads it back after a reopen and deletes it, so a build that left part of
memory out fails there.

On macOS the packaged app contains MediaPipe only inside
`Contents/Helpers/MoyenaPerception.app`, whose single entitlement is the sandbox.
From a source checkout, `isolation/macos.py` signs a copy of the environment's
Python with the same sandbox plus read access to Python, the packages and Moyena's
source. `scripts/watch_isolation.py` watches a running session from outside: open
connections, traffic, and what macOS refused.

What this does and does not prove. macOS refuses the worker every network
connection of its own, which is what stops MediaPipe's metrics upload. The
sandbox does not forbid asking macOS's own services for things: code written to
abuse them could, for example, have the certificate service fetch an address, or
leave data in the worker's container. MediaPipe has no code that we found doing
so, but this is protection against a library's telemetry, not against a
deliberately malicious one.

### Observation validity

Every `PerceptionObservation` has a status. Measurements (`features`,
`temporal`) exist only when the status is VALID, and the dataclass enforces
that. Any other status (NO_FACE, MULTIPLE_FACES, POOR_TRACKING,
MISSING_FRAME, STALE, CAMERA_UNAVAILABLE, CAMERA_DISABLED) interrupts the
temporal processor, which forgets in-progress eye closures, mouth openings and
half-seen blinks. A gap of more than 0.3 s between valid frames does the same.
This is the fix for the legacy bug where a closed-eye prediction outlived the
face.

### Presence and reactions

`PresenceTracker` needs 0.5 s of faces to say PRESENT and 3 s without one to
say ABSENT; missing or stale data turns into UNKNOWN after 2 s, never ABSENT.
`PerceptionReactions` greets on PRESENT (at most once per 30 s) and sets the
character's awareness, which the renderer shows as a badge: green while the
camera is in use, amber with "!" when it is on but not working.

## Deliberate omissions

No plugin system, dependency injection framework, async runtime or thread
pool. Perception uses two plain threads because that is all it needs.
