# Phase 5 design proposal: a character people want on their screen

Status: proposal only. Nothing here is started. Every item needs Rimo's and the architect's approval, and the art direction needs Rimo's decision before any work.

## 1. Where Phase 4 leaves us

The character now has a brain: a transition table for strict modes, a utility selector for ambient behaviour, a personality, delivery tracking for anything it offers, and a developer inspector. What it does not have:

- **A face worth looking at.** It is still the QPainter pebble from Phase 1. Every behaviour is expressed through five numbers (lift, squash, eyes, look, stretch).
- **Real-use tuning.** Flourish frequency, quiet-mode strength and personality defaults are first guesses, checked only by simulation and one demo.
- **Anything to do when you engage with it,** beyond a hop when clicked.
- **Movement.** The brief kept it in one place for Phase 4.

I think Phase 5 should fix the first two before adding features. A companion that looks placeholder and moves too often will not be kept running long enough for anything else to matter.

## 2. Proposed scope, in order

### 5.1 Tuning from real use (first, small)

- Rimo runs the Phase 4 build during normal work for a few days with diagnostics off.
- A local, opt-in **behaviour log**: which flourishes played, which requests were shown, dismissed or interrupted, and how often the user clicked or dragged the character. It records counts and timestamps of the character's own actions only, nothing about the user's activity beyond what the policy already uses. It stays on the Mac and is deleted on request.
- Then adjust gaps, weights, quiet-mode rules and personality defaults, and record each change with its reason.

What would change this plan: if Rimo finds the character distracting at any frequency, the next step is a stronger calm default, not more behaviours.

### 5.2 Art pipeline (needs an art-direction decision)

The architecture already separates "what pose" from "how drawn": behaviours produce a `Pose`, and the renderer draws it. Three ways to draw it:

| Option | How | For | Against |
|---|---|---|---|
| A. Vector parts in QPainter | Body, eyes, mouth and arms as paths with transforms driven by the pose | No new dependency; scales to any size; fits the current code | Needs someone to design the parts; limited richness |
| B. Layered SVG rig | Parts drawn in a vector tool, exported as SVG, rendered with Qt SVG and moved by the pose | Real artwork with the same pose model; still sharp on Retina | Qt SVG supports only a subset of SVG; needs an asset licence plan |
| C. Sprite sheets | Pre-rendered frames per behaviour | Richest look for the effort of the artist | Large assets; every new behaviour needs new art; blending is harder |

**Recommendation: B, with A as the fallback.** It keeps the pose-driven architecture, so behaviours and blending stay as they are. It also lets art be commissioned or drawn without touching the brain.

The asset source, its licence and its style are Rimo's decision. Nothing is downloaded until then.

### 5.3 Expressions as data

Today, an expression is a hard-coded eye style. Proposed: an `Expression` record (eyes, mouth, brows and blush, each a small number of named shapes) that behaviours and proactive states choose. This is still the character's own expression, not an estimate of the user's emotion.

### 5.4 Direct interaction

Grow the INTERACTING mode, which is already reserved at priority 80:

- Pet or poke: a long press or a double click, giving a different reaction from a click.
- A small radial or context menu on the character itself: quiet, calm, pause, break now, and "what are you doing?". The last one shows the current behaviour in words, as a trust feature.
- Short text bubbles with **fixed, local phrases** chosen by the same utility approach, for example a greeting variant or "back to it?" after a break. There is no generation and no network.

### 5.5 Movement (optional, behind a setting)

Rimo asked for this after the Phase 4 real-use hour: the ball rolling from the right edge of the screen to the left, and jumping in an excited mode (the in-place hop is in Phase 4 already). Let the character roll short distances along the bottom edge of the screen, or settle near the corner it was dragged to. Rules:

- never cover the cursor or a focused text field (that would need accessibility APIs, so the rule becomes "stay at the edge");
- never move during typing;
- off by default.

`movement.py` already has the screen geometry this needs.

## 3. Architecture changes

```
perception ─▶ human-state engine ─▶ BehaviourPolicy ─▶ requests ─┐
                                                                  ▼
                        user input ─▶ CharacterModel (HSM + table) ─▶ Pose + Expression ─▶ Renderer (A or B)
                                              ▲
                              AmbientDirector (utility) ── Personality, Context
```

- `Pose` gains an `expression` field and optional limb parameters. Renderers ignore what they cannot draw.
- A `Renderer` protocol lets the QPainter pebble and the SVG rig be swapped by configuration and compared side by side in the demo recorder.
- Phrase selection reuses `utility.select` with its own catalogue and cooldowns.
- Nothing in perception or human-state estimation changes.

## 4. Explicitly out of scope for Phase 5

LLM integration, voice, microphone, screen understanding, emotion recognition, long-term memory about the user, cloud services, mobile, automatic camera use and new fatigue algorithms. The behaviour log in 5.1 is about the character's actions, kept locally, and is opt-in.

**Conversation with a language model** is the obvious next step after this one. It needs its own design: privacy, on-device against remote, and what context the model may see. It should not be mixed into the phase that sets the character's look and feel.

## 5. Decisions needed before Phase 5 starts

1. Art direction: option A, B or C, and who makes the artwork.
2. Whether the opt-in local behaviour log is acceptable.
3. How often the character may roll across the screen, and whether it should be on by default (Rimo wants it; the Phase 4 hour said the current, still character does not distract).
4. How long the real-use tuning period should be before tuning starts.
