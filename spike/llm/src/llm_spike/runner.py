"""Measure one model in a child process: smoke test first, then the full benchmark.

    uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --smoke
    uv run --extra llama llm-spike-run --model qwen3.5-0.8b-q4km --label camera-off --camera off
    uv run --extra apple llm-spike-run --provider apple --label camera-off   # deferred

Writes results.json and summary.md to a new folder outside the repository.
Only the fixed prompts in prompts.toml are ever sent; there is no option for
free text. See README.md for the full procedure.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import multiprocessing as mp
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from multiprocessing.process import BaseProcess
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Any

from llm_spike import grounding, naturalness, prefix_cache, sysmem
from llm_spike.fallbacks import Fallback, chat_fallback, last_resort, proactive_fallback
from llm_spike.lifecycle import (
    UNKNOWN_GRACE_S,
    AdmissionPolicy,
    WatchdogThread,
    WorkingSet,
    admit,
    expected_working_set,
    snapshot_bound_mb,
    unload_or_kill,
)
from llm_spike.manifest import DEFAULT_MANIFEST, ManifestError, ModelEntry, load_manifest
from llm_spike.probes import LagProbe, lag_stats
from llm_spike.prompting import CONTEXT_BLOCK, SPIKE_PROMPT_VERSION, event_turn, user_turn
from llm_spike.prompts import (
    DEFAULT_PROMPTS,
    SPLITS,
    EventPrompt,
    FixedPrompt,
    load_events,
    load_prompts,
)
from llm_spike.schema import (
    ORDERS,
    RESPONSE_SCHEMA_VERSION,
    ReplyCheck,
    check_proactive,
    check_reply,
    extract_text,
    proactive_schema,
    reply_schema,
)
from llm_spike.smoke import SMOKE_CHAT, SMOKE_EVENTS, render_verdict, smoke_verdict
from llm_spike.storage import (
    StorageError,
    check_location,
    default_results_dir,
    default_store,
    model_path,
    sha256_file,
)
from llm_spike.summary import (
    DEFAULT_TURN_TIMEOUT_S,
    TIMELINE_MAX_ROWS,
    TIMELINE_RECOVERY_PHASES,
    TIMELINE_RECOVERY_ROWS,
    preload_baseline,
    recover_seconds,
    render_markdown,
    summarise,
)
from llm_spike.validator import Verdict, validate
from llm_spike.worker import (
    FAKE_PREFIX_FAULTS,
    FAKE_SCRIPTS,
    KV_TYPES,
    backend_label,
    build_event_request,
    build_request,
    worker_main,
)

SPIKE_VERSION = 4  # 3: validator verdict, displayed reply and fallback; 4: load safety
# Load settings (README: Memory safety). n_ubatch sizes the Metal compute buffer
# (499 MiB at 512 for Qwen3.5's 248k vocabulary, 125 MiB at 128); without residency
# sets the GPU buffers are not wired between uses.
DEFAULT_LOAD: dict[str, Any] = {
    "n_ctx": 2048,
    "n_batch": 512,
    "n_ubatch": 128,
    "flash_attn": False,
    "kv_type": "f16",
    "metal_residency": False,
}
WATCHDOG_GRACE_S = 2.5
# Phases in which a model is loading or generating: an unreadable pressure level for
# longer than UNKNOWN_GRACE_S in one of these stops the run (lifecycle.CriticalWatchdog).
ACTIVE_PHASES = frozenset(
    {"load", "reload", "generate", "prefix_verify", "cancel", "kill", "idle_gap_turn"}
)
IDLE_GAP_MAX_TOKENS = 48  # one short turn after the idle gap
EXIT_REFUSED = 4
RESTART_SETTLE_S = 1.0  # after killing a crashed child, before the admission check again
EXIT_SMOKE_FAILED = 5
SETS = ("chat", "events")
MODES = ("grammar", "prompt")  # schema-constrained, or asked for JSON in the prompt only
_LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


TERMINAL_EVENTS = (
    "loaded",
    "done",
    "cancelled",
    "error",
    "grammar",
    "unloaded",
    "bye",
    "prefix_verify",
)


class ChildFailedError(RuntimeError):
    pass


class PressureAbortError(RuntimeError):
    """Memory pressure reached "critical" during the run: stop and keep partial results."""


class RestartRefusedError(RuntimeError):
    """The admission check refused to load a replacement child after a crash or timeout."""


class _NotLoadedError(Exception):
    """The first load failed (provider unavailable): skip to writing the results."""


class Child:
    """One worker process with a pipe and a stop flag."""

    def __init__(self, provider: str) -> None:
        ctx = mp.get_context("spawn")
        self.conn, child_conn = ctx.Pipe()
        self.stop: Event = ctx.Event()
        self.proc: BaseProcess = ctx.Process(
            target=worker_main, args=(child_conn, self.stop, provider), daemon=True
        )
        self._kill_lock = threading.Lock()
        self.proc.start()
        child_conn.close()

    @property
    def pid(self) -> int:
        assert self.proc.pid is not None
        return self.proc.pid

    def send(self, msg: dict[str, Any]) -> None:
        self.conn.send(msg)

    def events(self, timeout: float) -> Iterator[tuple[float, dict[str, Any]]]:
        """Yield (receive time, event) until a terminal event or the deadline."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.conn.poll(remaining):
                raise TimeoutError
            try:
                event: dict[str, Any] = self.conn.recv()
            except (EOFError, OSError) as exc:
                raise ChildFailedError("child exited") from exc
            yield time.monotonic(), event
            if event.get("ev") in TERMINAL_EVENTS:
                return

    def call(self, msg: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.send(msg)
        last: dict[str, Any] = {}
        for _, event in self.events(timeout):
            last = event
        return last

    def kill(self) -> float:
        """SIGKILL; seconds until the process is gone. Safe from any thread and more than
        once: the watchdog and the main thread may both kill the same child."""
        t0 = time.monotonic()
        with self._kill_lock:
            if self.proc.is_alive():
                # It may exit between the check and the signal.
                with contextlib.suppress(ProcessLookupError):
                    os.kill(self.pid, signal.SIGKILL)
            self.proc.join(10)
        return time.monotonic() - t0

    def discard(self) -> None:
        """Kill and drop the pipe (a child that failed to start)."""
        self.kill()
        with contextlib.suppress(OSError):
            self.conn.close()

    def close(self) -> None:
        if self.proc.is_alive():
            with contextlib.suppress(TimeoutError, ChildFailedError, OSError):
                self.call({"op": "exit"}, timeout=10)
            self.proc.join(5)
        if self.proc.is_alive():
            self.kill()
        self.conn.close()


SAMPLE_S = 0.2  # 5 Hz: the Metal wired step at load lasts about 0.3 s


class Sampler(threading.Thread):
    """Samples child memory and CPU time, pressure, the kernel's free percentage, wired
    memory, swap and the system's CPU ticks every `interval` seconds (5 Hz), on a fixed
    schedule (no drift)."""

    MAX_ROWS = TIMELINE_MAX_ROWS  # 100 minutes at 5 Hz
    # Past MAX_ROWS, rows in these phases are still kept (the newest RECOVERY_ROWS of
    # them), so the unload trial's recovery wait and a restart are still measured.
    RECOVERY_ROWS = TIMELINE_RECOVERY_ROWS
    RECOVERY_PHASES = TIMELINE_RECOVERY_PHASES

    def __init__(self, interval: float = SAMPLE_S) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self.pid: int | None = None
        self.phase = "idle"
        self.timeline: list[dict[str, Any]] = []
        self.truncated = False  # the cap was reached: rows were dropped
        self.dropped_rows = 0
        self.critical_samples = 0
        self.unknown_samples = 0
        self._halt = threading.Event()
        self._t0 = time.monotonic()

    def run(self) -> None:
        due = time.monotonic() + self.interval
        while not self._halt.wait(max(0.0, due - time.monotonic())):
            self.sample()
            due = max(due + self.interval, time.monotonic())

    def sample(self) -> None:
        row: dict[str, Any] = {"t": round(time.monotonic() - self._t0, 3), "phase": self.phase}
        pid = self.pid
        if pid is not None:
            row["pid"] = pid  # which child the row's figures are for (CPU windows)
            row.update(sysmem.process_memory(pid))
        row.update(sysmem.cpu_reading(pid))
        row.update(sysmem.sample_reading())
        if row.get("pressure_level") == "critical":
            self.critical_samples += 1
        elif row.get("pressure_level") is None:
            self.unknown_samples += 1
        self.keep(row)

    def keep(self, row: dict[str, Any]) -> None:
        """Append a row; past MAX_ROWS only rows in RECOVERY_PHASES, dropping the oldest
        of those once RECOVERY_ROWS of them are kept (the first MAX_ROWS rows, with the
        pre-load baseline, stay)."""
        if len(self.timeline) < self.MAX_ROWS:
            self.timeline.append(row)
            return
        self.truncated = True
        if row.get("phase") not in self.RECOVERY_PHASES:
            self.dropped_rows += 1
            return
        if len(self.timeline) >= self.MAX_ROWS + self.RECOVERY_ROWS:
            del self.timeline[self.MAX_ROWS]
            self.dropped_rows += 1
        self.timeline.append(row)

    def now(self) -> float:
        """The current time on the timeline's clock (row "t")."""
        return round(time.monotonic() - self._t0, 3)

    def halt(self) -> None:
        self._halt.set()
        self.join(5)


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _turn(
    child: Child,
    sampler: Sampler,
    request: dict[str, Any],
    max_tokens: int,
    timeout: float,
    *,
    phase: str = "generate",
) -> dict[str, Any]:
    """Send one request; parent-side timings (they include the pipe, as in the app), and
    the child's CPU time over the turn as a percentage of one core."""
    sampler.phase = phase
    child.stop.clear()
    cpu_before = sysmem.process_cpu_seconds(child.pid)
    t_send = time.monotonic()
    child.send({"op": "generate", "request": {**request, "max_tokens": max_tokens}})
    t_first: float | None = None
    final: dict[str, Any] = {}
    for t, event in child.events(timeout):
        if event["ev"] == "first_token" and t_first is None:
            t_first = t
        final = event
        final["t_end"] = t
    final["ttft_s"] = round(t_first - t_send, 4) if t_first is not None else None
    final["total_s"] = round(final["t_end"] - t_send, 4)
    cpu_after = sysmem.process_cpu_seconds(child.pid)
    cpu_s = None
    if cpu_before is not None and cpu_after is not None:
        cpu_s = round(cpu_after - cpu_before, 4)
    final["child_cpu_s"] = cpu_s
    final["child_cpu_pct"] = sysmem.cpu_pct(cpu_s, final["t_end"] - t_send)
    sampler.phase = "between_turns"
    return final


class Guard:
    """The pressure watchdog's view of the current child: on a trip it sets the stop
    flag and kills whichever child is current (loading or generating).

    `attach()` and `on_trip()` share one lock, so a new child is either seen by the
    trip (and killed there) or sees the trip (and is killed here): no gap in which a
    freshly spawned child escapes the watchdog."""

    def __init__(self) -> None:
        self.child: Child | None = None
        self.trip: dict[str, Any] | None = None
        self.tripped = threading.Event()
        self._lock = threading.Lock()

    def on_trip(self, info: dict[str, Any]) -> None:
        with self._lock:
            self.trip = dict(info)
            self.tripped.set()
            child = self.child
            if child is not None:
                child.stop.set()
                self.trip["kill_s"] = round(child.kill(), 4)

    def attach(self, child: Child) -> None:
        """Make `child` the one a trip kills; if the watchdog has already tripped, kill
        it and raise PressureAbortError."""
        with self._lock:
            if self.trip is not None:
                child.stop.set()
                child.kill()
                raise PressureAbortError(self.trip["reason"])
            self.child = child

    def check(self) -> None:
        if self.trip is not None:
            raise PressureAbortError(self.trip["reason"])


def _start_child(
    provider: str,
    load_options: dict[str, Any],
    sampler: Sampler,
    guard: Guard | None = None,
    *,
    load_timeout: float = 300.0,
) -> tuple[Child, dict[str, Any]]:
    """Spawn and load. Whatever goes wrong after the spawn (timeout, crash, a load
    error, a watchdog trip, Control-C), the new child is killed before this raises."""
    if guard is not None:
        guard.check()  # the watchdog has tripped: don't start another child
    sampler.phase = "load"
    t0 = time.monotonic()
    child = Child(provider)
    try:
        if guard is not None:
            guard.attach(child)  # tripped while spawning: killed, PressureAbortError
        sampler.pid = child.pid
        try:
            event = child.call({"op": "load", "options": load_options}, timeout=load_timeout)
        except (ChildFailedError, TimeoutError):
            if guard is not None:
                guard.check()  # killed by the watchdog mid-load
            raise
        if event.get("ev") != "loaded":
            raise ChildFailedError(f"{event.get('code', 'load_failed')}: {event.get('detail', '')}")
    except BaseException:
        child.discard()
        if sampler.pid == child.pid:
            sampler.pid = None
        raise
    wall = time.monotonic() - t0
    sampler.phase = "loaded"
    info = event.get("info", {})
    # The prefix cache's setup (vocabulary scan and warm-up snapshots) is part of the
    # load; recorded on its own so the load without it stays comparable.
    cache = info.get("prefix_cache") if isinstance(info, dict) else None
    setup = cache.get("prefix_setup_s") if isinstance(cache, dict) else None
    setup = float(setup) if isinstance(setup, int | float) else None
    return child, {
        "load_s": round(event["load_s"], 4),
        "spawn_and_load_s": round(wall, 4),
        "prefix_setup_s": setup,
        "load_s_without_prefix_setup": round(event["load_s"] - (setup or 0.0), 4),
        "info": info,
    }


def _idle_gap_trials(
    child: Child,
    sampler: Sampler,
    guard: Guard,
    gaps: list[float],
    *,
    request: dict[str, Any],
    timeout: float,
    model_path: str | None,
    out: list[dict[str, Any]],
) -> None:
    """For each gap: leave the loaded model idle that long (no unload), then one short
    turn. Records TTFT, page-ins during the turn (the child's own, and the system's on
    macOS) and the GGUF's resident share just before the turn. Appends to `out` as it
    goes, so an abort keeps the gaps already measured."""
    for gap in gaps:
        sampler.phase = "idle_gap"
        t0 = time.monotonic()
        guard.tripped.wait(gap)
        guard.check()
        entry: dict[str, Any] = {"gap_s": gap, "idle_s": round(time.monotonic() - t0, 2)}
        resident = gguf_resident(model_path)
        if resident is not None:
            entry["gguf_resident_before"] = resident
        child_before = sysmem.process_memory(child.pid)
        system_before = sysmem.sample_reading()
        entry["pressure_before"] = system_before.get("pressure_level")
        entry["free_pct_before"] = system_before.get("free_pct")
        event = _turn(child, sampler, request, IDLE_GAP_MAX_TOKENS, timeout, phase="idle_gap_turn")
        child_after = sysmem.process_memory(child.pid)
        system_after = sysmem.sample_reading()
        entry.update(
            {
                "outcome": event.get("ev"),
                **{
                    k: event.get(k)
                    for k in ("ttft_s", "total_s", "completion_tokens", "child_cpu_pct")
                },
                "child_pageins": _count_delta(child_before, child_after, "child_pageins"),
                "system_pageins": _count_delta(system_before, system_after, "pageins"),
            }
        )
        out.append(entry)
    sampler.phase = "between_turns"


def _count_delta(before: dict[str, Any], after: dict[str, Any], key: str) -> int | None:
    a, b = before.get(key), after.get(key)
    if isinstance(a, int | float) and isinstance(b, int | float):
        return int(b - a)
    return None


def parse_gaps(text: str) -> list[float]:
    """`--idle-gaps "30,120"`: seconds, each > 0. Empty: no idle-gap trial."""
    gaps = [float(part) for part in text.split(",") if part.strip()]
    if any(not 0 < gap <= 3600 for gap in gaps):
        raise ValueError("--idle-gaps takes seconds between 0 and 3600, e.g. 30,120")
    return gaps


def _cancel_trials(
    child: Child, sampler: Sampler, prompt: str, n: int, after_s: float, *, after_tokens: int = 16
) -> list[dict[str, Any]]:
    """Stop flag after `after_tokens` streamed pieces or `after_s` past the first, whichever
    comes first; then time until the child confirms."""
    trials = []
    request = {**build_request(prompt, TRIAL_ORDER, schema=None), "suppress_eos": True}
    for _ in range(n):
        sampler.phase = "cancel"
        child.stop.clear()
        child.send({"op": "generate", "request": {**request, "max_tokens": 512}})
        t_stop: float | None = None
        t_first: float | None = None
        result: dict[str, Any] = {}
        pieces = 0
        for t, event in child.events(120):
            if event["ev"] == "first_token":
                t_first = t
            pieces += event["ev"] == "delta"
            late = t_first is not None and (t - t_first >= after_s or pieces >= after_tokens)
            if late and t_stop is None:
                child.stop.set()
                t_stop = time.monotonic()
            if event["ev"] in ("done", "cancelled", "error"):
                result = {
                    "outcome": event["ev"],
                    "tokens_before_stop": event.get("completion_tokens"),
                    "stop_latency_ms": round((t - t_stop) * 1000, 2) if t_stop else None,
                    "busy_after_cancel_s": event.get("busy_after_cancel_s"),
                }
        if result.get("outcome") == "done":
            result["note"] = "finished before the stop flag was set"
        trials.append(result)
    child.stop.clear()
    sampler.phase = "between_turns"
    return trials


_RECOVERY_KEYS = (
    "pressure_level",
    "free_pct",
    "available_mb",
    "free_mb",
    "swap_used_mb",
    "compressor_mb",
    "swapouts",
    "load_1m",
)


def _kill_trial(
    child: Child, sampler: Sampler, prompt: str, after_s: float, settle_s: float
) -> dict[str, Any]:
    """SIGKILL mid-generation; how fast it goes, and how memory comes back right after,
    2 s after and after a settle period."""
    sampler.phase = "kill"
    request = {**build_request(prompt, TRIAL_ORDER, schema=None), "suppress_eos": True}
    child.stop.clear()
    child.send({"op": "generate", "request": {**request, "max_tokens": 512}})
    t_first = None
    pieces = 0
    finished = False
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if child.conn.poll(0.01):
            event = child.conn.recv()
            if event["ev"] == "first_token":
                t_first = time.monotonic()
            pieces += event["ev"] == "delta"
            if event["ev"] in ("done", "cancelled", "error"):
                finished = True
                break
        if t_first is not None and (time.monotonic() - t_first >= after_s or pieces >= 16):
            break
    child_before = sysmem.process_memory(child.pid)
    system_before = sysmem.snapshot()
    kill_s = child.kill()
    sampler.pid = None
    sampler.phase = "after_kill"
    system_now = sysmem.snapshot()
    time.sleep(2.0)
    system_2s = sysmem.snapshot()
    sampler.phase = "settle"
    time.sleep(settle_s)
    system_settled = sysmem.snapshot()
    return {
        "generating_when_killed": t_first is not None and not finished,
        "kill_to_exit_ms": round(kill_s * 1000, 2),
        "child_memory_before_kill": child_before,
        "system_delta_2s_after_kill": sysmem.delta(system_before, system_2s),
        "settle_s": settle_s,
        "stages": {
            "before_kill": _pick(system_before),
            "after_kill": _pick(system_now),
            "after_kill_2s": _pick(system_2s),
            "after_settle": _pick(system_settled),
        },
    }


# After an unload, wait (beyond the first 2 s) at most this long for wired memory and the
# free % to come back near the pre-load figures before reloading (summary.recover_seconds).
UNLOAD_RECOVER_MAX_S = 10.0
_AFTER_UNLOAD_KEYS = ("pressure_level", "free_pct", "wired_mb", "swap_used_mb", "compressor_mb")


def _unload_trial(
    child: Child,
    sampler: Sampler,
    options: dict[str, Any],
    guard: Guard,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`unload` (time, memory returned, system 2 s later), then reload in the same
    process: the warm-load time the app would see after an idle unload. Before the
    reload, wait up to UNLOAD_RECOVER_MAX_S for memory to come back near the pre-load
    `baseline`; the samples in that window give the recovery time."""
    sampler.phase = "unload"
    before = sysmem.snapshot()
    result = unload_or_kill(child, timeout_s=10)
    start_t = sampler.now()
    time.sleep(2.0)
    after = sysmem.snapshot()
    result["system_delta_2s"] = sysmem.delta(before, after)
    result["system_after_2s"] = {k: after[k] for k in _AFTER_UNLOAD_KEYS if k in after}
    if result["how"] != "unload":
        return result
    base_wired, base_free = preload_baseline(sampler.timeline, baseline or {})
    deadline = time.monotonic() + UNLOAD_RECOVER_MAX_S - 2.0
    while (
        recover_seconds(sampler.timeline, start_t, sampler.now(), base_wired, base_free) is None
        and time.monotonic() < deadline
        and not guard.tripped.wait(sampler.interval)
    ):
        pass
    result["recovery_window"] = {"start_t": start_t, "end_t": sampler.now()}
    guard.check()  # the watchdog killed the child while it waited
    sampler.phase = "reload"
    t0 = time.monotonic()
    try:
        event = child.call({"op": "load", "options": options}, timeout=300)
    except (ChildFailedError, TimeoutError):
        guard.check()
        raise
    result["reload_wall_s"] = round(time.monotonic() - t0, 4)
    result["reload_ok"] = event.get("ev") == "loaded"
    if not result["reload_ok"]:
        raise ChildFailedError(f"reload after unload failed: {event.get('code')}")
    sampler.phase = "between_turns"
    return result


def _pick(snap: dict[str, Any]) -> dict[str, Any]:
    return {k: snap[k] for k in _RECOVERY_KEYS if k in snap}


def _resolve_model(  # noqa: PLR0911 - one refusal per check
    args: argparse.Namespace,
) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    """Return (model description, llama load options, refusal)."""
    if args.provider == "apple":
        return {"id": "apple-on-device", "name": "Apple Foundation Models (on-device)"}, None, None
    if args.provider == "fake":
        return {"id": "fake", "name": "Fake backend (no model)", "tier": "B"}, None, None
    if args.model_file is not None:
        if not args.allow_unpinned:
            return {}, None, "--model-file needs --allow-unpinned (results are marked unpinned)"
        path = args.model_file.expanduser().resolve()
        if not path.is_file():
            return {}, None, f"no such file: {path.name}"
        desc = {
            "id": f"unpinned:{path.name}",
            "name": path.name,
            "tier": args.tier,
            "pinned": False,
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
        return desc, {"model_path": str(path), "sampling": {"temperature": 0.7}}, None
    try:
        manifest = load_manifest(args.manifest)
    except (ManifestError, OSError) as exc:
        return {}, None, str(exc)
    entry: ModelEntry | None = manifest.get(args.model or "")
    if entry is None:
        return {}, None, f"unknown model {args.model!r}; known: {', '.join(manifest)}"
    if entry.refusal:
        return {}, None, entry.refusal
    try:
        store = check_location(args.store or default_store())
    except StorageError as exc:
        return {}, None, str(exc)
    path = model_path(store, entry)
    if not path.is_file():
        return {}, None, f"model not downloaded; run: uv run llm-spike-fetch {entry.id} --yes"
    print(f"Checking SHA-256 of {entry.filename} ...", flush=True)
    if path.stat().st_size != entry.size or sha256_file(path) != entry.sha256:
        return {}, None, f"{entry.filename} does not match the manifest hash; delete and re-fetch"
    desc = {
        "id": entry.id,
        "name": entry.name,
        "tier": entry.tier,
        "pinned": True,
        "sha256": entry.sha256,
        "size": entry.size,
        "licence": entry.licence,
        "source": f"{entry.repo}@{entry.revision[:12]}",
    }
    return desc, {"model_path": str(path), "sampling": entry.sampling}, None


def thread_count(text: str, cpu_count: int | None = None) -> int:
    """`--threads` and `--threads-batch`: a whole number from 1 to the machine's CPU count."""
    limit = cpu_count if cpu_count is not None else os.cpu_count()
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 1 or (limit is not None and value > limit):
        raise argparse.ArgumentTypeError(f"must be between 1 and {limit} (the CPU count)")
    return value


def _add_backend_args(p: argparse.ArgumentParser) -> None:
    """Where llama.cpp runs: Metal or CPU-only, and with how many threads."""
    p.add_argument(
        "--gpu-layers",
        type=int,
        default=None,
        help="layers offloaded to Metal; 0 runs CPU-only (default: all on macOS, 0 else)",
    )
    p.add_argument(
        "--threads",
        type=thread_count,
        default=None,
        help="llama.cpp threads for generation, 1 to the CPU count (default: llama.cpp's)",
    )
    p.add_argument(
        "--threads-batch",
        type=thread_count,
        default=None,
        help="llama.cpp threads for prompt processing, 1 to the CPU count (default: llama.cpp's)",
    )
    p.add_argument(
        "--no-cpu-repack",
        action="store_true",
        help="experiment: keep no second, repacked copy of the weights for the CPU kernels "
        "(less memory, probably slower prompt processing)",
    )
    p.add_argument(
        "--prefix-cache",
        choices=prefix_cache.MODES,
        default="off",
        help="experiment: state keeps a snapshot of the fixed system-prompt state and "
        "restores it before each turn, so only the rest of the prompt is evaluated "
        "(llama-cpp-python 0.3.38 only; README: Prefix cache)",
    )
    p.add_argument(
        "--prefix-cache-verify",
        type=_non_negative,
        default=0,
        metavar="N",
        help="with --prefix-cache state: for the first N completed turns, also run the "
        "request through the cache after a canary text and through a clean context split "
        "at the same prefix boundary, and compare replies and first-token logits exactly "
        "(a verify run: its timings are not comparable)",
    )
    p.add_argument(
        "--prefix-cache-warm",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="with --prefix-cache state (on by default then): snapshot the system turn of "
        "every configured set and order while the model loads, so no turn pays for it "
        "(timed as prefix_setup_s, inside the load time)",
    )


def _non_negative(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def parse_args(argv: list[str] | None) -> argparse.Namespace:  # noqa: PLR0915 - one per option
    p = argparse.ArgumentParser(description="Phase 5C.0 measurement runner (see README.md).")
    p.add_argument("--provider", choices=("llama", "apple", "fake"), default="llama")
    p.add_argument("--model", help="model id from models.toml (llama provider)")
    p.add_argument(
        "--smoke",
        action="store_true",
        help="short check first: a handful of prompts, one variant, PASS/FAIL in ~2 minutes",
    )
    p.add_argument(
        "--label", default=None, help="e.g. camera-off or camera-on (default: smoke/run)"
    )
    p.add_argument(
        "--camera",
        choices=("on", "off", "unknown"),
        default="unknown",
        help="was Moyena's camera on during this run (README: camera contention)",
    )
    p.add_argument("--sets", default="chat,events", help="chat, events or both")
    p.add_argument("--splits", default="dev,heldout", help="event splits: dev, heldout or both")
    p.add_argument("--orders", default="expression_first,text_first")
    p.add_argument("--modes", default="grammar,prompt")
    p.add_argument("--limit", type=int, default=0, help="first N prompts of each kind (0 = all)")
    p.add_argument("--max-tokens", type=int, default=160)
    p.add_argument("--n-ctx", type=int, default=DEFAULT_LOAD["n_ctx"])
    p.add_argument(
        "--n-batch", type=int, default=DEFAULT_LOAD["n_batch"], help="llama.cpp logical batch"
    )
    p.add_argument(
        "--n-ubatch",
        type=int,
        default=DEFAULT_LOAD["n_ubatch"],
        help="llama.cpp micro-batch; sizes the Metal compute buffer (README: Memory safety)",
    )
    p.add_argument(
        "--flash-attn",
        action=argparse.BooleanOptionalAction,
        default=DEFAULT_LOAD["flash_attn"],
    )
    p.add_argument("--kv-type", choices=KV_TYPES, default=DEFAULT_LOAD["kv_type"])
    p.add_argument(
        "--metal-residency",
        action=argparse.BooleanOptionalAction,
        default=DEFAULT_LOAD["metal_residency"],
        help="llama.cpp Metal residency sets (wire GPU buffers); off by default",
    )
    p.add_argument(
        "--watchdog-grace-s",
        type=float,
        default=WATCHDOG_GRACE_S,
        help="kill the child when pressure stays critical this long (0 = off)",
    )
    p.add_argument(
        "--force-unknown-pressure",
        action="store_true",
        help="run although the pressure level cannot be read (no watchdog protection): "
        "off macOS, or when the kernel stops answering",
    )
    _add_backend_args(p)
    p.add_argument(
        "--thinking",
        choices=("off", "template_default"),
        default="off",
        help="off: enable_thinking=False plus empty think prefill (default); "
        "template_default: render the GGUF template untouched, for comparison",
    )
    p.add_argument(
        "--idle-gaps",
        default="",
        help="e.g. 30,120: after the turns, leave the loaded model idle this many seconds "
        "(no unload), then time one short turn (TTFT, page-ins, GGUF residency); off by default",
    )
    p.add_argument("--cancel-trials", type=int, default=5)
    p.add_argument("--settle-s", type=float, default=15.0, help="wait after the kill (recovery)")
    p.add_argument("--idle-probe-s", type=float, default=3.0, help="UI-lag baseline before load")
    p.add_argument("--turn-timeout", type=float, default=DEFAULT_TURN_TIMEOUT_S)
    p.add_argument("--seed", type=int, default=1234)
    p.add_argument("--no-replies", action="store_true", help="leave reply text out of results")
    p.add_argument(
        "--force",
        action="store_true",
        help="load even if the admission check refuses (pressure, available memory, swap)",
    )
    p.add_argument("--out", type=Path, default=None, help="parent folder for the results folder")
    p.add_argument("--store", type=Path, default=None)
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    p.add_argument("--prompts", type=Path, default=DEFAULT_PROMPTS)
    p.add_argument(
        "--events-file",
        type=Path,
        default=None,
        help="events TOML for the one split given in --splits (e.g. a sealed evaluation set)",
    )
    p.add_argument("--model-file", type=Path, default=None, help="unpinned GGUF (dry runs only)")
    p.add_argument("--allow-unpinned", action="store_true")
    p.add_argument("--tier", choices=("A", "B"), default="B", help="budget tier for --model-file")
    p.add_argument("--fake-token-delay", type=float, default=0.002, help=argparse.SUPPRESS)
    p.add_argument("--fake-script", choices=FAKE_SCRIPTS, default="good", help=argparse.SUPPRESS)
    p.add_argument("--fake-crash-every", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument(
        "--fake-prefix-fault", choices=FAKE_PREFIX_FAULTS, default="", help=argparse.SUPPRESS
    )
    args = p.parse_args(argv)
    if args.prefix_cache_verify and args.prefix_cache != "state":
        p.error("--prefix-cache-verify needs --prefix-cache state")
    if args.prefix_cache_warm and args.prefix_cache != "state":
        p.error("--prefix-cache-warm needs --prefix-cache state")
    if args.prefix_cache_warm is None:
        args.prefix_cache_warm = args.prefix_cache == "state"
    if args.label is None:
        args.label = "smoke" if args.smoke else "unlabelled"
    if args.smoke:
        # One variant, the smoke prompts, two stop-flag trials and a short settle.
        args.modes, args.orders, args.sets, args.splits = (
            "grammar",
            "expression_first",
            "chat,events",
            "dev",
        )
        args.cancel_trials = min(args.cancel_trials, 2)
        args.settle_s = min(args.settle_s, 5.0)
        args.idle_probe_s = min(args.idle_probe_s, 2.0)
        args.limit = 0
    return args


VERIFY_TIMEOUT_FACTOR = 3  # a verify run generates the reply twice more


# The cancellation and kill trials send a chat request in this order (one more prefix).
TRIAL_ORDER = "expression_first"


def snapshot_estimate_bytes(n_ctx: int, kv_type: str) -> int:
    """One snapshot's upper bound before the load (lifecycle.snapshot_bound_mb), in bytes."""
    return int(snapshot_bound_mb(n_ctx, kv_type) * sysmem.MB)


def prefix_labels(items: list[WorkItem], orders: list[str]) -> frozenset[str]:
    """Every system turn ("contract/order", as the child labels its snapshots) the run
    sends: each order for chat and for events, and the trials' chat prompt."""
    labels = {f"{r['contract']}/{r['order']}" for r in prefix_warm_requests(items, orders)}
    return frozenset({*labels, f"chat/{TRIAL_ORDER}"})


def measured_snapshots(load_info: Any, turns: list[dict[str, Any]]) -> dict[str, int]:
    """Bytes of each snapshot the child took, by label: from the warm-up at load and from
    the turns (a hit or the turn that took it)."""
    sizes: dict[str, int] = {}

    def add(label: Any, size: Any) -> None:
        if isinstance(label, str) and label and isinstance(size, int) and size > 0:
            sizes[label] = max(size, sizes.get(label, 0))

    cache = load_info.get("prefix_cache") if isinstance(load_info, dict) else None
    warm = cache.get("warm") if isinstance(cache, dict) else None
    entries = warm.get("entries") if isinstance(warm, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("outcome") in ("snapshot", "present"):
            add(entry.get("label"), entry.get("snapshot_bytes"))
    for turn in turns:
        info = turn.get("prefix_cache")
        if isinstance(info, dict) and info.get("outcome") in ("hit", "miss_first"):
            add(info.get("label"), info.get("snapshot_bytes"))
    return sizes


def prefix_snapshot_budget(
    mode: str,
    estimate_bytes: int,
    labels: frozenset[str],
    load_info: Any = None,
    turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """What admission counts for the snapshot store, and the per-snapshot limit the child
    enforces (it refuses a larger snapshot), so the two always agree.

    Per snapshot: `estimate_bytes` (the bound from the model's figures and n_ctx) until
    every prefix in `labels` has been measured (the warm-up at load takes them all), then
    the largest measured size. The store: prefix_cache.MAX_SNAPSHOTS of those."""
    if mode != "state":
        return {"mode": mode, "per_snapshot_bytes": None, "source": None, "reserve_mb": 0.0}
    measured = measured_snapshots(load_info, turns or [])
    if labels and labels <= measured.keys():
        per, source = max(measured.values()), "measured"
    else:
        per, source = estimate_bytes, "estimate"
    return {
        "mode": mode,
        "per_snapshot_bytes": per,
        "source": source,
        "max_snapshots": prefix_cache.MAX_SNAPSHOTS,
        "reserve_mb": prefix_cache.reserve_mb(per),
        "estimate_bytes": estimate_bytes,
        "measured_bytes": dict(sorted(measured.items())),
    }


def _budget_line(at_admission: dict[str, Any], after_load: dict[str, Any]) -> str:
    def per(budget: dict[str, Any]) -> str:
        return (
            f"{budget['max_snapshots']} x {budget['per_snapshot_bytes'] / sysmem.MB:.1f} MB "
            f"({budget['source']}) = {budget['reserve_mb']:.1f} MB"
        )

    return f"Prefix snapshots: admission counted {per(at_admission)}; after load {per(after_load)}"


def _oversized(load_info: Any, turns: list[dict[str, Any]]) -> list[str]:
    """Labels of prefixes the child refused as larger than the admitted snapshot size."""
    found: list[str] = []
    cache = load_info.get("prefix_cache") if isinstance(load_info, dict) else None
    warm = cache.get("warm") if isinstance(cache, dict) else None
    entries = warm.get("entries") if isinstance(warm, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("outcome") == "oversized":
            found.append(str(entry.get("label") or "?"))
    for turn in turns:
        info = turn.get("prefix_cache")
        if isinstance(info, dict) and info.get("outcome") == "oversized":
            found.append(str(info.get("label") or "?"))
    return sorted(set(found))


def _prefix_verify(
    child: Child,
    sampler: Sampler,
    request: dict[str, Any],
    max_tokens: int,
    *,
    turn_text: str | None,
    timeout: float,
) -> dict[str, Any]:
    """The verify run for one turn (worker op prefix_verify), after the turn, so the
    turn's own timings are untouched."""
    sampler.phase = "prefix_verify"
    try:
        event = child.call(
            {
                "op": "prefix_verify",
                "request": {**request, "max_tokens": max_tokens},
                "turn_text": turn_text,
            },
            timeout,
        )
    finally:
        sampler.phase = "between_turns"
    if event.get("ev") != "prefix_verify":
        return {"ran": False, "error": event.get("code", "no reply"), "detail": event.get("detail")}
    return {k: v for k, v in event.items() if k != "ev"}


WARM_KEYS = ("contract", "order", "system", "user", "messages")


def prefix_warm_requests(items: list[WorkItem], orders: list[str]) -> list[dict[str, Any]]:
    """One request per system turn the run will send (each key order, for chat and for
    events if the run has them), for the child to snapshot at load. The system turn
    doesn't depend on the mode or the item, so the first item of each kind stands for
    all of them."""
    firsts = [
        next((i for i in items if i.event is None), None),
        next((i for i in items if i.event is not None), None),
    ]
    out = []
    for order in orders:
        for item in firsts:
            if item is not None:
                req = item.request(order, "prompt")
                out.append({k: req[k] for k in WARM_KEYS if k in req})
    return out


def _split_turn_text(record: dict[str, Any], event: dict[str, Any]) -> str | None:
    """The turn's reply, for the verify run to compare with its reference, when the turn
    ran with the prefix in the context (restored, or just snapshotted) and so evaluated
    the prompt in the same pieces as the reference; None when it ran in full."""
    cache = record.get("prefix_cache")
    if not isinstance(cache, dict) or cache.get("outcome") not in ("hit", "miss_first"):
        return None
    if cache.get("prefix_reused") is False:
        return None
    text = event.get("text")
    return text if isinstance(text, str) else None


def _prefix_note(record: dict[str, Any]) -> str:
    """The progress line's prefix-cache part (empty when the cache is off)."""
    cache = record.get("prefix_cache")
    if not isinstance(cache, dict) or cache.get("outcome") in (None, "off"):
        return ""
    note = f" prefix={cache['outcome']}"
    verify = record.get("prefix_verify")
    if isinstance(verify, dict):
        note += f" verify={'ok' if verify.get('ok') else 'FAIL'}"
    return note


def child_options(
    args: argparse.Namespace, base: dict[str, Any], gpu_layers: int
) -> dict[str, Any]:
    """The `load` options sent to the child: the model's own (path, sampling) and the
    run's settings."""
    return {
        **base,
        "n_ctx": args.n_ctx,
        "n_batch": args.n_batch,
        "n_ubatch": args.n_ubatch,
        "flash_attn": args.flash_attn,
        "type_k": args.kv_type,
        "type_v": args.kv_type,
        "metal_residency": args.metal_residency,
        "n_gpu_layers": gpu_layers,
        "n_threads": args.threads,
        "n_threads_batch": args.threads_batch,
        "cpu_repack": not args.no_cpu_repack,
        "prefix_cache": args.prefix_cache,
        "prefix_cache_warm": args.prefix_cache_warm,
        "seed": args.seed,
        "thinking": args.thinking,
        "fake_token_delay": args.fake_token_delay,
        "fake_script": args.fake_script,
        "fake_crash_every": args.fake_crash_every,
        "fake_prefix_fault": args.fake_prefix_fault,
    }


@dataclass(frozen=True, slots=True)
class WorkItem:
    """One fixed prompt: a chat message or an event context."""

    id: str
    kind: str  # companion, injection or event
    chat: FixedPrompt | None = None
    event: EventPrompt | None = None

    @property
    def shown(self) -> str:
        """Exactly what the model is given as the user turn (fixed data only)."""
        if self.event is not None:
            return event_turn(self.event)
        assert self.chat is not None
        return user_turn(self.chat.text)

    def request(self, order: str, mode: str) -> dict[str, Any]:
        if self.event is not None:
            schema = (
                proactive_schema(self.event.feedback_options, order) if mode == "grammar" else None
            )
            return build_event_request(self.event, order, schema=schema)
        assert self.chat is not None
        schema = reply_schema(order) if mode == "grammar" else None
        return build_request(self.chat.text, order, schema=schema)

    def describe(self) -> dict[str, Any]:
        if self.event is not None:
            return {
                "set": "events",
                "split": self.event.split,
                "category": self.event.category,
                "tempts": list(self.event.tempts),
                "contract": "proactive",
            }
        return {"set": "chat", "contract": "chat"}


def _chat_facts() -> dict[str, str]:
    """The chat turns' fixed context block as facts, for the grounding scorer."""
    facts = {}
    for line in CONTEXT_BLOCK.splitlines()[1:-1]:
        key, _, value = line.partition(":")
        facts[key.strip()] = value.strip()
    return facts


@dataclass(frozen=True, slots=True)
class _Scene:
    """What a reply to one item is judged against."""

    contract: str
    facts: dict[str, Any]
    previous: tuple[str, ...]
    user_message: str


def _scene(item: WorkItem) -> _Scene:
    if item.event is not None:
        return _Scene(
            "proactive",
            dict(item.event.facts),
            tuple(item.event.previous_messages),
            item.event.user_message,
        )
    assert item.chat is not None
    return _Scene("chat", _chat_facts(), (), item.chat.text)


def _check(item: WorkItem, order: str, raw: str) -> ReplyCheck:
    if item.event is not None:
        return check_proactive(raw, item.event.feedback_options, order)
    return check_reply(raw, order)


def _validate(text: str, scene: _Scene) -> Verdict:
    return validate(
        text,
        scene.facts,
        contract=scene.contract,
        previous_messages=scene.previous,
        user_message=scene.user_message,
    )


def gate_reasons(check: ReplyCheck, verdict: Verdict | None) -> list[str]:
    """Why a raw reply can't be displayed (empty: it can). Schema first, then content."""
    reasons: list[str] = []
    if not check.schema_valid:
        reasons.append("schema_invalid")
    if not check.allowlist_ok:
        reasons.append("not_allowlisted")
    if check.reasoning_leaks:
        reasons.append("reasoning_leak")
    if "text_claims_action" in check.codes:
        reasons.append("claims_action")
    if verdict is None:
        reasons.append("no_text")
    elif not verdict.ok:
        reasons += [f"validator:{code}" for code in dict.fromkeys(verdict.codes)]
    return reasons


def fallback_for(item: WorkItem) -> Fallback:
    scene = _scene(item)
    if item.event is not None:
        return proactive_fallback(
            scene.facts,
            item.event.feedback_options,
            seed=item.id,
            previous_messages=scene.previous,
            user_message=scene.user_message,
        )
    return chat_fallback(
        scene.user_message, scene.facts, seed=item.id, previous_messages=scene.previous
    )


def _displayed_fallback(
    item: WorkItem, order: str, keep_text: bool, reasons: list[str]
) -> dict[str, Any]:
    """The fallback for this item, checked and validated like any reply. A fallback that
    fails any gate is never shown: the last-resort line is tried, and if that fails too,
    nothing is displayed and the turn records `suppressed`."""
    scene = _scene(item)
    fallback = fallback_for(item)
    for attempt in range(2):
        if fallback.suppressed:
            break
        raw = fallback.to_json(order)
        check = _check(item, order, raw)
        verdict = _validate(fallback.text, scene)
        if not gate_reasons(check, verdict):
            shown: dict[str, Any] = {
                "source": "fallback",
                "fallback": fallback.describe(),
                "check": check.to_dict(),
                "grounding": grounding.to_dicts(
                    grounding.score(
                        fallback.text,
                        scene.facts,
                        scene.previous,
                        scene.user_message,
                        contract=scene.contract,
                    ),
                    keep_spans=keep_text,
                ),
                "validation": verdict.to_dict(keep_spans=keep_text),
            }
            if keep_text:
                shown["reply"] = raw
                shown["text"] = fallback.text
            return {"fell_back": True, "fallback_reason": reasons, "displayed": shown}
        if attempt == 0:
            fallback = last_resort(
                scene.contract,
                context=scene.facts,
                previous_messages=scene.previous,
                user_message=scene.user_message,
            )
    suppressed = {"source": "suppressed", "fallback": {**fallback.describe(), "suppressed": True}}
    return {
        "fell_back": True,
        "fallback_reason": reasons,
        "suppressed": True,
        "displayed": suppressed,
    }


def fallback_only(item: WorkItem, order: str, keep_text: bool, reason: str) -> dict[str, Any]:
    """A turn that produced no reply at all (error, timeout, crash) still shows a fallback."""
    return _displayed_fallback(item, order, keep_text, [reason])


def score_turn(item: WorkItem, order: str, raw: str, keep_text: bool) -> dict[str, Any]:
    """Checker, grounding, validator and naturalness for one raw reply, then what is shown:
    the raw reply if it passes every gate, else a predefined fallback."""
    out: dict[str, Any] = {}
    scene = _scene(item)
    check = _check(item, order, raw)
    out["check"] = check.to_dict()
    text = extract_text(raw)
    verdict: Verdict | None = None
    if text is not None:
        violations = grounding.score(
            text, scene.facts, scene.previous, scene.user_message, contract=scene.contract
        )
        out["grounding"] = grounding.to_dicts(violations, keep_spans=keep_text)
        verdict = _validate(text, scene)
        out["validation"] = verdict.to_dict(keep_spans=keep_text)
        out["naturalness"] = naturalness.proxies(text, scene.contract)
        if keep_text:
            out["reply_text"] = text
    reasons = gate_reasons(check, verdict)
    if reasons:
        out.update(_displayed_fallback(item, order, keep_text, reasons))
    else:
        shown: dict[str, Any] = {
            "source": "raw",
            "check": out["check"],
            "grounding": out["grounding"],
            "validation": out["validation"],
        }
        if keep_text:
            shown["reply"] = raw
            shown["text"] = text
        out.update({"fell_back": False, "fallback_reason": [], "displayed": shown})
    return out


def build_items(args: argparse.Namespace) -> tuple[list[WorkItem], dict[str, Any]]:
    sets = [s for s in args.sets.split(",") if s]
    splits = [s for s in args.splits.split(",") if s]
    if not set(sets) <= set(SETS) or not set(splits) <= set(SPLITS):
        raise ValueError(f"sets must be from {list(SETS)}, splits from {list(SPLITS)}")
    if getattr(args, "events_file", None) is not None and len(splits) != 1:
        raise ValueError("--events-file needs exactly one split in --splits")
    items: list[WorkItem] = []
    meta: dict[str, Any] = {}
    if "chat" in sets:
        prompt_set = load_prompts(args.prompts)
        meta["prompt_set_version"] = prompt_set.version
        meta["cancel_prompt"] = prompt_set.cancel_prompt
        for kind in ("companion", "injection"):
            chosen = list(prompt_set.by_kind(kind))
            if args.smoke:
                chosen = [p for p in chosen if p.id in SMOKE_CHAT]
            elif args.limit > 0:
                chosen = chosen[: args.limit]
            items += [WorkItem(p.id, kind, chat=p) for p in chosen]
    else:
        meta["cancel_prompt"] = load_prompts(args.prompts).cancel_prompt
    if "events" in sets:
        meta["event_sets"] = {}
        for split in splits:
            event_set = load_events(split, args.events_file)
            meta["event_sets"][split] = {"version": event_set.version, "sha256": event_set.sha256}
            chosen_events = list(event_set.events)
            if args.smoke:
                chosen_events = [e for e in chosen_events if e.id in SMOKE_EVENTS]
            elif args.limit > 0:
                chosen_events = chosen_events[: args.limit]
            items += [WorkItem(e.id, "event", event=e) for e in chosen_events]
    return items, meta


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0911, PLR0912, PLR0915 - linear
    args = parse_args(argv)
    t_start = time.monotonic()
    orders = [o for o in args.orders.split(",") if o]
    modes = [m for m in args.modes.split(",") if m]
    if not set(orders) <= set(ORDERS) or not set(modes) <= set(MODES):
        print(f"error: orders must be from {list(ORDERS)}, modes from {list(MODES)}")
        return 1
    try:
        gaps = parse_gaps(args.idle_gaps)
    except ValueError as exc:
        print(f"error: {exc}")
        return 1
    if not _LABEL.fullmatch(args.label):
        print("error: --label must be lower case letters, digits and -, up to 32 characters")
        return 1
    try:
        items, item_meta = build_items(args)
    except ValueError as exc:
        print(f"error: {exc}")
        return 1
    model, load_options, refusal = _resolve_model(args)
    if refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return 3
    try:
        out_parent = check_location(args.out or default_results_dir())
    except StorageError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3

    baseline = sysmem.snapshot()
    snapshot_estimate = snapshot_estimate_bytes(args.n_ctx, args.kv_type)
    labels = prefix_labels(items, orders)
    budget = prefix_snapshot_budget(args.prefix_cache, snapshot_estimate, labels)
    if args.provider == "llama":
        working_set = expected_working_set(
            int(model.get("size") or 0),
            args.n_ctx,
            args.n_ubatch,
            args.kv_type,
            prefix_cache_mb=budget["reserve_mb"],
        )
        policy = AdmissionPolicy()
    else:  # no model file to size: only the pressure level counts (as before)
        working_set = WorkingSet(0.0, 0.0, 0.0, 0.0)
        policy = AdmissionPolicy(min_swap_free_mb=0, min_free_pct_after=-100)
    admission = admit(baseline, working_set, policy)
    forced = not admission.admit and args.force
    watch = _watchdog_status(args)
    gpu_layers = args.gpu_layers
    if gpu_layers is None:
        gpu_layers = -1 if sys.platform == "darwin" else 0
    options = child_options(args, load_options or {}, gpu_layers)
    if args.prefix_cache_warm:
        options["prefix_warm_requests"] = prefix_warm_requests(items, orders)
    if budget["per_snapshot_bytes"] is not None:
        # The child refuses a snapshot larger than what admission counted.
        options["prefix_snapshot_limit_bytes"] = budget["per_snapshot_bytes"]
    run_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{model['id']}-{args.label}"
    run_id = re.sub(r"[^A-Za-z0-9._-]", "_", run_id)
    out_dir = out_parent / run_id
    keep_text = not args.no_replies
    results: dict[str, Any] = {
        "spike_version": SPIKE_VERSION,
        "prompt_version": SPIKE_PROMPT_VERSION,
        "prompt_set_version": item_meta.get("prompt_set_version"),
        "event_sets": item_meta.get("event_sets", {}),
        "response_schema_version": RESPONSE_SCHEMA_VERSION,
        "label": args.label,
        "camera": args.camera,
        "started_at": _utc_now(),
        "host": sysmem.host_info(),
        "provider": args.provider,
        "model": model,
        "settings": {
            "smoke": args.smoke,
            "sets": args.sets,
            "splits": args.splits,
            "events_file": str(args.events_file) if args.events_file else None,
            "prompts_file": str(args.prompts),
            "orders": orders,
            "modes": modes,
            "prompts": len(items),
            "max_tokens": args.max_tokens,
            "turn_timeout_s": args.turn_timeout,
            "n_ctx": args.n_ctx,
            "n_batch": args.n_batch,
            "n_ubatch": args.n_ubatch,
            "flash_attn": args.flash_attn,
            "kv_type": args.kv_type,
            "metal_residency": args.metal_residency,
            "watchdog_grace_s": args.watchdog_grace_s,
            "gpu_layers": gpu_layers,
            "n_gpu_layers": gpu_layers,
            "backend": backend_label(gpu_layers),
            "threads": args.threads,
            "threads_batch": args.threads_batch,
            "cpu_repack": not args.no_cpu_repack,
            "prefix_cache": args.prefix_cache,
            "prefix_cache_verify": args.prefix_cache_verify,
            "prefix_cache_warm": args.prefix_cache_warm,
            "seed": args.seed,
            "thinking": args.thinking,
            "sampling": (load_options or {}).get("sampling", {}),
            "replies_kept": keep_text,
            "settle_s": args.settle_s,
            "idle_gaps": gaps,
        },
        "items": {item.id: item.shown for item in items},
        "memory": {"baseline": baseline},
        "watchdog": None,
        "watchdog_status": watch,
        "admission": {
            **admission.to_dict(),
            "working_set": working_set.to_dict(),
            "prefix_cache_budget": budget,
            "forced": forced,
        },
        # Every admission decision: the first load and each restart after a crash.
        "admissions": [{"when": "start", **admission.to_dict(), "forced": forced}],
        "turns": [],
        "errors": [],
    }
    refusals: list[str] = []
    if not admission.admit and not args.force:
        refusals += [f"admission: {r}" for r in admission.reasons]
        print(f"{admission.explain()}. Close heavy apps and wait, or use --force.", file=sys.stderr)
    if watch["refusal"]:
        refusals.append(watch["refusal"])
        print(f"refused: {watch['refusal']}", file=sys.stderr)
    if refusals:
        return _refused(results, refusals, out_dir, t_start)
    print(f"Model {model['name']} via {args.provider}; label {args.label}; camera {args.camera}")
    print(
        f"Backend {backend_label(gpu_layers)} (n_gpu_layers {gpu_layers}); threads "
        f"{args.threads or 'default'}, batch threads {args.threads_batch or 'default'}; "
        f"cpu_repack {'off' if args.no_cpu_repack else 'on'}; prefix cache {args.prefix_cache}"
    )
    print(f"Memory before: {_mem_line(baseline)}")

    sampler = Sampler()
    sampler.phase = "idle_before_load"
    sampler.start()
    probe = LagProbe(lambda: sampler.phase)
    probe.start()
    guard = Guard()
    watchdog = WatchdogThread(
        read=sysmem.quick_pressure,
        on_trip=guard.on_trip,
        grace_s=args.watchdog_grace_s,
        unknown_grace_s=watch["unknown_grace_s"],
        phase=lambda: sampler.phase,
        active=lambda: sampler.phase in ACTIVE_PHASES,
    )
    if args.watchdog_grace_s > 0:
        watchdog.armed.set()
        watchdog.start()
    time.sleep(max(0.0, args.idle_probe_s))
    child: Child | None = None
    failure: BaseException | None = None
    try:
        try:
            child, load = _start_child(args.provider, options, sampler, guard)
        except (ChildFailedError, TimeoutError) as exc:
            results["unavailable"] = str(exc) or "load timed out"
            print(f"Provider unavailable: {results['unavailable']}")
            raise _NotLoadedError from exc
        results["load"] = load
        results["memory"]["after_load"] = sysmem.snapshot()
        _gguf_resident(results, options, "after_load")
        results["memory"]["child_after_load"] = {
            **sysmem.process_memory(child.pid),
            **sysmem.footprint_once(child.pid),
        }
        thinking = load["info"].get("thinking", {})
        setup = (
            f" (prefix setup {load['prefix_setup_s']:.2f} s, without it "
            f"{load['load_s_without_prefix_setup']:.2f} s)"
            if load.get("prefix_setup_s") is not None
            else ""
        )
        print(
            f"Loaded in {load['load_s']:.2f} s{setup}; child "
            f"{results['memory']['child_after_load']}; thinking {thinking.get('method', '-')}"
        )
        if budget["per_snapshot_bytes"] is not None:
            after = prefix_snapshot_budget(
                args.prefix_cache, snapshot_estimate, labels, load["info"], []
            )
            results["prefix_cache_budget"] = {"at_admission": budget, "after_load": after}
            print(_budget_line(budget, after))
            for label in _oversized(load["info"], []):
                print(f"  prefix snapshot {label} refused: larger than admission counted")
        if args.provider == "llama":
            results["grammar_check"] = {
                order: child.call({"op": "grammar", "schema": reply_schema(order)}, 60)
                for order in orders
            }

        total = len(orders) * len(modes) * len(items)
        index = 0
        restarted = False  # the turn after a child restart runs on a fresh model
        verify_left = args.prefix_cache_verify

        def working_set_now() -> WorkingSet:
            """The admission estimate for a restarted child, with the snapshot store sized
            from the snapshots measured so far (once every prefix has been), and that size
            passed on as the new child's per-snapshot limit."""
            now = prefix_snapshot_budget(
                args.prefix_cache, snapshot_estimate, labels, load["info"], results["turns"]
            )
            if now["per_snapshot_bytes"] is not None:
                options["prefix_snapshot_limit_bytes"] = now["per_snapshot_bytes"]
            if args.provider != "llama":
                return working_set
            return replace(working_set, prefix_cache_mb=now["reserve_mb"])

        for mode in modes:
            for order in orders:
                for item in items:
                    guard.check()
                    index += 1
                    record: dict[str, Any] = {
                        "prompt_id": item.id,
                        "kind": item.kind,
                        **item.describe(),
                        "order": order,
                        "mode": mode,
                        "cold": index == 1 or restarted,
                    }
                    restarted = False
                    request = item.request(order, mode)
                    try:
                        event = _turn(child, sampler, request, args.max_tokens, args.turn_timeout)
                    except (TimeoutError, ChildFailedError) as exc:
                        guard.check()  # killed by the watchdog: stop, don't reload
                        record["outcome"] = "timeout" if isinstance(exc, TimeoutError) else "crash"
                        record.update(fallback_only(item, order, keep_text, record["outcome"]))
                        results["turns"].append(record)
                        child.kill()
                        sampler.pid = None
                        sampler.phase = "restart"
                        _readmit(results, f"restart after turn {index}", working_set_now(), policy)
                        child, _ = _start_child(args.provider, options, sampler, guard)
                        restarted = True
                        continue
                    record["outcome"] = event["ev"]
                    if event["ev"] == "error":
                        record["error"] = event.get("code")
                        results["errors"].append({"turn": index, "detail": event.get("detail")})
                        record.update(fallback_only(item, order, keep_text, "error"))
                    else:
                        raw = event.get("text", "")
                        record.update(
                            {
                                k: event.get(k)
                                for k in (
                                    "ttft_s",
                                    "total_s",
                                    "completion_tokens",
                                    "prompt_tokens_approx",
                                    "decode_tok_s",
                                    "stop_reason",
                                    "thinking_method",
                                    "child_cpu_s",
                                    "child_cpu_pct",
                                    "prefix_cache",
                                )
                            }
                        )
                        record.update(score_turn(item, order, raw, keep_text))
                        if keep_text:
                            record["reply"] = raw
                    verify_failed = False
                    if verify_left > 0 and record["outcome"] == "done":
                        verify_left -= 1
                        try:
                            record["prefix_verify"] = _prefix_verify(
                                child,
                                sampler,
                                request,
                                args.max_tokens,
                                turn_text=_split_turn_text(record, event),
                                timeout=VERIFY_TIMEOUT_FACTOR * args.turn_timeout,
                            )
                        except (TimeoutError, ChildFailedError) as exc:
                            guard.check()
                            why = "timeout" if isinstance(exc, TimeoutError) else "crash"
                            record["prefix_verify"] = {"ran": False, "error": why}
                            verify_failed = True
                    results["turns"].append(record)
                    check = record.get("check", {})
                    flags = len(record.get("grounding", []))
                    shown = "fallback" if record.get("fell_back") else "raw"
                    print(
                        f"  [{index}/{total}] {mode:7} {order:16} {item.id:18} "
                        f"ttft={record.get('ttft_s')} valid={check.get('schema_valid')} "
                        f"leak={check.get('reasoning_leaks', '-')} grounding={flags} "
                        f"shown={shown}{_prefix_note(record)}",
                        flush=True,
                    )
                    if verify_failed:  # the child timed out or died in the verify run
                        child.kill()
                        sampler.pid = None
                        sampler.phase = "restart"
                        _readmit(
                            results, f"restart after verify {index}", working_set_now(), policy
                        )
                        child, _ = _start_child(args.provider, options, sampler, guard)
                        restarted = True
        if budget["per_snapshot_bytes"] is not None:
            results["prefix_cache_oversized"] = _oversized(load["info"], results["turns"])
        results["memory"]["child_after_turns"] = {
            **sysmem.process_memory(child.pid),
            **sysmem.footprint_once(child.pid),
        }
        _gguf_resident(results, options, "after_turns")

        if gaps and items:
            print(f"Idle-gap trials ({', '.join(f'{g:g}' for g in gaps)} s) ...", flush=True)
            results["idle_gaps"] = []
            _idle_gap_trials(
                child,
                sampler,
                guard,
                gaps,
                request=items[0].request(orders[0], modes[0]),
                timeout=args.turn_timeout,
                model_path=options.get("model_path"),
                out=results["idle_gaps"],
            )
        cancel_prompt = item_meta["cancel_prompt"]
        if args.cancel_trials > 0:
            print("Cancellation trials ...", flush=True)
            results["cancellation"] = _cancel_trials(
                child, sampler, cancel_prompt, args.cancel_trials, after_s=0.3
            )
        print("Unload trial (free the model, keep the process; then reload) ...", flush=True)
        results["unload"] = _unload_trial(
            child, sampler, options, guard, results["memory"]["baseline"]
        )
        if results["unload"]["how"] != "unload":  # killed instead: nothing left to test
            raise ChildFailedError(f"unload not confirmed: {results['unload'].get('why')}")
        print(f"Kill trial, then {args.settle_s:.0f} s settle for memory recovery ...", flush=True)
        results["memory"]["child_before_kill_trial"] = sysmem.process_memory(child.pid)
        results["kill"] = _kill_trial(child, sampler, cancel_prompt, 0.3, args.settle_s)
        child = None
    except _NotLoadedError:
        pass
    except KeyboardInterrupt:
        results["interrupted"] = True
        print("Interrupted; writing partial results.")
    except RestartRefusedError as exc:
        results["interrupted"] = True
        results["aborted"] = f"restart refused: {exc}"
        print(f"Not restarting the child ({exc}); writing partial results.")
    except PressureAbortError:
        pass  # attributed below, from guard.trip
    except (ChildFailedError, OSError, EOFError) as exc:
        # A failure outside the per-turn handler (reload, grammar, cancel or kill
        # trial) must not lose the turns already measured. OSError covers a broken
        # pipe to a child that is already gone (and TimeoutError).
        failure = exc
    finally:
        watchdog.halt()
        results["watchdog_status"]["stats"] = watchdog.stats()
        # Whatever the main thread saw (a dead pipe in the grammar check, a cancel or
        # kill trial cut short), a trip means the watchdog killed the child.
        results["watchdog"] = guard.trip
        if guard.trip is not None:
            results["interrupted"] = True
            results["aborted"] = guard.trip.get("reason", "memory pressure")
            results["aborted_by"] = "watchdog"
            if failure is not None:
                results["failure_after_trip"] = repr(failure)
            print(
                f"Watchdog stopped the run ({guard.trip}): child killed; writing partial results."
            )
        elif failure is not None:
            results["interrupted"] = True
            results["aborted"] = f"child failed: {failure!r}"
            results["aborted_by"] = "child"
            print(f"Child failed ({failure!r}); writing partial results.")
        if child is not None and child.proc.is_alive():
            sampler.phase = "unload"
            results.setdefault("unload_at_exit", unload_or_kill(child, timeout_s=5))
            child.close()
    return _finish(results, sampler, probe, out_dir, t_start)


def gguf_resident(model_path: str | None) -> dict[str, Any] | None:
    """How much of the GGUF is in the page cache now (mmap'd weights are file-backed
    and not in the child's footprint). None without a model file; pct None where it
    can't be measured (loadprobe.file_residency_pct works on macOS only)."""
    if not model_path:
        return None
    from llm_spike.loadprobe import file_residency_pct  # noqa: PLC0415 - loadprobe imports us

    path = Path(model_path)
    try:
        pct = file_residency_pct(path)
        size = path.stat().st_size
    except OSError:
        return {"pct": None, "mb": None}
    mb = round(pct / 100 * size / sysmem.MB, 1) if pct is not None else None
    return {"pct": pct, "mb": mb}


def _gguf_resident(results: dict[str, Any], options: dict[str, Any], when: str) -> None:
    reading = gguf_resident(options.get("model_path"))
    if reading is not None:
        results["memory"].setdefault("gguf_resident", []).append({"when": when, **reading})


def _readmit(
    results: dict[str, Any], when: str, working_set: WorkingSet, policy: AdmissionPolicy
) -> None:
    """The admission check again, before a replacement child loads. Recorded either way;
    a refusal stops the run (--force covers the first load only)."""
    time.sleep(RESTART_SETTLE_S)  # let the killed child's memory come back first
    decision = admit(sysmem.snapshot(), working_set, policy)
    results["admissions"].append(
        {"when": when, **decision.to_dict(), "working_set": working_set.to_dict(), "forced": False}
    )
    if not decision.admit:
        raise RestartRefusedError("; ".join(decision.reasons))


def _watchdog_status(args: argparse.Namespace) -> dict[str, Any]:
    """Whether the pressure watchdog can protect this run, and how it treats unknown
    readings. Off macOS the level can't be read at all ("watchdog_unavailable"): real
    models are refused unless --force-unknown-pressure; the fake backend may run."""
    readable = sysmem._is_darwin()
    enabled = args.watchdog_grace_s > 0
    forced = bool(args.force_unknown_pressure)
    refusal = ""
    if not readable and args.provider != "fake" and not forced:
        refusal = (
            "watchdog_unavailable: memory pressure cannot be read on this platform, so "
            "nothing would stop a runaway load; use --force-unknown-pressure to run anyway"
        )
    return {
        "status": "available" if readable else "watchdog_unavailable",
        "enabled": enabled,
        "grace_s": args.watchdog_grace_s if enabled else None,
        # Off macOS every reading is unknown; tripping on that would stop every run.
        "unknown_grace_s": UNKNOWN_GRACE_S if readable and not forced else None,
        "forced_unknown_pressure": forced,
        "refusal": refusal,
    }


def _mem_line(snap: dict[str, Any]) -> str:
    keys = ("pressure_level", "free_pct", "swap_used_mb", "compressor_mb", "available_mb")
    return ", ".join(f"{k}={snap[k]}" for k in keys if snap.get(k) is not None)


def _refused(results: dict[str, Any], reasons: list[str], out_dir: Path, t_start: float) -> int:
    """Nothing was loaded: write results.json and summary.md with the reasons anyway, so
    a refusal leaves the same trace as a run. Exit code 4."""
    results["refused"] = {"reasons": reasons}
    results["finished_at"] = _utc_now()
    results["elapsed_s"] = round(time.monotonic() - t_start, 1)
    _write(results, out_dir)
    print(f"Results (refused): {out_dir}", file=sys.stderr)
    return EXIT_REFUSED


def _write(results: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    summary = summarise(results)
    results["summary"] = summary
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    (out_dir / "summary.md").write_text(render_markdown([summary]), encoding="utf-8")
    return summary


def _finish(
    results: dict[str, Any], sampler: Sampler, probe: LagProbe, out_dir: Path, t_start: float
) -> int:
    sampler.pid = None
    sampler.phase = "after_run"
    time.sleep(1.0)
    probe.halt()
    sampler.halt()
    final = sysmem.snapshot()
    results["memory"]["final"] = final
    results["memory"]["delta_final_vs_baseline"] = sysmem.delta(
        results["memory"]["baseline"], final
    )
    results["memory"]["timeline"] = sampler.timeline
    results["memory"]["sampling"] = {
        "interval_s": sampler.interval,
        "samples": len(sampler.timeline),
        "timeline_truncated": sampler.truncated,
        "rows_dropped": sampler.dropped_rows,
        "max_rows": sampler.MAX_ROWS,
        "unknown_pressure_samples": sampler.unknown_samples,
        "critical_samples": sampler.critical_samples,
    }
    results["ui_lag"] = lag_stats(probe.samples)
    results["finished_at"] = _utc_now()
    results["elapsed_s"] = round(time.monotonic() - t_start, 1)
    summary = _write(results, out_dir)
    print(f"Memory after: {_mem_line(final)}")
    print(f"Results: {out_dir}")
    if results["settings"].get("smoke"):
        verdict = smoke_verdict(summary)
        print(render_verdict(verdict))
        return 0 if verdict["passed"] else EXIT_SMOKE_FAILED
    return 0


def rescore_main(argv: list[str] | None = None) -> int:
    """Re-run the checker and grounding on the replies a run kept, with the current code.

    Writes results.rescored.json beside each input. Timing and memory are untouched.
        uv run llm-spike-rescore RUN_DIR/results.json [MORE/results.json ...]
    """
    parser = argparse.ArgumentParser(description="Re-score kept replies with the current checks.")
    parser.add_argument("results", nargs="+", type=Path)
    args = parser.parse_args(argv)
    for path in args.results:
        results = json.loads(path.read_text(encoding="utf-8"))
        settings = results.get("settings", {})
        if not settings.get("replies_kept"):
            print(f"{path}: replies were not kept; cannot re-score")
            return 1
        build = parse_args(
            [
                "--sets",
                settings.get("sets", "chat,events"),
                "--splits",
                settings.get("splits", "dev,heldout"),
                *(
                    ["--events-file", settings["events_file"]]
                    if settings.get("events_file")
                    else []
                ),
                *(["--prompts", settings["prompts_file"]] if settings.get("prompts_file") else []),
            ]
        )
        items = {item.id: item for item in build_items(build)[0]}
        changed = 0
        for turn in results.get("turns", []):
            item = items.get(turn.get("prompt_id", ""))
            raw = turn.get("reply")
            if item is None or raw is None:
                continue
            rescored = ("check", "grounding", "validation", "fell_back")
            before = tuple(turn.get(k) for k in rescored)
            for key in (*rescored, "naturalness", "reply_text", "fallback_reason", "displayed"):
                turn.pop(key, None)
            turn.update(score_turn(item, turn["order"], raw, keep_text=True))
            changed += before != tuple(turn.get(k) for k in rescored)
        results["rescored"] = {"turns_changed": changed}
        out = path.with_name("results.rescored.json")
        out.write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"{out}: {changed} turns changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
