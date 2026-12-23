# Moyena

**A local-first, context-aware desktop companion for macOS.**

[![CI](https://github.com/swapdrimo17/moyena-companion/actions/workflows/ci.yml/badge.svg)](https://github.com/swapdrimo17/moyena-companion/actions/workflows/ci.yml)
[![Python 3.11](https://img.shields.io/badge/python-3.11-3776AB)](pyproject.toml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-555)](LICENSE)
[![macOS 15+](https://img.shields.io/badge/macOS-15%2B-333333)](#run-locally)
[![Package version: 0.2.1](https://img.shields.io/badge/version-0.2.1-276749)](pyproject.toml)

[Quick start](#run-locally) · [Architecture](#system-architecture) · [Memory & RAG](#memory-and-local-intelligence) · [Privacy](docs/privacy.md)

I'm building Moyena around a simple question: can a desktop companion know when to speak without knowing what's on the user's screen?

Moyena observes local activity, builds a temporary picture of the current session and starts short conversations or offers breaks at appropriate moments. It lives in a small animated desktop window and also responds when clicked.

<img src="docs/media/moyena-demo.gif" alt="Moyena's animated desktop character and interactive speech bubble" width="640">

The runtime is built in Python and PySide6. MediaPipe provides optional camera perception. No language model, paid API or cloud service is required for the default runtime.

## System architecture

```text
APP ACTIVITY ─────┐
                  ├──► CONTEXT ──► DECISION ──► MOYENA
OPTIONAL CAMERA ──┘                    ▲           │
                                       └─ reply ───┘
```

The context engine holds observations and estimates in memory. A deterministic policy decides whether an interaction is appropriate; the dialogue catalogue supplies its words. Replies feed back into the policy. App awareness and camera perception are independent, opt-in inputs.

## Run locally

Apple silicon, macOS 15+, [uv](https://docs.astral.sh/uv/) 0.11+.

```sh
git clone https://github.com/swapdrimo17/moyena-companion.git
cd moyena-companion
uv sync --locked
uv run moyena
```

The project pins Python 3.11. Right-click Moyena or use the menu bar icon to choose appearance, interaction mode, or App Awareness. Both the camera and foreground app awareness are opt-in.

For camera perception, fetch the pinned, checksum-verified model and check worker isolation:

```sh
uv run python scripts/fetch_model.py
uv run moyena --self-check
```

Linux and Windows can be used for development, with platform limitations. Camera perception is unavailable on Windows; the desktop overlay and helper isolation target macOS.

## Design decisions

- **Context without content.** App Awareness distinguishes foreground duration from estimated active usage and tracks switches and session context. It never reads titles, documents, keystrokes or browser history.
- **Bounded concurrency.** The optional perception pipeline uses separate capture and inference threads. A single-slot latest-frame buffer replaces stale frames rather than allowing a queue to grow.
- **Process isolation.** MediaPipe runs in a network-restricted helper process, communicating over binary pipes. Isolation is verified before the camera opens; camera perception fails closed if that boundary cannot be established.
- **Interaction control.** Quiet, Balanced, and Companion modes regulate unsolicited messages. Requests are revalidated before presentation, and delivery outcomes and explicit replies return to the policy.
- **Testable core.** Awareness, state and dialogue logic are independent of Qt. Simulated timelines exercise the real interaction policy without a camera, network, or desktop window.

The camera remains optional. Its detailed worker, landmark and temporal-processing pipeline is documented in [docs/architecture.md](docs/architecture.md).

## Memory and local intelligence

The runtime maintains temporary working memory. Opt-in persistent memory keeps stated settings, clicked answers, activity summaries and, if chosen, app usage in one local SQLite file, with inspection, export, scoped deletion and retention limits. Structured retrieval over it exists; generation does not use it yet.

**Target architecture — storage and structured retrieval are implemented; generation is not part of the default runtime yet**

```text
OPT-IN DATA ──► SQLITE ──► RAG ──► QWEN
                                  │
                                  ▼
                            GROUNDING CHECK
                              │         │
                            valid    fallback
                              ▼         ▼
                            REPLY    TEMPLATE
```

| Component | Status |
| --- | --- |
| Desktop awareness, working memory and contextual dialogue | Implemented |
| Local settings, pacing metadata and optional aggregate reply counts | Implemented |
| Consent-based SQLite persistence with inspection, export and deletion | Implemented (off by default) |
| Structured retrieval over local memory | Implemented |
| Adaptive habit learning | Planned |
| Retrieval-augmented generation (RAG) over local memory | Planned |
| Qwen3.5-0.8B local inference | Experimental, separate benchmark harness |

The current Qwen experiment uses CPU-only inference with four threads and prompt-state reuse. See [the LLM spike](spike/llm/) and the [CPU benchmark branch](https://github.com/swapdrimo17/moyena-companion/tree/feat/5c02-cpu/spike/llm). Unrestricted model-generated dialogue is not currently enabled; the deterministic policy remains the authority on when to speak.

## Source layout

| Path | Contents |
| --- | --- |
| [`src/moyena/awareness`](src/moyena/awareness/) | Foreground tracking, app activity, working context |
| [`src/moyena/state`](src/moyena/state/) | State estimation and behaviour policy |
| [`src/moyena/dialogue`](src/moyena/dialogue/) | Dialogue catalogue, selection and feedback |
| [`src/moyena/memory`](src/moyena/memory/) | Opt-in persistent memory: SQLite store, consent, retention, export and structured retrieval |
| [`src/moyena/perception`](src/moyena/perception/) | Camera capture, inference, isolation and temporal features |
| [`src/moyena/character`](src/moyena/character/) · [`ui`](src/moyena/ui/) | Character behaviour, rendering and conversation interface |
| [`scripts`](scripts/) · [`tests`](tests/) | Simulators, profiling, packaging and regression tests |
| [`spike/llm`](spike/llm/) | Separate language-model experiments |

## Development and validation

```sh
uv run pytest
uv run ruff check .
uv run mypy
```

The app has headless unit and integration tests, including awareness, pacing, privacy, camera isolation and UI behaviour. Reproduce synthetic engagement sessions or simulate an eight-hour day with the real policy:

```sh
uv run python scripts/simulate_engagement.py --seeds 1 2 3
uv run python scripts/simulate_character_day.py --seeds 1 2 3 --hours 8
```

To package the macOS prototype, run `bash scripts/build_macos_app.sh`. It produces an ad-hoc-signed, non-notarized `dist/Moyena.app`.

## Data and permissions

App observations remain in session memory unless you turn on Memory. Camera frames are not recorded or uploaded; the camera is off at launch. Private apps are excluded from tracking. Settings, limited pacing metadata and optional aggregate reply counts stay on disk locally.

Read [privacy and local data](docs/privacy.md) for consent, storage and deletion behaviour, including the limitations of camera isolation.

## License

[Apache License 2.0](LICENSE) · Copyright 2026 Swapnanil Das  
[Third-party notices](docs/credits.md)
