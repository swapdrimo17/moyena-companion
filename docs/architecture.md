# Moyena architecture (Phase 1)

## Layers

```
            ┌──────────────────────── Qt (PySide6) ────────────────────────┐
            │  app.py         wires everything, owns the event loop        │
            │  ui/overlay.py  window, input, timers                        │
            │  ui/renderer.py placeholder character drawing                │
            │  ui/tray.py     shared control menu + menu bar icon          │
            │  ui/macos.py    accessory-app policy (no Dock icon)          │
            └───────────────────────────────┬──────────────────────────────┘
                                            │ calls / subscribes
            ┌──────────────────── Qt-free core ────────────────────────────┐
            │  core/events.py     typed, immutable events                  │
            │  core/event_bus.py  synchronous typed pub/sub                │
            │  core/lifecycle.py  running / paused / hidden, shutdown hooks│
            │  character/state.py behaviour state machine                  │
            │  character/movement.py  screen-boundary geometry             │
            │  config.py          TOML load/validate/atomic save           │
            └──────────────────────────────────────────────────────────────┘
```

Everything under `core/`, `character/` and `config.py` imports no Qt, so it is
unit-tested without a display and can be reused by future background components.

## Event flow

The `EventBus` dispatches synchronously to handlers registered for an exact
event class. A failing handler is logged and does not stop the others.

| Event | Published by | Handled by |
|---|---|---|
| `PausedChanged` | `Lifecycle.set_paused` | app: character sleeps, timers stop |
| `VisibilityChanged` | `Lifecycle.set_visible` | app: window shown/hidden, timers stop |
| `QuitRequested` | `Lifecycle.request_quit` (menu, SIGINT, SIGTERM) | app: `QApplication.quit()` |
| `CharacterStateChanged` | `CharacterModel` | nothing yet; hook for later phases |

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

## Timers and resource use

| Situation | Frame timer | Deadline timer |
|---|---|---|
| Idle, visible | `idle_fps` (24) | off |
| Reacting or dragging | `active_fps` (60) | one shot at reaction end |
| Paused | off (one static repaint) | off |
| Hidden | off | off |

There are no other periodic timers. SIGINT/SIGTERM reach the Qt loop through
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

Moyena starts no threads or child processes.

## Configuration

`config.toml` is read with `tomllib`. Out-of-range or wrongly typed values
fall back to defaults with a warning. A file that is not valid TOML is renamed
to `config.toml.corrupt` and defaults are used. Saving writes a temp file,
fsyncs and renames it, so a crash cannot leave a half-written file. The
writer is about 20 lines, which avoided adding a TOML-writing dependency.

## Deliberate omissions

No plugin system, dependency injection framework, async runtime or thread
pool. These can be added when a real background component needs them.
