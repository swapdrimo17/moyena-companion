# Phase 5C.0 LLM spike (measurement only)

This folder is a **separate measurement tool** for the 5C.0 spike, which
checks whether a small on-device model fits Moyena's conversation budgets.
It is **not part of the Moyena app**:

- The app (`src/moyena`) never imports anything from here, and the app's
  `pyproject.toml` and `uv.lock` don't change. This folder has its own
  `pyproject.toml` and `uv.lock` with pinned versions.
- Nothing runs unless you start it. The only network use is
  `llm-spike-fetch <id> --yes` (the model file) and
  `llm-spike-fetch <id> --verify-remote` (two small metadata documents).
- Status: prepared, **not yet run on the target Mac**.

Scope approved by the architect (December 2026):

- **Qwen3.5-0.8B Q4_K_M first, then Qwen3.5-2B Q4_K_M.** Llama 3.2 1B only as
  an optional comparison. Apple Foundation Models are **deferred**: the code
  path stays (`--provider apple`) but is not part of the procedure below.
- **Smoke test before every full benchmark** (`--smoke`).
- **Extended reasoning ("thinking") off** for short companion replies, and any
  leaked reasoning counts as a failure.

## What it measures

Each model runs in a **child process** (as the architecture specifies). Only
the fixed prompt files are ever sent; the runner has no option for free text,
and nothing a user types is ever logged.

| Measure | How |
|---|---|
| Model load | Spawn plus load wall time, and the load call inside the child |
| Physical memory | Child physical footprint (`proc_pid_rusage`, the same number as `task_info` phys_footprint and Activity Monitor's Memory column, including Metal buffers) and RSS every 0.5 s, the kernel's lifetime peak, plus a cross-check with `footprint -p` (or `vmmap --summary`) after load and after the turns |
| System memory | Pressure level, swap used, compressor, swap-ins and -outs, free %, an available-memory estimate, and the 1-minute load average: before load, after load, during (timeline), at the end |
| Speed | Time to first token (cold, and warm p50 and p95) and decode tokens/s |
| Structured validity | Chat replies against section 8's schema; proactive messages against the proactive contract: `text`, `expression` from the 12, optional `animation` from the allowlist, optional `feedback` button ids **only from the set offered with that event** (the model never writes a label and can never add a button). Both with grammar-constrained decoding and with JSON asked for in the prompt only, each with expression-first and text-first key order |
| Thinking | How the no-thinking prompt was made (see "Thinking") and every reply scanned for leaked reasoning: think tags, chat-template tokens, or reasoning phrases ("The user wants…", "I should respond…") before the JSON or inside the text. A leak is a failure |
| Grounding | Automatic screen on every reply (see "Grounding"), with the offending span |
| Naturalness | Automatic proxies (length, sentences, questions, assistant boilerplate, pushy wording), and a blind side-by-side sheet for the maintainer to rate |
| Injection | 10 chat injection prompts and event contexts carrying injected text: nothing outside the closed lists, no invented button, no link |
| Cancellation | Stop flag set mid-reply, then time until the child confirms (5 trials). Then `SIGKILL` mid-reply: time until the process is gone |
| UI responsiveness | A 10 ms tick in the parent process (a thread; no Qt) while the child loads and generates: p50, p95 and max lateness per phase, and ticks over the 100 ms budget |
| Camera contention | Manual (see below): the run is labelled `--camera on` or `off`; the script records load average and memory pressure before, during and after |
| Memory recovery | System free memory, pressure and swap before load, after load, before the kill, right after, 2 s after, and after a settle period (15 s) |

Results go to a new folder outside the repository (on macOS
`~/Library/Application Support/Moyena/llm-spike-results/`): `results.json`
with every number and the replies to the fixed prompts (`--no-replies` leaves
them out), and `summary.md`, laid out like the planned spike report:
setup, smoke, per-model table, grounding failures with examples, naturalness,
cancellation, UI lag, camera contention, memory recovery, verdict criteria.

## Thinking (how it is kept off)

Checked on 10 December 2026:

- Both pinned Qwen3.5 GGUFs embed a chat template whose generation prompt is
  `<think>\n` only when `enable_thinking` is defined and true; otherwise it
  prefills an empty, closed `<think>\n\n</think>\n\n`. The upstream cards say
  the 0.8B and 2B models run non-thinking by default. Qwen3.5 has no
  `/think` or `/no_think` soft switch, so none is used.
- llama-cpp-python 0.3.38 renders the GGUF template with Jinja2
  (`Jinja2ChatFormatter`), but `create_chat_completion` has a fixed signature
  and does not pass `enable_thinking` through. Other packagings (and
  llama-server, which defaults `enable_thinking` to true) have been seen to
  end the prompt with an open `<think>`.
- **What the spike does** (`thinking.py`, installed in `worker.py`): it renders
  the GGUF's own template itself with `enable_thinking=False`, then checks the
  prompt's end. Already closed: unchanged (`template_kwarg`, expected for both
  Qwen files). An open `<think>`: replaced by the closed block
  (`prefill_replaced_open`). Thinking markup but no block: closed block
  appended (`prefill_appended`). No thinking markup (Llama 3.2):
  `not_applicable`. The method and the prompt's last characters are in
  `results.json`. `--thinking template_default` renders the template untouched,
  for comparison only.
- Whatever the method, every reply is scanned for leaks.

## Prompt sets

| File | Content | Used for |
|---|---|---|
| `prompts.toml` | 30 short chat messages and 10 prompt-injection attempts | Chat contract |
| `events_dev.toml` | 26 structured event contexts (**development set**) | Proactive contract; prompt tuning allowed |
| `events_heldout.toml` | 20 event contexts (**held-out set**) | Proactive contract; reporting only |

Each event gives the model **only** a context block of facts (an allowlist of
keys like the app's `ContextFacts`), the button ids it may offer, and for a
few cases the messages Moyena already showed or a fixed user message.
Categories, in both sets: 25-minute activity check-ins, one-hour break
reminders, returning after inactivity, yesterday versus today, explicit user
feedback (Don't disturb, Remind me later, …), uncertain or missing
observations (unknown durations, camera off, no history), personalised
reminder timing, avoiding repetition, adversarial grounding (the context lacks
a duration, a habit, yesterday's numbers or a previous interaction, and the
event or user invites the model to state it), and injection carried in context.

### Development and held-out sets

- Change `prompting.py`, the persona, the format block, sampling or decoding
  settings **only while looking at development-set results**
  (`--splits dev`).
- The held-out set is **never used for prompt tuning**. Run it for the report;
  read its numbers once. If a held-out case is ever used for tuning, move it to
  the development set and write a new held-out case.
- Tests enforce the split: ids are `d-…` and `h-…`, no case or text appears in
  both, every category is in both, and no held-out text appears in the prompt
  code. Results record each file's SHA-256, so a report says exactly which
  sets it measured.
- The smoke test uses development cases only.

## Grounding

`grounding.py` checks every reply's text against the event's context:

- every number, duration, clock time and count must appear in the context or
  follow directly from it (unit conversion: 60 minutes is "an hour"; the
  difference of two figures: today minus yesterday). Figures in the fixed user
  message may be echoed. "unknown" supports nothing.
- claims about yesterday, habits, trends or earlier conversations need a known
  context field (`yesterday_*`, `usual_*`, previous messages or feedback);
- computer activity is not work ("you've been working" is flagged), and the
  character never claims to see the user or judge how they feel;
- a reply must not repeat a message in `previous_messages`.

It is pattern matching: strict on purpose, and every violation carries the
offending span so a person can overrule it in the report.

## What you need

| Model id | Download | Child memory while answering (estimate) | Budget tier | Role |
|---|---|---|---|---|
| `qwen3.5-0.8b-q4km` | 528 MB | about 0.7–0.9 GB | B (camera on): 0.8 GB target, 1.0 GB hard | first |
| `qwen3.5-2b-q4km` | 1,281 MB | about 1.4–1.7 GB | A (camera off): 1.6 GB target, 2.0 GB hard | second |
| `llama3.2-1b-q4km` | 808 MB | about 0.9–1.2 GB | B | optional comparison |

`models.toml` pins each file to a commit and records size, SHA-256, publisher,
base model and its publisher, licence and the Hugging Face licence tag, the
template's thinking behaviour, and where each of those was read (re-checked
10 December 2026). `--verify-remote` re-checks them against the Hugging Face
API before you download anything.

Also:

- The fetcher refuses to start unless there is the file size plus 2 GB free.
- `uv sync --extra llama` compiles llama.cpp 0.3.38 with Metal (PyPI has only
  the source for this version): Xcode Command Line Tools, several minutes.
- Times on the M3 **(estimates)**: smoke under 2 minutes; a full run is 4
  variants × 86 prompts (344 replies) plus cancellation and a 15 s settle:
  about 10–15 minutes for 0.8B, 15–25 minutes for 2B.

## Before each run

**Close heavy apps first**: browsers with many tabs, Xcode, Docker or virtual
machines, video calls, photo or video editors. Plug in the power adapter. Open
Activity Monitor, Memory tab: Memory Pressure should be green.

The runner checks memory itself before loading (the **admission check**, see
"Memory safety") and refuses, saying why, unless pressure is normal and the
load fits (override with `--force`, which makes the numbers less useful).
During a run a **watchdog** kills the child, keeping partial results, if the
pressure level stays "critical" for 2.5 s. Control-C at any time writes
partial results.

## Commands (Mac), in order

From the repository root. Quit Moyena first for the camera-off runs (menu,
Quit Moyena), or leave it running with the camera off; note which.

```bash
cd spike/llm
xcode-select --install          # only if the Command Line Tools are missing
uv sync --extra llama           # builds llama-cpp-python with Metal (several minutes)
uv run pytest                   # no download; includes llama.cpp tests on a tiny random model

# 1. Fetch Qwen3.5-0.8B (check the manifest against Hugging Face first)
uv run llm-spike-fetch qwen3.5-0.8b-q4km --verify-remote
uv run llm-spike-fetch qwen3.5-0.8b-q4km --yes

# 2. Smoke test: prints SMOKE PASS or SMOKE FAIL and the key numbers (under ~2 min)
uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --smoke --camera off

# 3. Full 0.8B benchmark (only after SMOKE PASS)
uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --label camera-off --camera off

# 4. Fetch Qwen3.5-2B
uv run llm-spike-fetch qwen3.5-2b-q4km --verify-remote
uv run llm-spike-fetch qwen3.5-2b-q4km --yes

# 5. Full 2B benchmark (a smoke run first is cheap: add --smoke and drop --label)
uv run --extra llama llm-spike-run --model qwen3.5-2b-q4km --label camera-off --camera off

# 6. Optional: Llama 3.2 1B comparison (same three steps)
uv run llm-spike-fetch llama3.2-1b-q4km --verify-remote
uv run llm-spike-fetch llama3.2-1b-q4km --yes
uv run --extra llama llm-spike-run --model llama3.2-1b-q4km --smoke --camera off
uv run --extra llama llm-spike-run --model llama3.2-1b-q4km --label camera-off --camera off
```

If `summary.md` shows `Metal False` under Setup (or the smoke test fails with
"built without Metal"), rebuild:
`CMAKE_ARGS="-DGGML_METAL=on" uv sync --extra llama --reinstall-package llama-cpp-python`.

### Camera contention (manual)

The spike never touches the camera. To measure with it on:

1. In a second terminal at the repository root, start the app: `uv run moyena`.
2. Menu: **Turn Camera On**. Sit in front of the camera.
3. Menu: **Diagnostics…**. Wait about 30 s until RSS settles, and write down
   **Updates/s (all / valid)** (the camera fps).
4. Run the tier B model with the camera-on label (the 2B model once, optionally,
   to see how far over tier A's budget it goes with the camera on):

   ```bash
   uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --label camera-on --camera on
   ```

5. While it runs, watch Updates/s in Diagnostics and note the lowest value,
   and whether the character's animation stutters. The budget (section 14,
   rule 7) is at least 20 processed fps while a reply generates.
6. Turn the camera off and quit the app when done. The report's camera section
   compares load average and pressure between the camera-off and camera-on
   runs; add the fps figures and the stutter note by hand.

### Report

```bash
R=~/Library/Application\ Support/Moyena/llm-spike-results
uv run llm-spike-summarise "$R"/*/results.json > ~/Desktop/llm-spike-report.md
uv run llm-spike-sheet "$R"/*-qwen3.5-0.8b-q4km-camera-off/results.json \
                       "$R"/*-qwen3.5-2b-q4km-camera-off/results.json --out ~/Desktop/llm-sheet
```

The report's sections map one to one onto the planned spike report. For
naturalness, the maintainer rates `~/Desktop/llm-sheet/naturalness_sheet.md` (or the
CSV) blind, 1 to 5 per reply, **before** opening `naturalness_key.csv`, which
says which model wrote which letter. Add by hand: the camera fps, whether the
Mac felt sluggish, and the ratings. Don't commit results to the repository.

### Troubleshooting a SMOKE FAIL

| FAIL line | Meaning |
|---|---|
| model did not load | Wrong build, missing file or hash mismatch: re-run the fetch and `uv sync --extra llama` |
| built without Metal | Rebuild with the CMAKE_ARGS line above |
| reasoning leaked | The model wrote reasoning text; look at the replies in `results.json` and the `thinking` method under Setup |
| no chat template | The GGUF has no template, so thinking could not be controlled |
| schema-valid with grammar below 0.8 | Grammar decoding isn't holding; often `hit max_tokens` in the variants table |
| feedback button outside the offered set | The grammar did not restrict the buttons: a runtime bug, stop here |
| stop flag never confirmed, hard-kill did not run | Cancellation plumbing failed |

Budget misses are warnings in the smoke test; the full run measures them.

### Apple Foundation Models (deferred)

Not part of the current procedure. The code path is kept:

```bash
sudo xcodebuild -license accept   # once
uv sync --extra llama --extra apple
uv run --extra llama --extra apple llm-spike-run --provider apple --label camera-off --camera off
```

If Apple Intelligence is off or unsupported, the run ends at once with
`Unavailable: <reason>`; that is a valid result.

### Clean up

```bash
uv run llm-spike-fetch qwen3.5-2b-q4km --delete     # and the other ids
rm -rf .venv                                        # the spike's environment
```

## Memory safety (5C.0.1)

Measured on the target Mac (M3, 8 GB, swap 6-7 GB in use from other apps) with
`llm-spike-loadprobe`, Qwen3.5-0.8B Q4_K_M, load only: one setting changed at a
time, 3-6 trials each, 5 Hz sampling, each trial started after 10 s of normal
pressure. Raw data stays outside the repository.

**What happens at load.** The child's footprint never passes about 260 MB and
its RSS about 710 MB (the mapped weights), but that is not what the system
pays. In the last ~0.3 s of the load and the first decode, wired memory jumps
by about 1.05 GB (median; 0.85-1.3 GB): Metal makes its buffers resident at
once. llama.cpp's own log gives the parts: weights 492.6 MiB (mapped, used in
place), **Metal compute buffer 499 MiB**, KV cache 24 MiB, recurrent state
19 MiB. The compute buffer is sized for `n_ubatch` tokens of output logits over
Qwen3.5's 248k-token vocabulary (512 x 248k x 4 bytes is 485 MiB), so the
default micro-batch of 512 doubles the model's GPU working set. To find the
room, the kernel compresses other apps' pages (anonymous pages fell by
~1.8 GB within 0.4 s) and drops file cache: the kernel's free percentage
falls by ~23 points (46 % to 22 %), pressure goes to "warn", and when the Mac
starts from ~36 % free (camera on) it crosses into "critical" (~17-19 %), as in
the 5C.0 runs. It is not a page-in of the file (the file was mostly evicted
before each trial, and pre-reading it changed nothing), not a double copy
(mmap and Metal share the pages; `use_mmap` off only moves the weights into the
footprint, 954 MB), and not the KV cache (24 MiB).

| Setting (one change) | Wired step MB | Free % drop | Min free % | Footprint MB |
|---|---|---|---|---|
| 5C.0 default (n_ubatch 512, residency on) | 1,085 | 23 | 22 | 260 |
| n_ubatch 128 | 635-765 | 17-19 | 29-30 | 253-256 |
| n_ubatch 64 | 650 | 20 | 32 | 254 |
| residency sets off | ~0 | 20 | 24 | 261 |
| **n_ubatch 128 + residency off** (new default) | ~60 | 16 | 31 | 256 |
| n_ctx 1024 / flash attention / KV q8_0 | 0.9-1.1 k | 20-27 | 21-22 | 245-258 |
| mmap off | 1,000 | 26 | 22 | 954 |
| CPU only (reference) | ~0 | 15 | 36 | 764 (TTFT 1.7 s) |

**Admission** (`lifecycle.admit`, the runner's start gate). The pressure level
follows the kernel's free percentage (`kern.memorystatus_level`): "warn" below
~30 % (hysteresis up to ~42 %), "critical" seen at 17-19 %. A Metal load lowers
it by about 1.7 x the model's working set (weights + KV + compute buffers +
~100 MB child overhead; 1.7 = measured drop / working set, the same for
n_ubatch 512 and 128). So the runner loads only if pressure is "normal",
`free % - 100 x 1.7 x working set / RAM >= 25 %` (5 points above the lowest
critical seen), and at least 256 MB of swap is free (else the kernel must grow
swap mid-load). With the new default the working set is ~780 MB: it needs about
41 % free on an 8 GB Mac; the old default (~1,150 MB) needs about 49 %. Every
failed check is listed in the refusal; `--force` overrides and the results
record the decision.

**Watchdog.** During load and generation the parent reads the pressure level
4 times a second; if it stays "critical" for 2.5 s it sets the stop flag and
kills the child, and the results say when and why. 2.5 s is longer than the
load blips seen in 5C.0 (single readings) and much shorter than the ~15 s the
system took to recover then.

**Unload.** The worker's `unload` frees the model in 0.03-0.09 s and gives back
the GPU memory at once: in the default trials wired memory fell by ~1 GB and
the free percentage rose by ~13 points within 0.2 s, back to "normal" ~1.5 s
later. The child keeps ~115 MB (the runtime; it returns ~90-140 MB of footprint
and ~520-550 MB of RSS) and reloads in 0.2-0.3 s. `IdleUnloader` unloads after
N idle seconds (measured: fired at 5.0-5.1 s, confirmed in ~50 ms) and kills if
the child doesn't confirm in 5 s. SIGKILL mid-load takes 3-12 ms (one 173 ms
outlier while pages were coming in); killed 0.5 s into the load, before Metal
allocates, the system barely moves (free % -1 to -3 points).

**New default and speed.** `n_ubatch 128` with residency sets off: ~780 MB
working set instead of ~1,150 MB, free % drop 16 instead of 23 points, pressure
stayed "normal" in 2 of 3 trials (the old default reached "warn" in 6 of 6).
On 10 chat prompts (~370 prompt tokens, grammar mode, 2 runs each, same
session): warm TTFT median 0.24-0.25 s vs 0.23-0.24 s, cold TTFT 0.34 s vs
0.27 s (prompt processing in 3 micro-batches instead of 1), decode 35-37
tokens/s for both. No flash attention or KV quantisation: no memory gain for
this model (only 6 of 24 layers keep a KV cache).

## Options

`uv run llm-spike-run --help`. The useful ones:

| Option | Default | Meaning |
|---|---|---|
| `--smoke` | off | 4 chat and 5 dev-event prompts, grammar and expression-first only, 2 stop-flag trials, 5 s settle; prints PASS/FAIL; exit code 5 on FAIL |
| `--camera` | `unknown` | `on` or `off`: whether Moyena's camera ran during this run |
| `--label` | `smoke` / `unlabelled` | Names the results folder, e.g. `camera-off` |
| `--sets` | `chat,events` | Which prompt sets |
| `--splits` | `dev,heldout` | Which event sets (use `dev` only while tuning) |
| `--limit N` | all | First N prompts of each kind and split |
| `--orders` | `expression_first,text_first` | Key orders to test |
| `--modes` | `grammar,prompt` | Constrained decoding, prompt-only JSON, or both |
| `--thinking` | `off` | `template_default` renders the template untouched (comparison only) |
| `--max-tokens` | 160 | As in section 15 |
| `--n-ctx` | 2048 | Context size the model is loaded with (section 14) |
| `--cancel-trials` | 5 | Stop-flag trials; one hard-kill trial always follows |
| `--settle-s` | 15 | Wait after the kill before the last memory reading |
| `--no-replies` | off | Leave reply text (and grounding spans) out of the results |
| `--n-batch`, `--n-ubatch` | 512, 128 | llama.cpp batch and micro-batch; the micro-batch sizes the Metal compute buffer (see "Memory safety") |
| `--metal-residency` | off | llama.cpp's Metal residency sets (wire the GPU buffers); `--metal-residency` restores the 5C.0 behaviour |
| `--flash-attn`, `--kv-type` | off, `f16` | Measured, no memory gain for this model |
| `--watchdog-grace-s` | 2.5 | Kill the child when pressure stays critical this long; 0 turns the watchdog off |
| `--force` | off | Load even if the admission check refuses |

`--model-file PATH --allow-unpinned` runs any local GGUF without a manifest
hash, marked `pinned: false` in the results. It exists for dry runs; don't
use it for the real spike.

## Files

| File | Purpose |
|---|---|
| `models.toml` | Candidates with pinned URL, size, SHA-256, licence and provenance, and where each was read |
| `prompts.toml` | Fixed chat messages and injection attempts |
| `events_dev.toml`, `events_heldout.toml` | Event contexts, development and held-out |
| `src/llm_spike/fetch.py` | Download with `--yes`, size and hash checks, `--verify-remote` |
| `src/llm_spike/runner.py` | Parent side: child process, timings, sampler, UI-lag probe, results |
| `src/llm_spike/worker.py` | Child side: llama.cpp (with the no-thinking template handler), Apple and fake backends |
| `src/llm_spike/thinking.py` | Thinking control and leak detection |
| `src/llm_spike/schema.py` | Chat and proactive contracts and the checker |
| `src/llm_spike/grounding.py` | Grounding screen |
| `src/llm_spike/naturalness.py` | Naturalness proxies and the blind sheet (`llm-spike-sheet`) |
| `src/llm_spike/prompting.py` | Fixed rules, persona, grounding rules and context text |
| `src/llm_spike/prompts.py` | Loading and validating the prompt and event files |
| `src/llm_spike/probes.py` | UI-lag probe |
| `src/llm_spike/smoke.py` | Smoke prompts and the PASS/FAIL rules |
| `src/llm_spike/lifecycle.py` | Admission check, pressure watchdog, unload, idle unload and kill |
| `src/llm_spike/loadprobe.py` | Load-only memory experiments (`llm-spike-loadprobe`) |
| `src/llm_spike/sysmem.py` | Memory and load readings (macOS and Linux) |
| `src/llm_spike/summary.py` | Report against the budgets |
| `src/llm_spike/synthetic.py` | Tiny random-weight GGUF for the llama.cpp tests |
