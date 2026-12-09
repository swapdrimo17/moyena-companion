# Phase 5A report: expressions and appearance engine

Built on branch `p5a-appearance` (from 7fe965e) and merged into `feat/phase-05-expressive-intelligence`, which starts from main at 5937369 (Phase 4). Linux only: nothing in this phase was run on a Mac.

## Summary

Appearance is now separate from behaviour and animation. A new Qt-free package, `moyena.appearance`, describes skins (artwork) and faces (expressions) as validated data. The existing QPainter renderer is the first backend that draws them. It composes four independent layers: the skin, the expression (blended on its own clock), the pose (lift, squash, stretch, look, roll), and a blink layer that runs on its own schedule.

The character has twelve expressions. Its behaviour and state choose between them. Nothing about the user is an input. There are four skins. `classic` is the old green pebble and stays the default. The other three are procedural prototypes that only appear when chosen in the config or the new Appearance menu. With `classic` and the neutral expression, the character draws as before. The existing renderer tests pass unchanged.

## What was built

| File | What |
|---|---|
| `src/moyena/appearance/schema.py` | `Colour`, `BodyShape`, `BodyTexture`, `Palette`, `Lighting`, `Deformation`, `FaceStyle`, `Skin` (artwork) and `Face` (expression). Frozen dataclasses checked at construction. `blend_faces`. No Qt. |
| `src/moyena/appearance/skins.py` | The four presets, `DEFAULT_SKIN = "classic"`, `skin_named()` (unknown name: classic plus a warning). |
| `src/moyena/appearance/expressions.py` | `Expression` (12), `FACES`, the behaviour and state to expression maps, `expression_for()`, `apply_pose_eyes()`, `ExpressionBlender`, `Blinker`, `blink_closure()`. |
| `src/moyena/ui/skin_painter.py` | QPainter backend: `SkinArt` (per-skin cached paths, gradients and layer images), `draw_face`, `draw_mark`. |
| `src/moyena/ui/renderer.py` | `CharacterRenderer(skin=None, seed=None)` composes the layers; `set_skin()`; `draw()` (pose + face, no state, for previews and tests). Pose functions and `PoseBlender` are unchanged. |
| `src/moyena/ui/overlay.py` | One line: after a pause, the settle repaint lasts `SETTLE_SECONDS` (0.22 s, the longer of the pose and expression blends) instead of 0.15 s. Nothing that moves the window. |
| `config.py`, `tray.py`, `app.py` | `[character] skin`, an Appearance submenu, `MoyenaApp.set_skin()`, and a tray icon that follows the skin. Each change sits in its own block marked "Phase 5A". |
| `scripts/render_expression_sheet.py` | Offscreen preview sheets (below). |
| `scripts/benchmark_appearance.py` | Paint cost and idle CPU/RSS per skin, runnable against an older tree. |

`movement.py` was not touched. No locomotion code and no new dependencies.

## Schema

A **Skin** is artwork only:

- `BodyShape`: `kind` (pebble, mochi, puff, bubble), width and height as fractions of the window, corner radii, bottom flattening, puff bumps. The height is capped at 0.76 of the window so the highest hop still fits.
- `BodyTexture`: `kind` (smooth, gloss, fluff, stars), density, mark size, opacity, a fixed `seed`, and an optional pearlescent `sheen` (colours plus opacity). It is generated in code, never loaded from a file.
- `Palette`: body (light, mid, dark), outline, eyes, eye shine, mouth, tongue, cheeks, ink for marks, sparkle, sweat, anger, ground shadow, highlight.
- `Lighting` (highlights and shadows): light position and radius, specular gloss, rim light, core shadow, ground shadow strength, outline width, and whether the base shading turns with the roll.
- `Deformation`: squash gain, stretch gain, extra stretch in the air.
- `FaceStyle`: eye shape (oval, round, tall), eye size, spacing and height, mouth height, `rest_mouth` (classic: 0, no mouth at rest), cheek style (oval or soft), size and placement, line weight, eye shine.

A **Face** is an expression only. Every value is a float with a checked range, so any two faces blend:

- eyes: `eye_open` (eyelid openness), `eye_smile` (lower lid up, ^ at 1), `eye_scale`, `gaze_x`/`gaze_y` (eye direction), `lid_tilt` (cross or worried), `wink`, `eye_asymmetry`, `sparkle`, and `closed_curve` (the shape of a closed eye: arch, line or bowl)
- brows: visibility, tilt, raise, asymmetry
- mouth: size, width, curve, open, wave, tilt, sideways shift, tongue
- cheeks: `blush`
- `mark`: none, sparkle, exclaim, question, dots, zz, anger, sweat, tear or note, with a strength. Marks cross-fade during a blend.

A test checks that no skin part carries a face field, so expressions cannot be baked into textures.

## Expressions

| Expression | Main features | Mark |
|---|---|---|
| neutral | the Phase 1-4 face: oval eyes, cheeks, no mouth on classic (a small calm mouth on the prototypes) | none |
| happy | ^ ^ eyes, wide smile slightly open, stronger blush | none |
| excited | big eyes with star highlights, raised brows, big open D-shaped grin, strong blush | sparkles |
| curious | bigger eyes looking up and to one side, one brow raised, small "o" mouth | none |
| confused | uneven eyes, one brow raised, wavy mouth | ? |
| thinking | eyes up and to the side, slightly lowered lids, one brow raised, small mouth pushed to one side | thought dots |
| surprised | very large eyes, raised brows, round O mouth | ! |
| sleepy | eyes mostly shut (bowl-shaped), droopy lids, small yawn | z z |
| playful | right-eye wink, tongue out, tilted smile, blush | note |
| concerned | worried lids and brows, small wobbly frown | sweat drop |
| annoyed | half-closed cross lids, brows down to the middle, side glance, flat tilted frown | anger mark |
| sad | droopy worried lids, eyes down, worried brows, frown | tear |

Blending: `ExpressionBlender` eases over 0.22 s from the face on screen, so a change in the middle of a blend continues from there.

Blinking: `Blinker` (seeded; 2.8-6.5 s apart, 0.15 s long, 18 % double blinks) gives an eyelid closure that is applied after the blend, over any expression. The ambient `blink` clip now closes and opens along the same smooth curve. A doze or sleep closes the lids over 90 ms. While the eyes are closed by something else, the blinker postpones its next blink.

## Behaviour to expression

The only inputs are the character's state, its ambient behaviour id, its reaction progress and the time in its current state.

| Character state or behaviour | Expression |
|---|---|
| idle: breathe, blink, or no ambient clip | neutral |
| look_around | curious (the pose's gaze adds to the face's) |
| hop | excited |
| stretch | happy |
| fidget | playful |
| doze | sleepy |
| arrive (app-switch jump) | happy |
| click reaction | surprised for the first 25 %, then playful |
| drag | surprised for the first 0.6 s, then playful |
| greeting | happy |
| break offer | concerned |
| sleeping (paused) | sleepy, eyes fully closed, z z |

Confused, thinking, annoyed and sad exist as data, but no current behaviour uses them.

`Pose.eyes` from the Phase 4 behaviours still works:

- "closed" and "sleep" go through the eyelid layer.
- "wide" enlarges the eyes.
- "happy" gives ^ ^ eyes only on the neutral face. Every behaviour that used it now has its own expression, which takes precedence.

## Skins

All artwork is drawn in code: gradients, paths and seeded scatter. Nothing is downloaded or third-party.

| Skin | Look | Status |
|---|---|---|
| `classic` | the Phase 1-4 green pebble | default and fallback, unchanged |
| `jelly_mochi` | glossy mint jelly, dome with a flatter base, gloss highlight, tiny suspended bubbles, translucent rim light, squashes 35 % more | prototype |
| `fluffy_puff` | pastel pink puff with a scalloped edge, soft light tufts, soft outline, soft gradient blush | prototype |
| `cosmic_bubble` | pearlescent bubble: soft pastel colour blobs over periwinkle, a few tiny stars, gloss, rim light | prototype |

Unknown or invalid `skin` values (a wrong name, a number, an empty string) fall back to classic with a log warning. In the menu, prototypes are labelled "(prototype)". Switching skin keeps the pose, expression and blink state, saves the config, and redraws the tray icon.

**Roll** (`Pose.roll`, for Phase 5B):

- The texture, gloss and sheen turn with the roll.
- On classic, which has nothing else to show rotation, the base shading turns.
- The puff's scalloped edge turns too. Other silhouettes and the face stay upright.
- The face shifts towards `Pose.look` by up to 3.5 % of the body width. Phase 5B can set `look` towards the direction of travel to get "the face leads".

## Preview sheets

Generated by `scripts/render_expression_sheet.py` into `/mnt/project-files/moyena-phase5/preview/`:

- `expressions_1x.png`, `expressions_2x.png`: 12 expressions by 4 skins in a 102 x 120 px window, at 1x and 2x pixels
- `roll_strip.png`: each skin at roll 0, 30, 90, 180 and 270 degrees, plus excited at 135
- `blink_strip.png`: each expression with lid closure 0, 0.6 and 1 (classic and jelly)
- `mapping.png`: what the full renderer draws for each state and behaviour
- `*_dark.png`: the same on a dark background

I looked at every sheet at 1x and 2x and changed the drawing until each expression could be told apart at 1x:

- The wavy mouth was jagged and is now sampled more finely.
- The bubble's sheen was a conical gradient with a visible centre point. It is now soft colour blobs.
- The rim light is now a gradient. It used to be a boolean path, which came out polygonal.
- The fluff dots looked like foam and are now soft tufts.
- Marks have a pale halo so they read on dark desktops.

Automated proxy: at 102 x 120 px every pair of expressions differs in at least 150 pixels on every skin. The measured minimum is about 300, for happy against playful.

## Tests

`uv run pytest -q` (Linux, offscreen Qt): **694 passed, 2 skipped** on `p5a-appearance` (the same two macOS-only tests). Before: 625 passed. On the integrated Phase 5 branch, with 5B merged as well: **807 passed, 2 skipped**.

New tests: 69.

- `tests/test_appearance.py` (51, no Qt): schema validation (16 invalid cases), skins, classic unchanged, fallback with warning, no expression in skins, the 12 faces, a difference of at least 3 features between every pair, blend endpoints and mark cross-fade, blender restart from the shown face, frame-to-frame smoothness, the full mapping table, `Pose.eyes` folding, blink profile, deterministic seeded blinking, restart after a long gap, hold, blinking independent of the expression, and that the appearance code imports nothing from `moyena.perception`, `moyena.state` or `moyena.interpretation`. That last one is checked statically on the source and at run time in a clean interpreter, which also confirms no Qt is loaded.
- `tests/test_renderer_appearance.py` (18, Qt offscreen): every skin draws every expression; expressions are distinguishable at normal size; a blink closes the eyes over every expression. One test drives the real paint path, starts a new expression just before the blinker's first blink, and checks that at the blink's peak the expression is still blending while the eyes are shut. Also: the ambient blink clip closes and opens smoothly; the roll turns the body while the eye pixels stay put; switching skin keeps the live layers; icon painting leaves them alone; skin config round trip and fallback; the menu switches and saves the skin; config reaches the renderer; a click shows surprised or playful through the real overlay with the camera off.

Changed existing test: `tests/test_config.py::test_character_table_holds_only_the_characters_own_settings` lists the `[character]` keys, and now includes `skin`. This change is intended. No other existing test was changed.

Camera: every new app-level test asserts the camera stays off. Nothing in this phase reads the camera, screen, app names or keys.

## Benchmarks

Method: `scripts/benchmark_appearance.py`, run once on this branch and once with `PYTHONPATH` pointing at an export of 7fe965e.

- Machine: Linux VM, x86_64, 4 vCPUs, Python 3.11.18, Qt offscreen platform. Other agents were using the same machine, so expect a few percent of noise.
- Paint cost: `CharacterRenderer.paint()` into an offscreen 102 x 120 image, 3000 frames per case after 50 warm-up frames, timed with `perf_counter`.
- Idle CPU and RSS: the real app in a fresh process per skin, camera refused, 3 s warm-up, then 30 s resting. CPU is process CPU time over wall time, as a percentage of one core. Two runs each.

Raw results: `docs/phase5a/measurements/`.

Paint cost per frame, mean (p95), microseconds, at 1x pixels:

| Case | 7fe965e | classic | jelly_mochi | fluffy_puff | cosmic_bubble |
|---|---|---|---|---|---|
| idle (breathing) | 108 (128) | 126 (162) | 260 (316) | 234 (283) | 202 (338) |
| click reaction | 113 (152) | 349 (492) | 469 (684) | 403 (475) | 395 (597) |
| greeting | 103 (129) | 311 (380) | 470 (705) | 407 (461) | 398 (616) |
| break offer | 140 (178) | 374 (536) | 490 (624) | 444 (508) | 393 (454) |
| drag | 86 (110) | 321 (479) | 413 (466) | 410 (649) | 332 (384) |
| roll + all expressions | n/a | 256 (327) | 423 (629) | 393 (472) | 309 (385) |

At 2x pixels (Retina-sized buffer), means: baseline idle 214, click 208. Classic idle 229, click 483. Jelly idle 485, click 735. Fluffy idle 473, click 754. Bubble idle 382, click 648.

Idle app, camera off, 30 s, two runs:

| | CPU % of one core | RSS at end (MB) | Peak RSS (MB) | Frames drawn |
|---|---|---|---|---|
| 7fe965e | 1.42, 1.60 | 73.0 | 77.7 | 792, 779 |
| classic | 2.02, 1.75 | 73.7, 73.8 | 81.3 | 793, 777 |
| jelly_mochi | 2.83, 2.37 | 74.1 | 81.3 | 777, 779 |
| fluffy_puff | 2.53, 2.25 | 74.5, 74.4 | 81.3 | 778, 800 |
| cosmic_bubble | 2.14, 2.15 | 74.4 | 81.3 | 778, 777 |

What this says:

- The resting classic frame costs about 20 µs more than before.
- Any face with a mouth, brows or a mark costs about 3x the old frame, mostly in Qt stroking about 25-30 µs per stroked path.
- The prototypes add about 75-135 µs per idle frame for their layer images.
- Idle CPU rose by about 0.4 points for classic and 0.6-1.1 points for the prototypes.
- Resident memory at the end is 0.7-1.5 MB higher.
- The peak RSS of the benchmark process is 3.6 MB higher for every skin, classic included. I did not find the cause. In a separate startup check, peak RSS after `import moyena.app` was 0.8 MB higher than the baseline.
- The first version cost about 3.7x the baseline for an idle classic frame. Caching brought it down to the numbers above (commit "Cheaper painting").

## Known issues and weak spots

- **Closest pair:** happy against playful. They are distinct (wink, tongue, note mark), but at a glance both read as "pleased".
- **Curious** differs from neutral only by brows, a small mouth, bigger eyes and gaze. It has no mark, so it is the subtlest face at 1x.
- **Annoyed** reads closer to cross than mildly annoyed.
- **Concerned** has a sweat drop, which some people read as nervous rather than gentle concern. The break offer uses this expression.
- **Fluffy puff:** the texture is very soft. The "fluffy" reading comes mostly from the scalloped edge.
- **Cosmic bubble:** the pale body gives a little less contrast around the face than the others.
- **Gloss turns with the roll:** the brief asked for this. It reads as rotation, but it is not how a real highlight behaves, and the gloss can pass over a cheek or eye for a moment.
- **No variation:** the wink is always the right eye, and a click is always surprised then playful.
- **Behaviour changes on classic:**
  - look_around, hop, stretch, fidget, greeting, click, drag and the break offer now show a mouth, brows or marks.
  - Sleeping draws a vector "z z" instead of a font "z", and a small mouth.
  - A blink now has a short close-and-open curve instead of a hard switch.
  - Rimo should see these on screen.
- **Blink rate:** the independent blinker and the ambient blink clip both blink while idle. The blinker postpones itself after a clip blink, but I did not measure the combined blink rate.
- **Sheen mask:** the sheen layer image is masked by the silhouette in body space. That is correct for round shapes and for the puff, whose edge turns too. A future non-round skin with a sheen would need its own mask.
- **Diagnostics:** the panel does not show the current expression or skin yet.
- **Not checked:** the Mac, Retina on real hardware, and how the marks look over busy wallpapers.

## Open questions for Rimo

1. Art direction: which of the three prototypes, if any, is worth turning into final artwork, or should we commission something else? All three are opt-in until you approve one.
2. Should the default face show a small mouth (as the prototypes do), or stay mouthless like the classic pebble?
3. Accent marks (? ! z z, sweat, tear, anger, note, sparkles): keep them, make them smaller, or drop some? They are the main reason the faces read at 120 px.
4. Break offer: is a sweat drop right for "gentle concern", or should it be worried brows only?
5. Click reaction: surprised then playful every time, or alternate between the two?
6. While rolling, should the gloss stay fixed (physically right) and only the texture turn, or turn with the body as now?
7. Which unused expressions (confused, thinking, annoyed, sad) should behaviours ever use? An annoyed or sad face from a work companion may feel wrong. My suggestion is to leave them unused until there is a clear reason.
