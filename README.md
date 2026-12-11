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
- **Has a face of its own.** Expressions come from what it is doing (curious, sleepy, playful, excited) and never mirror yours. Four looks, with Jelly Mochi as the default.
- **Notices, if you let it.** With the camera turned on, it tracks presence, eye opening, blinks and head pose using MediaPipe face landmarks, on-device.
- **Offers a break.** From system idle time alone (no keystrokes, no window titles), it knows how long you have been at it. With the camera on, it also weighs signs of tiredness against your own baseline. It asks in a small speech bubble and takes "no" for an answer. A storybook bubble with one-tap replies is in final review.
- **Stays out of the way.** Calm Mode, Quiet Mode, pause, hide. Optional short rolls along the screen are off by default and stop the moment you type.

## Quick start

Requires an Apple silicon Mac with macOS 15 or later, and [uv](https://docs.astral.sh/uv/) 0.11+. uv installs Python 3.11 and the locked dependencies.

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
- **Frames never leave memory.** Camera frames are never saved, recorded or sent. Moyena does not identify people, estimate emotions or build a face profile. Measurements such as blink rate stay in memory and are forgotten when you turn the camera off. A log on your Mac (`~/Library/Logs/Moyena`) records state changes by category only, such as when you stepped away, never a measurement; it is never sent anywhere.
- **One network caveat: MediaPipe.** Moyena's own code makes no network calls while it runs. The MediaPipe library it uses for face landmarks sends performance and usage metrics (not images) to Google, as [its own notice](https://pypi.org/project/mediapipe/) says. It is loaded only when you turn the camera on, so with the camera off nothing is sent. The one download at setup is the face model, verified against a pinned SHA-256.
- **No microphone, screen recording or accessibility access.** Activity comes from one system idle-time number; keystrokes, documents, app names and browser history are never read.
- **The camera only nudges.** It can prompt a greeting or a break offer. Expressions and movement come from the character's own behaviour.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/architecture-dark.svg">
    <img src="docs/media/architecture-light.svg" width="100%" alt="Moyena runtime by thread: the capture thread fills a one-frame buffer; the inference thread runs frame quality, MediaPipe landmarks, reliability and temporal stages; results cross to the Qt UI thread, where an event bus connects presence, the 1 s state controller and the character.">
  </picture>
</p>

Events, lifecycle and configuration import no Qt and are tested without a display. Perception runs on two worker threads, capture and inference, and hands each result to the UI thread through a queued signal. Break offers also work with the camera off, from the system idle time alone. More detail in [docs/architecture.md](docs/architecture.md).

## Roadmap

- **Now:** proactive speech bubbles with reply buttons, in final review.
- **Next:** local conversation with a small on-device model (Qwen). A test harness is built; the model has not been run yet.
- **Later:** private, on-device memory of your routines so suggestions fit your day. Designed; not built.

## Develop

```sh
uv run pytest        # tests; Qt tests use the offscreen platform
uv run ruff check .  # lint
uv run mypy          # strict type check
```

## Credits

- Face landmarks: Google MediaPipe Face Landmarker, Apache License 2.0. Downloaded at setup, not stored here.

## License

Copyright 2026 Swapnanil Das. Licensed under the Apache License 2.0; see [LICENSE](LICENSE).

---

<p align="center"><sub>Made by <a href="https://github.com/swapdrimo17">Swapnanil Das</a>.</sub></p>
