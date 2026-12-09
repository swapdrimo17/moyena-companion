# Phase 4 report: autonomous character intelligence

Branch: `feat/phase-04-character-intelligence` (pushed, not merged).
Base: `main` at `964dbfa` (Phase 3 and 3.1 merged with `--no-ff`).
Design: [PHASE_04_DESIGN.md](PHASE_04_DESIGN.md), section 8 lists where the build differs from it.
Next phase (design only): [PHASE_05_DESIGN.md](PHASE_05_DESIGN.md).
Final verification after ChatGPT's review (Part A: bounded memory, pause during a drag, quiet mode, end-to-end delivery tests, animation and window preferences, clean benchmarks): [PHASE_04_FINAL_VERIFICATION.md](PHASE_04_FINAL_VERIFICATION.md).

Status: built, tested, benchmarked, tuned once after Rimo's first real use, then given a jump on app and desktop switches at Rimo's request (section 13). Ready for review.

## 1. Summary

Moyena now has a character that does small things on its own while staying put. It breathes, blinks, glances around, and now and then stretches, fidgets or dozes. What it does depends on a temperament (four traits in the config file), what the computer is doing, and what it did recently. It never moves its screen position, never takes focus, and never turns the camera on.

Under that sit two pieces that are easier to judge from the code than from the demo:

- One data table decides every character state change. Each entry has a reason, and each timed state reports how it ended (completed, interrupted, dismissed, cancelled).
- Greetings and break offers are now requests with ids and a lifecycle. A request counts as delivered only once it is on screen, cooldowns start at display, retries are capped, and a dismissal stops retries.

Numbers:

- Tests: 247 on `main`, 595 on the branch. At `4da31ee`, Linux 593 passed and 2 skipped (macOS only); the Mac passed all 595. Ruff and strict mypy are clean.
- CPU: no measurable change on Linux (idle 2.27 → 2.33 %, within run-to-run spread). On the Mac, idle 5.215 → 5.207 % under memory pressure (section 11 has the caveats).
- Memory: +0.6 MB resident on Linux after one fix. +6.3 MB peak on the Mac, not explained yet.
- Simulated 8-hour days: 4 seeds, all checks pass. After tuning, about 154–169 flourishes per hour of ambient time (was 100–108), gaps 12–25 s with a median of 19 s, except in quiet mode where gaps run to 350–630 s.
- Real use: one hour by Rimo. Not distracting, too still, liked the blinking, nothing broken. That led to a hop, livelier glances and fidgets, shorter gaps, and keeping the window above every app. Rimo then asked for an animation when switching apps; on macOS the character now jumps once the moment you switch app or desktop. Rimo's log showed 6 jumps for 6 switches (section 13).

What I can't claim: that the character feels natural. One hour of use said "not distracting but too still". The tuned version hasn't had its hour yet.

## 2. Architecture

The design recommended a hierarchical state machine for modes and utility scoring for ambient behaviour inside the lowest mode. That's what was built.

```
            HumanStateUpdated (Phase 3)      tray / config / diagnostics
                     │                                  │
                     ▼                                  ▼
  BehaviourPolicy ── requests (id, kind, TTL) ──►  app.py ──► set_context(...)
       ▲   │                                         │          set_calm / quiet
       │   └─ acknowledge(id, outcome) ◄──────┐      ▼
       │                                      │  CharacterModel (state.py)
  InteractionLedger                           │    ├─ transitions.TABLE  (mode HSM)
  (32 requests, 128 log entries)              │    │     (state, trigger) → Rule
                                              │    ├─ AmbientDirector (AMBIENT only)
                                              │    │     └─ UtilitySelector
                                              │    │          CATALOGUE × Personality
                                              │    │          × context × freshness
                                              │    └─ CharacterStateChanged(prev, cur, cause)
                                              │                 │
                                              └──── state_reactions ◄┘
                                                         │
                               OverlayWindow ◄───────────┘
                                 ├─ one single-shot deadline timer (PreciseTimer)
                                 ├─ frame timer only while something moves
                                 └─ Renderer + PoseBlender (150 ms)
```

New modules under `src/moyena/character/`: `transitions.py`, `ambient.py`, `utility.py`, `behaviours.py`, `personality.py`, `pose.py`, `interactions.py`. `state.py` was refactored around them. Nothing new runs on its own thread, and no new timers poll: the overlay still wakes only at the model's next deadline or while a frame is animating.

## 3. Modes and the transition table

| Mode | Priority | States |
|---|---|---|
| HELD | 100 | DRAGGING |
| ASLEEP | 90 | SLEEPING (paused) |
| INTERACTING | 80 | REACTING (click) |
| PROACTIVE | 60 | GREETING, SUGGESTING_BREAK |
| AMBIENT | 10 | IDLE (ambient behaviours run here) |

A higher mode may cut into a lower one; a lower one never cuts into a higher one. `transitions.TABLE` is keyed by `(CharacterState, Trigger)` and has an entry for all 60 pairs, so there's no implicit "do nothing" path. A test fails if a pair is missing. Each rule names its target, its exit cause and a short reason, and the reason shows up in the Character tab.

Examples of how the table reads:

| From | Trigger | Result | Exit cause |
|---|---|---|---|
| IDLE | CLICK | REACTING | – |
| REACTING | DRAG_START | DRAGGING | INTERRUPTED |
| GREETING | AWARENESS_LOST | IDLE | CANCELLED |
| SUGGESTING_BREAK | DISMISS | IDLE | DISMISSED |
| SUGGESTING_BREAK | DEADLINE | IDLE | COMPLETED |
| DRAGGING | PAUSE | refused: "pause takes effect on drop" | – |
| SLEEPING | CLICK | refused | – |
| SLEEPING | DRAG_START | DRAGGING | – |

`CharacterStateChanged` now carries `cause`. That's the contract the policy uses to tell "the offer was shown and timed out" from "the user dismissed it" from "the user picked the character up mid-offer".

## 4. Ambient behaviours and utility selection

| Behaviour | Duration (s) | Weight | Cooldown (s) | Rules |
|---|---|---|---|---|
| breathe | 2.5–6 | 1.0 | 0 | always allowed; the calm fallback |
| blink | 0.12–0.22 | 2.5 | 1.5 | not twice in a row |
| look_around | 2.5–4.5 | 1.0 | 45 | curiosity trait; ×0.8 while the user is active; ×0.25 in quiet mode |
| stretch | 2.5–4.0 | 0.6 | 180 | settled for 60 s; not in the last 2 clips; energy trait; off in quiet mode |
| fidget | 1.0–1.8 | 0.7 | 60 | energy trait; off in quiet mode |
| hop | 1.6–2.2 | 0.7 | 50 | three hops in place, happy eyes; energy trait; ×0.6 while active, ×1.2 idle; off in quiet and calm mode; drawn at 60 fps |
| doze | 10–20 | 0.5 | 300 | no recent input; settled for 120 s; sleepiness trait; ×1.6 when idle |
| arrive | 0.55–0.65 | – | 1 | played only on an app or desktop switch (macOS), never chosen by utility; one jump in place; off in quiet and calm mode; drawn at 60 fps |

Score = base weight × personality affinity × context factor × freshness. Affinity is `0.25 + 1.5 × trait`, so a trait of 0 still leaves a quarter weight and a trait of 1 gives 1.75×. Freshness falls for anything used recently, using a bounded history.

Flourishes (look_around, stretch, fidget, hop, doze) are spaced 12–25 s apart (20–40 s before the real-use feedback). Restraint lengthens that gap and energy shortens it; quiet mode stretches it another 1.5×. Between flourishes only breathe and blink run. `arrive` is a flourish too, but the selector never picks it: it scores 0 with the reason "plays only when the app asks for it". The app plays it when the user switches app or desktop (section 13, item 6).

The selector runs only when the current clip ends, never per frame. Each pick stores its rationale: every candidate's score, and why each excluded one was excluded (cooldown with seconds left, "not in the last 2", "quiet mode", "calm mode", and so on). If every candidate is excluded, breathe wins. Missing context (no camera, no activity data yet) gives neutral factors of 1.0, not guesses.

The RNG is seeded and the clock is injected, so a seed plus a scripted event list replays the same character day exactly. That's how the simulated days in section 10 work.

Selection takes 76–98 µs on average on Linux and 113–142 µs on the Mac.

## 5. Personality, calm mode, quiet mode

```toml
[character]
energy = 0.3       # stretch and fidget
curiosity = 0.5    # looking around
sleepiness = 0.3   # dozing
restraint = 0.8    # longer gaps between flourishes
calm_mode = false
```

A value outside 0–1, or one that isn't a number, falls back to its default with a warning in the log; a missing table uses the defaults. Calm mode (tray toggle, persisted) allows only breathe and blink. Quiet mode is the existing Phase 3 switch; it now also turns off stretch and fidget, cuts look_around to a quarter, and withdraws a break offer that's on screen.

## 6. Timing and pose blending

`PoseBlender` in the renderer blends between poses over 150 ms whenever `model.revision` changes, so a click that interrupts a stretch eases out of it instead of snapping. Eye style switches at once: blending a 150 ms blink over 150 ms would erase it.

The overlay keeps one single-shot deadline timer for "the current clip ends" and a frame timer that runs only while a pose is moving. While paused or hidden both are stopped. A short settle timer repaints the sleeping pose once after pause, which is where the small paused-CPU increase in section 11 comes from.

## 7. Interaction delivery acknowledgement

Greetings and break offers are requests:

```
Requested → Accepted → Displayed → Completed | Dismissed | Interrupted
          ↘ Rejected (busy, paused, hidden, quiet)
          ↘ Expired (TTL ran out before display)
                       Displayed → Cancelled (quiet mode withdrew it)
```

- The policy makes a request with an id and a TTL (greeting 60 s, break offer 600 s). The app forwards it to the character, and the character's state change and exit cause come back as acknowledgements through `policy.acknowledge(request_id, outcome, now, detail)`.
- **Delivered means displayed.** A request that was accepted but never shown does not count, and does not start a cooldown.
- **Cooldowns start at display**, not at the request.
- **Retries are bounded.** Only a Rejected request (character busy) is retried: at most 3 attempts in all, at least 15 s apart, and only while its reason still holds (the user is still present, same break episode, not paused, hidden or quiet). A request expires after its TTL or when the attempts run out. An interruption after display counts as delivered and is never retried.
- **A dismissal ends it for good** and starts the dismiss snooze. Quiet mode or a change of context ends it as Cancelled, which does not.
- Out-of-order, duplicate or unknown acknowledgements are counted and ignored; the allowed moves are in one table (`interactions.TRANSITIONS`).
- Hidden now blocks proactive requests the same way pause does. Before this, a hidden companion would "deliver" a greeting to an invisible window.

The ledger keeps the last 32 requests and a 128-entry event log, both bounded. The Character tab shows both.

## 8. Context and the camera

The selector's context is two fields taken from the existing `HumanStateUpdated` events, activity state and computer state, plus the quiet and calm flags. Presence is not a selector input; the camera still matters only to the Phase 3 greeting policy, and only if the user turned it on. Camera off is the normal case and was the default in every test, the demo and three of the four simulated days. Nothing in Phase 4 can turn the camera on. Inactivity is never read as absence: a quiet keyboard makes doze a bit more likely, nothing more.

## 9. Diagnostics: Character tab and developer preview

`moyena --diagnostics` has a new Character tab: mode and priority, state, the current ambient behaviour, recent behaviours and flourishes, the last selection (eligible behaviours with score and share, excluded ones with the reason), time to the next flourish, context, personality, cooldowns, selection time, the random seed, the last interruptions, and the request ledger (pending, finished, recent outcomes, totals and ignored acks). It refreshes only while it's the visible tab, and its timer stops when the window hides.

The developer preview (developer mode only) plays any one catalogue behaviour on the live character, so each can be checked by eye. It goes through the same rules: a preview is refused, with the reason shown, while the character is held, asleep or busy.

## 10. Tests and simulated days

- 247 tests on `main`, 595 on the branch, two of which run only on macOS. None were removed.
- Linux at `2992ec2`: 572 passed; Ruff and mypy (strict) clean.
- Mac at `9c82b3b` (before the feedback changes): 546 passed twice (49.9 s and 47.5 s).
- Mac at `f69ad86`: the suite crashed (segfault) part way. The new Spaces call sent an Objective-C message to `winId()` under Qt's offscreen platform, where it isn't an `NSView`. Fixed in `2992ec2`: the call runs only on the Cocoa platform, with a test.
- Mac at `2992ec2`: 572 passed twice (54.0 s and 50.9 s). `scripts/check_overlay_macos.py` passes: collection behaviour 337, level 25, hidesOnDeactivate false, both right after show and 3 s later.
- Linux at `f55afb0` (the arrival): 586 passed, 1 skipped; Ruff and mypy (strict) clean.
- Mac at `f55afb0`: 587 passed (50.7 s); `check_overlay_macos.py` passes. App rebuilt from it.
- After the review fixes (`b28c9da`): Linux 592 passed, 2 skipped (two macOS-only tests); Mac 594 passed (49.7 s), including the test that posts a real Space-change notification end to end. `check_overlay_macos.py` passes; the app is rebuilt from `b28c9da`, ad-hoc signed and valid.
- After the swipe fix (`4da31ee`): Linux 593 passed, 2 skipped; Mac 595 passed. `check_overlay_macos.py` passes; the app is rebuilt from `4da31ee`, ad-hoc signed and valid, with no `.task` model inside.
- `ea352ed`, `a2a271a` and the later report commits change only Markdown; `9696d65` changes only the demo script.

The new tests cover the full transition table, every exit cause, selection with a fixed seed, history bounds, calm and quiet exclusions, the fallback, pose blending, the request lifecycle (including duplicates, out-of-order acks, TTL expiry, retry limits and dismissal), hidden and quiet interactions, the Character tab, a footprint test that fails if the character core starts importing `secrets` or `hashlib`, the arrival (never chosen by utility, refused above IDLE, in quiet and calm mode and with the screen locked, the cooldown, one jump with no crouch, Moyena's own activation ignored), and a privacy scan (section 16).

`scripts/simulate_character_day.py` runs the whole stack (policy, app glue, character, ledger) on a fake clock with a scripted day of work, reading, lock, away, clicks, drags, pauses, hides and quiet toggles. Results after tuning, at `351f2ce`:

| Seed | Camera | Ambient h | Clips | Flourishes (look/fidget/hop/stretch/doze) | Per ambient h | Gap min/median/max (s) | Requests shown → completed/dismissed/interrupted | Retries | Checks |
|---|---|---|---|---|---|---|---|---|---|
| 1 | off | 6.23 | 9705 | 364/266/280/103/8 | 164 | 12.0 / 19.3 / 39.6 | 5 → 4/1/0 | 0 | pass |
| 2 | off | 6.63 | 10264 | 367/265/282/101/7 | 154 | 12.0 / 19.2 / 633.0 | 5 → 2/3/0 | 0 | pass |
| 3 | off | 6.21 | 9550 | 333/247/276/95/10 | 155 | 12.0 / 18.8 / 347.6 | 5 → 3/1/1 | 0 | pass |
| 4 | on | 4.75 | 7376 | 276/212/226/80/8 | 169 | 12.0 / 18.8 / 31.9 | 7 → 4/1/2 | 0 | pass |

Before tuning (`a2a271a`) the same seeds gave 100–108 flourishes per ambient hour with gaps of 20.0 / 30.5 / 40.0 s outside quiet mode.

After every event the simulation checks that: every timed state has a deadline and ends within its limit; a visible idle character always has an ambient deadline armed and a paused or hidden one never does; no deadline is overdue or stuck; event-bus subscriptions don't leak; the ledger stays within capacity with at most one undelivered request per kind. The table also shows no flourish ever followed another directly (longest flourish run 1). The two long gaps are quiet-mode stretches (section 14).

## 11. Performance: Phase 3 against Phase 4

These comparisons were made before the real-use tuning; section 13 has the cost of the tuning itself.

`scripts/benchmark_character.py` runs idle, animation (scripted clicks), paused and hidden phases and records CPU, RSS, frame timing, paint time, timer wake-ups, transitions and selection latency. The same script ran against `main` and the branch, alternating, under the same conditions.

### Linux (offscreen Qt, container, n = 2 each side, after the memory fix)

| Metric | Phase 3 | Phase 4 |
|---|---|---|
| idle CPU % | 2.27 [2.18–2.36] | 2.33 [2.28–2.38] |
| animation CPU % | 4.35 [4.28–4.41] | 4.53 [4.44–4.62] |
| paused CPU % | 0.24 [0.24–0.25] | 0.29 [0.29–0.29] |
| hidden CPU % | 0.20 [0.19–0.20] | 0.21 [0.21–0.21] |
| RSS after start MB | 68.5 | 69.1 |
| peak RSS MB | 76.8 | 77.5 |
| selection mean µs | – | 76.5 idle, 97.9 animation |

An earlier set of three runs each side (before the memory fix) gave idle 2.11 → 2.12 % and animation 4.16 → 4.10 %, with frame rate, frame interval p95, lateness and paint time unchanged or slightly lower. Across both sets the CPU differences sit inside the spread between runs, so I read them as no change.

Memory: the first comparison showed +4.2 MB. All of it was `import secrets` in the ambient director, which pulls in `hashlib` and OpenSSL for one random number. The seed now comes from `os.urandom` (`04cb03b`) and the gap is +0.6 MB.

Wake-ups: Phase 4 adds one deadline wake-up per ambient clip, about 1,400 clips an hour at idle. With Qt's default coarse timer some deadlines fired a few ms early and needed a second wake-up (about 1,970 an hour). `9c82b3b` makes that timer precise. The frame timer still accounts for over 97 % of wake-ups at idle (about 85,700 an hour, as in Phase 3).

### Mac (real window, `9c82b3b` against `main`)

Conditions were not clean: about 6 GB of swap was in use again. Five of the twelve runs lost window exposure part way through (the overlay stopped being drawn) and were thrown out, so the animation row is one run per side.

| Metric | Phase 3 | Phase 4 |
|---|---|---|
| idle CPU % | 5.215 | 5.207 |
| animation CPU % | 11.49 | 11.55 |
| paused CPU % | 0.58 | 0.72 |
| hidden CPU % | 0.50 | 0.53 |
| peak RSS | – | +6.3 MB |
| idle deadline wake-ups/h | – | 1,561–1,643 |
| selection mean µs | – | 113–142 |

Idle and animation CPU are the same within noise. Paused is up 0.14 points, from the settle repaint after pause. Entering pause costs a 56–140 ms paint in both versions, so that's old, not new. The +6.3 MB on the Mac doesn't match the +0.6 MB on Linux, and I haven't found why; with swap in use I don't trust RSS comparisons on that machine much, but it should be measured again on a clean boot.

## 12. Mac app and demo video

**App.** `dist/Moyena.app` built with PyInstaller in 23 s: 306 MB, ad-hoc signed, `codesign --verify` passes, and the MediaPipe `.task` model is not inside it (it's still fetched and hash-checked on first camera use). Launched, it sat at about 5 % CPU and 42–50 MB. Quitting it via `osascript` returned error -128 ("User canceled") even though the process did exit; I haven't looked into it. That first bundle predated the precise-timer fix. The bundle Rimo uses now is rebuilt from `4da31ee` and has everything in this report.

**Demo.** `moyena-phase4-demo.mp4`, 83.5 s, 960×540, 2,505 frames, rendered offscreen by `scripts/record_demo.py` from the real character code with a fake clock, so it's reproducible. It is not a screen recording and contains no camera images. Fifteen scenes:

1. Natural idle: breathing, blinking, now and then a small flourish
2. Blinking, then looking around (developer preview)
3. Stretching (developer preview)
4. Excited little hops, in place (developer preview)
5. Switching app or desktop (macOS): one jump at once
6. A click: a short reaction
7. Dragged: held while it moves, then put down
8. Smooth transitions: a click interrupts a stretch
9. Personality: two temperaments side by side
10. An optional break offer
11. Quiet mode: the offer is withdrawn; no unsolicited greetings
12. Calm mode: breathing and blinking only
13. Camera off (the default): a greeting after the screen unlocks
14. Paused: asleep, animation timers stopped
15. Resumed

The video was re-rendered at `9696d65`, so it has the 12–25 s spacing, the hop and the arrival jump. The arrival scene calls the jump directly, because an offscreen render has no desktops to switch; Rimo's own screen recording and the app log are the evidence that a real switch triggers it (section 13).

The demo, stills and these reports are in the project files, not the repository.

## 13. Real use and what changed

The brief says to collect feedback before finalising frequency, and not to call the character natural on the strength of tests. Rimo ran it for about an hour of normal work and answered four questions:

| Question | Answer |
|---|---|
| Did the movement pull your attention away from work? | No. |
| Too lively, too still, or about right? | Too still; "very minimal". Expected excited jumping, and rolling across the screen. |
| Anything broken or jumpy? | No. |
| Liked or disliked? | Liked the blinking. Wants the character above all apps. |

Rimo also found two copies running and noticed it says nothing and shows little expression.

What changed, in order:

1. **One copy only** (`0b01110`). Nothing stopped `uv run moyena` and `Moyena.app` running together: two characters, one config file written by both, and a fight over the camera if it's on. A lock next to the config now makes a second copy log "already running" and exit with code 3 before opening a window. A lock left by a crashed copy is taken over.
2. **Above every app** (`79d249a`, `ceb0dcd`, `82f3329`). Qt's stay-on-top flag keeps the window on one desktop and out of full-screen apps. The overlay now sets the macOS window to join all Spaces, sit beside full-screen apps, skip window cycling, and never hide when another app is active, at the status-window level (25). It doesn't activate the app or take focus; a test checks that no such message is sent. `scripts/check_overlay_macos.py` reads the settings back on a real Mac.
3. **Livelier** (`03d3712`, `b40916f`, `a4f773c`, `351f2ce`):
   - a new **hop** flourish: three hops in place, each lower than the last, with a crouch before and a squash on landing, happy eyes, at most 11 % of the window height. It plays at 60 fps because 24 fps steps looked choppy on paper (about 4 % of the height per frame);
   - flourishes **12–25 s apart** instead of 20–40 s;
   - **look_around** sits up a little taller while it looks, and glances slightly further;
   - **fidget** wiggles about 40 % more.
4. **Rolling across the screen is not in Phase 4.** The brief says the character never moves its screen position, and rolling is the change most likely to distract. Rimo chose to put it in Phase 5.
5. **Speech and facial expression are not in Phase 4** either (voice and emotion features are excluded by the brief). The character's only text is the "break?" bubble and the "z" while paused. This is the biggest gap between what Rimo expected and what Phase 4 is; `PHASE_05_DESIGN.md` covers expressions as data and art options.
6. **A jump when switching app or desktop** (`3121c82`, `f55afb0`). After the tuning, Rimo asked: "give an animation to the ball while changing applications when Moyena is appearing". The first version was built on Rimo's Mac. It listens to two NSWorkspace notifications, active Space changed and app activated. They arrive through an NSObject subclass created at run time with ctypes. There is no pyobjc, no polling and no permission. The app waited 180 ms for the switch to settle, then played a 1.3–1.5 s clip: a crouch, a jump, a small rebound and a glance to each side. It had a 4 s cooldown and was refused while another flourish ran.

   Rimo tried it and asked: "when I change screens change the animation to one jump immediately without delay". In `f55afb0` the clip is one jump straight away, with no crouch and no glance. It lasts 0.55–0.65 s, lifts up to 0.13 of the window height and lands with a squash. The settle delay is gone. The cooldown is 1 s, because one swipe posts two notifications. The jump cuts any ambient clip that is running. It is still refused while the character is dragged, paused, reacting to a click, greeting or offering a break; in quiet or calm mode; with the screen locked; and while the window is hidden. Moyena itself coming to the front is ignored.

   A parallel version that polled the frontmost app's pid every 500 ms was built by agents and dropped. The notification version has no timer wake-ups and already worked on the Mac. The polling version's privacy test was kept: `tests/test_privacy.py` fails if the source names any API that reads an app's or window's identity or contents. The jump was not benchmarked.

   An independent review of the arrival code found no crash risk in the Objective-C calls, and five real problems, fixed in the next commit. Switching every 10 s used to stop every other flourish, because each jump restarted the flourish gap; the jump now leaves the rhythm alone and only keeps the next flourish 3 s clear of it. A desktop swipe was dropped while Moyena itself was frontmost; the "is it Moyena?" check now applies only to app activations, which have their own Objective-C method. A slow swipe could post its two notifications more than 1 s apart and jump twice; notifications less than 1 s apart now count as one switch. Handing focus back at launch looked like a switch; the first 2 s after start are ignored. A failure half way through registration could leave an observer behind; everything is now looked up first and cleaned up on failure.

   Rimo then sent a screen recording of two full-screen swipes: the ball only breathed after each one, with no jump. During a Space swipe macOS reports the overlay as not exposed, and the ambient director is suspended while it isn't, so the jump was refused ("ambient is not running") at the moment the notification arrived. In `4da31ee` the app retries every 40 ms for up to 1.5 s until the window is seen on the new Space, then jumps. Whether the watcher started, and each jump or the reason one was skipped, is now logged at INFO, without any app identity. After the rebuild, Rimo's log showed the watcher running and 6 jumps for 6 switches, none skipped, and Rimo said "its good".

Cost of the tuning (Linux, offscreen, one 120 s run per phase each side, `a2a271a` against `351f2ce`): idle CPU 1.90 → 1.95 %, animation 3.26 → 3.48 %, paused and hidden unchanged (0.18 and 0.16 %). Idle frame wake-ups rose about 2.6 % because hops draw at 60 fps. That's within the noise of single runs, and far below what the Mac's own run-to-run spread was.

Not yet known: whether the tuned version still doesn't distract. It needs another hour of use. About 45 hops an hour (one every 80 s or so) may be too many; raising the hop cooldown from 50 s to 90–120 s is the first knob if it is.

## 14. Known issues

1. **Quiet mode starves flourishes.** With stretch, fidget and hop off and look_around at a quarter, quiet stretches go 350–630 s with nothing but breathing and blinking. That may be exactly what quiet should mean. Rimo didn't comment on quiet mode.
2. **The tuned rate is untested by a person.** About 155–169 flourishes per ambient hour, a quarter of them hops. See section 13.
3. **Retries never happened in simulation.** The retry path is covered by unit tests, but no simulated day produced a rejected or expired request, so it's untested end to end.
4. **Doze is rare:** 4–9 per 8-hour day. It needs 120 s settled and no recent input, which a scripted day rarely gives. Possibly fine; possibly invisible.
5. **Paused CPU +0.14 points on the Mac** from the settle repaint.
6. **Mac RSS +6.3 MB** unexplained, measured under swap.
7. **Mac benchmark conditions were not clean** (swap, lost exposure on 5 of 12 runs).
8. **Quit via AppleScript returns -128** although the app exits.
9. **`_suggested_episodes` in the policy grows without bound.** It holds one entry per break episode, so it's tiny in practice, but it's the one unbounded structure left and should be capped.
10. **PyInstaller build warnings** (missing optional modules) were not cleaned up. The app runs.
11. **The 12–25 s gap leans on the hop.** Without it, cooldowns on the other flourishes push about a fifth of gaps past 25 s. Making the hop rarer later will lengthen gaps unless other cooldowns shrink.
12. **The over-all-apps settings are proven on the window, not by eye.** `scripts/check_overlay_macos.py` reads the right values back on the Mac (section 10); whether it looks right over every full-screen app Rimo uses is still to be seen. Getting there cost one crash: the first version messaged a non-Cocoa `winId()` in the test suite (fixed in `2992ec2`).
13. **Fixed: the app bundle was out of date.** It is rebuilt from `4da31ee`. Any later commit needs another rebuild before the app is shared.
14. **From Phase 3.1, still open:** the intermittent test failure seen twice and the 7.9 s freeze. Neither came back during Phase 4 testing; neither is explained.
15. **The arrival has been checked over a few switches, not a working session.** Six switches, six jumps, confirmed by Rimo and the log. Whether a jump on every switch gets tiresome over a day is unknown; the 1 s cooldown is the only limit.
16. **Fixed: the arrival used to push other flourishes back.** It restarted the flourish gap, so frequent switching starved hops, stretches and the rest. It now leaves the rhythm alone (a test switches every 10 s for 10 minutes and still sees other flourishes).

## 15. Approaches considered and rejected

- **Behaviour trees.** Good for long chains of conditional actions. Moyena has seven short ambient clips and a handful of modes; a tree would add a tick loop and a framework's worth of structure for that. It also makes priorities implicit in tree order, and the brief wanted them in one table.
- **Pure utility AI for everything.** Scores are fine for "what to do while idle", but being held or paused must win every time. Expressing that as scores means tuning weights to fake a guarantee. Modes give the guarantee directly.
- **Choosing a new behaviour every frame or tick.** Wasteful, and it makes the rationale meaningless. Selection runs only when a clip ends.
- **Per-frame random jitter for "liveliness".** Looks nervous, and it would keep the frame timer awake all the time.
- **Sprites or downloaded art, and an animation framework** (`QPropertyAnimation` and similar). Excluded by the brief. Poses are still drawn in code and blended by a small class. Phase 5 design discusses art options.
- **Counting a request as delivered when accepted.** It can be accepted and never shown (paused a moment later, hidden). Display is the only honest point.
- **Treating quiet-mode withdrawal as a dismissal.** The user didn't say "not now" to the offer; they turned quiet on. Cancelled doesn't start the snooze.
- **`secrets` for the seed.** 4 MB for one number.
- **Time of day and session length as selector inputs.** They'd need a decision on what a late-night character should do. Left for tuning.
- **Polling the frontmost app's pid every 500 ms** to notice switches. A parallel version did this. It was replaced by the system's switch notifications, which need no timer wake-ups and already worked on the Mac.
- **A 180 ms settle delay before the arrival.** The first version waited for the new Space to settle. Rimo wanted the jump without delay, so it plays on the first notification and the 1 s cooldown absorbs the second.

## 16. Privacy and scope

Nothing in Phase 4 reads keystroke content, screen contents, documents, browser history or application contents. No new permissions are requested. Noticing an app or desktop switch reads nothing about the app: only that macOS posted a switch notification, and whether the frontmost process is Moyena itself (its pid against Moyena's own). `tests/test_privacy.py` fails if the source ever names an API that reads an app's or window's identity or contents. No biometric value is stored; the character keeps only its own clip history in memory. The camera is never started by the character or the policy. Excluded features (LLMs, voice, screen understanding, long-term memory, cloud, and the rest of the brief's list) were not touched. `PROGRESS_SUMMARY.md` stays outside the repository; the ignore rule and pre-commit hook from Phase 3.1 are in place.

## 17. Commits

Top-level commits on the branch since `main`, oldest first:

| Commit | What |
|---|---|
| `8377561` | Contract: `CharacterStateChanged` carries the exit cause |
| `dd4a6d3` | Merge: transition table, ambient behaviours, utility selection, personality, pose blending |
| `3c512f6` | Merge: interaction delivery acknowledgement, character benchmark, demo recorder |
| `c925e70` | Merge: Character tab and developer preview |
| `5970a2a` | Merge: quiet withdrawal, evaluation acks, simulated day, benchmark wake-ups, demo scenes, `os.urandom` seed |
| `9c82b3b` | Precise deadline timer; sub-10 s cooldowns shown with a decimal |
| `ea352ed` | Design as-built section; Phase 5 design (design only) |
| `a2a271a` | README |
| `2730a42` | This report |
| `0b01110` | One Moyena per config: a second copy exits at once |
| `aa1f260` | Merge: keep the character over all apps and on every Space (macOS) |
| `03d3712`, `b40916f`, `a4f773c`, `467732d` | Hop flourish; 12–25 s gaps; livelier glance and fidget; hop demo scene |
| `351f2ce` | Hop drawn at the active frame rate |
| `f69ad86` | Docs: real-use feedback and changes |
| `2992ec2` | Spaces call only on the Cocoa platform (fixes the Mac test crash) |
| `3121c82` | Arrival on an app or desktop switch (macOS): notifications, 180 ms settle, 1.3–1.5 s clip |
| `f55afb0` | Arrival as one jump at once, 1 s cooldown; privacy scan of the source |
| `1a16aef`, `8ccdd3d` | Docs for the arrival; Mac results |
| `b28c9da` | Arrival review fixes: flourish rhythm kept, desktop swipe while Moyena is frontmost, 1 s burst, 2 s startup grace, cleanup on failed registration |
| `4da31ee` | Arrival waits until the window is seen after a swipe; outcome logged |
| `9696d65` | Demo: arrival scene |

The merges are local merges of parallel work branches into the Phase 4 branch; the branches were deleted after merging. Nothing was force-pushed and no public history was rewritten.

## 18. Questions for review

1. Is the mode table the right place for "pause during a drag takes effect on drop", or should pause always win?
2. Is a display-time cooldown right for break offers that get interrupted a second after appearing? Today that counts as delivered.
3. Should quiet mode keep some look-arounds, or is near-stillness the point?
4. Rimo found 100 flourishes an hour too still and not distracting. Is 155–169 an hour, about a quarter of them hops, a sensible next step, or should the hop be rarer?
5. Should the Mac memory and CPU comparison be repeated on a clean boot before merge, or is the Linux result enough given the Mac run's caveats?
6. Is the status-window level (25) right for an always-visible companion, or should it stay at the floating level (3) and rely on the Spaces settings alone? Level 25 also sits above other apps' modal panels.
7. Should the arrival jump on every switch, or should it be limited (say, at most once every 10–20 s) to keep it from getting old over a day?
