# Phase 4 (main) vs Phase 5 branch: Linux benchmark

Run on 9 December 2026 in the Linux cloud container, offscreen Qt, no swap,
load average under 0.4 at every run start. Same script for both sides
(`scripts/benchmark_phase4_final.py run --seconds 30 --quiet-seconds 20
--switches 10 --cycles 5 --settle 10`), three runs each, alternating
P4, P5, P4, P5 ...

- P4: `main` at 5937369 (Phase 4 merged).
- P5: `feat/phase-05-expressive-intelligence` at ebb9cbb (5A + 5B + 5C).
  Default settings, so the skin is `classic` and movement is off.

Values are the median with the [min-max] of three runs. Raw JSON and logs
are outside the repository (project files,
`moyena-phase5/benchmarks/linux-p4-vs-p5/`).

| Metric | P4 | P5 |
|---|---|---|
| idle CPU % | 1.69 [1.59-1.81] | 1.59 [1.33-1.78] |
| animation CPU % | 2.56 [2.42-2.69] | **4.07 [3.95-4.30]** |
| paused CPU % | 0.24 [0.22-0.28] | 0.27 [0.22-0.30] |
| hidden CPU % | 0.17 [0.16-0.20] | 0.19 [0.18-0.21] |
| animation paint mean ms | 0.21 [0.21-0.22] | **0.50 [0.49-0.52]** |
| idle paint mean ms | 0.30 [0.28-0.31] | 0.33 [0.29-0.37] |
| RSS after start MB | 70.19 [69.84-70.80] | 71.06 [71.02-71.09] |
| anon memory after start MB | 32.66 [32.29-33.41] | 33.41 [33.39-33.45] |
| peak RSS MB | 80.84 [78.54-85.33] | 76.57 [76.54-76.61] |
| modules after start | 329 | 336 |
| animation fps | 56.98 | 56.99 |
| animation frames > 1.5x interval | 26.33 | 25.00 |
| selection mean us (whole run) | 69.9 | 66.8 |
| switch -> arrive clip mean us | 299 | 292 |
| switch -> first frame mean ms | 18.02 | 17.92 |
| paused / hidden frame wake-ups | 0 / 0 | 0 / 0 |
| threads, fds, QTimers after shutdown | 4, 5, 0 | 4, 5, 0 |

## Findings

1. **Animation CPU is up about 1.5 points (+59 %).** The cause is paint
   time: 0.21 ms to 0.50 ms per frame while animating, from the expression
   and blink layers drawn on every frame. Idle CPU did not change. At 60 fps
   on the Mac (where Phase 4 animation measured 8.6 to 9.2 %) a similar
   relative increase would be noticeable. This has not been measured on the
   Mac. Caching the face layer per expression and blend step is the obvious
   fix; it was not attempted in this round.
2. **Memory.** RSS after start is up 0.9 MB, matching the 7 extra modules
   (the `appearance` package and the skin painter) and 0.75 MB more
   anonymous memory. Peak RSS is lower on P5 (76.6 MB against 78.5 to 85.3 MB);
   I have not found why, and P4's spread is wide, so I would not count it
   as a saving. No growth
   across 5 pause/hide/show cycles on either side (under 0.1 MB).
3. **Idle frame rate looks higher on P5 (26 vs 24 fps). This is not a
   scheduling change.** Each P5 idle window held 99 to 127 frames at the
   active interval (17 ms), which is one hop. None of the P4 idle windows
   held a hop. A 60-second trace of each build showed both hopping at the
   same 17 ms interval (P4 at 43 s, P5 at 37 s); whether a hop falls inside
   the 30-second window is chance. Idle CPU was not higher despite the hop.
4. **Latency, wake-ups and cleanup are unchanged.** Arrival, ambient
   selection and first frame after a switch are within noise. Paused and
   hidden still use no frame timer. Threads, file descriptors and timers
   return to the same values after shutdown.

Not covered: the non-classic skins (5A's own benchmark measured those), the
movement path (5B's benchmark), and any Mac numbers.
