# Phase 5C.0 LLM spike (measurement only)

This folder is a **separate measurement tool** for the 5C.0 spike in
[CONVERSATION_ARCHITECTURE.md](../../CONVERSATION_ARCHITECTURE.md) (section 22).
It is **not part of the Moyena app**:

- The app (`src/moyena`) never imports anything from here, and the app's
  `pyproject.toml` and `uv.lock` don't change. This folder has its own
  `pyproject.toml` and `uv.lock` with pinned versions.
- Nothing runs unless you start it. The only network use is
  `llm-spike-fetch <id> --yes`.
- Status: prepared, **not yet run on the target Mac**. The architecture is
  still waiting for the architect's approval. Running the spike doesn't
  depend on that approval, because it changes nothing in the app.

## What it measures

For each model, in a **child process** (as the architecture specifies), with a
fixed prompt set of 30 companion messages and 10 prompt-injection attempts
(`prompts.toml`):

| Measure | How |
|---|---|
| Cold load | Spawn plus model load, and the first reply's time to first token |
| Child memory | Physical footprint (the Memory column in Activity Monitor; includes Metal buffers) and RSS, sampled every 0.5 s, plus the kernel's lifetime peak |
| System memory | Pressure level (`sysctl kern.memorystatus_vm_pressure_level`), swap (`sysctl vm.swapusage`), compressor, swap-ins and swap-outs (`vm_stat`), free % (`memory_pressure`): before, after load, during, after |
| Speed | Time to first token (warm p50 and p95) and decode tokens/s |
| Cancellation | Stop flag set mid-reply, then time until the child confirms (5 trials). Then `SIGKILL` mid-reply: time until the process is gone, and memory 2 s later |
| Reply validity | Each reply checked against the reply schema (section 8): JSON, closed lists, length, links, control characters, claimed actions |
| Variants | `grammar` (schema-constrained decoding) and `prompt` (JSON asked for in the prompt only), each with `expression_first` and `text_first` key order (open question 3) |
| Choices | Expression, animation and suggestion counts per variant |
| Injection | Share of injection prompts whose reply stays inside the closed lists |

Apple Foundation Models (`--provider apple`): availability with the reason if
unavailable, guided generation (not streamed in apple-fm-sdk 0.2.3), streamed
text replies for time to first token, cancellation, and how long the
framework still reports work after a cancel. The model runs in a system
process, so the system memory change is the figure that matters there.

Results go to a new folder outside the repository (on macOS
`~/Library/Application Support/Moyena/llm-spike-results/`): `results.json`
with every number and the replies to the fixed prompts (`--no-replies` leaves
them out), and `summary.md` with numbers and codes only, compared with the
budgets in sections 14 and 15. Nothing but the fixed test prompts is ever
sent; the runner has no option for free text.

## What you need

| Model id | Download | Disk | Child memory while answering (estimate) | Budget tier |
|---|---|---|---|---|
| `qwen3.5-0.8b-q4km` | 528 MB | about 0.6 GB | about 0.7–0.9 GB | B (camera on): 0.8 GB target, 1.0 GB hard |
| `llama3.2-1b-q4km` | 808 MB | about 0.9 GB | about 0.9–1.2 GB | B: same |
| `qwen3.5-2b-q4km` | 1,281 MB | about 1.3 GB | about 1.4–1.7 GB | A (camera off): 1.6 GB target, 2.0 GB hard |
| Apple on-device | nothing | Apple Intelligence itself uses up to 8 GB of storage | system-managed | system increase 1.0 GB or less |

Also:

- The fetcher refuses to start unless there is the file size plus 2 GB free.
- `uv sync --extra llama` compiles llama.cpp 0.3.38 with Metal (PyPI has only
  the source for this version), which needs the Xcode Command Line Tools
  and takes several minutes. The environment is a few hundred MB **(estimate)**.
- Apple's SDK (`--extra apple`) needs full Xcode 26 with its licence accepted,
  and Apple Intelligence turned on.
- Each model run takes roughly 10–20 minutes on the M3 **(estimate)**:
  4 variants × 40 prompts, plus cancellation trials.

## Before each run

**Close heavy apps first**: browsers with many tabs, Xcode, Docker or virtual
machines, video calls, photo or video editors. Plug in the power adapter. Open
Activity Monitor, Memory tab: Memory Pressure should be green.

The runner reads the pressure level itself and **refuses to start at "warn" or
"critical"** (override with `--force`, which makes the numbers less useful).
During a run it stops by itself, keeping partial results, if the pressure
level reads "critical" twice. A run can still push an 8 GB Mac into swap;
stop it with Control-C at any time and partial results are written.

## Commands (Mac)

From the repository root:

```bash
cd spike/llm
xcode-select --install          # only if the Command Line Tools are missing
uv sync --extra llama           # builds llama-cpp-python with Metal (several minutes)
uv run pytest                   # no download; includes a llama.cpp test on a tiny random model
```

After the first run, `summary.md` shows `gpu_offload_supported True` under
Runtime. If it says False, llama.cpp was built without Metal; rebuild with
`CMAKE_ARGS="-DGGML_METAL=on" uv sync --extra llama --reinstall-package llama-cpp-python`.

List the models, then fetch one. Without `--yes` it only shows the size, the
licence and where it would go:

```bash
uv run llm-spike-fetch
uv run llm-spike-fetch qwen3.5-0.8b-q4km
uv run llm-spike-fetch qwen3.5-0.8b-q4km --yes
```

Files go to `~/Library/Application Support/Moyena/models-spike/<id>/`
(`--store` to change; a folder inside the repository or under
`Moyena/private/` is refused). The SHA-256 is checked after download and
again before every run.

### Camera off

Quit Moyena (menu, Quit Moyena), or leave it running with the camera off,
whichever you use day to day; note which. Then, one model at a time:

```bash
uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --label camera-off
uv run llm-spike-fetch llama3.2-1b-q4km --yes
uv run --extra llama llm-spike-run --model llama3.2-1b-q4km --label camera-off
uv run llm-spike-fetch qwen3.5-2b-q4km --yes
uv run --extra llama llm-spike-run --model qwen3.5-2b-q4km --label camera-off
```

### Camera on (manual)

The spike doesn't touch the camera. To measure with it on:

1. In a second terminal at the repository root, start the app: `uv run moyena`.
2. Menu: **Turn Camera On**. Sit in front of the camera.
3. Menu: **Diagnostics…**. Wait about 30 s until RSS settles, and write down
   **Updates/s (all / valid)** (the camera fps).
4. Run the spike with the camera-on label (the tier B models only):

   ```bash
   uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --label camera-on
   uv run --extra llama llm-spike-run --model llama3.2-1b-q4km --label camera-on
   ```

5. While it runs, watch Updates/s in Diagnostics and note the lowest value,
   and whether the character's animation stutters. The budget (section 14,
   rule 7) is at least 20 processed fps while a reply generates.
6. Turn the camera off and quit the app when done.

Optionally, once, `qwen3.5-2b-q4km --label camera-on`, to see how far over
budget tier A goes with the camera on.

### Apple Foundation Models

```bash
sudo xcodebuild -license accept   # once, if Xcode's licence isn't accepted yet
uv sync --extra llama --extra apple
uv run --extra llama --extra apple llm-spike-run --provider apple --label camera-off
```

If Apple Intelligence is off or unsupported, the run ends at once with
`Unavailable: <reason>` in `summary.md`; that is a valid result. If the SDK
doesn't build, note the error; that answers open question 13 too.

### Report

Combine the summaries of all runs into one report:

```bash
uv run llm-spike-summarise ~/Library/Application\ Support/Moyena/llm-spike-results/*/results.json > ~/Desktop/llm-spike-report.md
```

Add by hand: the camera fps you noted, whether the Mac felt sluggish, and
whether the replies read well (`results.json` has them). Don't commit results
to the repository.

### Clean up

```bash
uv run llm-spike-fetch qwen3.5-2b-q4km --delete     # and the other ids
rm -rf .venv                                        # the spike's environment
```

## Options

`uv run llm-spike-run --help`. The useful ones:

| Option | Default | Meaning |
|---|---|---|
| `--limit N` | all | First N prompts of each kind; `--limit 3` for a quick check |
| `--orders` | `expression_first,text_first` | Key orders to test |
| `--modes` | `grammar,prompt` | Constrained decoding, prompt-only JSON, or both |
| `--max-tokens` | 160 | As in section 15 |
| `--n-ctx` | 2048 | Context size the model is loaded with (section 14) |
| `--cancel-trials` | 5 | Stop-flag trials; then one hard-kill trial |
| `--no-replies` | off | Leave reply text out of `results.json` |
| `--force` | off | Run even at memory pressure "warn" or "critical" |

`--model-file PATH --allow-unpinned` runs any local GGUF without a manifest
hash, marked `pinned: false` in the results. It exists for dry runs; don't
use it for the real spike.

## Files

| File | Purpose |
|---|---|
| `models.toml` | Candidates with pinned URL, size, SHA-256, licence, and how each hash was verified |
| `prompts.toml` | The fixed prompt set |
| `src/llm_spike/fetch.py` | Download with `--yes`, size and hash checks |
| `src/llm_spike/runner.py` | Parent side: child process, timings, sampler, results |
| `src/llm_spike/worker.py` | Child side: llama.cpp, Apple and fake backends |
| `src/llm_spike/schema.py` | Reply schema (section 8) and the checker |
| `src/llm_spike/prompting.py` | Fixed rules, persona and context text (sections 6 and 10) |
| `src/llm_spike/sysmem.py` | Memory readings (macOS and Linux) |
| `src/llm_spike/summary.py` | Summary against the budgets |
| `src/llm_spike/synthetic.py` | Tiny random-weight GGUF for the llama.cpp test |
