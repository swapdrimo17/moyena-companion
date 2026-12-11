# Source of this vendored skill

Status: **proposed for approval** (experimental branch `exp/art-skills` only).
Not approved for the main branch until Rimo signs off.

| | |
|---|---|
| Upstream | https://github.com/LottieFiles/motion-design-skill |
| Path upstream | `skills/motion-design/` (+ repository-root `LICENSE`) |
| Branch | `main` |
| Commit SHA | Not recorded. The GitHub API and github.com were not reachable from the review session (network policy); files were fetched from `raw.githubusercontent.com/LottieFiles/motion-design-skill/main/...`. Pin a commit with `git ls-remote https://github.com/LottieFiles/motion-design-skill main` before approval and compare the blob hashes below. |
| Fetched | 2026-12-11 |
| Licence | MIT (SPDX: `MIT`), Copyright (c) 2025 LottieFiles. The full text is in `LICENSE` next to this file and must stay with the files. The SKILL.md frontmatter also says `license: MIT`. |
| Modified? | No. Every vendored file is byte-for-byte upstream. |

## What was left out, and why

- `reference/export-and-render.md` is **not vendored**. It contains only the
  hand-off to LottieFiles "Creator MCP", a hosted remote MCP server
  (`https://creator.mcp.lottiefiles.com/mcp`) with browser sign-in, plus the
  commands to add it at user scope. Moyena adds no MCP servers and no
  external services. `SKILL.md` (unmodified) still has a short
  "Rendered File Exports (Creator MCP)" section and two links to that file;
  those links are dangling on purpose. **Do not follow that section in this
  repository**: never suggest or add Creator MCP, and never export Lottie,
  GIF or video through a service. Moyena renders everything with QPainter.
- `README.md` (upstream marketing and install instructions) is not vendored.

## What it contains

Markdown only: `SKILL.md`, `director/` (philosophy, Disney principles,
emotion mapping, choreography, personality, context and accessibility),
`patterns/` (entrance/exit, state feedback, ambient, multi-element) and
`reference/` (timing and easing tables, property selection, quality
checklist, troubleshooting). No scripts, no hooks, no MCP configuration, no
package manifests, no fonts or binaries, no network calls.

## How to read it for Moyena

The skill is written for web tools (CSS cubic-bezier values, Framer Motion,
GSAP). Use `.claude/skills/moyena-art-direction/SKILL.md` for the Qt
translation (QEasingCurve names and numbers, the damped-spring settle, no
idle repaint). Two upstream rules do **not** apply as written to Moyena:

- "Always three motion layers — primary + secondary + ambient": Moyena has no
  ambient motion on the bubble. Idle means no repaint.
- Ambient loops (breathing, floating, gradient shift): not on the bubble; the
  character's existing breathing and blinking are the only idle motion.

## File hashes (git blob SHA-1, then the first 16 hex digits of SHA-256)

```
cf29711a87aa93532c1253aa71c8c9815938abe2 9fc2e8685daa09e2 LICENSE
4246c64986636d6ed2ab8ed4a571eaa77b455502 c639050706d07e62 SKILL.md
8b0322efe715247e4e120c561d2023308d2273a2 c81257b56160b9b2 director/choreography.md
97bc36ee57deb70b2c721caaad41b76191a066dd 550e96a1c8c36951 director/context-adaptation.md
b48ea367dca840ec251b4cc36adbdc6df34c243f 7aaa8a065d9940da director/core-philosophy.md
040e1ed776993ea0071388425143e39bc7664d0b 4b6758da6742475c director/decision-framework.md
4e573031d960aaf69aeea9aa42a2d00a1985afcc 39024711890c2684 director/disney-principles.md
3a923b76b405231074881f5f27415a7ec8978fd6 a279e55a3f52a9f5 director/emotion-mapping.md
63e319397123f15169af44e3da904d32fd8a34c9 66a3623b66548694 director/motion-personality.md
c989603d1e8749220e66d7273f349bb69db72b82 d49db19db40425de director/narrative-structure.md
17d6533571b39a1e8a171b6366623bf8df6c1e1b f9cfa00d3325dcea patterns/ambient-continuous.md
4f3dc318565fce5ae410da5c95448bc786d1407f 70b3fc3a8d58ebe5 patterns/entrance-exit.md
68aab1c0ccfd08a535a59bc01b3d39ad4823dc72 46c8da91843c593d patterns/multi-element.md
8efb7209986ee450a11df829c413a943ff156de7 dac86388c2d8fcdf patterns/state-feedback.md
21e8594a4eb360093b22aa3ed3146dbb513618ce 053d830795fc824f reference/property-selection.md
a3d7033f744256e3b6d45468b64a3f19b48ebb6e c11bf193b700d9c9 reference/quality-checklist.md
810de35c9923d8f43ffc37aeef70faebb7e5bbfc e478f3b99c4cac3f reference/timing-easing-tables.md
dbae0ebed28c920893393d9210661c1c4e27bf64 69e5aaeee108231d reference/troubleshooting.md
```
