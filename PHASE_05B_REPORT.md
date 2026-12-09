# Phase 5B report: autonomous desktop movement

Built on branch `p5b-movement` (from `7fe965e`) and merged into `feat/phase-05-expressive-intelligence` (from main at 5937369). Everything here was built and
measured on Linux (x86_64, Qt `offscreen` platform). Nothing in this phase has
run on a Mac yet; the list of what only a real Mac can confirm is in
"Known issues".

## Summary

The character can now, if the user opts in, roll a short way along the screen
now and then, stop and look round, sometimes hop, turn and roll back. It is
**off by default** ("Stay Put"): a user who changes nothing sees no difference,
and the default paint path is unchanged.

- A pure movement controller (`src/moyena/character/locomotion.py`) plans and
  samples short trips with smooth acceleration and deceleration. The body's
  roll angle is distance / radius, with the sign of the direction.
- An exploration is a flourish called `explore` in the existing behaviour
  catalogue. The existing utility selector chooses it like any other
  flourish, with cooldowns, history, quiet and calm rules, and context
  requirements.
- The overlay moves the window with `move()` on the frame timer it already
  has, and only while a trip runs. A press, a drag, a click reaction, a
  greeting, a break offer, pause, hide, quiet or calm mode, typing and screen
  changes all stop it, at once or by easing to a stop.
- `[movement]` settings and a **Movement** submenu: Stay Put / Explore a
  Little, how often, and Return to Resting Place.
- Tests: 108 new (735 passed, 2 skipped on Linux on `p5b-movement`; 625 passed at
  `7fe965e`; 807 passed, 2 skipped on the integrated Phase 5 branch).
  Benchmarks and an offscreen demo are below.

## What was built

| File | What |
|---|---|
| `src/moyena/character/locomotion.py` (new) | Pure controller: trips, velocity profile, roll angle, lanes and bounds, settle and cancel, return home, `apply_motion` |
| `src/moyena/character/behaviours.py` | The `explore` record and `EXPLORE_FREQUENCIES`, in one marked block |
| `src/moyena/character/ambient.py`, `state.py` | `set_movement(frequency or None)`; explore is in the director's disabled set unless movement is on |
| `src/moyena/ui/overlay.py` | Marked "Phase 5B" block: starts, steps, settles and cancels trips; `MotionBlender`; press, drop, reclamp hooks |
| `src/moyena/config.py` | `[movement]`: `mode`, `frequency`, `range`, validated |
| `src/moyena/ui/tray.py`, `src/moyena/app.py` | Movement submenu; applying and saving the settings; the resting place is saved at quit |
| `scripts/record_movement_demo.py` (new) | Offscreen demo on a mock screen |
| `scripts/benchmark_movement.py` (new), `scripts/benchmark_character.py` | Cost of movement (A/B in one process); `--movement` phases |
| `tests/test_locomotion.py`, `test_movement_selection.py`, `test_movement_qt.py`, `test_movement_app.py` (new) | See "Tests" |

`src/moyena/ui/renderer.py` was not touched, and no appearance, expression or
skin module was added. The only things this phase puts on the pose are
`roll`, `lift` (for the hop), a little `squash`, and `look` (the gaze), all
while a trip runs. The renderer keeps drawing the face.

## The movement controller

`Locomotion` is separate from the animation system. It owns where the window
goes while the character explores and how far the ball has rolled. The
animation system (ambient clips, reactions, the renderer) keeps owning the
body's shape and the face. They meet in one function,
`apply_motion(pose, sample)`, which adds the motion to the pose the animation
system produced. Other `Pose` fields pass through `dataclasses.replace`
unchanged, so expressions added in 5A are not affected.

A **trip** is a short sequence of segments, planned at once, with absolute
times. Every call takes an explicit `now`. Nothing reads a clock.

```
ready -> roll -> look [-> hop] [-> turn -> roll back] -> rest
```

- **ready** (0.4 s): a small crouch while the eyes turn the way it will go.
- **roll**: the speed rises along a smoothstep over 0.45 s, cruises at up to
  140 px/s, and falls the same way. Position and speed are continuous, so
  there are no jolts. A short roll (under about 63 px) never reaches full
  speed. The roll time is `max(0.45 + d / 140, 0.9)` s.
- **look** (1.0 to 2.0 s): it stops with a small settling squash, glances
  back, then looks ahead again.
- **hop** (0.75 s, in 38 % of planned trips): crouch, one hop of 0.10 of the
  window height (inside the renderer's 0.15 headroom), and a landing squash.
  The window stays where it is. Only `Pose.lift` changes.
- **turn** (0.45 s): the eyes swing round to the other side.
- **roll back** (in 63 % of planned trips, and always when the character is
  more than 75 % of the range from home): it rolls back to the resting place,
  or to where the trip started if home is right there.
- **rest** (0.35 s): the gaze eases back to the middle.

**Roll angle.** `roll = roll0 + (x - x_start) / radius` radians, positive to
the right (clockwise on screen, Qt's `rotate()` convention). The radius is
half the renderer's `body_rect` width (40.8 px at the default height of
120). The angle is kept between trips, so a ball that rolled right and
stopped stays turned. When a trip ends, the angle is snapped to the whole
pixel where the window stopped. After 1000 trips the angle still equals
`(x - home.x) / radius` to within 1e-6 rad, so it never winds up (tested).

**Planning to fit the clip.** The overlay passes the time left in the
`explore` clip as the budget, minus 0.2 s. The plan drops the optional parts
first, then shortens the outward roll. It returns `None` if even a 40 px
roll does not fit, or if there is no room. Trips last 5.5 s on average and
8.9 s at most (400 seeded plans, default range, a 1440 px wide screen, home
at the bottom right). The mean path is 270 px and the longest 573 px.

**Settle and cancel.**

- `settle(now)` eases to a stop. From a roll it coasts down from its current
  speed over at most 0.45 s, without reversing and never leaving the lane.
  Mid-hop it lands first. Standing still, it lets the gaze settle.
- `cancel(now)` stops on the spot. It returns where it stopped.

**Determinism.** The planner's random generator is seeded from the
character's seed (`seed ^ 0x10C0`). The same seed and the same calls at the
same times give the same trips (tested).

## Boundaries

- **Lane.** The window's left edge stays in a lane: the available geometry
  of the screen the character is on (Qt's `availableGeometry`, which leaves
  out the menu bar and the Dock), less a 4 px margin, intersected with
  `home.x ± range`. Every target is drawn inside the lane, so it never wanders
  further than `range` from the resting place and never crosses to another
  display. If it starts outside the lane (for example after the range was
  made smaller), the lane is widened to include the start, and every target
  lies back towards home.
- **The row never changes.** It rolls along the row where the user put it.
  The hop only lifts the drawing inside the window.
- **Every frame is checked.** If the trip's screen area is no longer among
  the current areas (unplugged, resized, Dock moved), the trip stops on the
  spot and the position is constrained to the screens as they are now. This
  is checked on each frame, even before Qt's notification arrives. A screen
  change notification cancels the trip and reclamps, and the resting place is
  re-constrained so it can still be reached.
- **Home on another display.** If the resting place is on another display
  (after a display change), the next exploration re-anchors home where the
  character is, rather than crossing over.
- **Privacy.** Nothing reads screen contents, window titles, app names or
  bundle ids. The only inputs are the screens' available geometry, which the
  overlay already used.

## Controls

| Control | Effect |
|---|---|
| `[movement] mode = "stationary"` (default) / menu **Stay Put** | `explore` is in the selector's disabled set and the overlay never plans a trip. The paint path is the Phase 4 one: the motion layer is not installed until movement is first used. |
| `mode = "explore"` / **Explore a Little** | `explore` can be selected |
| `frequency = "fewer" / "normal" / "more"` (menu: Now and Then / Sometimes / Often, enabled only while exploring) | Weight 0.3 / 0.5 / 0.8 and cooldown 900 / 360 / 180 s: at most 4 / 10 / 20 trips an hour |
| `range` (0.05 to 0.5, default 0.2) | How far from the resting place, as a share of the current screen's width. Out-of-range or non-numeric values fall back to 0.2 with a warning. |
| **Return to Resting Place** | Rolls back along the row, also in Stay Put mode (it is the user's command). When it cannot animate (paused, hidden, held, or home is on another row or display), it places the window directly. |

Which events stop a trip, and how:

| Event | Effect on a trip |
|---|---|
| Mouse press on the character | Cancelled before any drag starts. The user's hand wins at once. |
| Drop after a drag | The drop point becomes the new resting place |
| Click reaction, greeting, break offer | Settles: these are not `IDLE`, so the trip may not continue |
| Pause | Settles. Frames run only until it has stopped, then every timer stops as before. |
| Hide, covered or locked screen (not exposed) | Cancelled on the spot |
| Quiet mode, calm mode | The `explore` clip yields (existing flourish rule), and the trip settles |
| Typing or moving the mouse (`ActivityState.ACTIVE`) | `explore` needs `NO_RECENT_INPUT`: it is never chosen, and a running one yields and settles |
| Switching to Stay Put while moving | Settles where it is |

Other guarantees:

- **Focus and input.** The window keeps its flags
  (`WindowDoesNotAcceptFocus`, `WA_ShowWithoutActivating`, `Tool`). The
  movement code only calls `move()`. A test patches `activateWindow`,
  `raise_` and `setFocus` to fail and runs whole trips. No input events are
  synthesised. No Accessibility or Input Monitoring permission is needed.
- **Saved position.** At quit the resting place is saved, not wherever an
  exploration left the character. Until a trip has moved the window, that is
  simply the window's position, as before.

## How utility selection drives it

`explore` is an ordinary flourish record:

| Property | Value |
|---|---|
| Duration | 7 to 10 s |
| Trait | curiosity |
| Settled time needed | 30 s (`min_settled`) |
| History | not among the last 2 flourishes (`not_in_last=2`) |
| Requirements | `SCREEN_AVAILABLE` and `NO_RECENT_INPUT` |
| Interruption | `YIELD` |
| Weight and cooldown | set by the frequency level |

The selector scores it with everything else. Calm and quiet exclude it
through the same rule as the other flourishes. While movement is off it is in
`AmbientDirector.disabled` ("turned off in settings"). It draws one random
number per selection like every other draw, so a default director makes
exactly the same choices as before.

When the overlay sees a new `explore` clip (by the model's revision), it plans
one trip that fits the clip. The trip continues only while that same clip
plays and the character is `IDLE`. Anything that ends the clip (yield,
preview, arrival jump, state change) makes it settle. This is how "occasional
short sequences, never continuous wandering" is enforced: one bounded trip
per chosen clip, spaced by the flourish gap (12 to 25 s) and the cooldown.

Measured selection rates come from simulated, never-interrupted sessions
with unknown context, which is what you get with the camera off. Each figure
is 5 seeds × 8 h:

| Level | Trips per hour |
|---|---|
| fewer | 3.75 to 3.9 |
| normal | 8.9 to 9.0 |
| more | 15.9 to 17.1 |

Real use should give fewer, because `explore` is excluded while the user is
active.

## Integration with the renderer (and Phase 5A)

The roll reaches the pose through `MotionBlender`. It is a subclass of the
renderer's `PoseBlender`, and the overlay installs it as `renderer.blender`
the first time movement is used. It calls the original blend and then
`apply_motion`. `blender.shown` stays the animation system's pose, so blends
between clips are not disturbed by the motion. The movement layer is
applied after the blend, because the controller's values are already
continuous.

On `p5b-movement` alone the renderer did not draw `Pose.roll`. On the
integrated branch it does: 5A's skin painter turns the body texture, sheen
and gloss by `Pose.roll` (`SkinPainter.draw_body`) while the silhouette and
face stay upright, so the face stays readable during a roll. The merge kept
`MotionBlender` as the seam; it still wraps `renderer.blender`.

## Tests

735 passed, 2 skipped (macOS only) on Linux with `QT_QPA_PLATFORM=offscreen`
on `p5b-movement`. At `7fe965e` it was 625 passed, 2 skipped. On the
integrated Phase 5 branch (5A + 5B on Phase 4): 807 passed, 2 skipped.

New tests (108):

- `tests/test_locomotion.py` (56, pure):
  - the velocity profile is smooth, complete and never reverses, and its
    derivative matches the speed
  - roll angle = distance / radius with the sign of the direction, kept
    between trips
  - plan shape, budget fit and continuity frame by frame
  - lift stays inside the headroom, and trips start and end at rest
  - same seed gives the same trips; no room or no time gives no trip
  - range validation
  - every frame stays inside the screen and the range
  - displays side by side, stacked, of different sizes and at negative
    coordinates (8 starting points × 8 seeds × up to 12 trips): never leaves
    the starting display
  - home on another display is re-anchored, not crossed
  - a display removed or resized mid-move, and no screens at all
  - cancel stops on the spot; settle coasts without reversing, lands a hop
    first and never leaves the lane
  - return home, including a home at the very edge, refusals, and
    interrupting an exploration
  - long sessions: 1000 explorations × 3 seeds, one in seven cut short by
    settle or cancel. It stays inside the screen and the range, and the roll
    angle stays tied to the position.
- `tests/test_movement_selection.py` (15):
  - stationary never explores in 4 h
  - "normal" explores, with every gap at least the cooldown
  - fewer < normal < more
  - turning movement off again works
  - movement and hop or arrival preferences combine
  - excluded in quiet and calm mode, while typing and when locked
  - a running exploration yields to quiet, calm and typing
  - camera-independent (unknown context)
  - the model passes the setting through
- `tests/test_movement_qt.py` (22, real overlay window, fake clock, mock
  screens):
  - stationary by default, even when explore plays
  - the motion layer goes in only once movement is used
  - the window moves every frame at the active rate and stays inside the
    screen, and the pose's roll equals the controller's
  - one trip per clip
  - a press cancels at once, and a drag sets the new resting place
  - click, greeting, break offer, quiet, calm and typing settle the trip
  - pause settles, then every timer stops; hide cancels
  - turning movement off settles
  - a screen change cancels and reclamps
  - a display removed without a signal stops on the next frame
  - return home by rolling, while stationary, and placed directly when
    paused or on another row
  - never activates, raises or focuses the window
- `tests/test_movement_app.py` (15):
  - the `[movement]` defaults, a round trip and invalid values
  - the default app never explores
  - config reaches the character and the menu
  - menu changes apply and are saved at once
  - Return to Resting Place from the menu
  - quit saves the resting place, not where it wandered (a real trip on a
    fake clock)
  - the app's quiet, calm, pause and hide stop a trip
  - the camera stays off

Existing tests changed only where they list the catalogue or the disabled
set. `explore` is added to the catalogue-ids test and to the expected
disabled set in one preference test. Two tests that expect "every flourish
appears" leave out `explore`, which a default director never chooses.

## Benchmarks

**Machine:**

| | |
|---|---|
| CPU | Intel Xeon @ 2.30 GHz, 4 vCPU |
| OS | Linux 6.18, x86_64 |
| Python | 3.11.18 |
| Qt platform | `offscreen` |
| Camera | off |

CPU is this process only: process CPU time / wall time, in % of one core.

### Method: A/B in one process

`scripts/benchmark_movement.py --seconds 20 --rounds 6` runs each case 6
times, 20 s each, with the real Qt event loop. Every run is a fresh model and
window with the same seed (7), so the ambient clips are the same in every
case. The case order alternates each round. The table gives the median and,
in brackets, the range. All cases run the same 50 ms helper timer, which
starts trips only in "moving".

The cases:

- **baseline** bypasses the per-sync movement check. That is `7fe965e`'s
  per-frame path; the paint path is identical, because the motion layer is
  not installed while stationary.
- **stationary** is this branch with movement off (the default).
- **explore_on** has movement on, between trips.
- **moving** has back-to-back explorations; the window was moving 99 % of
  the time.

| Case | CPU % (median, range) | Frame timer wake-ups / h | Deadline wake-ups / h | Frames / s | Paint p50 | Movement step p50 (p95) |
|---|---|---|---|---|---|---|
| baseline | 1.53 (1.45 to 1.66) | 85,709 | 1,621 | 23.8 | 0.268 ms | none |
| stationary | 1.48 (1.38 to 1.56) | 85,705 | 1,621 | 23.8 | 0.265 ms | none |
| explore_on | 1.52 (1.39 to 1.72) | 85,707 | 1,621 | 23.8 | 0.269 ms | none |
| moving | 3.91 (3.39 to 4.24) | 210,309 | 0 * | 58.4 | 0.217 ms | 0.092 ms (0.13 to 0.17) |

\* While moving, the helper starts a new explore clip whenever a trip ends,
so the clip deadline timer is restarted before it ever fires. In normal use
the deadline wake-ups are the same as idle.

- **Idle with movement off is unchanged.** The wake-ups are the same, and the
  CPU difference (1.48 against 1.53 %) is inside the run-to-run spread.
- **While moving,** the frame timer runs at the active rate (60 fps
  configured, 58.4 measured) instead of 24. That is about 2.5 times the
  wake-ups and +2.4 percentage points of one core. The movement step itself
  (screen list, `frame()`, `move()`) takes 0.09 ms per frame.

### Memory

RSS after starting the full app with the camera off, 3 s after start, 3 runs
each:

| Build | RSS |
|---|---|
| `7fe965e` | 69.2 to 69.3 MB |
| this branch | 69.4 to 69.5 MB |

That is about +0.2 MB, the code of the new module. RSS does not grow while
moving: it went up by 0.1 to 0.2 MB per case in the A/B run in every case,
including baseline, because each case creates a new window.

### Whole-app phases

`scripts/benchmark_character.py --seconds 30 --no-lag-probe [--movement]`,
one run each. The ambient seed is random per run, so idle phases differ by
whichever flourishes happened.

| Phase | `7fe965e` | This branch |
|---|---|---|
| idle | 1.76 % | 2.20 % (this run included a hop: 122 frames at 60 fps) |
| animation | 3.31 % | 3.33 % |
| paused | 0.21 % | 0.23 % |
| hidden | 0.17 % | 0.16 % |
| explore_on | none | 1.81 % (0 trips in 30 s) |
| moving | none | 4.64 % (7 trips; moving 98.8 % of the time; 210,725 frame wake-ups / h) |

These two runs overlapped a Phase 5A benchmark on the same machine; I found
its output in the shared temporary folder afterwards. Use the A/B table above
for comparisons.

### Estimated cost in normal use

This is derived from the measurements above, not measured end to end.

- At "normal", an uninterrupted session chose about 9 trips per hour, and a
  trip lasts 5.5 s on average. That is about 50 s of movement per hour.
- At 58.4 − 23.8 extra frames per second, that is about 1,700 extra frame
  wake-ups per hour, on top of about 85,700 at idle.
- On average that is about +0.03 percentage points of one core.

The window server's own cost of moving a translucent window is not part of
the process CPU figure. That needs a Mac.

## Demo

Files are in `/mnt/project-files/moyena-phase5/demo/`:

- `integrated/p5b-movement-demo.mp4` and `integrated/stills/`: the current
  demo, re-rendered on the integrated branch. The roll is drawn by the real
  renderer with the Jelly Mochi skin (`--skin`, default `jelly_mochi`).
- `p5b-movement-demo.mp4`, `p5b-movement-stills/`,
  `p5b-movement-contact-sheet.png`: the earlier version from `p5b-movement`
  (H.264, 960×540, 30 fps, 21 s), which drew seam ticks because the
  renderer could not draw roll yet. Superseded.

It was made with:

```
QT_QPA_PLATFORM=offscreen uv run python scripts/record_movement_demo.py OUT.mp4 --stills DIR --h264
```

It paints only the overlay widget (`grab()`) onto a drawn mock desktop: a
menu bar, a Dock, and the available area between them. Time is virtual, and
the model seed is 0, the first seed whose first exploration both hops and
turns.

Scenes:

1. Stay Put: explore plays but nothing moves.
2. Explore a Little: ready, roll 143 px left, look, hop, turn, roll back
   home, rest.
3. A press stops a roll at once (then a click reaction).
4. Return to Resting Place, interrupting an exploration.
5. Paused mid-roll: it coasts to a stop, then sleeps.

The window stayed on one row, between x = 365 and x = 620 in a 960 px wide
area.

## Known issues

### Only a real Mac can confirm

- **Smoothness and cost.** Moving the window 60 times a second with
  `move()` on macOS: is it smooth at the status-window level and at the
  floating level, on all Spaces, and over full-screen apps? Is there tearing
  or lag behind ProMotion's 120 Hz? What does WindowServer cost while it
  rolls?
- **Focus.** `move()` must never make Moyena active or take key focus.
  `scripts/check_overlay_macos.py` checks focus on show. It does not yet
  check during a roll.
- **Available geometry with an auto-hiding Dock or menu bar.** When either is
  hidden, `availableGeometry` includes their space, so the bottom row can sit
  where the Dock appears. This is the same as the existing placement. Stage
  Manager has not been checked either.
- **Multiple displays:** displays side by side and stacked, with "Displays
  have separate Spaces" on and off, mixed Retina and non-Retina, a display
  arranged at negative coordinates, and unplugging a display mid-roll. The
  per-frame check is tested with mock geometry only.
- **Pressing a moving window.** The window moves between the OS hit test and
  Qt's event, so a press near the body's edge might miss.
- **Never moving while typing.** This depends on the activity estimate being
  available. With `ActivityState.UNKNOWN` (no activity signal) the
  requirement is neutral, as for every other flourish, so the character could
  start a trip while the user types. On the Mac the existing activity source
  should be available; that should be confirmed.

### Other

- **The motion seam.** The roll reaches the pose through `MotionBlender`,
  which depends on
  `CharacterRenderer.blender` being a `PoseBlender` with
  `pose(key, target, t)`. If a later phase replaces the renderer (for example with a
  `Renderer` protocol), this seam must move. Two options are a
  `paint(..., motion=...)` argument or a pose post-processor hook. The body
  radius comes from `renderer.body_rect()` when the overlay is created.
- **A press mid-hop.** The motion layer is applied after the pose blend, so
  cancelling mid-hop (a press) drops the hop's lift (at most 0.10 of the
  height) in one frame.
- **Return trips and flourishes.** During a Return to Resting Place trip,
  ambient clips keep playing, so a hop flourish could play while it rolls
  home. Explorations cannot overlap a flourish: they are the flourish.
- **Not on the diagnostics panel.** The panel does not show the movement
  state; this was left out to keep shared edits small. The log does: lines
  starting "Movement:".
- **Wayland.** On Linux under Wayland, client `move()` of a top-level window
  is ignored, as it is for the existing drag.
- **Range is in screen widths.** It is a share of the current screen's
  width, not logical pixels. The same setting means more pixels on a wide
  display.

## Open questions

1. **Defaults.** Is "normal" (at most 10 trips an hour, about 9 in an idle,
   uninterrupted hour) the right rate? Should movement stay off by default?
   It is off now, as the brief asked. PHASE_05_DESIGN decision 3.
2. **Which row.** Should it roll only along the bottom edge of the screen
   (the design note says "along the bottom edge"), snapping to that row when
   exploration starts? Or should it roll along whatever row the user left it
   on, as now?
3. **No activity signal.** Should exploration need a *known* not-typing state
   (`ActivityState.IDLE`) rather than "not known to be typing"? That would be
   stricter than the other flourishes, and it would mean no movement at all
   wherever activity cannot be measured.
4. **Stay Put.** Should switching to Stay Put also roll the character back to
   its resting place? Now it stays where the trip stopped, and Return to
   Resting Place is separate.
5. **The motion seam.** The integrated renderer uses the same convention
   (`Pose.roll` in radians, positive clockwise on screen, cumulative and never
   wrapped, face upright). Open: should the seam stay `MotionBlender` or
   become an explicit renderer argument?
6. **Other displays.** Should exploration ever be allowed to cross to
   another display? Now it never does.
7. **Range unit.** Is a share of the screen width right, or would a fixed
   logical-pixel range be better?
