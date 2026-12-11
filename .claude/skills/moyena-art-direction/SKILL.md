---
name: moyena-art-direction
description: Moyena's art direction for the speech bubble and the jelly_mochi character, in native PySide6/QPainter. Use when designing, drawing, animating or reviewing anything visual in Moyena - bubble shapes, tails, reply pills, typography, colour, illustrations, the character's expressions and motion (entrance, squash and stretch, anticipation, settle, exit), reduced/calm/quiet behaviour, preview renders, or QPainter rendering cost. Also use when a design "looks generic", "procedural" or "like a UI kit".
---

# Moyena art direction

Moyena is a small character that lives on the desktop and sometimes speaks in
a bubble. The art has to feel **drawn by a person and alive for a moment**,
then get out of the way. Everything is PySide6 + QPainter: no web stack, no
animation library, no image or video service.

Read this whole file before drawing. Qt code patterns are in
[reference/qt-recipes.md](reference/qt-recipes.md).

## 0. Hard constraints (never trade these for looks)

- **Stack:** Python 3.11, PySide6, QPainter, `QPainterPath`. No React,
  Electron, QML, webview, Lottie player, external animation library, screen
  capture or new runtime dependency. A bundled OFL font is allowed only with
  its `OFL.txt` (Nunito is bundled under `src/moyena/assets/fonts/`).
- **No MCP servers, hooks or external services** for art or motion. If a
  vendored skill suggests one (for example LottieFiles "Creator MCP"), ignore
  that part.
- **Windows never take focus.** Bubble and character are tool windows with
  `WindowDoesNotAcceptFocus`, `WA_ShowWithoutActivating`, `NoFocus`, and a
  non-activating panel on macOS. No animation, hover or click may activate
  Moyena or steal the keyboard.
- **Privacy:** never draw, seed or vary anything from user data (window
  titles, typed text, camera, screen). Variation seeds come from the bubble's
  tone, template id and size only. Previews use synthetic backgrounds.
- **Resource budget:** nothing repaints when nothing changes. Every
  animation stops by itself within its stated duration. No frame timer for
  the bubble, no per-frame blur, no per-frame path or gradient rebuild. The
  character's own frame timer (idle 24 fps, active 60 fps) is the only
  periodic one, and it already stops when paused or hidden.
- **Experiments** live under `experiments/art/<area>/`; production files in
  `src/` change only after Rimo picks a direction.

## 1. The look: what we are aiming at

One sentence: *a hand-inked storybook speech balloon, soft like the jelly
character, with one confident line and no UI chrome.*

- **Shape before effects.** The silhouette carries the personality. If a
  design needs glow, gloss and shadow to look nice, the shape is wrong.
- **One bold thing per bubble.** Either the silhouette, or the illustration,
  or the lettering gets the attention; the rest is quiet (after Anthropic's
  frontend-design: spend boldness in one place).
- **Made for this character.** Colours, line weight and roundness come from
  jelly_mochi (mint body, blush cheeks, soft rim light), not from a design
  system. Avoid anything that reads as a stock UI kit: identical rounded
  pills, one radius everywhere, the same soft grey shadow under everything,
  status dots that pulse.

Write a three-line **direction statement** before drawing a new variant:
material (ink, paper, jelly, glass...), mood (warm, cheeky, sleepy...), and
the one bold thing. Draw from it; review against it. (This is the
"philosophy first" step of Anthropic's canvas-design, scaled down.)

## 2. Artistic speech bubble design

**Silhouette**
- Speech bubbles are **ellipses or soft lozenges with a little life**, not
  rectangles with scallops. Aim for a body whose width:height is 1.4-2.2 and
  whose outline has 3-6 gentle changes of curvature, not 10-14 identical
  bumps.
- If lobes are used (cloud style), **vary them**: radii from a seeded
  sequence within +-15-25 %, unequal spacing, larger lobes on the top and the
  side away from the tail, flatter base. Never a ring of equal circles.
- Build outlines from cubic Beziers through a few control points, not from
  unions of circles. Unions create pinched creases and look procedural.
- The **tail is a gesture**: it leaves the body from the lower third on the
  character's side, curves (one bend, slight S at most), tapers to a soft
  point aimed at the character's mouth, not its centre. Its root blends into
  the body with a fillet of 3-6 px, never a sharp notch.
- Keep a stable **seed** per (tone, template, size bucket) so the same
  message always gets the same shape and nothing jitters between repaints.

**Line and fill**
- A drawn outline (ink line) does more for "hand-made" than any shadow. Use a
  filled stroke shape with width varying 1.3-2.4 px at 1x (thicker on the
  underside and the tail's outer curve), dark warm colour, not black.
- Fill: one flat colour or a very gentle two-stop gradient (top 3-5 % lighter).
  No glossy highlight band unless the direction is "liquid jelly".
- **Shadow:** at most one tight contact shadow: same silhouette, offset
  1-2 px down, 0-2 px blur baked into the cache, 8-14 % opacity, warm
  tint. No halo glow. On dark desktops prefer a 1 px light rim or a
  slightly lighter outline instead of a darker shadow.

**Layout inside the bubble**
- Padding: horizontal 14-18 px, vertical 10-14 px at 1x; the text block must
  sit optically centred (nudge up 1 px because descenders look heavy).
- The bubble grows to fit its text. **Message text never wraps into an
  orphan:** choose the wrap width that balances line lengths (see 4).
- Replies sit below the message on their own row, left-aligned with the text,
  not jammed beside it.

**Reply buttons (pills/chips)**
- One line each, always. A label that does not fit means a wider bubble or a
  shorter label ("Take a break" fits; never "Take a / break").
- Height 26-30 px at 1x, horizontal padding 10-14 px, gap 8-10 px between
  pills; icon 12-14 px with 6 px to the label.
- Hierarchy by fill, not by size: the primary is filled, the others are
  outlined or tinted; at most three replies.
- They should look drawn too: same ink line family as the bubble, slightly
  irregular radius (not a perfect stadium), no inner shadow.

## 3. Organic vector shapes

- Prefer few control points with smooth tangents. Check curvature visually
  at 2x: no flat spots, no kinks, no sudden radius changes.
- **Hand-drawn wobble** = low-frequency displacement along the normal
  (amplitude 0.4-1.2 px at 1x, 2-4 waves per perimeter), seeded, computed
  once. High-frequency noise reads as a jagged rendering bug.
- Keep shapes **closed and simple** (`QPainterPath.simplified()` after
  unions) so fills and `contains()` behave.
- The same path object is used to paint and to hit-test (see 12).

## 4. Expressive typography

- Message: Nunito (bundled) at weight 700-800 for short lines, size 15-17 px
  at 1x; leading 1.15-1.25 of the size; tracking -0.5 % to -1 % for 16 px+
  (larger type wants tighter tracking, small type slightly looser; after
  Emil Kowalski's apple-design notes). Pill labels: 12.5-13.5 px, weight
  600-700, tracking +1 %.
- **Line breaking:** try every wrap width from the narrowest that gives at
  most 3 lines up to the max, and pick the one with the smallest difference
  between the longest and shortest line, rejecting a last line of a single
  short word. "Hi again! / Nice to see you." beats "Hi again! Nice to / see /
  you.".
- Hierarchy by weight and size, never by tracked-out ALL CAPS labels.
- Do not accent one word with a different colour or italic by reflex; that
  is a generated-design tell. Emphasis, if any, is motion (section 7) or a
  bolder weight for a whole short line.
- A second typeface is allowed only as a bundled OFL font with its licence,
  and only if it is clearly different (a hand-lettered face for the storybook
  direction, for example). Check the font's own `OFL.txt` before bundling.
- Text colour contrast against the bubble fill: at least 7:1 for the message,
  4.5:1 for pill labels. Measure it; do not eyeball.

## 5. Colour harmony

- Start from the character: mint body (cool), blush cheeks (warm pink), warm
  cream highlights. Bubble fills sit in the **warm neutral** family (cream,
  paper, warm charcoal for dark), so the mint character stays the focal
  colour.
- One accent per bubble, taken from the character (blush pink or a deeper
  mint), used for the primary pill and the illustration. Tones (greeting,
  check-in, break offer, acknowledgement) change the accent, not the whole
  palette.
- Ink line: the fill's hue, much darker and less saturated (for cream, a warm
  brown around L* 25-30). Never pure black, never pure white.
- Dark variant: fill around L* 18-22 warm charcoal, text cream, ink line a
  shade lighter than the fill so the edge reads on black desktops.
- Check on **busy backgrounds**: the bubble body must be opaque enough
  (alpha 0.96-1.0) that saturated wallpaper never shows through text.

## 6. Hand-drawn decorative elements

- Decorations are small (14-24 px), sparse (one per bubble) and tell
  something: a sprout for a check-in, a teacup for a break, a heart for
  thanks. They sit on or overlap the bubble edge, like a sticker or doodle,
  not in a reserved corner box.
- Draw them with the same ink line family and 2-3 flat colours. Tiny
  imperfections (a stroke that does not quite close, a slightly tilted
  baseline of 2-4 degrees) are what make them feel drawn.
- Motion marks (2-3 short strokes, a small sparkle) may appear once on
  entrance and fade; they never loop.

## 7. Character animation and emotion-driven motion

Moyena's expressions are in `src/moyena/appearance/expressions.py`
(neutral, happy, excited, curious, confused, thinking, surprised, sleepy,
playful, concerned, annoyed, sad). Map emotion to motion with these
defaults (after LottieFiles motion-design's emotion table, retimed for a
small desktop character):

| Emotion | Motion character | Duration | Qt curve | Overshoot |
|---|---|---|---|---|
| happy / playful | up-arc, small bounce | 220-320 ms | spring zeta 0.55-0.65 | 8-15 % |
| excited | quick pop, one squash | 180-260 ms | OutBack, overshoot 1.7 | 10 % |
| curious | lean and tilt 3-6 deg | 260-360 ms | OutCubic | 0-3 % |
| surprised | fast expand then settle | 120 ms + 220 ms | OutExpo then spring zeta 0.7 | 5 % |
| calm / thinking | slow, smooth | 400-700 ms | InOutSine | 0 |
| sleepy / sad | slow, downward, heavy | 500-900 ms | InOutCubic | 0 |
| concerned | small, still, close | 250-350 ms | OutQuad | 0 |

- **Coordinated reactions:** the face leads. Expression change starts 60-120
  ms before the bubble appears (the character "decides to speak"); the bubble
  grows from the tail tip towards the reading area; when a reply is pressed,
  the character reacts 80-150 ms after the press.
- **Visual storytelling:** every bubble is a tiny scene with beats: notice
  (face) -> speak (bubble emerges) -> settle -> wait (still) -> answer (pill
  press) -> react (face) -> leave (bubble exits, face returns to rest). If a
  beat has no purpose, cut it.
- **Restraint:** a bubble seen many times a day gets the smallest motion; the
  first greeting of the day may have the most. Actions the user triggers
  often get no animation at all (after Emil Kowalski's frequency rule).

## 8. Squash and stretch, anticipation, follow-through

- **Volume is preserved:** for squash `a`, scale x by `1 + a` and y by
  `1 / (1 + a)`. Anchor at the contact point (character: bottom centre;
  bubble: tail tip).
- Amounts: character hop or nod 4-8 %; bubble entrance 2-4 %; pill press
  3 % (scale 0.97). Jelly is elastic: up to 12 % on a big moment, never more.
- **Anticipation:** 10-20 % of the main action's size, 60-120 ms, opposite
  direction (dip 2 px before a hop; bubble pulls in to 0.97 before a pop is
  too much for a bubble; use it for the character, not the bubble).
- **Follow-through and overlap:** secondary parts lag the main one by 40-100
  ms and settle 80-150 ms later: the tail settles after the body, the
  illustration after the bubble, the pills fade in 40-70 ms apart.
- **Settle** with a damped spring that stops (section 10), never a loop.

## 9. Bubble life cycle (the default recipe)

| Phase | What moves | Timing | Curve |
|---|---|---|---|
| Emerge | scale 0.90 -> 1.0 from tail tip, opacity 0 -> 1 | opacity done by 160 ms; spring peaks at ~225 ms and rests by ~390 ms (curve: 220 ms) | spring zeta 0.7, period 0.32 s (4.6 % overshoot), or BezierSpline (0.23, 1, 0.32, 1) with none |
| Squash | x 1.03 / y 0.97 at landing | inside the spring | volume preserved |
| Content | text and pills fade in, pills 50 ms apart | starts at 60 % of emerge, 120-160 ms each | OutCubic |
| Idle | nothing | - | no repaint |
| Pill hover | fill tint change only | 90-120 ms | OutQuad |
| Pill press | scale 0.97, then release | press 80 ms, release 160-200 ms | OutQuad / spring zeta 0.8 |
| Emphasis (rare) | one 1.0 -> 1.03 -> 1.0 pulse of the bubble or a one-time wiggle of the illustration (+-4 deg) | 260-320 ms | spring zeta 0.6 |
| Leave | opacity 1 -> 0, scale 1.0 -> 0.96 towards the tail | 130-160 ms (65-75 % of the entrance) | OutQuad on opacity, InQuad on scale |

Never start at scale 0: "nothing in the real world appears from nothing"
(Emil Kowalski). Exits are short, so their curve matters less; never a long
ease-in that makes the user wait.

## 10. From web motion to Qt (translation table)

| Web idea | Qt/PySide6 practice |
|---|---|
| CSS `transition` / WAAPI | `QVariantAnimation` (value 0.0 -> 1.0) driving a few floats; `update()` in `valueChanged`. `QPropertyAnimation` only for real Qt properties (`windowOpacity`) and never for window geometry per frame. |
| `ease-out` / `ease-in-out` | `QEasingCurve.Type.OutCubic`, `OutQuint` (strong), `InOutSine` (calm), `InOutCubic` (on-screen moves). |
| `cubic-bezier(x1, y1, x2, y2)` | `QEasingCurve(Type.BezierSpline)` + `addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1, 1))`. Strong ease-out (0.23, 1, 0.32, 1); MD3 emphasized (0.05, 0.7, 0.1, 1); calm (0.4, 0, 0.2, 1). |
| `ease-out-back` | `Type.OutBack` with `setOvershoot(s)`: s = 0.6 -> ~1 % peak, 1.0 -> ~4 %, 1.3 -> ~6 %, 1.70158 -> ~10 %. |
| spring (stiffness/damping, or Apple damping + response) | Linear `QVariantAnimation` over the computed settle time, mapping elapsed seconds through the damped-spring formula below; snap to the exact target and stop on `finished`. |
| `OutElastic` | Avoid for UI: it rings too long. If used, amplitude 1.0, period 0.4, duration <= 450 ms. |
| stagger 30-80 ms | `QTimer.singleShot` is not needed: offset each element's local progress, `p_i = clamp((t - i*delay)/dur)`, inside the one animation. |
| interruptible transitions | On a new target, start the next animation from the **current painted value** (keep it in a field), never from the old end value; stop the old animation first. |
| `transform` + `opacity` only | Paint a cached pixmap with a `QTransform` and `setOpacity`. Rebuild paths, gradients and text layout only when content, size, theme or devicePixelRatio change. |
| `will-change` / GPU layer | Pre-render the whole bubble (including text) into one `QPixmap` for the duration of the entrance/exit; paint text live only when settled. |
| `prefers-reduced-motion` | macOS `NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion` (a plain read; no Accessibility permission). Read it when a bubble is about to show. |
| hover only on fine pointers | Desktop always has a pointer; still keep hover feedback to colour/tint, never movement that slides the target away. |

**Damped spring (underdamped, 0 -> 1).** With damping ratio `z` (0 < z < 1)
and natural period `T` seconds (Apple's "response"):
`w = 2*pi/T`, `wd = w*sqrt(1 - z*z)`,
`x(t) = 1 - exp(-z*w*t) * (cos(wd*t) + (z*w/wd) * sin(wd*t))`.
Peak overshoot is `exp(-z*pi/sqrt(1 - z*z))`: z 0.5 -> 16 %, 0.6 -> 9.5 %,
0.7 -> 4.6 %, 0.8 -> 1.5 %. Settle time to within 0.5 %:
`ts = -ln(0.005)/(z*w)`: z 0.7 / T 0.35 s -> 0.42 s; z 0.8 / T 0.30 s ->
0.32 s; z 0.6 / T 0.40 s -> 0.56 s. Run the animation for `ts`, then set the
value to exactly 1 and stop. Code in `reference/qt-recipes.md`.

## 11. Minimal, unobtrusive desktop interactions

- The bubble is a guest: it appears beside the character, never over the
  user's text caret or active window centre, never flashes, never moves while
  being read, never animates in a loop.
- **Reduced motion** (macOS setting on): no scale, no squash, no overshoot,
  no character hop; opacity cross-fades of 120-150 ms; expression changes
  are instant swaps or 120 ms fades.
- **Calm mode** (`config.character.calm_mode`: "breathing and blinking
  only"): bubble emerges with opacity plus at most 2 % scale on OutCubic, no
  spring, no emphasis pulse, no decorative motion marks; character reactions
  are expression changes only.
- **Quiet mode** (`config.companion.quiet_mode`): no proactive bubbles. Art
  for quiet mode is about what is *not* shown.
- Clicks: a press on a pill answers; a press on the bubble body dismisses; a
  press on the transparent rest of the window does nothing. Feedback appears
  within 50 ms of the press, and the state changes on the press, not when an
  animation ends.

## 12. Performance-conscious QPainter rendering

- **Cache by key:** `(size, side, tone, theme, devicePixelRatio, seed)` ->
  `QPixmap` of size `logical * dpr` with `setDevicePixelRatio(dpr)`.
  Outline, fill, contact shadow, ink line and illustration go in it once.
- **Shadows and blur** are baked once into the cache (blur a small offscreen
  image once, or fake softness with 2-3 expanding low-alpha fills). Never
  `QGraphicsBlurEffect` or a per-frame blur.
- **Paint cost per frame during animation:** one `drawPixmap` with a
  transform and opacity (enable `SmoothPixmapTransform`), nothing else.
  Settled paint: cached pixmap + text + pills.
- **No idle repaint:** after `finished`, nothing calls `update()` until
  content changes or the pointer moves to another pill. Verify by counting
  paint events in a test.
- **Window size is fixed** for the whole life cycle: size the window for the
  largest frame (overshoot and squash margins, about 6 % plus the shadow),
  and animate inside it. Resizing or moving a top-level window every frame
  is expensive and flickers on macOS.
- **devicePixelRatio:** read `self.devicePixelRatioF()` at paint time; rebuild
  the cache when it changes (moving between Retina and non-Retina screens).
  Snap 1 px lines to half-pixels at 1x so they stay crisp.
- **Hit-testing matches drawing:** keep the exact `QPainterPath` used for the
  body+tail and each pill's path in logical coordinates; test
  `path.contains(pos)` against the *settled* geometry (and ignore clicks while
  the exit fades). Hit areas may extend up to 3 px beyond a pill but never
  into its neighbour.
- Text: build `QTextLayout`/line breaks once per message; `drawText` with
  `QFontMetricsF` measurements, `QFont.setHintingPreference(PreferNoHinting)`
  for even letterforms on macOS.

## 13. Critique checklist (the Mochi Cloud v3 problems and their cures)

Score each 0-2; anything at 0 blocks the design.

1. **Heavy shadows/glow:** is there a halo or wide soft shadow around the
   bubble? Cure: tight contact shadow 8-14 %, or an ink line instead.
2. **Mechanical scallops:** are the lobes equal, evenly spaced, or more than
   six? Would a person draw it this way? Cure: seeded variation, Bezier
   outline, fewer bigger curves.
3. **Cramped buttons:** pill height under 26 px, gap under 8 px, text
   touching the edge, labels on two lines? Cure: one-line labels, wider
   bubble, padding per section 2.
4. **Text wrapping:** orphans ("you."), three short lines where two balanced
   ones fit, ragged right with a one-word line? Cure: balanced wrap search.
5. **Generic typography:** default weights, one size for everything, no
   tracking adjustment, labels in all caps? Cure: section 4.
6. **Proportions:** with the character at its real size (default height
   120 px), is the bubble taller than about 1.1 x the character or wider
   than about 2.5 x it? Is the text cap height clearly larger than the
   character's eye height? The character must stay the star.
7. **Lack of variation:** do all tones share one silhouette and one
   decoration slot? Cure: per-tone silhouette families and seeded micro
   variation, stable per message.
8. **Stock UI kit smell:** identical pills, uniform radius, grey drop
   shadow, icon-in-a-box? Redraw with the ink line family.
9. **Motion:** does anything loop, bounce on a utility action, scale from
   zero, run longer than 600 ms in total, or keep repainting when still?
10. **Modes:** reduced motion, calm and quiet each produce the behaviour in
    section 11.

## 14. Review procedure (always look at real pixels)

1. Render **actual-size previews** with the character beside the bubble
   (follow `scripts/render_bubble_previews.py` and `scripts/record_demo.py`
   for offscreen drawing; `QT_QPA_PLATFORM=offscreen`), at devicePixelRatio
   1 and 2, on three synthetic backgrounds: light (pale grey-blue), dark
   (near-black navy) and busy (saturated gradient with stripes and shapes).
   Every tone, light and dark bubble, plus a hover and a pressed state.
2. For motion, render a **film strip** of frames at 0, 40, 80, 120, 160, 200,
   240, 320 and 480 ms (and the reduced-motion and calm variants) into one
   image, plus the curve plotted under it.
3. **Open the images with the Read tool and look.** Judge like an
   illustrator: silhouette at a glance, then line, then colour, then type.
   Write down what is wrong before changing code.
4. Fix the biggest problem only; re-render; look again. Two or three passes
   are normal. In the last pass refine what is there instead of adding new
   elements (canvas-design's "refine, do not add" rule).
5. Measure: contrast ratios, pill sizes, paint count during and after the
   animation (must be zero after `finished`), cache rebuild count.
6. Compare side by side with the v3 contact sheet and Rimo's reference
   concepts; state in one line per checklist item what changed.

## Sources and licences

Ideas below are summarised in our own words; short quoted phrases are marked.

- **LottieFiles, motion-design-skill** (MIT, Copyright (c) 2025 LottieFiles),
  vendored at `.claude/skills/motion-design/`: emotion-to-motion mapping,
  material-based overshoot, Disney principles adapted to UI (squash and
  stretch with volume preservation, anticipation 10-20 %, follow-through
  offsets), entrance longer than exit, stagger budgets, reduced-motion
  substitutions. Its Creator MCP hand-off is not used.
- **Emil Kowalski, skills** (MIT, Copyright (c) 2026 Emil Kowalski),
  `review-animations` vendored at `.claude/skills/review-animations/`; ideas
  from animate, apple-design, interrupt-ui, choreograph, emil-design-eng:
  frequency gate, name a purpose, strong ease-out curve (0.23, 1, 0.32, 1),
  short UI durations, never scale from zero (quoted phrase above), scale from
  the trigger, interrupt from the current value, damping ratio + response
  springs with critically damped defaults, reduced motion as gentler not
  none, size-specific tracking and leading.
- **Anthropic, skills** (Apache-2.0, Copyright 2026 Anthropic, PBC; not
  vendored): canvas-design (write a short design philosophy first; refine
  what exists instead of adding), algorithmic-art (seeded, reproducible
  variation), frontend-design (avoid generated-design defaults; spend
  boldness in one place).
- **Kyle Zantos, design-motion-principles** (MIT; not vendored): the
  anti-slop motion list (pulsing indicators, bounce on utility actions,
  stagger everywhere).
- **Paul Bakaus, impeccable** (Apache-2.0; rejected, not vendored): hover
  feedback must not move the target out from under the pointer.
- **Deenu Khan, animation-styles** (MIT; rejected, not vendored): style
  vocabulary (pencil "on twos", line boil, papercut) and the beat structure
  of a short scene.
- Moyena's own documents: `src/moyena/ui/speech_bubble.py` docstring,
  `docs/architecture.md` (timers and window behaviour).

Full review, risks and the vendoring decision: `experiments/art/skills/SKILLS_REVIEW.md`.
