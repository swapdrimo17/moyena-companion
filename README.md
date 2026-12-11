<p align="center">
  <img src="docs/media/banner@2x.png" width="100%" alt="Moyena: a small friend for your desktop. It notices when you need a break, and keeps it to itself.">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-it-does">What it does</a> ·
  <a href="#privacy">Privacy</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

<p align="center">
  <img src="docs/media/moyena-demo.gif" width="760" alt="Moyena asks whether you are still working, offers three replies, then answers and fades away.">
  <br><sub>The storybook speech bubble shown here is in final review and lands in the next release.</sub>
</p>

Moyena is a little jelly character that lives on your Mac's desktop. It breathes, blinks, looks around and dozes off. It can tell when you have been at the screen for a long stretch and offer a break in a small speech bubble; with the camera turned on, it also notices when you look tired. All of it runs on your Mac.

## What it does

- **Lives on your desktop.** An always-on-top character you can drag anywhere. It reacts when clicked, stays over full-screen apps and every Space, and remembers where you put it.
- **Has a face of its own.** Twelve expressions driven by what it is doing (curious, sleepy, playful, excited), never by reading yours. Four looks, with Jelly Mochi as the default.
- **Notices, if you let it.** With the camera turned on, it tracks presence, eye opening, blinks and head pose using MediaPipe face landmarks, on-device.
- **Offers a break.** From system idle time alone (no keystrokes, no window titles), it knows how long you have been at it. With the camera on, it also weighs signs of tiredness against your own baseline. It asks in a small speech bubble and takes "no" for an answer. A storybook bubble with one-tap replies is in final review.
- **Stays out of the way.** Calm Mode, Quiet Mode, pause, hide. Optional short rolls along the screen are off by default and stop the moment you type.

## Quick start

Requires macOS 14 or later and [uv](https://docs.astral.sh/uv/) 0.11+. uv installs Python 3.11 and the locked dependencies.

```sh
git clone https://github.com/swapdrimo17/moyena-companion.git
cd moyena-companion
uv sync
uv run python scripts/fetch_model.py   # once: downloads and verifies the face model
uv run moyena
```

Right-click the character, or use the menu bar icon, for the camera, appearance, movement and quiet settings. Linux and Windows work for development; the always-on-top behaviour is tuned for macOS.

## Privacy

- **The camera is off at every launch.** It turns on only when you choose *Turn Camera On*, and a green dot shows while it is in use.
- **Frames never leave memory.** Nothing is saved, recorded or sent. Moyena does not identify people, estimate emotions or build a face profile.
- **No network at runtime.** The one download is the face model, verified against a pinned SHA-256.
- **No microphone, screen recording or accessibility access.** Activity comes from one system idle-time number; keystrokes, documents, app names and browser history are never read.
- **Its moods are its own.** Expressions and movement come from the character's behaviour, not from what the camera sees.

## How it works

<p align="center">
  <img src="docs/media/architecture.svg" width="100%" alt="Camera to perception to interpretation to human state, then character, dialogue and the desktop UI, all on a Qt-free core.">
</p>

The core (events, lifecycle, configuration) imports no Qt and is tested without a display. Perception runs on its own thread and hands results to the UI thread through queued signals. More detail in [docs/architecture.md](docs/architecture.md).

## Roadmap

- **Now:** proactive speech bubbles with reply buttons, in final review.
- **Next:** local conversation with a small on-device model (Qwen). Being measured on real hardware; not shipped.
- **Later:** private, on-device memory of your routines so suggestions fit your day. Designed; not built.

## Develop

```sh
uv run pytest        # tests; Qt tests use the offscreen platform
uv run ruff check .  # lint
uv run mypy          # strict type check
```

## Credits

- Face landmarks: Google MediaPipe Face Landmarker, Apache License 2.0. Downloaded at setup, not stored here.
- Fonts for the speech bubble, both SIL Open Font License 1.1 and shipped with the package:
  - Fraunces (variable: weight, optical size, SOFT and WONK; from the Google Fonts repository), copyright 2018 The Fraunces Project Authors, for the message. Font and licence in `src/moyena/assets/fonts/fraunces/`.
  - Nunito (variable weight), copyright 2014 The Nunito Project Authors, for the answers. Font and licence in `src/moyena/assets/fonts/`.
  - If either cannot be loaded, the bubble falls back to a system serif (the message) or a rounded system font (the answers).

## License

Copyright 2026 Swapnanil Das. Licensed under the Apache License 2.0; see [LICENSE](LICENSE).

---

<p align="center"><sub>Made by <a href="https://github.com/swapdrimo17">Swapnanil Das</a>.</sub></p>
