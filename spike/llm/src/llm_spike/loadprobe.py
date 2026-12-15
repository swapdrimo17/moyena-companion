"""Load-only memory experiments: what a model load does to the system, setting by setting.

    uv run --extra llama llm-spike-loadprobe --model qwen3.5-0.8b-q4km --config default \\
        --repeat 3 --out ~/somewhere/outside/the/repo

Each trial, one at a time: wait for "normal" pressure (10 s in a row, give up
after 5 minutes), sample for a short baseline, start a child, load with the
chosen settings, optionally decode a few tokens, hold, `unload` (time it and the
memory returned), exit, and watch the system settle. Sampling is 5 Hz: child
footprint and RSS, pressure level, the kernel's free percentage, vm_stat
(free, inactive, wired, compressor, ...) and swap. A trial is aborted (child
killed) if "critical" lasts over 10 s; the whole session stops if swap grows by
more than 3 GB from the first trial's start.

Only fixed prompts are used (the smoke cancel prompt); nothing a user types.
Writes one JSON file per trial and a `trials.jsonl` index to --out.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import mmap
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from llm_spike import sysmem
from llm_spike.lifecycle import IdleUnloader, unload_or_kill
from llm_spike.manifest import DEFAULT_MANIFEST, load_manifest
from llm_spike.runner import Child
from llm_spike.storage import check_location, default_store, model_path
from llm_spike.worker import build_request

# Named settings, each one change from "default" (the 5C.0 benchmark's settings).
CONFIGS: dict[str, dict[str, Any]] = {
    "default": {},
    "no-mmap": {"use_mmap": False},
    "ctx1024": {"n_ctx": 1024},
    "ub128": {"n_batch": 128, "n_ubatch": 128},
    "b512-ub128": {"n_batch": 512, "n_ubatch": 128},
    "flash": {"flash_attn": True},
    "kv-q8": {"flash_attn": True, "type_k": "q8_0", "type_v": "q8_0"},
    "cpu": {"n_gpu_layers": 0},
    "no-residency": {"env": {"GGML_METAL_NO_RESIDENCY": "1"}},
    "no-shared": {"env": {"GGML_METAL_SHARED_BUFFERS_DISABLE": "1"}},
    "prewarm": {"prewarm": True},
    "recommended": {"n_batch": 512, "n_ubatch": 128, "metal_residency": False},
    "b512-ub64": {"n_batch": 512, "n_ubatch": 64},
    "old-default": {"n_ubatch": 512, "metal_residency": True},
    "ub128-no-residency": {
        "n_batch": 512,
        "n_ubatch": 128,
        "env": {"GGML_METAL_NO_RESIDENCY": "1"},
    },
}
# The 5C.0 benchmark's settings; "recommended" is the runner's default now.
BASE = {"n_ctx": 2048, "n_gpu_layers": -1}
SAMPLE_S = 0.2
CRITICAL_ABORT_S = 10.0
SWAP_STOP_MB = 3072.0
VM_KEYS = (
    "free_mb",
    "inactive_mb",
    "speculative_mb",
    "wired_mb",
    "compressor_mb",
    "purgeable_mb",
    "file_backed_mb",
    "anonymous_mb",
    "swapouts",
    "swapins",
)


class StopSessionError(RuntimeError):
    pass


def _vm() -> dict[str, Any]:
    out = sysmem.parse_vm_stat(sysmem._sh(["vm_stat"]))
    return {k: out[k] for k in VM_KEYS if k in out}


def _swap() -> dict[str, float]:
    return sysmem.parse_swapusage(sysmem._sh(["sysctl", "-n", "vm.swapusage"]))


def file_residency_pct(path: Path) -> float | None:
    """Share of the file's pages in the page cache (mincore), without reading it."""
    if not sysmem._is_darwin():  # a call, so mypy checks this function on every platform
        return None
    libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int64,
    ]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
    size = path.stat().st_size
    n_pages = (size + mmap.PAGESIZE - 1) // mmap.PAGESIZE
    fd = os.open(path, os.O_RDONLY)
    try:
        addr = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
        if addr in (None, ctypes.c_void_p(-1).value):
            return None
        try:
            vec = ctypes.create_string_buffer(n_pages)
            if libc.mincore(addr, size, vec) != 0:
                return None
            resident = sum(1 for b in vec.raw if b & 1)
        finally:
            libc.munmap(addr, size)
    finally:
        os.close(fd)
    return round(100 * resident / n_pages, 1)


class TrialSampler(threading.Thread):
    def __init__(self, t0: float) -> None:
        super().__init__(daemon=True)
        self.t0 = t0
        self.pid: int | None = None
        self.phase = "baseline"
        self.rows: list[dict[str, Any]] = []
        self.critical_since: float | None = None
        self.abort = threading.Event()
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.is_set():
            t = time.monotonic()
            row: dict[str, Any] = {"t": round(t - self.t0, 2), "phase": self.phase}
            if self.pid is not None:
                row.update(sysmem.process_memory(self.pid))
            row.update(sysmem.quick_pressure())
            row.update(_vm())
            row.update(_swap())
            self.rows.append(row)
            if row.get("pressure_level") == "critical":
                self.critical_since = self.critical_since or t
                if t - self.critical_since > CRITICAL_ABORT_S:
                    self.abort.set()
            else:
                self.critical_since = None
            self._halt.wait(max(0.0, SAMPLE_S - (time.monotonic() - t)))

    def halt(self) -> None:
        self._halt.set()
        self.join(5)


def wait_for_normal(hold_s: float = 10.0, give_up_s: float = 300.0) -> float:
    """Seconds waited until "normal" held for `hold_s`; raises StopSessionError on timeout."""
    t0 = time.monotonic()
    since: float | None = None
    while True:
        now = time.monotonic()
        level = sysmem.quick_pressure().get("pressure_level")
        if level == "normal":
            since = since or now
            if now - since >= hold_s:
                return round(now - t0, 1)
        else:
            since = None
        if now - t0 > give_up_s:
            raise StopSessionError(
                f"pressure not normal for {hold_s:.0f} s within {give_up_s:.0f} s"
            )
        time.sleep(0.5)


def _sleep_watch(sampler: TrialSampler, seconds: float) -> bool:
    """Sleep; True if the critical-abort fired."""
    return sampler.abort.wait(seconds)


def run_trial(  # noqa: PLR0912, PLR0915 - one linear experiment script
    path: Path,
    config: str,
    *,
    warmup_tokens: int,
    hold_s: float,
    settle_s: float,
    kill_mid_load_s: float | None,
    idle_unload_s: float | None = None,
) -> dict[str, Any]:
    spec = dict(CONFIGS[config])
    env = spec.pop("env", {})
    prewarm = spec.pop("prewarm", False)
    options = {**BASE, **spec, "model_path": str(path), "seed": 1, "thinking": "off"}
    trial: dict[str, Any] = {"config": config, "options": {**options, "model_path": path.name}}
    trial["env"] = env
    trial["started_at"] = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    trial["file_resident_pct_before"] = file_residency_pct(path)
    if prewarm:
        t = time.monotonic()
        subprocess.run(["cat", str(path)], stdout=subprocess.DEVNULL, check=False)
        trial["prewarm_s"] = round(time.monotonic() - t, 2)
        time.sleep(3.0)
        trial["file_resident_pct_after_prewarm"] = file_residency_pct(path)
    t0 = time.monotonic()
    sampler = TrialSampler(t0)
    sampler.start()
    child: Child | None = None
    saved_env = {k: os.environ.get(k) for k in env}
    try:
        time.sleep(3.0)
        sampler.phase = "spawn"
        os.environ.update(env)
        try:
            child = Child("llama")
        finally:
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        sampler.pid = child.pid
        time.sleep(1.0)  # spawn and imports, so "load" is the load only
        sampler.phase = "load"
        t_load = time.monotonic()
        trial["t_load_start"] = round(t_load - t0, 2)
        child.send({"op": "load", "options": options})
        if kill_mid_load_s is not None:
            time.sleep(kill_mid_load_s)
            before = sysmem.process_memory(child.pid)
            kill_s = child.kill()
            trial["kill_mid_load"] = {
                "after_s": kill_mid_load_s,
                "child_before": before,
                "kill_to_exit_ms": round(kill_s * 1000, 2),
            }
            sampler.pid = None
            child = None
            sampler.phase = "settle"
            trial["aborted"] = _sleep_watch(sampler, settle_s) or None
            return trial
        event: dict[str, Any] = {}
        while not event:
            if sampler.abort.is_set():
                raise TimeoutError("critical > 10 s during load")
            if child.conn.poll(0.05):
                event = child.conn.recv()
        trial["load_wall_s"] = round(time.monotonic() - t_load, 3)
        if event.get("ev") != "loaded":
            trial["error"] = event
            return trial
        trial["load_s"] = round(event["load_s"], 3)
        trial["t_loaded"] = round(time.monotonic() - t0, 2)
        sampler.phase = "loaded"
        trial["child_after_load"] = sysmem.process_memory(child.pid)
        if warmup_tokens > 0:
            sampler.phase = "warmup"
            request = build_request("Say hello.", "expression_first", schema=None)
            t_send = time.monotonic()
            child.send({"op": "generate", "request": {**request, "max_tokens": warmup_tokens}})
            ttft = None
            final: dict[str, Any] = {}
            for t, ev in child.events(120):
                if ev["ev"] == "first_token" and ttft is None:
                    ttft = t - t_send
                final = ev
            trial["warmup"] = {
                "ttft_s": round(ttft, 3) if ttft else None,
                "decode_tok_s": final.get("decode_tok_s"),
                "tokens": final.get("completion_tokens"),
            }
            sampler.phase = "loaded"
        if _sleep_watch(sampler, hold_s):
            raise TimeoutError("critical > 10 s while loaded")
        trial["child_before_unload"] = sysmem.process_memory(child.pid)
        if idle_unload_s is not None:
            # The idle unloader decides when: no request since the warm-up.
            done = threading.Event()
            idle = IdleUnloader(child, idle_unload_s, on_unload=lambda _: done.set())
            idle.start()
            done.wait(idle_unload_s + 15)
            sampler.phase = "unload"
            t_unload = time.monotonic()
            idle.halt()
            trial["unload"] = idle.result or {"how": "none"}
        else:
            sampler.phase = "unload"
            t_unload = time.monotonic()
            trial["unload"] = unload_or_kill(child, timeout_s=10)
        trial["t_unload"] = round(t_unload - t0, 2)
        sampler.phase = "unloaded"
        time.sleep(3.0)
        trial["child_after_unload_3s"] = sysmem.process_memory(child.pid)
        sampler.phase = "exit"
        child.close()
        child = None
        sampler.pid = None
        sampler.phase = "settle"
        trial["t_exit"] = round(time.monotonic() - t0, 2)
        _sleep_watch(sampler, settle_s)
    except TimeoutError as exc:
        trial["aborted"] = str(exc)
    finally:
        if child is not None:
            child.kill()
        sampler.halt()
        trial["timeline"] = sampler.rows
    return trial


def _level_rank(level: str | None) -> int:
    return {"normal": 1, "warn": 2, "critical": 4}.get(level or "", 0)


def _minus(a: float | None, b: float | None) -> float | None:
    return round(a - b, 2) if a is not None and b is not None else None


def summarise_trial(trial: dict[str, Any]) -> dict[str, Any]:
    rows = trial.get("timeline", [])
    base = [r for r in rows if r["phase"] == "baseline"]
    active = [r for r in rows if r["phase"] in ("load", "loaded", "warmup")]
    after = [r for r in rows if r["phase"] in ("unloaded", "exit", "settle")]

    def med(rs: list[dict[str, Any]], key: str) -> float | None:
        vals = [r[key] for r in rs if isinstance(r.get(key), int | float)]
        return round(statistics.median(vals), 1) if vals else None

    def peak(rs: list[dict[str, Any]], key: str) -> float | None:
        vals = [r[key] for r in rs if isinstance(r.get(key), int | float)]
        return max(vals) if vals else None

    def low(rs: list[dict[str, Any]], key: str) -> float | None:
        vals = [r[key] for r in rs if isinstance(r.get(key), int | float)]
        return min(vals) if vals else None

    crit = [r for r in rows if r.get("pressure_level") == "critical"]
    # Longest run of consecutive critical samples, in seconds.
    longest = run = 0
    for r in rows:
        run = run + 1 if r.get("pressure_level") == "critical" else 0
        longest = max(longest, run)
    first_crit = next((r["t"] for r in rows if r.get("pressure_level") == "critical"), None)
    t_load = trial.get("t_load_start")
    lifetime = [r.get("lifetime_max_footprint_mb") for r in rows]
    peak_fp = max(
        [v for v in [peak(rows, "footprint_mb"), *lifetime] if isinstance(v, int | float)],
        default=None,
    )
    b_wired, b_comp, b_swap = (
        med(base, "wired_mb"),
        med(base, "compressor_mb"),
        med(base, "swap_used_mb"),
    )
    unload = trial.get("unload", {})
    back_normal = None
    t_exit = trial.get("t_exit")
    if t_exit is not None:
        back_normal = next(
            (
                round(r["t"] - t_exit, 2)
                for r in rows
                if r["t"] >= t_exit and r.get("pressure_level") == "normal"
            ),
            None,
        )
    return {
        "config": trial["config"],
        "aborted": trial.get("aborted"),
        "file_resident_pct_before": trial.get("file_resident_pct_before"),
        "baseline_level": max(
            (r.get("pressure_level") for r in base), key=_level_rank, default=None
        ),
        "baseline_free_pct": med(base, "free_pct"),
        "load_s": trial.get("load_s"),
        "peak_footprint_mb": peak_fp,
        "peak_rss_mb": peak(rows, "rss_mb"),
        "loaded_footprint_mb": (trial.get("child_before_unload") or {}).get("footprint_mb"),
        "min_free_pct": low(active, "free_pct"),
        "free_pct_drop": _minus(med(base, "free_pct"), low(active, "free_pct")),
        "max_level": max((r.get("pressure_level") for r in rows), key=_level_rank, default=None),
        "critical_s": round(len(crit) * SAMPLE_S, 1),
        "longest_critical_s": round(longest * SAMPLE_S, 1),
        "first_critical_after_load_s": _minus(first_crit, t_load),
        "wired_delta_mb": _minus(peak(active, "wired_mb"), b_wired),
        "compressor_delta_mb": _minus(peak(active + after, "compressor_mb"), b_comp),
        "swap_delta_mb": _minus(peak(rows, "swap_used_mb"), b_swap),
        "free_mb_min": low(active, "free_mb"),
        "unload_how": unload.get("how"),
        "unload_s": unload.get("unload_s"),
        "unload_returned_mb": unload.get("returned_mb"),
        "wired_after_unload_mb": _minus(
            med([r for r in rows if r["phase"] == "unloaded"], "wired_mb"), b_wired
        ),
        "normal_after_exit_s": back_normal,
        "warmup": trial.get("warmup"),
        "kill_mid_load": trial.get("kill_mid_load"),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Load-only memory experiments (one at a time).")
    p.add_argument("--model", default="qwen3.5-0.8b-q4km")
    p.add_argument("--config", action="append", choices=sorted(CONFIGS), required=True)
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--warmup-tokens", type=int, default=16)
    p.add_argument("--hold-s", type=float, default=5.0)
    p.add_argument("--settle-s", type=float, default=15.0)
    p.add_argument("--kill-mid-load-s", type=float, default=None)
    p.add_argument("--idle-unload-s", type=float, default=None, help="unload by idle timer")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--swap-start-mb", type=float, default=None, help="session start (swap guard)")
    args = p.parse_args(argv)
    entry = load_manifest(DEFAULT_MANIFEST)[args.model]
    path = model_path(check_location(default_store()), entry)
    out = check_location(args.out.expanduser())
    out.mkdir(parents=True, exist_ok=True)
    swap_start = args.swap_start_mb or _swap().get("swap_used_mb", 0.0)
    index = out / "trials.jsonl"
    for rep in range(args.repeat):
        for config in args.config:
            swap_now = _swap().get("swap_used_mb", 0.0)
            if swap_now - swap_start > SWAP_STOP_MB:
                print(f"STOP: swap grew {swap_now - swap_start:.0f} MB this session")
                return 2
            try:
                waited = wait_for_normal()
            except StopSessionError as exc:
                print(f"STOP: {exc}")
                return 3
            trial = run_trial(
                path,
                config,
                warmup_tokens=args.warmup_tokens,
                hold_s=args.hold_s,
                settle_s=args.settle_s,
                kill_mid_load_s=args.kill_mid_load_s,
                idle_unload_s=args.idle_unload_s,
            )
            trial["waited_for_normal_s"] = waited
            trial["repeat"] = rep
            summary = summarise_trial(trial)
            summary["waited_for_normal_s"] = waited
            stamp = dt.datetime.now().strftime("%H%M%S")
            (out / f"{stamp}-{config}-{rep}.json").write_text(json.dumps(trial, indent=1))
            with index.open("a") as fh:
                fh.write(json.dumps(summary) + "\n")
            print(json.dumps(summary), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
