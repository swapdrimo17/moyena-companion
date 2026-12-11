# Source of this vendored skill

Status: **proposed for approval** (experimental branch `exp/art-skills` only).
Not approved for the main branch until Rimo signs off. Second priority: if
only one vendored skill is accepted, take `motion-design` and leave this out.

| | |
|---|---|
| Upstream | https://github.com/emilkowalski/skills |
| Path upstream | `skills/review-animations/` (+ repository-root `LICENSE`) |
| Branch | `main` |
| Commit SHA | Not recorded. The GitHub API and github.com were not reachable from the review session (network policy); files were fetched from `raw.githubusercontent.com/emilkowalski/skills/main/...`. Pin a commit with `git ls-remote https://github.com/emilkowalski/skills main` before approval and compare the blob hashes below. |
| Fetched | 2026-12-11 |
| Licence | MIT (SPDX: `MIT`), Copyright (c) 2026 Emil Kowalski (repository-root `LICENSE`; the plugin manifest also says `"license": "MIT"`). The full text is in `LICENSE` next to this file and must stay with the files. |
| Modified? | No. Every vendored file is byte-for-byte upstream. |

## What it is

A strict, review-only skill for animation code: ten standards (justified
motion, frequency, easing direction, short UI durations, origin, interruption,
cheap properties, reduced motion, asymmetric timing, cohesion), a findings
table and a Block/Approve verdict. Markdown only: `SKILL.md` and
`STANDARDS.md`. No scripts, hooks, MCP configuration, package manifests or
network calls. Its frontmatter sets `disable-model-invocation: true`, so it
runs only when someone types `/review-animations`; Claude never loads it on
its own.

`STANDARDS.md` links to two external easing-curve websites; nothing fetches
them. The upstream plugin (`/plugin install emil@emilkowalski`) was **not**
used: it would install all 21 skills in the repository, most of them for
React, React Native, browsers and npm libraries.

## How to read it for Moyena

Its examples are CSS, Motion (Framer Motion), Base UI and WAAPI. Moyena is
PySide6 + QPainter. When reviewing Moyena code, keep the ten standards and
the output format, and translate the values with the table in
`.claude/skills/moyena-art-direction/SKILL.md` ("From web motion to Qt"):

- `transform`/`opacity` only → animate a cached pixmap's scale, offset and
  `setOpacity`; never rebuild paths, gradients or text layout per frame.
- `prefers-reduced-motion` → macOS
  `NSWorkspace.accessibilityDisplayShouldReduceMotion`, plus Moyena's calm
  and quiet modes.
- `:hover` gating and `transform-origin` → hit-testing that matches the
  painted shape; scale from the tail tip.
- Springs → a short `QVariantAnimation` with a damped-spring value function
  that stops.

## File hashes (git blob SHA-1, then the first 16 hex digits of SHA-256)

```
57b46f1fd11dc62351ea548104a88aa3f659c11b 4ff5bdb7887ec143 LICENSE
fda7305d2c7b80ee9acc669dc35497fa1015f9a0 2528efb498ee4740 SKILL.md
065db58d4331a93c8efe4ea4e9b5f62b599527dc 2d2c28e9fe98dd55 STANDARDS.md
```
