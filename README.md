# Moyena

An on-device desktop companion for macOS, built around context-aware interactions rather than screen monitoring. Moyena lives in a small floating window, responds when clicked, and starts conversations or suggests a break when the timing is appropriate.

<img src="docs/media/moyena-demo.gif" alt="Moyena offering a check-in with interactive replies" width="680">

The current implementation uses local activity signals and a rule-based conversation policy. It works without the camera, an LLM, or an API key.

## Run locally

Requires an Apple silicon Mac running macOS 15 or later and [uv](https://docs.astral.sh/uv/) 0.11+. The project pins Python 3.11.

```sh
git clone https://github.com/swapdrimo17/moyena-companion.git
cd moyena-companion
uv sync --locked
uv run moyena
```

Right-click Moyena or use the menu bar icon to change the appearance, enable App Awareness, or adjust the interaction frequency.

For optional camera perception, download the checksum-verified face landmark model:

```sh
uv run python scripts/fetch_model.py
uv run moyena --self-check
```

Linux and Windows can be used for development (camera perception is unavailable on Windows). The desktop overlay and camera isolation are designed primarily for macOS.

## What Moyena does

- Tracks foreground applications, app switches, and estimated active usage when **App Awareness** is enabled.
- Keeps short-term session context to offer relevant check-ins, reminders, and breaks. Click the character to start an interaction at any time.
- Adjusts unsolicited interactions with Quiet, Balanced, and Companion modes. Private apps can be excluded, and quiet time can be enabled.
- Supports optional on-device presence, blink, and head-pose detection through MediaPipe.
- Includes an animated, draggable character with four appearances and configurable movement.

## Implementation

The desktop interface is written in Python and PySide6. Activity tracking, context, dialogue selection, and character behavior are separated from the interface so the core can be tested without a display. The policy distinguishes observations from estimates; an idle computer, for example, doesn't tell Moyena what its user is doing.

| Component | Responsibility |
| --- | --- |
| [`awareness/`](src/moyena/awareness/) | Foreground app tracking, session context, working memory |
| [`state/`](src/moyena/state/) and [`dialogue/`](src/moyena/dialogue/) | Interaction policy, pacing, contextual dialogue and feedback |
| [`perception/`](src/moyena/perception/) | Optional camera pipeline; MediaPipe runs in a network-restricted helper process |
| [`character/`](src/moyena/character/) and [`ui/`](src/moyena/ui/) | Character behavior, rendering, overlay and speech bubbles |
| [`spike/llm/`](spike/llm/) | Independent local language-model experiments |

See [architecture](docs/architecture.md) for threading, event dispatch, and process isolation.

## Privacy

App Awareness and camera perception are opt-in. The app does not read screen contents, window titles, documents, keystrokes, or browser history. App observations are held in session memory, and camera frames are not recorded or uploaded. Settings and limited interaction metadata are stored locally.

See [privacy and local data](docs/privacy.md) for exactly what is stored, how to clear it, and the limitations of camera isolation.

## Current work

The next step is to make the companion useful across sessions rather than starting from scratch every time.

- Opt-in persistent memory using SQLite, with inspection, retention, and deletion controls.
- Habit learning and structured retrieval-augmented generation (RAG) over local memory.
- Integration of a small local Qwen model for grounded dialogue. Inference has been benchmarked separately; it is not part of the default runtime yet.

## Development

```sh
uv run pytest
uv run ruff check .
uv run mypy
```

The test suite covers awareness, interaction policy, character behavior, perception isolation, and privacy. To build the macOS prototype with PyInstaller:

```sh
bash scripts/build_macos_app.sh
```

The build produces an ad-hoc-signed `dist/Moyena.app`. It is not notarized.

## License

[Apache License 2.0](LICENSE). Copyright 2026 Swapnanil Das.

Third-party model and font notices are listed in [docs/credits.md](docs/credits.md).
