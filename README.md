# Moyena

A lightweight, privacy-first desktop companion. Phase 1 is the foundation: a small
always-on-top character that sits on your desktop, reacts when clicked, can be
dragged anywhere, and stays out of your way.

Moyena does not use the camera, microphone, screen recording, accessibility
APIs or the network. It sends no data anywhere.

## Requirements

- macOS 14 or later (Apple Silicon or Intel), or Linux / Windows for development
- [uv](https://docs.astral.sh/uv/) 0.11 or later

uv installs Python 3.11 and the pinned dependencies from `uv.lock` for you.

## Run

```sh
cd moyena
uv sync          # first time only
uv run moyena
```

Options: `--reset-position`, `--log-level DEBUG`, `--config PATH`, `--no-log-file`.
`uv run python -m moyena` also works.

## Use

- **Click** the character for a short reaction.
- **Drag** it anywhere. The position is saved and restored on the next launch.
- **Right-click** it, or use the menu bar icon, for Hide/Show, Pause/Resume and Quit.
- Paused: the character sleeps and does no animation work.
- Hidden: the window is gone and no timers run. Show it again from the menu bar icon.
- `Ctrl+C` in the terminal or `kill <pid>` (SIGTERM) shuts down cleanly.

## Files it writes

| What | macOS | Linux |
|---|---|---|
| Settings (`config.toml`) | `~/Library/Application Support/Moyena/` | `~/.config/moyena/` |
| Log (rotated, max ~1.5 MB) | `~/Library/Logs/Moyena/moyena.log` | `~/.config/moyena/moyena.log` |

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
```

## Develop

```sh
uv run pytest            # tests (Qt tests use the offscreen platform)
uv run ruff check .      # lint
uv run ruff format .     # format
uv run mypy              # strict type check
uv run python scripts/measure.py   # startup, CPU, memory, shutdown measurements
```

See [docs/architecture.md](docs/architecture.md) for how the code is organised.
