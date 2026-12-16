<p align="center">
  <img src="docs/media/banner@2x.png" width="100%" alt="Moyena: a small desktop companion that notices when you need a break. Everything stays on your Mac.">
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
</p>

Moyena is a little jelly character that lives on your Mac's desktop. It breathes, blinks, looks around and dozes off. It can tell when you have been at the screen for a long stretch and offer a break in a small speech bubble; with the camera turned on, it also notices when you look tired. All of it runs on your Mac.

## What it does

- **Lives on your desktop.** An always-on-top character you can drag anywhere. It reacts when clicked, stays over full-screen apps and every Space, and remembers where you put it.
- **Has a face of its own.** Expressions come from what it is doing (curious, sleepy, playful, excited) and never mirror yours. Four looks, with Jelly Mochi as the default.
- **Notices, if you let it.** With the camera turned on, it tracks presence, eye opening, blinks and head pose using MediaPipe face landmarks, on-device.
- **Offers a break.** From system idle time alone (no keystrokes, no window titles), it knows how long you have been at it. With the camera on, it also weighs signs of tiredness against your own baseline. It asks in a storybook speech bubble with one-tap replies (take a break, remind me later, skip) and takes "no" for an answer.
- **Checks in, gently.** After a long stretch of computer use, or when input resumes after a long quiet spell, it may check in through the same bubble. Check-ins can be made less frequent or turned off, and *Don't disturb* holds everything for a while.
- **Knows which app you're in, if you let it.** *App Awareness* is off until you turn it on. Then Moyena notices which app is in front, for how long and how often you switch, and picks natural moments to say something: after a long stretch, at a pause, when you come back to an app. In Balanced and Companion she also starts a friendly chat now and then during ordinary use (about every ten minutes in Companion), and takes a small gap in your typing to do it. *Interaction Mode* (Quiet, Balanced, Companion) caps how often she starts a conversation; a click on her always works. You can make an app private or keep her quiet in it, and *What Moyena Knows…* shows everything she knows right now, each item marked as seen, estimated, possible or unknown.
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

Right-click the character, or use the menu bar icon, for the camera, App Awareness, appearance, movement and quiet settings. Linux works for development, and Windows does too without the camera; the always-on-top behaviour is tuned for macOS.

## Privacy

- **The camera is off at every launch.** It turns on only when you choose *Turn Camera On*, and a green dot shows while it is in use.
- **Frames never leave memory.** Camera frames are never saved, recorded or sent. Moyena does not identify people, estimate emotions or build a face profile. Measurements such as blink rate stay in memory and are forgotten when you turn the camera off. A log on your Mac (`~/Library/Logs/Moyena`) records events with their times, such as when you stepped away, switched app (never which one) or showed signs of tiredness. At quit it adds a few session counts: how often Moyena had a reason to speak, how often she did, what held her back by kind of reason, and the time between her messages (kinds and numbers only, never an app and never her words or yours). It holds no images and no eye, blink or head measurements, and Moyena never sends it. Delete the folder to clear it, or start with `--no-log-file`.
- **Face tracking has no network access.** Google's MediaPipe library, which finds the face landmarks, tries to send performance and usage metrics (not images) to Google, as [its own notice](https://pypi.org/project/mediapipe/) says. Moyena therefore runs it in a separate process, and macOS refuses that process's own network connections (Apple's App Sandbox). In three camera sessions of 10 to 15 minutes, with the packaged app and the version run from source, MediaPipe's upload attempts were refused and no traffic was seen from Moyena or the face-tracking process, checked about once a second. This stops the library's own uploads; it is not a promise about code written to get around the sandbox. If the isolation cannot be set up, the camera stays off. [How it works](docs/architecture.md).
- **Moyena itself sends nothing.** Its own code contacts no server. Setup downloads Python, the packages and the face model, which is checked against a pinned SHA-256.
- **No microphone, screen recording or accessibility access.** Activity comes from how long the Mac has been idle, whether it is locked or asleep, and the fact that you switched app or desktop. Keystrokes, documents, window titles, web addresses, the clipboard, screen contents and browser history are never read.
- **App names only with App Awareness on.** The front app's name and identifier are read only while App Awareness is on. What Moyena learns from them stays in memory on this Mac, is never logged or sent, and is forgotten when you turn App Awareness off, pause it, clear it in *What Moyena Knows…* or quit. A private app is never read beyond its identifier (to recognise it as private): never named, timed or kept. Meeting apps only make Moyena quiet; she cannot tell whether you are sharing your screen or presenting.
- **What is kept on disk.** `config.toml` holds your settings, including the identifiers of apps you made private or quiet. Reply counts (`feedback.json`: how often each kind of message was accepted, snoozed, declined, dismissed or ignored; no app, time or words) are kept only if you turn on *Keep Reply Counts*. Turning it off stops adding to them; the counts saved so far stay until *Delete reply counts* removes them. `pacing.json` holds only the time a *Quiet time* request ends and the times of the last few messages Moyena started herself, so silence and the interaction mode's limits survive a restart; it has no words, topics or apps, and you can delete it at any time. Plus the log above.
- **The camera only nudges.** It can prompt a greeting or a break offer. Expressions and movement come from the character's own behaviour.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/architecture-dark.svg">
    <img src="docs/media/architecture-light.svg" width="100%" alt="Moyena runtime: the capture thread fills a one-frame buffer; the inference thread runs frame quality, sends each frame over a pipe to MediaPipe in a separate App Sandbox helper process with no network access, then runs reliability and temporal stages; results cross to the Qt UI thread, where an event bus connects presence, the 1 s state controller and the character.">
  </picture>
</p>

Events, lifecycle and configuration import no Qt and are tested without a display. Perception runs on two worker threads, capture and inference, and hands each result to the UI thread through a queued signal. MediaPipe itself runs in a separate helper process that the App Sandbox keeps off the network; frames go in and landmarks come out over pipes. Break offers also work with the camera off, from the system idle time alone. More detail in [docs/architecture.md](docs/architecture.md).

## Roadmap

- **Done:** proactive speech bubbles with reply buttons, for break offers, reminders and check-ins.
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
- Fonts for the speech bubble, both SIL Open Font License 1.1 and shipped with the package:
  - Fraunces (variable: weight, optical size, SOFT and WONK; from the Google Fonts repository), copyright 2018 The Fraunces Project Authors, for the message. Font and licence in `src/moyena/assets/fonts/fraunces/`.
  - Nunito (variable weight), copyright 2014 The Nunito Project Authors, for the answers. Font and licence in `src/moyena/assets/fonts/`.
  - If either cannot be loaded, the bubble falls back to a system serif (the message) or a rounded system font (the answers).

## License

Copyright 2026 Swapnanil Das. Licensed under the Apache License 2.0; see [LICENSE](LICENSE).

---

<p align="center"><sub>Made by <a href="https://github.com/swapdrimo17">Swapnanil Das</a>.</sub></p>
