# Moyena

Moyena is a context-aware desktop companion for macOS. It observes local activity, builds a short-lived understanding of a work session, and decides when to start a conversation, offer a break, or stay quiet.

<img src="docs/media/moyena-demo.gif" alt="Moyena's animated desktop character and interactive speech bubble" width="640">

Written in Python and PySide6, with optional on-device MediaPipe perception. The default runtime needs neither a language model nor a cloud API.

## System architecture

```mermaid
flowchart TB
    subgraph Signals["Local observations"]
        direction LR
        App["Foreground app<br/>opt-in"]
        Idle["Idle time / lock / sleep"]
        Camera["Camera<br/>opt-in"]
    end

    App --> Tracker["AppTracker"]
    Idle --> Controller["StateController<br/>1-second activity sample"]
    Controller --> Tracker
    Camera --> Perception["PerceptionController<br/>isolated MediaPipe pipeline"]
    Perception -->|Observation| Controller

    subgraph Core["Context and decision-making"]
        Memory["WorkingMemory<br/>session context in RAM"]
        State["HumanStateEngine<br/>activity / presence / fatigue"]
        Policy["BehaviourPolicy<br/>evidence, eligibility, pacing"]
        Memory -->|Context moments| Policy
        State -->|State estimates| Policy
    end

    Tracker -->|AppActivity| Memory
    Controller --> State
    Click["User click"] --> Policy
    Policy -->|BehaviourDecided via EventBus| Reactions["StateReactions<br/>revalidate request"]
    Reactions --> Output["CharacterModel + SpeechController<br/>PySide6 overlay"]
    Output -.->|Reply or delivery outcome| Policy
```

A central requirement is that sensing, decision-making, and rendering remain separate. The core operates on typed observations and estimates, not screenshots or application content. The policy can reject an interaction even when a contextual event has occurred.

The camera is an independent, optional input; its failure does not stop desktop awareness or conversation. `HumanStateEngine` owns the behaviour policy, and `StateController` coordinates the runtime and publishes its decisions.

## Interaction pipeline

An app switch or a continued foreground session updates context. Rather than asking a model to guess what the user is doing, the runtime evaluates the evidence and selects a predefined conversational line only if the interaction is appropriate.

```mermaid
sequenceDiagram
    participant OS as macOS
    participant S as StateController
    participant M as WorkingMemory
    participant P as BehaviourPolicy
    participant UI as Presentation

    OS->>S: Foreground observation + idle sample
    S->>M: App activity and session time
    M-->>S: Candidate context moments
    S->>P: Context and state estimates
    P-->>S: BehaviourDecision
    alt Interaction requested
        S->>UI: BehaviourDecided (EventBus)
        Note over UI: Revalidate request and choose dialogue
        UI-->>P: Displayed or rejected
        opt User replies
            UI->>P: Reply outcome
        end
    else Quiet, cooldown, or insufficient evidence
        Note over S,UI: No bubble is shown
    end
```

For example, a long confirmed foreground stint can produce a check-in asking whether the user is still working. An idle interval alone cannot establish whether someone is thinking, away, or using a phone. The dialogue is deliberately phrased as a question.

## Design decisions

- **Context without content.** App Awareness distinguishes foreground duration from estimated active usage and tracks switches and session context. It never reads titles, documents, keystrokes or browser history.
- **Bounded concurrency.** The optional perception pipeline uses separate capture and inference threads. A single-slot latest-frame buffer replaces stale frames rather than allowing a queue to grow.
- **Process isolation.** MediaPipe runs in a network-restricted helper process, communicating over binary pipes. Isolation is verified before the camera opens; camera perception fails closed if that boundary cannot be established.
- **Interaction control.** Quiet, Balanced, and Companion modes regulate unsolicited messages. Requests are revalidated before presentation, and delivery outcomes and explicit replies return to the policy.
- **Testable core.** Awareness, state and dialogue logic are independent of Qt. Simulated timelines exercise the real interaction policy without a camera, network, or desktop window.

The camera remains optional. Its detailed worker, landmark and temporal-processing pipeline is documented in [docs/architecture.md](docs/architecture.md).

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

## Memory and local intelligence

The current runtime maintains temporary working memory. The next stage adds persistent context so Moyena can remember preferences and patterns across sessions.

**Proposed architecture — not part of the default runtime yet**

```mermaid
flowchart LR
    Events["Opt-in<br/>observations"] -.-> DB[("SQLite<br/>local memory")]
    DB -.-> Retriever["Structured<br/>retrieval"]
    Retriever -.-> LLM["Qwen<br/>grounded candidate"]
    LLM -.-> Gate{"Grounding<br/>and policy"}
    Gate -->|Valid| Dialogue["Dialogue"]
    Gate -->|Fallback| Template["Reviewed<br/>template"]
    Template --> Dialogue
```

| Component | Status |
| --- | --- |
| Desktop awareness, working memory and contextual dialogue | Implemented |
| Local settings, pacing metadata and optional aggregate reply counts | Implemented |
| Consent-based SQLite persistence and adaptive habit learning | In development |
| Structured retrieval-augmented generation (RAG) over local memory | Planned |
| Qwen3.5-0.8B local inference | Experimental, separate benchmark harness |

The current Qwen experiment uses CPU-only inference with four threads and prompt-state reuse. See [the LLM spike](spike/llm/) and the [CPU benchmark branch](https://github.com/swapdrimo17/moyena-companion/tree/feat/5c02-cpu/spike/llm). Unrestricted model-generated dialogue is not currently enabled; the deterministic policy remains the authority on when to speak.

## Source layout

| Path | Contents |
| --- | --- |
| [`src/moyena/awareness`](src/moyena/awareness/) | Foreground tracking, app activity, working context |
| [`src/moyena/state`](src/moyena/state/) | State estimation and behaviour policy |
| [`src/moyena/dialogue`](src/moyena/dialogue/) | Dialogue catalogue, selection and feedback |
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

App observations remain in session memory. Camera frames are not recorded or uploaded; the camera is off at launch. Private apps are excluded from tracking. Settings, limited pacing metadata and optional aggregate reply counts stay on disk locally.

Read [privacy and local data](docs/privacy.md) for consent, storage and deletion behaviour, including the limitations of camera isolation.

## License

[Apache License 2.0](LICENSE) · Copyright 2026 Swapnanil Das  
[Third-party notices](docs/credits.md)
