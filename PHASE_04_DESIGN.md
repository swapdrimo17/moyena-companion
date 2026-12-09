# Phase 4 design: character behaviour architecture

Status: approved and implemented in Phase 4 (branch `feat/phase-04-character-intelligence`). Section 8 lists where the build differs from this design. No assets, animation libraries or new dependencies were added.

## 1. What exists today

I read the four pieces that decide what the character does on screen.

**`character/state.py` (`CharacterModel`).** A flat state machine with six states: IDLE, REACTING, DRAGGING, SLEEPING, GREETING and SUGGESTING_BREAK. Three of them are timed and end at a monotonic deadline. Interruption rules are hard-coded in each method: `greet()` and `suggest_break()` only run from IDLE, `click()` runs from anything except SLEEPING and DRAGGING, and a drag ends into SLEEPING or IDLE depending on pause. Awareness (camera off, watching, away, unavailable) is a separate field that only changes the badge. The model never polls; the overlay asks `next_deadline()` and arms one timer.

**`ui/renderer.py`.** `pose_for(state, t, progress)` returns a `Pose` (lift, squash, eye style) from a hand-written formula per state. Idle is a fixed 3.2 s breath and a blink every 4.2 s. There is exactly one idle behaviour, and it repeats identically for hours.

**`character/state_reactions.py` and `perception_reactions.py`.** Adapters from bus events to model calls. `StateReactions` maps a `BehaviourDecided` to `greet()` or `suggest_break()` and logs when the character was busy. `PerceptionReactions` now only sets awareness.

**`state/policy.py` (`BehaviourPolicy`).** Decides *whether* the companion may act: greeting after a confirmed return (with `GreetTrigger`), staying quiet while idle or away, and the break offer, with cooldowns, per-episode de-duplication, dismissal snooze, quiet mode and pause.

The split between "may I act" (policy) and "how do I look" (character) is right and should stay. The weak points for Phase 4 are all on the character side:

1. Every new behaviour means a new enum member, a new method with its own interruption check, and a new branch in `pose_for`. Interruption rules are scattered across methods, so with ten behaviours nobody will be able to say what can interrupt what.
2. There is no notion of priority. "Only from IDLE" is the single rule, which means a low-value idle flourish would block a greeting if idle flourishes became states.
3. There is no variation, no non-repetition and no personality. The same blink period forever.
4. Cooldowns live only in the policy. Cosmetic behaviours (a yawn, a look around) need their own cooldowns that the policy should not know about.

## 2. Requirements from the brief

The architecture has to support:

- idle animations with variation and no obvious repetition;
- context reactions (greeting, break offer, being clicked, dragged, paused, camera state);
- personality parameters that change timing and choice without code changes;
- priorities and interruption: what may cut off what, and what happens to the thing that was cut off;
- smooth transitions between behaviours;
- cooldowns and non-repetition per behaviour;
- interaction that works with the camera off (clicks, drag, time of day, session length, idle/lock);
- a slot for conversation later, without building it now.

And from the standing constraints: no LLM, no microphone, deterministic and testable without Qt, cheap enough to sit beside a 30 fps overlay without measurable cost.

## 3. Options

### Behaviour trees

A tree of selectors, sequences and conditions is ticked every frame. Strong at long scripted sequences with fallbacks (approach, check, act, recover), which is why games use them for NPC tasks.

For Moyena it is a poor fit. The character has no multi-step tasks; it has a handful of moods and a lot of small, interchangeable flourishes. Expressing "pick one of eight idle animations, weighted, not the last two, respecting cooldowns" in a tree needs a custom random-selector node anyway, and the interruption semantics (which branch was running, what to resume) are implicit in tick order, which makes them hard to test and hard to explain in a review. It also wants a per-frame tick, while the current model is deadline-driven and does no work between events.

### Utility AI

Every candidate behaviour gets a score from the current context (time since last shown, personality weight, user activity, session length). The highest score, or a weighted random draw among the top few, wins.

Good at exactly the thing the current code cannot do: variation, personality and soft preferences. Bad at hard rules. "Never show a yawn during a break offer" or "a drag always wins" become score tweaks that someone will eventually break by tuning a curve. Scores are also hard to debug without tooling.

### Hierarchical state machine (HSM)

The existing flat machine, grouped into parent states with explicit transitions, entry/exit actions and a priority on each transition. Hard rules (drag beats everything, sleep blocks proactive behaviours, a break offer is not interrupted by an idle flourish) are visible in one table and easy to test.

On its own an HSM still has the variation problem: an "Idle" parent with twelve child states and hand-written transitions between them becomes a tangle.

## 4. Recommendation: HSM for modes, utility selection inside a mode

Use a small hierarchical state machine for the things that must be strict, and a utility selector for the things that should vary.

```
Character
├── Asleep              (app paused)              priority 90
├── Held                (dragging)                priority 100
├── Interacting         (clicked; later: conversation)  priority 80
├── Proactive           (from BehaviourPolicy)    priority 60
│   ├── Greeting
│   └── OfferingBreak
└── Ambient             (default)                 priority 10
    └── one of: Breathe, Blink, LookAround, Stretch, Doze, Fidget, ...
        chosen by the utility selector
```

**The HSM layer** owns modes and interruption. Each mode has a priority and an interruption policy:

| Mode | Can be interrupted by | When interrupted | On exit |
|---|---|---|---|
| Held | nothing | n/a | back to Asleep or Ambient |
| Asleep | Held | resumes after drag | Ambient |
| Interacting | Held, Asleep | dropped | Ambient |
| Proactive | Held, Asleep, Interacting (a click on a break offer is the dismissal) | Greeting dropped; OfferingBreak reported as "not shown" to the policy | Ambient |
| Ambient | anything above it | current clip ends early with a short blend | picks the next clip |

This table replaces the scattered `if self._state is not IDLE` checks. It lives as data (one dict), and the tests iterate it.

**The utility selector** runs only when Ambient needs its next clip. Each ambient behaviour is a small record:

```python
@dataclass(frozen=True)
class AmbientBehaviour:
    name: str
    duration: tuple[float, float]  # seconds, randomised within the range
    base_weight: float
    cooldown: float  # seconds before it may play again
    requires: frozenset[str] = frozenset()  # e.g. {"user_idle"}, {"camera_off"}
    blocks_after: int = 2  # not among the last N clips
```

Score = base weight × personality multiplier × context multiplier, zero if on cooldown, in the last N clips, or a requirement is unmet. Then draw by weight with a seeded RNG. Seeding makes every test deterministic and lets a bug report include the seed.

Context the selector may read is limited to what already exists in `HumanState` and the app: activity (active, idle), computer state, presence, session length, time of day, camera on or off. Nothing new is sensed. With the camera off the selector still has activity, session length and time of day, so ambient behaviour keeps working.

**Personality** is a TOML table of multipliers and timing scales, for example `energy` (shortens gaps, raises the weight of Fidget and LookAround), `sleepiness` (raises Doze late in the evening or after long idle) and `restraint` (lengthens every gap, the default for a work companion). Three or four parameters, each in [0, 1], all validated like the existing config. No learning, and nothing about the user is stored.

**Transitions.** Poses are already continuous values (lift, squash, eyes). Each behaviour produces a target pose curve; on a switch the renderer blends from the current pose to the new one over 120–200 ms. This keeps the current pure `pose_for` style: `pose_for(behaviour, t, progress, from_pose, blend)` stays a pure function, so it can be unit-tested without Qt.

**Timing stays deadline-driven.** Every mode and clip has an end time. The model exposes `next_deadline()` as now; the overlay already arms a single timer from it. Frame rendering at 30 fps happens only while something is animating, which is the current behaviour.

**Where the policy fits.** Unchanged. The policy still decides *whether* a greeting or break offer is allowed. The HSM decides whether the character can show it *now*. When it cannot (held, asleep), it tells the policy so the episode is not marked as delivered. That closes a gap in today's code, where `StateReactions` logs "busy; not shown" but the policy has already recorded the episode as suggested.

**Future conversation** is a child of Interacting. It needs nothing else from this design: it has a priority, it can be interrupted by a drag, and it returns to Ambient. What it says and how is a separate decision and out of scope.

## 5. Why this and not the others

- It keeps hard rules hard. Drag, sleep and the break offer have fixed precedence in one table that a reviewer can read.
- It gives variation where variation is wanted, without hand-writing transitions between a dozen idle clips.
- It extends the current code instead of replacing it. `CharacterModel` already is a small state machine with deadlines; the HSM adds a parent level and a data-driven interruption table. The renderer already computes poses from continuous values.
- It is testable without Qt or randomness: fake clock, seeded RNG, pure pose functions.
- A behaviour tree would add a framework for a problem the character does not have. Pure utility AI would make safety rules depend on tuned numbers.

## 6. Risks and open questions

- **Annoyance is the main risk, not technology.** More behaviours means more movement in the corner of someone's screen. I would ship with `restraint` high, average gaps of 20–40 s between ambient clips, and a "calm" option that keeps only breathing and blinking. This needs a real usage check by Rimo before any tuning.
- **Art.** The current pebble character is a placeholder drawn with QPainter. The architecture does not depend on the art: clips produce poses, and a sprite or vector renderer can consume them later. Choosing art, an animation format or any library is a separate approval.
- **Non-repetition across restarts.** Cooldowns are in memory only. After a restart the first clips may repeat what the user just saw. I think that is acceptable and avoids persisting anything new.
- **Break offer not shown.** Feeding "not shown" back to the policy changes Phase 3 semantics slightly (an episode can be retried). It needs a test that it cannot loop.
- **CPU.** Selection runs once per clip, not per frame, so the cost is negligible. Rendering cost is unchanged while animating. I would still measure idle CPU before and after on the Mac.

## 7. Proposed Phase 4 steps (done)

1. Move interruption rules into a data table; keep the current six states; prove behaviour is unchanged with the existing tests.
2. Add the Ambient parent and the utility selector with three clips (Breathe, Blink with jitter, LookAround). Seeded RNG, cooldowns, no-repeat window.
3. Pose blending in the renderer.
4. Personality TOML with validation; default `restraint` high.
5. "Not shown" feedback from the character to the policy.
6. Mac session with Rimo: one working day with the character on, then decide on gaps and clip set.

Each step is small enough to review on its own.

## 8. As built: differences from this design

1. **Pose blending** is a `PoseBlender` in the renderer keyed by `model.revision`, not an extra argument to `pose_for`. Eye style switches at once instead of blending, because a 150 ms blend would swallow a 150 ms blink.
2. **Interrupted break offers are not reported as "not shown".** The brief settled this: an interruption after the offer was displayed counts as delivered. The character reports how each timed state ended (`ExitCause`), and the policy's request ledger decides. A request the character *refused* (busy) is retried within a budget.
3. **A redundant resume no longer ends a reaction or greeting.** RESUME only wakes SLEEPING.
4. **Quiet mode** turns stretch and fidget off and cuts look-around to a quarter; doze stays, because it is calm. In practice that leaves long quiet periods with almost no flourishes while the user types. That may be right; Rimo's real-use feedback decides.
5. **Quiet mode withdraws a break offer as CANCELLED**, not DISMISSED, so turning quiet on is not treated as "not now" and does not start the dismissal snooze.
6. **Session length and time of day are not selector inputs.** History, cooldowns and "settled" time already give enough variety; time of day would need a decision about what a late-night character should do, which belongs with tuning.
7. **The ambient seed comes from `os.urandom`**, not `secrets`: importing `secrets` loaded OpenSSL and cost 4 MB.
8. **Hidden blocks proactive requests**, like pause. Before, a hidden companion "delivered" greetings to an invisible window.
9. **After real use: a hop flourish and shorter gaps.** Rimo's first hour: not distracting, too still. A seventh behaviour, `hop` (three hops in place, energy trait, off in quiet and calm mode), was added, and flourish gaps went from 20–40 s to 12–25 s. Behaviours gained a `fast_frames` flag so the hop draws at the active frame rate.
10. **The overlay joins every Space and floats over full-screen apps** (macOS collection behaviour plus status-window level), because Qt's stay-on-top flag alone kept it on one desktop.
11. **Only one copy runs per config folder** (a `QLockFile` next to the config).
12. **Rolling across the screen stays out of Phase 4**, as the brief says; Rimo chose Phase 5 for it.
13. **An arrival jump on app and desktop switches (macOS).** Rimo asked for an animation when switching apps. Behaviours gained an `on_demand` flag: the selector never picks such a behaviour, and the app asks for it. A `SwitchWatcher` listens to NSWorkspace's Space-changed and app-activated notifications through a ctypes NSObject subclass, with no polling and no permission, and ignores Moyena itself coming to the front. The first version waited 180 ms and played a 1.3–1.5 s crouch, jump and glance. After trying it Rimo asked for one jump without delay, so `arrive` is now one jump of 0.55–0.65 s, played at once, with a 1 s cooldown, cutting any running ambient clip. It plays only in IDLE, never in quiet or calm mode, with the screen locked or while hidden. It counts as a flourish, so it pushes the next random flourish back.
