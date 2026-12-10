# Phase 5C.1 report: proactive dialogue with predefined lines

Branch `feat/phase-05c-proactive-dialogue`, three commits on top of `1d6e9f4`:

| Commit | What |
|---|---|
| `3ee8e52` | Policy and character: check-ins, revalidation, feedback, frequency, CHECKING_IN state |
| `2a14391` | Dialogue catalogue, speech bubble window, speech controller, tray, config, renderer |
| `a95431d` | Bubble demo script, Mac focus check script, hello bubbles that complete once read |

The report itself is in the fourth commit.

## Summary

Moyena now speaks in a small bubble beside the character. Every line comes
from a fixed catalogue. There is no model, no network, no microphone and no
storage. The behaviour policy still decides whether and when anything
happens. The catalogue only provides the words for a request's topic, and
the bubble only shows them.

- After 25 minutes of computer activity, a check-in with three options.
- After 60 minutes, the break offer with Take a break, Remind me later and
  Skip.
- When input returns after a long quiet stretch, a hello.
- Greetings after a camera return or an unlock, as before, now with words.
- Every bubble is an `InteractionRequest` with an id. It is revalidated just
  before it is shown, and a cooldown starts only once it is displayed.
- A click on an option is the only feedback. Its effects last for the
  session only and are deterministic. Everything goes to a `FeedbackSink`,
  which by default records nothing.
- A bubble that is ignored ends COMPLETED. It is never treated as a "no".

## What was built

### Events (`src/moyena/state/policy.py`, `schema.py`)

| Event | How it is detected | What is said |
|---|---|---|
| 25 min of activity | continuous session, `check_in_after` = 1500 s | CHECK_IN, topic `check_in_active` |
| 60 min of activity | the existing session break (`session_limit`, set from `break_reminder_minutes` = 60) | SUGGEST_BREAK, topic `break_session` (or `break_fatigue` on camera evidence) |
| Visual return | as before (camera ABSENT, then PRESENT) | GREET, topic `greet_return` |
| Session resumed: lock or sleep | as before (computer LOCKED, then available) | GREET, topic `greet_resumed` |
| Session resumed: inactivity / extended inactivity | input again after `extended_inactivity` = 900 s with none | CHECK_IN, topic `check_in_resumed` (a hello with no options) |
| Option click | `BehaviourPolicy.feedback(request_id, reply, now)` | an acknowledgement line |

- **Configurable defaults.** `[companion] check_in_minutes` (default 25,
  range 5 to 120) and the existing `break_reminder_minutes` (default 60) set
  the two thresholds. `config.py` validates them, comments them in the
  generated TOML, and warns when the check-in would come at or after the
  break offer.
- **Inactivity is not a return.** The hello after inactivity is a check-in
  and not a greeting, so the existing rule still holds: reading without
  typing never counts as being away. Nobody is said to have left.
- **One hello per return.** A lock or camera return during the same quiet
  stretch is greeted instead of getting a hello, never both.
- **During the inactivity itself nothing is said.** STAY_QUIET applies as
  before.

### Catalogue (`src/moyena/dialogue/catalogue.py`, `feedback.py`)

- **Lines.** Each main `Topic` has about ten `Line(text, expression, replies)`
  variants (the rarer hello after a quiet stretch, camera-evidence break
  offer and reminder have seven or eight). The acknowledgements, nine per
  reply, have their own expressions. (Expanded after Rimo's 5C.1 review.)
- **Placeholders.** `{minutes}`, `{duration}`, `{snooze}` and `{quiet}` are
  filled from the live configuration (`Durations`), each only in the topic
  or reply it belongs to; no line has a number of its own. `duration_phrase`
  gives values like "25 minutes", "an hour" or "1 hour 30 minutes".
- **No repeats.** `LineChooser(seed)` never repeats a key's previous line
  and never repeats the line said just before, whatever its key. The seed
  makes it deterministic.
- **Accurate words.** No line states that the user is working, busy or
  tired, or says anything about their mood, health or posture. "Working"
  appears only as the question the user answers ("Still working?"). A test
  enforces this with a list of forbidden phrasings.
- **Plain text.** `plain_text` removes control and bidi characters, collapses
  whitespace and caps the length: 80 for a line, 16 for a label.
- **Replies.** `Reply` and `REPLIES_FOR` define which replies fit which kind:
  - check-in: Still working, Just browsing, Don't disturb
  - break: Take a break, Remind me later, Skip
  - greeting: none

### Speech bubble (`src/moyena/ui/speech_bubble.py`, `dialogue/placement.py`, `ui/macos.py`)

- **A separate window.** The bubble is its own frameless, translucent
  top-level tool window. It has the overlay's window flags plus
  `WindowDoesNotAcceptFocus`, `WA_ShowWithoutActivating` and `NoFocus`.
- **macOS.** In `showEvent`, `make_non_activating` adds
  `NSWindowStyleMaskNonactivatingPanel` to the style mask when the window is
  an NSPanel and sets `becomesKeyOnlyIfNeeded`. `float_above_all_spaces`
  keeps it at the overlay's level on all Spaces. Both only set window
  properties: they never activate the app or make the window key.
- **Plain painting.** Everything, including the reply buttons ("chips"), is
  drawn with `QPainter.drawText`. There is no QLabel, rich text, link
  activation or mnemonic, so `<b>`, `&` and URLs are drawn as plain
  characters. Chips are hit-tested on press.
- **Placement.** `place_bubble` puts the bubble above the character, or
  below it when there is no room. It grows toward the middle of the screen,
  with the tail at a quarter or three quarters of its width, and is clamped
  inside the character's screen with a 4 px margin.
- **Following the character.** The bubble follows `OverlayWindow.position_changed`
  (new; emitted from `moveEvent`). It hides when a drag starts or the
  character falls asleep.
- **No frame timer.** It repaints only when its content changes or the
  pointer moves onto another chip. One single-shot `QTimer` handles the
  timeout.
- **Dismissing.**
  - Greetings and acknowledgements time out by themselves: greetings after
    3 to 6 s depending on length, acknowledgements after 2.6 s.
  - An offer with options closes when the character's state ends: 30 s for
    a check-in (`check_in_duration`, new) and 45 s for a break offer, as
    before.
  - A click on the text closes any bubble.
- **"break?" is gone.** The renderer's drawn word and its outline are
  removed. The renderer now takes a `speech_expression` override, which
  never applies while dragging or sleeping.

### Plumbing (`policy.py`, `character/interactions.py`, `state_reactions.py`, `ui/speech.py`)

- **Requests.**
  - Every bubble comes from an `InteractionRequest`, which now has a
    `topic`.
  - CHECK_IN is a new kind. ANSWERED is a new outcome: terminal, and
    reachable only from DISPLAYED.
  - DISPLAYED counts as delivered: `acknowledge` starts that kind's cooldown
    at display.
  - Each episode is recorded in `_offered_until` (check-in episodes per
    session start or per return), so it is never requested twice.
- **Revalidation.** `StateReactions` calls `policy.revalidate(id, now)`
  right after the character accepts a request and before DISPLAYED is
  recorded or the bubble is shown. If the moment has passed, the request is
  CANCELLED (or EXPIRED if it is too late) and the character goes back to
  idle without a word. The checks are quiet, pause, hide, Don't disturb,
  lock, presence, activity and whether the episode is still current.
- **Suppression.** `_blocked` now also covers Don't disturb. The bubble is
  taken down on quiet mode, pause or hide. Hiding the app now also withdraws
  a pending offer (`withdraw_suggestion`, CANCELLED).
- **Frequency.** `[companion] check_ins` = off, fewer or normal, also in a
  tray submenu.
  - Off stops check-ins.
  - Fewer doubles every proactive cooldown: greet, break and check-in.
  - Normal keeps them as they are.
- **Retries.** A check-in that the character refuses (for example during a
  drag) is retried like greetings and breaks: `delivery_attempts`,
  `retry_interval`, then EXPIRED. The request lives for 60 s.
- **Ignored is not "no".** A timeout ends COMPLETED: no snooze, no
  preference, nothing in the sink. Closing a check-in (a click on its text
  or on the character) ends DISMISSED with no break snooze. Closing a break
  offer is still "not now", as before.
- **Feedback effects.** `feedback()` accepts one reply per request, only for
  a shown request and only a reply that fits its kind. The effects last for
  the session only:

  | Reply | Effect |
  |---|---|
  | Don't disturb | holds greetings, check-ins and break offers for `do_not_disturb_minutes` (default 60, range 10 to 480) and cancels undelivered requests. The tray has "End Don't Disturb". |
  | Remind me later | re-offers the break after `remind_later_minutes` (default 10, range 5 to 60), at most `max_reminders` = 2 per episode. When none are left the option is not shown. The re-offer uses topic `break_reminder` and skips the break cooldown. |
  | Take a break | the existing break flow: the offer ends ANSWERED, the break cooldown has run since display, any reminder is cleared, and a real pause of `break_resets_session` starts a new session |
  | Skip | ends the offer and clears any reminder; the cooldown has run since display |
  | Still working, Just browsing | acknowledged; the cooldown has run since display |

  Every accepted reply is passed to `FeedbackSink.record(FeedbackRecord)`.
  The default `NullFeedbackSink` drops it.

### Character (`character/transitions.py`, `state.py`, `appearance/expressions.py`, `ui/renderer.py`)

- **New state and transitions.** `CharacterState.CHECKING_IN` is PROACTIVE
  and timed. The table has new rows:

  | State | Trigger | Result |
  |---|---|---|
  | IDLE | CHECK_IN | CHECKING_IN |
  | CHECKING_IN | CLICK | cut to REACTING |
  | CHECKING_IN | DISMISS | REST (DISMISSED) |
  | CHECKING_IN | ANSWER | REACTING (ANSWERED) |
  | CHECKING_IN | DEADLINE | REST (COMPLETED) |
  | CHECKING_IN | DRAG_START | cut to DRAGGING |
  | CHECKING_IN | PAUSE | cut to SLEEPING |
  | SUGGESTING_BREAK | ANSWER | REACTING (ANSWERED) |

  Every other (state, trigger) pair is refused explicitly, so the
  completeness test still passes.
- **Expressions.** Each line carries an expression, shown through the
  renderer override; CHECKING_IN's default is CURIOUS. After a click the
  character plays the usual reaction, and the acknowledgement line brings
  its own expression (HAPPY, PLAYFUL, SLEEPY or NEUTRAL).
- **Drags and sleep.** A check-in is never shown during a drag or while
  asleep: the transition is refused and the request retried. A drag or
  pause during a check-in cuts to DRAGGING or SLEEPING, and the bubble
  hides.
- **New methods.** `model.check_in()`, `model.answer()` and
  `model.complete_check_in()`. The last one ends a hello once it has been
  read.

### Tray (`ui/tray.py`, `app.py`)

A "Check-ins" submenu has:
- a status line, for example "Check-ins: after 25 min of activity" or
  "Don't disturb: 42 min left"
- Off, Fewer and Normal as radio items
- "End Don't Disturb", enabled only while Don't disturb is on

It refreshes each time the menu opens. The choice is saved to the config
like the other tray settings.

### Scripts

- `scripts/record_bubble_demo.py` renders the real policy, model, state
  reactions, overlay, speech controller and bubble on one virtual clock.
  Only Moyena's own windows are grabbed, onto a drawn mock desktop. Clicks
  are real mouse events. Output goes only where the caller says.
- `scripts/check_bubble_macos.py` is a Mac check. It reports the panel
  class, the non-activating bit, the level, the frontmost process by pid
  and the key window. It also asks for a manual typing test while a chip is
  clicked.
- `scripts/simulate_character_day.py` knows CHECKING_IN. Its simulated user
  also clicks check-ins.

## Tests

```
QT_QPA_PLATFORM=offscreen uv run pytest -q   -> 1003 passed, 2 skipped (macOS only)
uv run ruff check .                          -> All checks passed
uv run ruff format --check .                 -> 187 files already formatted
uv run mypy                                  -> no issues in 144 source files
```

Collected tests went from 835 to 1005, an increase of 170:

| File | Tests | Covers |
|---|---|---|
| `tests/test_dialogue_policy.py` (new) | 34 | the 25/60 timeline; configurable threshold; one check-in per episode; hello after inactivity, not a greeting; a lock is greeted once; suppression by quiet, pause, hide, lock and Don't disturb; fewer/normal/off; ignored is not feedback; each reply's effect; bounded reminders; revalidation (moment passed, away, locked, session over, too late); ledger lifecycles; bounded retries during a drag |
| `tests/test_dialogue_catalogue.py` (new) | 61 | every topic has variants, expressions and fitting replies; no "working" claims; plain text (bidi, control characters, markup, length); placeholders; no back-to-back repeats |
| `tests/test_dialogue_placement.py` (new) | 6 | above or flipped below, grows toward the middle, stays inside at every edge and on any screen, works without screen information |
| `tests/test_speech_bubble.py` (new) | 22 | no focus taken (window flags, attributes, a spy on activation calls, source scan); literal text; chips, text click and timeout; flip, clamp and follow; the Mac helper sets properties only; the renderer draws no words; the whole app path from click to acknowledgement to feedback; Remind me later; ignored ends COMPLETED; drag, pause, hide, quiet and off take the bubble down; greetings linger; tray status |
| `tests/test_character_transitions.py` | 119 to 165 | the new rows, refusals, CHECK_IN as a proactive trigger, check-in deadline |
| `tests/test_privacy.py` | 1 to 2 | a new test that dialogue and speech code imports no network, audio or storage modules and uses no rich text (added; nothing relaxed) |
| `test_interactions`, `test_config`, `test_policy_memory` | changed | ANSWERED is terminal; new companion keys; the older test pins `frequency="off"` so check-ins do not change what it measures |

## Demo

```
QT_QPA_PLATFORM=offscreen uv run python scripts/record_bubble_demo.py \
    $SCRATCH/moyena-5c1-bubbles.mp4 \
    --stills $SCRATCH/stills --h264
```

- **Video.** `$SCRATCH/moyena-5c1-bubbles.mp4`: H.264,
  1035 frames, 34.5 s, 960x540. `$SCRATCH` is a scratch folder outside the
  repository; nothing from the demo is committed.
- **Stills.** In `$SCRATCH/stills/`:

  | Still | Shows |
  |---|---|
  | `b1-check-in` | the 25-minute check-in with three options |
  | `b2-still-working` | after a click on Still working: "Got it. Carry on!", a happy face and the click ring |
  | `b3-break-offer` | the 60-minute break offer |
  | `b4-remind-later` | "Okay, in 10 minutes then." |
  | `b5-reminder` | the re-offer 10 minutes later |
  | `b6-take-a-break` | "Enjoy your break!" |
  | `b7-hello-again` | input after 16 quiet minutes: "Oh, hi! The computer was quiet for a bit." |
  | `b8-quiet-mode` | Quiet Mode on and 25 active minutes later, no bubble; the caption reads "held back: check-in: quiet mode" |
  | `b9-ignored` | a check-in nobody answers |
  | `b10-gone` | the same check-in gone by itself, ledger "completed" |

Ledger at the end of the run:

| Request | Kind | Outcome |
|---|---|---|
| #1 | check_in | answered |
| #2 | suggest_break | answered (Remind me later) |
| #3 | suggest_break | answered (Take a break) |
| #4 | check_in, the hello | completed |
| #5 | check_in, ignored | completed |

The quiet-mode check-in was never requested. It shows up only in the list
of suppressed behaviours.

## Benchmark

`scripts/benchmark_character.py --seconds 25 --no-lag-probe`, offscreen,
same machine, before at `1d6e9f4` and after at `a95431d`. The full app runs,
including the idle speech controller.

| Phase | CPU before | CPU after |
|---|---|---|
| idle | 2.97 % | 2.13 % |
| animation | 6.15 % | 5.60 % |
| paused | 0.26 % | 0.21 % |
| hidden | 0.20 % | 0.20 % |

| Measure | Before | After |
|---|---|---|
| Frame timer stopped when paused or hidden | yes | yes |
| Paint mean, idle | 0.69 ms | 0.55 ms |
| Paint mean, animation | 0.79 ms | 0.76 ms |
| Peak RSS | 75.3 MB | 77.4 MB (+2.1) |
| RSS after start | 70.2 MB | 72.4 MB (+2.2) |

- **CPU.** The CPU changes are within run-to-run noise. Nothing is added
  per frame. The renderer now draws less in SUGGESTING_BREAK, and the
  benchmark rarely reaches that state.
- **Memory.** About 2 MB more, which matches the extra modules and the
  hidden bubble widget. This was not investigated further.
- **The bubble itself.** It has no frame timer. Its only timer is the
  single-shot timeout, and tests check `timer_active` for each kind of
  bubble: none for an offer, none while hidden. The
  benchmark never shows the bubble, because no check-in falls inside its
  25 s phases.

JSON files are in `$SCRATCH/bench/`.

## Known issues

### Only a real Mac can confirm

Run `uv run python scripts/check_bubble_macos.py` on the Mac.

- **The panel.** Is the bubble's NSWindow an NSPanel under Qt's cocoa
  plugin for a `Tool` window? Does the non-activating style bit, set after
  the window has been created, really take effect? AppKit documents this
  bit as one that is safest at init. The script prints the class and the
  mask.
- **Clicks.** Does a click on a chip reach Qt (the bubble does not accept
  focus) while the user's app stays frontmost and keeps the keyboard? The
  offscreen platform activates every window it shows, so tests can only
  check flags, attributes and that no activation call is made.
- **Window level and Spaces.** Is the bubble at the overlay's level, above
  the character, on all Spaces and over full-screen apps?
- **Overlay clicks.** Does a click on the overlay (to close a bubble)
  activate Moyena? The overlay is not a non-activating panel. This has not
  changed from earlier phases, but it now matters more.
- **Rendering.** Text rendering and the translucent rounded corners on
  Retina, and the drop shadow macOS may add to the translucent window.
- **Multiple displays.** Placement with displays at negative coordinates
  was tested with mock geometry only.

### Other

- **Expression override.** While a greeting lingers, the line's expression
  replaces the ambient face for its few seconds.
- **"Fewer" works only through cooldowns.** It does not raise any threshold.
  A user who picks it still gets the first check-in at 25 minutes.
- **Hiding withdraws an offer.** Hiding the app now cancels a pending offer
  (CANCELLED) instead of letting it run out in the background.
- **Text clicks behave differently by kind.** On a check-in, a click on the
  text closes it with no effect. On a break offer, it is still "not now",
  which keeps the earlier click-to-dismiss behaviour (open question 1).
- **Wrapping.** Long lines wrap at 210 px. With the 80-character cap a
  bubble has at most four lines, which has not been tried with large
  system fonts.
- **The demo.** The click ring and captions are drawn by the demo, not by
  the app. The demo's speed-up (8x) applies to the virtual clock only.

Minor items are in `POLISH_BACKLOG.md` under "Phase 5C.1".

## Open questions

1. **Text click on a break offer.** Should a click on the bubble's text
   still mean "not now" (snooze), or should only Skip and Remind me later
   carry meaning, as for check-ins?
2. **Scope of "Off".** Should it also stop greetings? Now greetings follow
   quiet mode only.
3. **Extended inactivity setting.** `extended_inactivity` (15 min) and
   `max_reminders` (2) are policy constants and are not in the config.
   Should they be?
4. **Overlay as a panel.** Should the overlay also become a non-activating
   panel, so that a click on the character never activates Moyena?
5. **Interpreting feedback.** Now every reply only reaches the sink. Should
   a later phase interpret "Just browsing", for example as a longer
   check-in interval, and if so, with what limits?
6. **Same-session repeats.** Lines never repeat back to back, but the same
   line can come back later in a session. Is that acceptable?

## Verified versus assumed

**Verified here (Linux, offscreen Qt):**

- All the tests above.
- The demo run end to end, including every ledger outcome, with each still
  checked by eye.
- The benchmark before and after.
- The bubble's window flags and attributes, and that no code path calls
  `activateWindow`, `raise_` or `setFocus`.
- Plain-text rendering.
- Placement at every edge with mock screens.
- That no frame timer runs for the bubble.

**Assumed (not verified):**

- Everything listed under "Only a real Mac can confirm".
- That the session-only feedback effects feel right in daily use.
- That 30 s is long enough to read and answer a check-in.
- That the catalogue's wording reads naturally to users.
