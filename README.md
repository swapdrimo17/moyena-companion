# Moyena

A lightweight, privacy-first desktop companion: a small always-on-top
character that sits on your desktop, reacts when clicked, can be dragged
anywhere, and stays out of your way.

Phase 2 adds optional webcam perception. With the camera turned on, Moyena
notices when you arrive or leave and measures eye opening, blinks, mouth
opening and head orientation, entirely on your Mac.

## Privacy

- The camera is **off at every launch**. It turns on only when you choose
  **Turn Camera On** in Moyena's menu.
- A **green dot** on the character shows whenever the camera is in use
  (macOS also lights its camera indicator).
- Pausing, hiding, turning the camera off or quitting **releases the camera**.
- All processing is local. Frames are never saved, recorded or sent anywhere.
  Moyena does not identify people, estimate emotions or keep any face profile.
- The only network use is `scripts/fetch_model.py`, which you run once to
  download the face model.
- Moyena does not use the microphone, screen recording or accessibility APIs.

## Requirements

- macOS 14 or later (Apple Silicon or Intel), or Linux / Windows for development
- [uv](https://docs.astral.sh/uv/) 0.11 or later

uv installs Python 3.11 and the pinned dependencies from `uv.lock` for you.

## Run

```sh
cd moyena
uv sync                                  # first time only
uv run python scripts/fetch_model.py     # first time only: downloads the face model
uv run moyena
```

Options: `--reset-position`, `--log-level DEBUG`, `--config PATH`, `--no-log-file`,
`--diagnostics` (adds **Perception Diagnostics…** to the menu).

If macOS asks for camera access, the request is for the app you launched Moyena
from (for example Terminal). If you deny it, the menu shows
"Camera: access denied"; allow it in System Settings > Privacy & Security >
Camera and turn the camera on again.
`uv run python -m moyena` also works.

## Use

- **Click** the character for a short reaction.
- **Drag** it anywhere. The position is saved and restored on the next launch.
- **Right-click** it, or use the menu bar icon, for Hide/Show, Pause/Resume and Quit.
- **Turn Camera On/Off** from the menu. The status line above it says what the
  camera is doing.
- Paused: the character sleeps and does no animation work.
- Hidden: the window is gone and no timers run. Show it again from the menu bar icon.
- `Ctrl+C` in the terminal or `kill <pid>` (SIGTERM) shuts down cleanly.
- Left alone, it breathes and blinks, and every 12 to 25 seconds it looks
  around, does a few excited hops in place, stretches, fidgets or dozes off.
  It stays where you put it, above other apps, on every desktop and over
  full-screen apps, and only one copy runs at a time. On macOS it jumps once
  when you switch app or desktop, except in Calm and Quiet Mode. These are the
  character's own behaviours. They say nothing about you.
- **Movement** (menu): **Stay Put** is the default. With **Explore a Little**
  it now and then rolls a short way along its row and stops, looks round,
  maybe hops, and often rolls back; never further than its range from where
  you put it, never onto another display, never while you type, and not in
  Calm or Quiet Mode, while paused or hidden. Pressing or dragging it stops it
  at once. **Return to Resting Place** rolls it back to where you last put it.
- **Calm Mode** (menu) keeps it to breathing and blinking. **Quiet Mode** also
  turns off the livelier movements (hops, stretches, fidgets) and any break or welcome-back offers.
- Its temperament is in the `[character]` table of the config file: `energy`,
  `curiosity`, `sleepiness` and `restraint`, each from 0 to 1. The default is
  calm, a little curious and very restrained.
- Its face changes with what it is doing (excited when it hops, curious when
  it looks around, sleepy when it dozes, playful when clicked). These are the
  character's own expressions, never a reading of yours.
- **Appearance** (menu), or `skin` in `[character]`: `classic` (the default),
  or one of three prototype looks, `jelly_mochi`, `fluffy_puff` and
  `cosmic_bubble`, whose artwork is not final yet.
- With `--diagnostics`, the diagnostics window has a **Character** tab that
  shows why it chose what it is doing, plus a developer preview that plays a
  single animation.

## Files it writes

| What | macOS | Linux |
|---|---|---|
| Settings (`config.toml`) | `~/Library/Application Support/Moyena/` | `~/.config/moyena/` |
| Log (rotated, max ~1.5 MB) | `~/Library/Logs/Moyena/moyena.log` | `~/.config/moyena/moyena.log` |
| Face model (3.8 MB, downloaded once) | `~/Library/Application Support/Moyena/models/` | `~/.local/share/moyena/models/` |

Set `MOYENA_CONFIG` to use a different settings file. Edit settings while Moyena
is not running, because it saves its position on exit.

```toml
[window]
height = 120        # pixels, 48-400
x = 1200            # saved automatically
y = 700

[animation]
idle_fps = 24       # gentle breathing and blinking
active_fps = 60     # during a reaction or drag
reaction_seconds = 1.2

[movement]
mode = "stationary"  # or "explore": short rolls now and then
frequency = "normal" # fewer, normal or more (at most 4, 10 or 20 trips an hour)
range = 0.2          # how far from its resting place, as a share of the screen width (0.05-0.5)

[perception]
camera_index = 0    # which camera, if you have more than one
capture_width = 640
capture_height = 480
capture_fps = 30
model_path = ""     # empty: the default location above
diagnostics = false # true offers the diagnostics panel in the menu
```

There is no setting that turns the camera on at launch, by design.

## Develop

```sh
uv run pytest            # tests (Qt tests use the offscreen platform)
uv run ruff check .      # lint
uv run ruff format .     # format
uv run mypy              # strict type check
uv run python scripts/measure.py   # startup, CPU, memory, shutdown measurements
uv run python scripts/benchmark_perception.py   # real-camera performance and cleanup
uv run python scripts/manual_check.py           # guided manual camera scenarios
uv run python scripts/check_overlay_macos.py    # macOS: character stays over all apps and Spaces
uv run python scripts/benchmark_movement.py     # what autonomous movement costs (off, on, moving)
uv run python scripts/record_movement_demo.py OUT.mp4   # offscreen movement demo
```

See [docs/architecture.md](docs/architecture.md) for how the code is organised.

## Third-party model

Face landmarks come from Google's MediaPipe Face Landmarker
(`face_landmarker.task`, float16, version 1), released under the Apache
License 2.0 according to its model card. It is downloaded by
`scripts/fetch_model.py`, verified against a pinned SHA-256, and not stored in
this repository. Only the landmark and transform outputs are used; the
expression ("blendshape") output is switched off.

## Bundled fonts

The speech bubble's message uses Fraunces (variable: weight, optical size,
SOFT and WONK, from the Google Fonts repository), copyright 2018 The
Fraunces Project Authors, under the SIL Open Font License 1.1; the font file
and its licence are in `src/moyena/assets/fonts/fraunces/`. Its answers use
Nunito (variable weight), copyright 2014 The Nunito Project Authors, also
under the SIL Open Font License 1.1, in `src/moyena/assets/fonts/`. Both ship
with the package; if one cannot be loaded, the bubble falls back to a system
serif (the message) or a rounded system font (the answers).
