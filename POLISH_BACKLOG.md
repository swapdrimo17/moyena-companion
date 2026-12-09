# Polish backlog

Non-critical improvements, kept out of the phase plan on purpose. Nothing here
blocks a merge. An item moves into a phase only if it turns out to be a bug that
users hit, a privacy or stability problem, or a significant resource cost.

Postponed by Rimo until the core product is complete (9 December 2026), and
planned for Phase 8: Rapier physics, advanced jelly deformation, more skins,
advanced rolling animation, cosmetic refinements and non-critical performance
work. Do not start a separate physics experiment before then.

Each item says where it came from. "Mac" marks things only a real Mac can
confirm.

## Performance

- **Face drawing cost while animating.** Linux: animation CPU 2.56 % to
  4.07 % from Phase 4 to Phase 5, because paint time went from 0.21 to 0.50 ms
  per frame. Idle CPU is unchanged. A cached face layer per expression and
  blend step would remove most of it. Moves into the current phase if the Mac
  measurement shows a significant regression.
  (`docs/phase5/BENCHMARK_P4_VS_P5.md`)
- **Peak RSS +3.6 MB** in the 5A benchmark, not explained. (PHASE_05A_REPORT)
- **The rolling window costs about 3.9 % CPU while moving** on Linux. Movement
  is off by default. WindowServer cost on the Mac is unmeasured. (PHASE_05B_REPORT, Mac)

## Appearance

- Happy and playful look alike at a glance; curious is the subtlest face at 1x
  and has no mark.
- Annoyed reads closer to cross than mildly annoyed.
- The break offer's sweat drop can read as nervous rather than gentle concern.
- Fluffy Puff's texture is very soft; Cosmic Bubble has less contrast around the
  face. (Both are prototypes; Jelly Mochi is the preferred look.)
- The gloss turns with the roll, which is not how a real highlight behaves, and
  can pass over a cheek or eye for a moment.
- No variation: the wink is always the right eye, and a click is always
  surprised then playful.
- The independent blinker and the ambient blink clip both blink while idle.
  The combined blink rate has not been measured.
- A future non-round skin with a sheen needs its own mask.
- Marks over busy wallpapers have not been checked. (Mac)

## Movement

- Pressing near the edge of a moving window might miss, because the window
  moves between the OS hit test and Qt's event. (Mac)
- A press mid-hop drops the hop's lift (at most 10 % of the height) in one frame.
- During Return to Resting Place, a hop flourish can play while it rolls home.
- With an auto-hiding Dock or menu bar the bottom row can sit where the Dock
  appears (same as existing placement). Stage Manager not checked. (Mac)
- Range is a share of the screen width, so the same setting means more pixels
  on a wide display.
- On Linux under Wayland, `move()` of a top-level window is ignored (same as
  the existing drag).

## Diagnostics

- The diagnostics panel shows neither the current expression and skin nor the
  movement state. The log has "Movement:" lines.

## Code structure

- The motion seam (`MotionBlender`) depends on `CharacterRenderer.blender`
  being a `PoseBlender`. If the renderer is replaced, move it to an explicit
  renderer argument or a pose post-processor.

## Phase 4 leftovers

- The Mac overlay check reads the window level only at show and at the end,
  so a brief drop in between would not show.
- Full-screen apps, modal dialogs and multiple displays were not checked by
  eye in floating mode. (Mac)
- The scratch branch `p5-integration` on GitHub can be deleted.
