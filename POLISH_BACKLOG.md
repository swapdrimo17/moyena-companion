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
  (`docs/phase5/BENCHMARK_P4_VS_P5.md`). Mac, 9 December, median of 3 under
  heavy swap and a busy machine: animation 2.51 % to 5.60 %, idle 1.78 % to
  2.56 %, paint about 0.6 ms instead of 0.2 ms. Judged not a blocker: under
  6 % of one core while animating. Re-measure on a quiet Mac.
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

- Rolling home can show the eyes facing the wrong way when the trip started
  away from the resting place (`locomotion.py`, `facing = -facing`).
  Found by code reading on the Mac verification pass; cosmetic.
- Possible, not reproduced: a right-click during a drag might leave the
  character "held" until the next full drag. Needs a test.
- Explore needs about 2 minutes without keyboard or mouse input, so with
  movement on it can look as if nothing happens while the Mac is in use.
  Document in the menu tooltip or reconsider the threshold.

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

- **Launch focus.** Qt makes Moyena the active app at launch and Moyena hands
  focus back once without checking. On the Mac the overlay check failed 1 of 6
  hands-off runs on Phase 4 and Phase 5 alike. Setting
  `QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM=1` stopped the activation
  in 10 of 10 runs; before adopting it, check the menu bar icon, the context
  menu, the diagnostics panel and a Finder launch.

  **Fixed and verified on the Mac** (`de757af`, 9 December): 10 of 10 hands-off
  overlay checks passed and the movement check's focus test passed. Still to
  check by hand: menu-bar icon, context menu, diagnostics panel, Finder launch
  of the packaged app.

  Details of the fix (branch `fix-launch-focus`).
  `create_qt_app` (used by `moyena.__main__`, so the packaged app, and by both
  Mac check scripts) sets the variable on macOS before QApplication exists,
  unless the user set it. It skips Qt's switch to a Dock app and its launch
  activation (`activateIgnoringOtherApps`, plus a second activation on
  macOS 14+). `LaunchFocusGuard` stays as a fallback: it hands back, re-checks
  by process id at 0.1 to 1 s, hands back at most 3 times and logs one
  `Launch focus: ...` line. It stops at the first mouse press, menu opening or
  diagnostics panel, so the user's own windows keep focus. Verify on the Mac,
  hands off, with a terminal frontmost:

      for i in $(seq 10); do uv run python scripts/check_overlay_macos.py | tail -1; done
      uv run python scripts/check_movement_macos.py   # "focus" line PASS

  PASS: 10 of 10 `PASS`. The focus block should read
  `launch guard: no outcome yet, 0 hand-back(s)` (Qt never activated Moyena).
  Then `uv run moyena --diagnostics` and check by hand, with
  `~/Library/Logs/Moyena/moyena.log` open: typing in the terminal right after
  launch stays there; the log shows
  `Launch focus: Moyena did not become active at launch`; a menu bar icon
  click opens the menu; a right-click on the character opens the menu;
  Diagnostics opens in front with an active (not greyed) title bar. Build with
  `scripts/build_macos_app.sh`, double-click `dist/Moyena.app` in Finder,
  and repeat the menu and diagnostics checks (no Dock icon). To compare with
  the old behaviour, set
  `QT_MAC_DISABLE_FOREGROUND_APPLICATION_TRANSFORM=` (empty): the guard then
  logs how many hand-backs it needed.
- One unexplained +5.4 MB cleanup result in 6 Mac movement-check runs (the
  others went down 5 to 13 MB), measured with 10 to 15 GB of swap in use.
  Re-check on a quiet Mac.

- The Mac overlay check reads the window level only at show and at the end,
  so a brief drop in between would not show.
- Full-screen apps, modal dialogs and multiple displays were not checked by
  eye in floating mode. (Mac)
- The scratch branch `p5-integration` on GitHub can be deleted.

## Phase 5C.1 (proactive dialogue)

From PHASE_05C_1_REPORT.

- **The speech expression replaces the ambient face** for the few seconds a
  greeting lingers. A blend back, or keeping ambient blinks, would read
  softer.
- **"Fewer" only stretches cooldowns.** The first check-in still comes at
  the configured minute. A later threshold for "fewer" may match the word
  better.
- **The check-in pose** reuses the break offer's gentle sway with a smaller
  amplitude. It could have its own lean toward the bubble.
- **Long lines** wrap at 210 px; with large system fonts an 80-character
  line may need a wider bubble. Not tried. (Mac)
- **Bubble shadow and corners** on Retina with the translucent window are
  unchecked; macOS may add its own shadow. (Mac)
- **Activation is untestable offscreen.** The offscreen Qt platform
  activates every shown window, so focus tests check flags, attributes and
  the absence of activation calls. `scripts/check_bubble_macos.py` covers it
  on a Mac. (Mac)
- **Same-session repeats.** Lines never repeat back to back, but the same
  line can return later in a long session. A longer memory per topic would
  spread them out.
- **Demo click ring** is drawn by the demo script only; the app has no click
  feedback on chips beyond the hover state and the acknowledgement line.
