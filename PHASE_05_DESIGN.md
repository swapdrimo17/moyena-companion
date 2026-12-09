# Phase 5 design proposal: a character people want on their screen

Status: proposal, updated for the architect's Phase 5 brief.

- Per that brief, **5A (appearance and the 12 character expressions)** and **5B (optional rolling movement)** are being built in this phase, on their own branches. This document doesn't report on them; their own reports will.
- **5C (conversation)** is design only. Nothing in it gets built until the architect has reviewed the conversation architecture. See section 2, "5C".
- Everything else here is still a proposal that needs Rimo's and the architect's approval.

| Part | What | State |
|---|---|---|
| 5A | Appearance and expressions (sections 5.2, 5.3) | being built per the brief |
| 5B | Movement (section 5.5) | being built per the brief |
| 5C | Conversation: [CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md) | design only, awaiting architect review |
| 5D | Voice (push-to-talk, spoken replies): [PUSH_TO_TALK_PROPOSAL.md](PUSH_TO_TALK_PROPOSAL.md) | proposal only, separate approval |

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

*Phase 5A: being built per the architect's brief.*

The architecture already separates "what pose" from "how drawn": behaviours produce a `Pose`, and the renderer draws it. Three ways to draw it:

| Option | How | For | Against |
|---|---|---|---|
| A. Vector parts in QPainter | Body, eyes, mouth and arms as paths with transforms driven by the pose | No new dependency; scales to any size; fits the current code | Needs someone to design the parts; limited richness |
| B. Layered SVG rig | Parts drawn in a vector tool, exported as SVG, rendered with Qt SVG and moved by the pose | Real artwork with the same pose model; still sharp on Retina | Qt SVG supports only a subset of SVG; needs an asset licence plan |
| C. Sprite sheets | Pre-rendered frames per behaviour | Richest look for the effort of the artist | Large assets; every new behaviour needs new art; blending is harder |

**Recommendation: B, with A as the fallback.** It keeps the pose-driven architecture, so behaviours and blending stay as they are. It also lets art be commissioned or drawn without touching the brain.

The asset source, its licence and its style are Rimo's decision. Nothing is downloaded until then.

### 5.3 Expressions as data

*Phase 5A: being built per the architect's brief, with 12 expressions: neutral, happy, excited, curious, confused, thinking, surprised, sleepy, playful, concerned, annoyed, sad. 5C drives them through validated proposals.*

Today, an expression is a hard-coded eye style. Proposed: an `Expression` record (eyes, mouth, brows and blush, each a small number of named shapes) that behaviours and proactive states choose. This is still the character's own expression, not an estimate of the user's emotion.

### 5.4 Direct interaction

Grow the INTERACTING mode, which is already reserved at priority 80:

- Pet or poke: a long press or a double click, giving a different reaction from a click.
- A small radial or context menu on the character itself: quiet, calm, pause, break now, and "what are you doing?". The last one shows the current behaviour in words, as a trust feature.
- Short text bubbles with **fixed, local phrases** chosen by the same utility approach, for example a greeting variant or "back to it?" after a break. There is no generation and no network. *(These phrases become 5C's offline fallback, the `CannedProvider`.)*

### 5.5 Movement (optional, behind a setting)

*Phase 5B: being built per the architect's brief. 5C never moves the character across the screen.*

Rimo asked for this after the Phase 4 real-use hour: the ball rolling from the right edge of the screen to the left, and jumping in an excited mode (the in-place hop is in Phase 4 already). Let the character roll short distances along the bottom edge of the screen, or settle near the corner it was dragged to. Rules:

- never cover the cursor or a focused text field (that would need accessibility APIs, so the rule becomes "stay at the edge");
- never move during typing;
- off by default.

`movement.py` already has the screen geometry this needs.

### 5C Conversation (design only)

The architect's brief added conversation to Phase 5 as a design. The full design is in [CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md). In short:

- **Text chat.** A small focusable chat window, opened by the user. Replies appear in a plain-text speech bubble beside the character and stream in as they are generated. The user can stop a reply at any time. Drag, pause, hide or a new message cancels it.
- **Structured replies as untrusted proposals.** Every reply is JSON with these fields:
  - `expression`: one of the 12;
  - `text`: 240 characters at most;
  - `animation`: from a small allowlist, or none;
  - `suggestion`: a closed list of app actions that do nothing until the user confirms, or none.

  A validator, the transition table and the expression and behaviour rules each check the proposal. The model has no tools and can't touch the camera, privacy settings, modes, window position or anything outside the character.
- **One new state, no new machine.** `CONVERSING` sits in the INTERACTING mode (priority 80), with rows in `transitions.TABLE`. Each turn is an `InteractionKind.REPLY` request in the existing ledger. Proactive greetings and break offers wait while a conversation is open.
- **Providers.** One interface (streaming, cancel, timeouts) with four backends:
  - canned local phrases;
  - a local model in a child process;
  - Apple's on-device Foundation Models;
  - an opt-in OpenAI-compatible endpoint. It is off by default, needs per-endpoint consent, keeps its key in the Keychain, shows a visible indicator, and never takes over silently when local inference fails.
- **Context.** Coarse, allowlisted words only: time of day, session length bucket, activity, the character's own state and a few user preferences. Nothing derived from the camera, no human-state estimates, no frames, landmarks, measurements, screen contents, app names, window titles or keystrokes.
- **Local models on 8 GB, ranked:**
  1. Apple Foundation Models, if available and within budget;
  2. Qwen3.5-2B Q4_K_M (1.28 GB) on llama.cpp with the camera off, and Qwen3.5-0.8B (528 MB) with the camera on;
  3. Llama 3.2 1B as the fallback.

  Budgets: model ceiling 1.6 GB with the camera off (2.0 GB hard), 0.8 GB with it on (1.0 GB hard). First token 1.0 s or less (p50, warm). At least 15 tok/s. A memory-pressure gate refuses to load and falls back to canned replies. The camera is never switched off to make room.
- **Logging.** No conversation text in logs at any level. History is in memory only: 6 turns, cleared on quit.
- **Rollout.** Starts with a measurement spike on Rimo's Mac (5C.0), then UI and labelled predefined replies (5C.1), then the on-device provider (5C.2). The OpenAI-compatible endpoint (5C.3) and voice (Phase 5D) need separate approval.

**Voice** is the separate Phase 5D proposal, [PUSH_TO_TALK_PROPOSAL.md](PUSH_TO_TALK_PROPOSAL.md):

- push-to-talk only, never always listening;
- on-device speech-to-text, preferably Apple's `SpeechTranscriber`;
- optional spoken replies with the system voice, mouth synced to speech, stopped by any user action;
- no audio stored;
- no microphone or speech code until its approvals are given.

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

Building LLM integration, voice or microphone access, screen understanding, emotion recognition, long-term memory about the user, cloud services, mobile, automatic camera use and new fatigue algorithms. The behaviour log in 5.1 is about the character's actions, kept locally, and is opt-in.

**Conversation with a language model** now has its own design (5C, above): privacy, on-device against remote, and what context the model may see. It is kept out of the 5A/5B build work and is not implemented in this phase until the architect has reviewed it. Push-to-talk is a separate proposal with its own approvals.

## 5. Decisions needed before Phase 5 starts

1. Art direction: option A, B or C, and who makes the artwork.
2. Whether the opt-in local behaviour log is acceptable.
3. How often the character may roll across the screen, and whether it should be on by default (Rimo wants it; the Phase 4 hour said the current, still character does not distract).
4. How long the real-use tuning period should be before tuning starts.
5. Conversation (5C): the open questions in [CONVERSATION_ARCHITECTURE.md](CONVERSATION_ARCHITECTURE.md), section 23. The first ones to settle are provider order, camera-on behaviour and the suggestion list.
6. Voice (5D): whether it is wanted, and the approvals in [PUSH_TO_TALK_PROPOSAL.md](PUSH_TO_TALK_PROPOSAL.md), section 12.
