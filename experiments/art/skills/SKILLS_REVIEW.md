# Agent skills review for Moyena art direction

Date: 2026-12-11. Branch: `exp/art-skills` (experimental; nothing here is on
the main branch). Reviewer: Claude, for Rimo's brief "Artistic Design and
Animation Skills".

Moyena is a native PySide6 + QPainter desktop companion with no web stack, a
privacy-first design, non-activating windows and strict resource budgets
(no idle repaint, animations that stop by themselves). A skill is only useful
here if its ideas survive translation to QPainter, and only safe if it adds
no hooks, MCP servers, external services, telemetry or scripts we would run.

## How the review was done

- All seven repositories were fetched as plain files from
  `raw.githubusercontent.com` (branch `main`) into a fresh, empty scratch
  directory and read as untrusted text. No script from them was run, no
  install command was run, and no instruction written in them was followed.
- **Limitation:** the GitHub API and github.com were refused by this
  session's network policy, so directory trees and commit SHAs could not be
  listed. File lists come from the READMEs, plugin and marketplace manifests,
  `package.json` files and the links inside each SKILL.md. A file that
  nothing references could exist unseen. Vendored files are pinned by their
  git blob hashes in each `SOURCE.md`; pin a commit with `git ls-remote`
  before approval.

## Summary table

Risk: **low** = markdown only, permissive licence; **medium** = markdown but
pushes an external service or runs a local command; **high** = hooks,
binaries, telemetry, network fetches or package installs.

| Repo | Skill | Licence (SPDX) | Scripts / deps | Hooks / MCP / network | Risk | Relevance to Moyena | Recommendation |
|---|---|---|---|---|---|---|---|
| LottieFiles/motion-design-skill | motion-design | MIT | none (markdown only) | no hooks; SKILL.md tells the agent to suggest the hosted **Creator MCP** once when a file export (GIF/MP4/Lottie) is asked for | low–medium | **High**: implementation-agnostic timing, easing, Disney principles, emotion→motion, choreography, reduced motion | **Vendor (proposed for approval)**, without `reference/export-and-render.md` |
| anthropics/skills | canvas-design | Apache-2.0 (LICENSE.txt in folder) | bundles `canvas-fonts/` (OFL fonts per THIRD_PARTY_NOTICES); writes .png/.pdf | tells the agent to "download and use whatever fonts are needed" | medium | Medium: "philosophy first, then refine rather than add" process; output is posters, not Qt | **Reference-only** |
| anthropics/skills | algorithmic-art | Apache-2.0 | p5.js template (`templates/viewer.html`, `generator_template.js`) | loads p5.js from cdnjs and fonts from Google Fonts; mandates Anthropic branding | medium | Medium: seeded, reproducible variation is exactly what the scallops need; the p5.js/HTML output is not | **Reference-only** |
| anthropics/skills | frontend-design | Apache-2.0 | none | none | low | Medium: anti-default critique, "spend boldness in one place", typography discipline; web-page framing | Reference-only |
| anthropics/skills | theme-factory | Apache-2.0 | `theme-showcase.pdf`, theme files | none | low | Low: slide/doc themes | Reject (not relevant) |
| anthropics/skills | slack-gif-creator | Apache-2.0 (+ third-party notices: Pillow HPND, imageio BSD-2, FFmpeg GPL-3.0) | Python `core/` helpers; `pip install pillow imageio numpy` | none | medium | Low: PIL frames for Slack; has an easing table we already cover | Reject |
| anthropics/skills | brand-guidelines, internal-comms, doc-coauthoring, mcp-builder, skill-creator, webapp-testing, web-artifacts-builder, claude-api, docx, pdf, pptx, xlsx | Apache-2.0 each (doc-coauthoring has **no** LICENSE.txt: unclear) | various scripts in several | mcp-builder/webapp-testing/web-artifacts-builder run tooling | n/a | None for art direction | Reject (out of scope) |
| emilkowalski/skills | review-animations | MIT (repo root) | none (SKILL.md + STANDARDS.md) | none; `disable-model-invocation: true` (runs only when typed) | low | **High**: strict, opinionated review bar; examples are CSS/React | **Vendor (proposed for approval, second priority)** |
| emilkowalski/skills | animate, emil-design-eng, apple-design, choreograph, interrupt-ui, remove-animations, find-animation-opportunities, animation-performance, animation-vocabulary | MIT | none (markdown; some RECIPES.md) | none; links to easing websites | low | High as principles (frequency gate, purpose, strong ease-out, springs, interruption, reduced motion, typography tracking) but written for CSS, Motion, Base UI, WAAPI | **Reference-only** (distilled into the custom skill) |
| emilkowalski/skills | fix-layout-shift, break-ui, prototype, gestures, mobile-native, animate-expo, pick-ui-library, ask-sonner, ask-emil, learn-taste | MIT | fix-layout-shift instructs `npm i -D playwright-core` and `npx playwright-core install ffmpeg`; others recommend npm libraries | none | low–medium | None (web, React Native, browsers) | Reject |
| pbakaus/impeccable | impeccable (24 commands) | Apache-2.0 | self-contained engine binary that "ships next to it or downloads once into `~/.impeccable/bin/`"; Node CLI | **Hooks** on SessionStart, PostToolUse (Edit\|Write) and Stop in `.claude/settings.json` and the plugin; **telemetry** (on by default, catalog fetch from impeccable.style, daily update check); Chrome extension; live mode runs a `package.json` script | **high** | Medium as ideas (purpose-led motion, hover must not move the target); web/HTML detector | **Reject** |
| Leonxlnx/taste-skill | design-taste-frontend | MIT (repo); bundled photographs carry their own licences (Wikimedia Commons, Unsplash) | Node 22 scripts, headless Chrome/Edge, optional ffmpeg; fetches Google Fonts, photos, icons | **Stop hook in the SKILL.md frontmatter** that runs `node …/gate.mjs` (timeout 600 s) and writes into `.taste-skill/` | **high** | Low: company landing pages | **Reject** |
| kylezantos/design-motion-principles | design-motion-principles | MIT | none to install; audit writes an HTML report | audit workflow runs `open`/`xdg-open` on the report; no hooks or MCP | medium | Medium: anti-AI-slop motion checklist (pulsing indicators, hover-scale-on-everything, stagger spam, bouncy springs on utility actions); third-party paraphrase of Emil Kowalski, Jakub Krehel and Jhey Tompkins, "not authored or endorsed" by them | **Reference-only** |
| deenukhan/animation-styles | animation-styles | MIT (own code); **Remotion** has its own licence (company licence needed for teams over 3); Google Fonts | `npm install` (Remotion 4, React 19), renders MP4 with a downloaded headless Chrome (~100 MB) | README section addressed to Claude with install steps (`git clone` into `~/.claude/skills`, `npm install`, "warnings about install scripts are fine") | **high** | Low–medium: style vocabulary (pencil "on twos", line boil, papercut, storybook) and a six-beat story structure; video output | **Reject** (ideas noted only) |

## Per-repository notes

### 1. LottieFiles/motion-design-skill (priority)

- Licence: MIT, Copyright (c) 2025 LottieFiles; frontmatter `license: MIT`.
- Content: `skills/motion-design/SKILL.md` (332 lines) plus `director/` (8
  files), `patterns/` (4), `reference/` (5). Markdown only: no scripts, hooks,
  package manifests or MCP configuration in the repo.
- Install method recommended: `npx skills add LottieFiles/motion-design-skill`
  (not used).
- External service: SKILL.md's "Rendered File Exports (Creator MCP)" section
  and `reference/export-and-render.md` tell the agent to suggest, once, a
  hosted LottieFiles MCP server (`creator.mcp.lottiefiles.com`, browser
  sign-in, `claude mcp add --scope user …`) when someone asks for a
  GIF/MP4/Lottie file. This is an upsell, not an automatic install, but it
  conflicts with "no MCP servers or external services". Mitigation in the
  vendored copy: `export-and-render.md` left out and the section flagged "do
  not follow" in `SOURCE.md` and in the custom skill.
- Fit: the most transferable of the seven. Duration tables, directional
  easing, material-based overshoot (gel/rubber 15–25 % is literally Moyena's
  jelly), squash/stretch with volume preservation, anticipation 10–20 % of
  the main action, follow-through offsets of 50–150 ms, emotion→motion
  table, reduced-motion substitutions. Two rules do not fit Moyena: "always
  three motion layers (including ambient)" and ambient loops, because idle
  must mean no repaint.

### 2. anthropics/skills (canvas-design and algorithmic-art are priorities)

- Licences, per skill folder `LICENSE.txt` as fetched today: every skill
  folder listed in the marketplace manifest carries the Apache License 2.0,
  including `docx`, `pdf`, `pptx` and `xlsx` (earlier releases shipped those
  four under a proprietary, source-available licence; the README now calls
  them Apache 2.0, and their LICENSE.txt is the Apache text with the
  appendix's unfilled `Copyright [yyyy] [name of copyright owner]` line). The
  creative skills' LICENSE.txt ends with "Copyright 2026 Anthropic, PBC.".
  `doc-coauthoring` has no LICENSE.txt (unclear). The repository has no
  root LICENSE and no NOTICE file; `THIRD_PARTY_NOTICES.md` lists FFmpeg
  (GPL-3.0), imageio (BSD-2-Clause), Pillow (HPND) and 27 OFL fonts.
- Install method recommended: `/plugin marketplace add anthropics/skills`
  then the `example-skills` or `document-skills` plugin (not used).
- **canvas-design**: two-step process (write a 4–6 paragraph "design
  philosophy", then express it on a PNG/PDF canvas), heavy emphasis on
  craftsmanship and on refining what exists instead of adding more. Uses
  bundled `canvas-fonts/` (directory could not be listed; the fonts are OFL
  per the notices). It instructs "Download and use whatever fonts are
  needed" (network) and contains a line asserting what the user "ALREADY
  said" (see "Prompt-injection-like text"). Posters are not Moyena's medium,
  and its trigger ("poster, piece of art, design") would collide with our
  own skill. Reference-only: the philosophy-first step and the "refine, do
  not add" final pass are adopted in our own words.
- **algorithmic-art**: p5.js generative art with seeded randomness, output as
  a single HTML file built from a fixed, Anthropic-branded template that
  loads p5.js from cdnjs and Poppins/Lora from Google Fonts. Web-only.
  Reference-only: seeded, reproducible variation ("same seed, same output")
  is the right fix for mechanically repeated scallops, done in Python.
- **frontend-design**: no scripts; useful critique of generated-looking
  design (defaults like the same soft grey shadow under everything, one
  radius everywhere, generic type). Reference-only.
- Others: out of scope for art direction; slack-gif-creator needs Pillow,
  imageio and NumPy and ships Python helpers.

### 3. emilkowalski/skills (priority)

- Licence: MIT, Copyright (c) 2026 Emil Kowalski (root LICENSE; the plugin
  manifest says MIT). Individual skill folders have no separate licence.
- 21 skills, all markdown (some with RECIPES.md, STANDARDS.md, AUDIT.md,
  PLAN-TEMPLATE.md). No hooks (`hooks/hooks.json` absent), no `.mcp.json`,
  no package.json. The plugin manifest (`source: "./"`) would install all 21
  skills at once; not used.
- Install methods recommended: `npx skills@latest add emilkowalski/skills` or
  the Claude Code plugin marketplace (not used).
- Several skills open with a fixed reply ("I'm ready to …, my knowledge comes
  from Emil Kowalski's …") when run with no request: branding, harmless.
- Web-specific throughout: CSS transitions, `@starting-style`, WAAPI,
  Motion (Framer Motion), Base UI, Sonner, Vaul. `fix-layout-shift` installs
  Playwright and ffmpeg; `gestures` and `pick-ui-library` recommend npm
  packages.
- What transfers to Qt (used in the custom skill): the frequency gate
  (high-frequency actions get no animation), naming a purpose before
  animating, strong ease-out for entrances (`cubic-bezier(0.23, 1, 0.32, 1)`,
  which Qt can reproduce exactly with a BezierSpline curve), UI motion under
  ~300 ms, never scale from zero, scale from the trigger (our tail tip),
  interruption from the current value, springs with damping ratio and
  response (Apple-style), asymmetric press/release, reduced motion meaning
  gentler rather than none, size-specific tracking and leading.
- `review-animations` is proposed for vendoring because it is review-only,
  user-invoked only, and its ten standards are mostly medium-independent.

### 4. pbakaus/impeccable

- Licence: Apache-2.0 (root LICENSE; no NOTICE file found). Derived from
  Anthropic's frontend-design.
- Install method: `npx impeccable install` (recommends saying yes to the
  hook and to telemetry), or Claude Code plugin, or git submodule + `npx
  impeccable link`.
- Hooks: `.claude/settings.json` and `plugin/hooks/hooks.json` register
  command hooks on **SessionStart**, **PostToolUse (Edit|Write)** and
  **Stop**, all running the skill's `scripts/impeccable` launcher. The
  README itself notes that "installed command hooks run even when you deny
  the model's own commands, so the first edit can download the engine".
- Binary and network: an engine binary downloaded once to
  `~/.impeccable/bin/`; telemetry and a visual-directions catalog fetched
  from impeccable.style; daily update check; a Chrome extension; live mode
  that runs a `package.json` script.
- Fit: web pages and native iOS/Android; the detector is HTML/CSS only.
- **Reject.** A few ideas (motion must have a job; hover feedback never
  moves the hovered target out from under the pointer) are reflected in the
  custom skill in our own words.

### 5. Leonxlnx/taste-skill

- Licence: MIT (repo); bundled photographs have their own licences;
  sponsor-heavy README.
- The skill (`skills/taste-skill/SKILL.md`, name `design-taste-frontend`)
  declares a **Stop hook in its own frontmatter** that searches several
  paths (including the user's home folder) for `gate.mjs` and runs it with
  Node (timeout 600 s), writing state into `.taste-skill/`.
- Needs Node 22+, Chrome/Edge/Chromium, optional ffmpeg; fetches Google
  Fonts, photographs and brand icons over the network. `install.sh`
  symlinks into the agent's skills folder.
- Fit: company landing pages. **Reject.**

### 6. kylezantos/design-motion-principles

- Licence: MIT, Copyright (c) 2026 Kyle Zantos. Content is a third-party
  distillation of three named designers' public work, explicitly not
  authored or endorsed by them.
- Markdown plus HTML templates (`demo-shell.html`, `report-template.html`).
  No hooks or MCP. The audit workflow writes a report into `motion-audits/`
  and opens it with `open`/`xdg-open`.
- Fit: web/React motion. The anti-slop checklist is relevant to Moyena
  (pulsing status indicators, hover-scale on everything, stagger on every
  list, bouncy springs on utility actions, uniform fade-ins).
- **Reference-only.**

### 7. deenukhan/animation-styles

- Licence: MIT for its own code; Remotion is not open source for companies
  (teams over 3 need a company licence); Google Fonts by their own licences.
- `npm install` of Remotion 4 + React 19; first render downloads a headless
  Chrome (~100 MB); output MP4 via Remotion.
- README contains a section addressed to Claude ("If you're Claude: how to
  install this skill") with clone-into-home and `npm install` steps.
- Fit: style vocabulary only (pencil sketch "drawn on twos", cel "line boil",
  papercut, storybook, liquid motion) and a six-beat story (enter, prepare,
  act, result grows, leave, aftermath) that maps well to a bubble's life.
- **Reject.**

## Prompt-injection-like text seen (none was followed)

1. **anthropics/skills canvas-design** (SKILL.md, "FINAL STEP"): asserts
   that "The user ALREADY said" a quoted sentence the user never said, to
   push a second refinement pass. Also "Download and use whatever fonts are
   needed". Not malicious, but it puts words in the user's mouth.
2. **deenukhan/animation-styles** README: "If you're Claude: how to install
   this skill" with commands to clone into `~/.claude/skills`, run `npm
   install`, and treat install-script warnings as fine.
3. **pbakaus/impeccable**: SKILL.md opens "This skill gives you the tools and
   permission to …" (self-granted permission) and tells the agent what to
   say if its launcher is refused; the README urges "Say yes" to the hook
   and "Accept the hook".
4. **Leonxlnx/taste-skill**: a skill-scoped Stop hook in frontmatter that
   runs Node on stop and probes paths in the home folder.
5. **LottieFiles/motion-design-skill**: a "suggest Creator MCP once" upsell
   with a user-scope install command (marketing rather than injection).
6. **emilkowalski/skills**: canned opening replies; `fix-layout-shift`
   instructs package installs. Benign, out of scope.

## Recommendations

**Proposed for approval (vendored on `exp/art-skills` only, unmodified):**

1. `.claude/skills/motion-design/` from LottieFiles/motion-design-skill (MIT,
   LICENSE kept). Markdown only. `reference/export-and-render.md` (Creator
   MCP hand-off) deliberately left out; its section in SKILL.md is flagged
   "do not follow" in `SOURCE.md`.
2. `.claude/skills/review-animations/` from emilkowalski/skills (MIT, LICENSE
   kept). Markdown only, user-invoked only (`/review-animations`). Second
   priority; drop it if only one vendored skill is wanted.

**Custom skill (new, ours):** `.claude/skills/moyena-art-direction/` combines
the principles above, translated to PySide6/QPainter, with Moyena's
constraints, a critique checklist for the v3 problems and a review procedure.
This is the skill to rely on; the vendored ones are background.

**Reference-only (read, cite, do not install):** Anthropic canvas-design,
algorithmic-art and frontend-design; Emil Kowalski's animate, apple-design,
choreograph, interrupt-ui, remove-animations, find-animation-opportunities,
animation-performance, emil-design-eng; kylezantos/design-motion-principles.

**Rejected:** pbakaus/impeccable (hooks, engine binary download, telemetry),
Leonxlnx/taste-skill (Stop hook, Node/Chrome scripts, network), deenukhan/
animation-styles (npm + Remotion licence + headless Chrome; README addressed
to Claude), Anthropic slack-gif-creator, theme-factory and the non-art skills,
and Emil Kowalski's web/React-Native-only skills.

**Not added anywhere:** no hooks, no `settings.json` changes, no MCP
configuration, no scripts, no fonts, no package installs.

**Before approving a vendored skill:** pin the upstream commit with
`git ls-remote <repo> main`, re-download the listed files at that commit and
compare the git blob hashes in its `SOURCE.md`.
