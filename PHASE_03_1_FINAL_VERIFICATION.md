# Phase 3.1 final verification

Branch `feat/phase-03-human-state`, verified at commit **`a1cb06f`** on both machines. Phase 3 is not merged. Phase 4 is not started. Nothing about fatigue, frame rate, presence dwell or the other approved decisions was changed.

## 1. Result

| Question | Answer |
|---|---|
| Does the 7.9 s freeze happen on a Mac that is not swapping? | No. It did not happen in 33 minutes of camera time over four runs. The worst UI tick was 109 ms and the worst inference 166 ms. |
| Does the 4.68 s release on pause happen? | No. 18 timed pause releases: 87 ms or less in the short runs, 216 ms at most in the long one. |
| Is the app stable for 30 minutes with the camera on? | Yes. 53,958 frames captured, 53,956 processed, 1 dropped. No UI stall over 250 ms, and no growth in memory. |
| Does the intermittent test failure reproduce? | No. 20 full runs at `a1cb06f` (10 on the Mac, 10 on Linux, half of each under CPU load) all passed. It is unresolved, not fixed. |
| Were credentials exposed? | No. Section 5. |

**Merge recommendation: ready to merge after ChatGPT's approval.** Two items stay open as known issues, not blockers: the cause of the earlier freeze is not proven (section 3), and the intermittent failure has not been identified (section 4).

## 2. Clean-machine conditions

- MacBook Air M3, 8 cores (4 performance, 4 efficiency), 8 GB of RAM, macOS 26.0.1, Python 3.11.18.
- Freshly restarted. Before the first benchmark: **swap 3 MB, 54% of memory free, 2 foreground apps.** For comparison, the previous runs had about 10 GB of swap in use and roughly 60 MB free.
- After the restart, iCloud, OneDrive and Spotlight drove the load average to 45. I waited until it fell to about 5 before starting, and they were still active in the background during benchmarks 1–3.
- Rimo started the benchmarks from Terminal, in front of the camera. An earlier attempt launched from the Claude app was refused the camera by macOS (that app has no camera permission). Its files were set aside and are not counted.

Memory during the runs, as each benchmark recorded it:

| Run | Swap at start → end | Free memory start → end |
|---|---|---|
| Benchmark 1 | 3 → 3 MB | 54% → 43% |
| Benchmark 2 | 3 → 3 MB | 46% → 41% |
| Benchmark 3 | 3 → 3 MB | 45% → 43% |
| 30 min stability | 3 → 243 MB | 45% → 32% |

## 3. Benchmarks: before and after

"Before" is the Phase 3.1 run of 8 December (20:39), on the swapping Mac. "After" gives the three 60 s runs and then the 30 min run.

| Measure | Before | Benchmarks 1 / 2 / 3 | 30 min run |
|---|---|---|---|
| Frames processed per second | 14.5 | 29.9 / 29.9 / 29.9 | 30.0 |
| Inference mean / p95 / max (ms) | 26.6 / 35.9 / **7965** | 7.6 / 9.1 / 42 · 7.6 / 9.0 / 25 · 7.8 / 9.9 / 17 | 9.5 / 11.0 / 166 |
| Capture to result, max (ms) | 8277 | 43 / 25 / 18 | 181 |
| Inference calls over 250 ms | at least 1 | 0 / 0 / 0 | 0 |
| Frames captured / processed / dropped | 1144 / 1022 / 103 | ~1800 / same / 0 in each | 53,958 / 53,956 / 1 |
| UI lag, camera on: mean / max (ms) | 7.2 / **7883** | 0.6 / 88 · 0.6 / 96 · 0.3 / 109 | 0.2 / 107 |
| UI ticks over 50 ms | 38 | 2 / 2 / 2 | 7 of 179,736 |
| UI stalls over 250 ms | at least 1 | 0 / 0 / 0 | 0 |
| UI lag, camera off, max (ms) | 51 | 2.4 / 2.6 / 3.1 | 3.0 |
| Release on pause (ms), mean / max | **4675** (one sample) | 74 / 87 · 81 / 87 · 80 / 87 (5 each) | 148 / 216 (3) |
| Release on hide (ms) | 95 | 82 / 87 / 84 | 89 |
| 10 on/off cycles: disable call blocks the UI, max (ms) | 8.5 | ≤ 0.15 | ≤ 0.15 |
| 10 on/off cycles: disable to confirmed release, mean / max (ms) | 134 / 195 | 80 / 86 · 81 / 87 · 78 / 87 | 130 / 144 |
| 10 on/off cycles: UI lag max (ms) | 121 | 4.7 / 2.8 / 3.7 | 6.3 |
| Enable to first frame (s) | 2.22 | 1.79 / 1.67 / 1.70 | 1.71 |
| CPU, camera off / on (% of one core) | 5.9 / 34.8 | 4.2 / 34.6 · 3.8 / 34.1 · 4.2 / 35.0 | 4.4 / 36.7 |
| Shutdown (s), threads left | 0.13, none | 0.09 / 0.10 / 0.10, none | 0.11, none |
| Network sockets | none | none | none |

Points I want to make explicit:

- **Same CPU, twice the work.** CPU with the camera on is about the same as before (35%), but the app now processes 30 frames a second instead of 14.5, and each inference takes 7.6 ms instead of 26.6 ms. The earlier numbers were slowed by the machine, not by the app.
- **The camera itself delivered 30 fps this time**, against 22–23 fps in the earlier runs. I don't know why; low light (which lengthens exposure) and system load are both possible. The frame-rate decision does not depend on it: the default processes every frame the camera delivers.
- **Pause release.** The new per-worker timing shows the capture thread accounts for almost all of it (it leaves 52–212 ms after the stop request; the inference thread leaves in 1–21 ms). So the release time is the camera driver letting go, not inference.
- **The long run was slower to release** (up to 216 ms, against 87 ms in the short runs), and on/off cycles went from about 80 ms to 130 ms. By then system swap had risen to 243 MB. Still far below the 5 s deadline, and every release was confirmed.

**Memory over 30 minutes.** Resident memory rose to 418 MB early, then stayed between about 100 and 200 MB. It dropped by more than 50 MB six times and ended at 98 MB. Meanwhile system swap rose from 3 to 243 MB. I read that as macOS compressing or paging out the app's idle pages, not as a leak: a leak would grow, and this shrank. Peak memory is 420–431 MB against 253 MB before. The earlier run was processing half as many frames on a machine that was taking pages away, so the two peaks are not comparable.

**What caused the 7.9 s freeze?** The brief says not to assume paging without evidence, so here is what the evidence does and does not show:

- It **supports** a memory explanation. The freeze, the 4.68 s release, the 293 ms late timer and the slow test runs all happened while the Mac had about 10 GB of swap in use. None of them happened with swap near zero.
- It **does not prove** one. I never reproduced the freeze, so I have no stall to line up with paging counters. The new benchmark can now do that: it timestamps every stall and records paging around it, plus the script's own screenshot and `lsof` work. But on a healthy machine there was nothing to catch.
- **Other differences between the runs**, so the comparison is not clean: the camera delivered 30 fps instead of 22, and background sync was running this time.

Conclusion: **the freeze does not occur under normal memory conditions. Its cause is not confirmed.** If it is seen again, the benchmark JSON will now say when it happened and what the system was doing.

## 4. Test stability

All runs at commit `a1cb06f`, 247 tests, pytest 9.2.0, no retry or rerun plugin. Every run was saved with `-v -rfE` and JUnit XML, so a failure would have its test name and traceback.

| Machine | Condition | Runs | Result | Duration |
|---|---|---|---|---|
| Mac M3 | normal | 5 | 247 passed ×5 | 42.5–43.8 s |
| Mac M3 | 6 busy processes on 8 cores (load average 20–34) | 5 | 247 passed ×5 | 44.0–45.3 s |
| Linux container | normal | 5 | 247 passed ×5 | 59–62 s |
| Linux container | 3 busy processes on 4 cores | 5 | 247 passed ×5 | 58–64 s |

Ruff and strict mypy are clean on both machines (81 files).

**The intermittent failure.** It has been seen twice in total: once on the Mac on 8 December, while it was swapping heavily, and once on Linux at commit `a87595f`. Neither time was the output kept with test names. That gap is closed now: every run keeps full logs. It did not occur in these 20 runs, nor in the 15 earlier Linux runs after it last appeared. Two failures in about 70 full runs since Phase 3.1 began is consistent with a timing-sensitive test, and both failing runs were slower than usual. That is a hypothesis. No test was retried, skipped or loosened to get these results.

## 5. Privacy audit of the accidental commit

**What happened.** Commit `6cffd41` added `PROGRESS_SUMMARY.md` to the public branch. Commit `28ea1e6`, pushed minutes later, removed it. The file is still readable in the branch history, which was not rewritten.

**What the file contains.** I checked it line by line and with pattern searches:

| Category | Found? |
|---|---|
| Credentials, API keys, passwords | No |
| Authentication tokens (GitHub, cloud, chat or API key formats) | No |
| Email addresses | No |
| Absolute local paths (`/Users/<name>/…`) | No |
| Home-relative paths | Yes: the project folder and the location of a stray archive and the measurements folder, written relative to `~` |
| Personal identifiers | The product owner's first-name display name, which is already in every public report |
| Private measurement data | Aggregate eye-opening values from Phase 2.1 (typical open, keyboard and closed levels). The same values are already public in `PHASE_02_1_REPORT.md` and `docs/phase2_1/`. No per-frame data. |
| Machine-specific information | RAM size and swap use during testing (also in the public Phase 3.1 report), and a note that the home folder is a Git repository with no remote (also in the public Phase 1 report) |

**Assessment.** Nothing in it needs revoking. Everything in it was already public elsewhere in the repository. The exposure added no new information, but it was still a process failure: personal notes do not belong in a public repository.

**Related finding, not new.** I searched the whole history for absolute home paths. The only hit is the known one in `PHASE_01_REPORT.md` (added in Phase 1, removed later, recorded as an open item since Phase 2.1). It contains the macOS account name. Removing it from history would mean rewriting public history, which needs Rimo's explicit approval. I have not done it.

**Safeguards added (`870dc69`):**

- `.gitignore` now excludes `PROGRESS_SUMMARY.md` and `*.local.md`.
- `.githooks/pre-commit` refuses private files (the progress summary, traces, measurements, private and recording folders, model bundles) and any added line with an absolute home-folder path. It is enabled per clone with `git config core.hooksPath .githooks`, and is now enabled on Rimo's Mac and in my checkout. I tested it: it refused a forced commit of the progress summary.
- `tests/test_repository_hygiene.py` runs with every test suite and fails if any private file is tracked, if the progress summary is not ignored, or if any tracked text file contains an absolute home path. This protects clones that never enabled the hook.

The personal progress summary is updated in the project files, outside the repository.

## 6. Remaining limitations

- The intermittent test failure is unidentified (section 4).
- The cause of the earlier freeze is not confirmed (section 3).
- Release times roughly double after 30 minutes as system swap grows. They stay under 250 ms.
- The camera's own delivery rate varied between sessions (22–23 fps, then 30 fps), for reasons not established.
- Still not tested with real conditions: prescription glasses, more than one person, genuine low light, a covered camera, and sleep while the screen is unlocked.
- Every fatigue and presence comparison in Phase 3.1 is synthetic.
- An absolute home path with the macOS account name remains in the public history of `PHASE_01_REPORT.md`.

## 7. Commits since the Phase 3.1 report

```
a1cb06f Benchmark: locate stalls in time against paging and the script's own work; time repeated pause releases per worker
870dc69 Guard the public repository against personal files
28ea1e6 Keep the progress summary out of the public repository
6cffd41 Phase 3.1 report with Mac results; progress summary
```

This report is committed after them. Raw Mac logs and benchmark JSON files stay in the ignored `measurements/phase31-final/` folder on the Mac; the numbers above are copied from them.

## 8. Recommendation

Merge `feat/phase-03-human-state` into `main` with `--no-ff` once ChatGPT approves. The reliability checks the brief named all pass on a healthy machine at one commit, on both platforms. The two open items are tracked with better instruments than before, and neither has a reproduction to act on.

Before Phase 4, decide whether to rewrite history to remove the old absolute path in `PHASE_01_REPORT.md`. It would be a force-push to `main`, so it is Rimo's decision.
