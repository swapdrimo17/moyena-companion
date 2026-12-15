"""Model lifecycle safety: admission before load, a pressure watchdog, unload and kill.

Written for the spike's runner but kept free of the runner (and of any model
runtime) so the same rules can later move into the app:

- `admit()` decides, from one system memory snapshot, whether loading a model
  of a given expected working set is safe now. It returns a structured
  decision with every reason it refuses.
- `CriticalWatchdog` decides, from a stream of pressure readings, when
  "critical" has lasted longer than a short grace period, or when the level has
  been unreadable for too long during load or generation. `WatchdogThread`
  polls the kernel and calls back once (the caller cancels and kills).
- `unload_or_kill()` asks the child to free its model and falls back to SIGKILL
  if it doesn't confirm in time. `IdleUnloader` does that after N idle seconds.

The numbers (working set, margins, grace) come from the load experiments on the
target Mac (M3, 8 GB); see README.md, "Memory safety".
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from typing import Any, Protocol, TypeGuard

MB = 1024 * 1024

# --- expected working set --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkingSet:
    """What loading a model adds to the system, in MB (not just the child's footprint:
    Metal wires the mapped weights too, so they count even with mmap)."""

    weights_mb: float
    kv_mb: float
    compute_mb: float
    overhead_mb: float
    # The prefix cache's snapshot store (runner --prefix-cache state), else 0.
    prefix_cache_mb: float = 0.0

    @property
    def total_mb(self) -> float:
        return round(
            self.weights_mb
            + self.kv_mb
            + self.compute_mb
            + self.overhead_mb
            + self.prefix_cache_mb,
            1,
        )

    def to_dict(self) -> dict[str, float]:
        return {**asdict(self), "total_mb": self.total_mb}


# Qwen3.5-0.8B, from llama.cpp 0.3.38's own log on the M3 (n_ctx 2048, n_ubatch 512):
# weights 492.6 MiB (mapped, used by Metal in place), KV cache 24 MiB (f16; only 6 of
# the 24 layers attend), recurrent state 19.3 MiB, Metal compute buffer 499 MiB and CPU
# compute 14 MiB. The compute buffer is sized for n_ubatch tokens of output logits over
# a 248k-token vocabulary (512 x 248k x 4 bytes is 485 MiB), so it scales with n_ubatch.
# Overhead: the child's Python and runtime (about 100 MB of footprint with no model).
KV_MB_PER_1K_CTX_F16 = 12.0
RECURRENT_STATE_MB = 20.0
COMPUTE_MB_PER_UBATCH_TOKEN = 499.0 / 512
CPU_COMPUTE_MB = 14.0
CHILD_OVERHEAD_MB = 100.0


def _sequence_state_mb(n_tokens: int, kv_type: str) -> float:
    """The attention KV cache for `n_tokens` plus the recurrent state, in MB."""
    kv_scale = {"f16": 1.0, "q8_0": 0.53, "q4_0": 0.28}.get(kv_type, 1.0)
    return round(KV_MB_PER_1K_CTX_F16 * n_tokens / 1024 * kv_scale + RECURRENT_STATE_MB, 1)


def snapshot_bound_mb(n_ctx: int, kv_type: str = "f16") -> float:
    """Upper bound on one prefix-cache snapshot before any has been measured.

    A snapshot is one sequence's state (llama_state_seq_get_size_ext): the recurrent
    state plus the attention KV cache of the prefix's tokens. The parent cannot count
    the prefix's tokens before the load (it never imports the runtime, and the GGUF's
    own chat template renders the prompt), but a prefix always fits in the context, so
    n_ctx bounds it. For Qwen3.5-0.8B at n_ctx 2048 (f16): 20 + 24 = 44 MB, against
    27.4e6 bytes (26.1 MB) measured for its 582-token prefix. A snapshot larger than the
    bound the child was given is refused there (prefix_cache, outcome `oversized`)."""
    return _sequence_state_mb(n_ctx, kv_type)


def expected_working_set(
    model_bytes: int,
    n_ctx: int,
    n_ubatch: int = 512,
    kv_type: str = "f16",
    *,
    prefix_cache_mb: float = 0.0,
) -> WorkingSet:
    """Estimate for Qwen3.5-0.8B-class models; conservative for the others (the
    compute buffer dominates, and it scales with the micro-batch, not the model).
    `prefix_cache_mb` is the snapshot store's allowance (runner.prefix_snapshot_budget:
    the store's cap x the bound or the measured size of one snapshot)."""
    return WorkingSet(
        weights_mb=round(model_bytes / MB, 1),
        kv_mb=_sequence_state_mb(n_ctx, kv_type),
        compute_mb=round(COMPUTE_MB_PER_UBATCH_TOKEN * n_ubatch + CPU_COMPUTE_MB, 1),
        overhead_mb=CHILD_OVERHEAD_MB,
        prefix_cache_mb=round(prefix_cache_mb, 1),
    )


# --- admission -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AdmissionPolicy:
    """Thresholds for `admit()` (README.md, "Memory safety", has the measurements).

    The kernel's free percentage (kern.memorystatus_level, `memory_pressure`'s "free
    percentage") is what the pressure level follows: on the 8 GB M3, "warn" below about
    30 % (with hysteresis up to about 42 %), "critical" seen at 17-19 %. A Metal load
    lowers it by about `load_cost_factor` x the working set (the GPU buffers are wired
    at once, and the kernel compresses other apps' pages and drops file cache to make
    room), so:

        cost            = load_cost_factor x working set
        available       = free_pct x RAM (the kernel's own estimate)
        predicted after = free_pct - 100 x cost / RAM   must stay >= min_free_pct_after
    """

    load_cost_factor: float = 1.7
    min_free_pct_after: float = 25.0
    # macOS adds 1 GB swap files on demand; with less than this free in the current
    # files, the kernel must grow swap during the load (a stall) or is out of disk.
    min_swap_free_mb: float = 256.0
    require_normal: bool = True
    # Only when the kernel's free percentage is missing (e.g. not macOS): free +
    # speculative + purgeable + this share of inactive pages.
    reclaimable_inactive_fraction: float = 0.5


@dataclass(frozen=True, slots=True)
class AdmissionDecision:
    admit: bool
    reasons: tuple[str, ...]
    required_mb: float
    available_mb: float | None
    free_pct: float | None
    predicted_free_pct_after: float | None
    pressure_level: str | None
    swap_free_mb: float | None
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["reasons"] = list(self.reasons)
        return out

    def explain(self) -> str:
        if self.admit:
            return (
                f"admitted: about {self.required_mb:.0f} MB needed, {self.available_mb} MB "
                f"available (free {self.free_pct}% -> about {self.predicted_free_pct_after}%)"
            )
        return "refused: " + "; ".join(self.reasons)


def vm_stat_available(snap: dict[str, Any], policy: AdmissionPolicy) -> float | None:
    """Fallback estimate from page counts, in MB."""
    if "free_mb" not in snap or "inactive_mb" not in snap:
        return None
    return round(
        float(snap["free_mb"])
        + float(snap.get("speculative_mb", 0.0))
        + float(snap.get("purgeable_mb", 0.0))
        + policy.reclaimable_inactive_fraction * float(snap["inactive_mb"]),
        1,
    )


def _swap_check(snap: dict[str, Any], policy: AdmissionPolicy) -> tuple[float | None, str]:
    """(swap free in MB, refusal reason or ""). macOS adds swap files on demand, so a
    total of 0 means no swap is in use yet, not that swap is full: that passes. Missing
    figures fail closed: the check cannot be made, so the load is refused."""
    if policy.min_swap_free_mb <= 0:
        return None, ""
    total, used = snap.get("swap_total_mb"), snap.get("swap_used_mb")
    if not _is_number(total) or not _is_number(used):
        return None, "swap figures unavailable (cannot check swap headroom)"
    if float(total) <= 0:
        return None, ""
    free = round(float(total) - float(used), 1)
    if free < policy.min_swap_free_mb:
        return free, f"swap nearly full: {free:.0f} MB free of {float(total):.0f} MB"
    return free, ""


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def admit(
    snap: dict[str, Any],
    working_set: WorkingSet | float,
    policy: AdmissionPolicy | None = None,
) -> AdmissionDecision:
    """Decide whether to load now. `snap` is a `sysmem.snapshot()`-shaped dict.
    Every failed check adds a reason; the load is admitted only with none."""
    policy = policy or AdmissionPolicy()
    ws = working_set.total_mb if isinstance(working_set, WorkingSet) else float(working_set)
    required = round(policy.load_cost_factor * ws, 1)
    reasons: list[str] = []
    level = snap.get("pressure_level")
    if level is None:
        reasons.append("pressure level unknown")
    elif policy.require_normal and level != "normal":
        reasons.append(f"memory pressure is {level}, not normal")

    free_pct = snap.get("free_pct")
    ram = snap.get("ram_mb")
    available: float | None = None
    after: float | None = None
    source = ""
    if isinstance(free_pct, int | float) and isinstance(ram, int | float) and ram > 0:
        source = "kernel_free_pct"
        available = round(float(free_pct) * float(ram) / 100, 1)
        after = round(float(free_pct) - 100.0 * required / float(ram), 1)
        if after < policy.min_free_pct_after:
            reasons.append(
                f"free memory would drop from {free_pct}% to about {after}% "
                f"(minimum {policy.min_free_pct_after:.0f}%; the load needs about "
                f"{required:.0f} MB)"
            )
    else:
        available = vm_stat_available(snap, policy)
        if available is None:
            reasons.append("memory statistics unavailable")
        else:
            source = "vm_stat"
            floor = policy.min_free_pct_after / 100 * float(ram or 0)
            if available - required < floor:
                reasons.append(
                    f"available memory about {available:.0f} MB does not cover the "
                    f"{required:.0f} MB the load needs plus {floor:.0f} MB reserve"
                )

    swap_free, swap_reason = _swap_check(snap, policy)
    if swap_reason:
        reasons.append(swap_reason)
    return AdmissionDecision(
        admit=not reasons,
        reasons=tuple(reasons),
        required_mb=required,
        available_mb=available,
        free_pct=float(free_pct) if isinstance(free_pct, int | float) else None,
        predicted_free_pct_after=after,
        pressure_level=level,
        swap_free_mb=swap_free,
        source=source,
    )


# --- watchdog ------------------------------------------------------------------


# Pressure that cannot be read is not safe: after this long without a reading during
# load or generation, the watchdog trips as if pressure were critical.
UNKNOWN_GRACE_S = 5.0
TRIP_CRITICAL = "memory pressure critical"
TRIP_UNKNOWN = "pressure_unknown"


@dataclass(slots=True)
class CriticalWatchdog:
    """Trips once "critical" has been read continuously for `grace_s` seconds, or once
    the level has been unknown (None) continuously for `unknown_grace_s` seconds while
    `active` (load or generation).

    Any non-critical reading resets the critical clock; an unknown reading neither
    starts nor resets it. Any known reading, or an inactive moment, resets the unknown
    clock. `unknown_grace_s=None` only counts unknown readings (never trips on them).
    After tripping it stays tripped; `trip_kind` says why."""

    grace_s: float = 2.5
    unknown_grace_s: float | None = UNKNOWN_GRACE_S
    critical_since: float | None = None
    unknown_since: float | None = None
    tripped_at: float | None = None
    trip_kind: str | None = None
    longest_critical_s: float = 0.0
    longest_unknown_s: float = 0.0
    readings: int = 0
    unknown_readings: int = 0
    critical_readings: int = 0

    def observe(self, t: float, level: str | None, *, active: bool = True) -> bool:
        if self.tripped_at is not None:
            return True
        self.readings += 1
        if level is None:
            self.unknown_readings += 1
            if not active or self.unknown_grace_s is None:
                self.unknown_since = None
                return False
            if self.unknown_since is None:
                self.unknown_since = t
            held = t - self.unknown_since
            self.longest_unknown_s = max(self.longest_unknown_s, held)
            if held >= self.unknown_grace_s:
                return self._trip(t, TRIP_UNKNOWN)
            return False
        self.unknown_since = None
        if level == "critical":
            self.critical_readings += 1
            if self.critical_since is None:
                self.critical_since = t
            held = t - self.critical_since
            self.longest_critical_s = max(self.longest_critical_s, held)
            if held >= self.grace_s:
                return self._trip(t, TRIP_CRITICAL)
        else:
            self.critical_since = None
        return False

    def _trip(self, t: float, kind: str) -> bool:
        self.tripped_at = t
        self.trip_kind = kind
        return True

    @property
    def tripped(self) -> bool:
        return self.tripped_at is not None

    def stats(self) -> dict[str, Any]:
        return {
            "grace_s": self.grace_s,
            "unknown_grace_s": self.unknown_grace_s,
            "readings": self.readings,
            "unknown_readings": self.unknown_readings,
            "critical_readings": self.critical_readings,
            "longest_critical_s": round(self.longest_critical_s, 2),
            "longest_unknown_s": round(self.longest_unknown_s, 2),
            "tripped": self.trip_kind,
        }


class WatchdogThread(threading.Thread):
    """Polls `read()` every `interval` s while armed; calls `on_trip(info)` once.

    `active()` says whether a model is loading or generating: only then does a
    stretch of unknown readings count towards a trip. One thread serves the whole
    run, whichever child is current (the callback finds the child)."""

    def __init__(
        self,
        read: Callable[[], dict[str, Any]],
        on_trip: Callable[[dict[str, Any]], None],
        *,
        grace_s: float = 2.5,
        unknown_grace_s: float | None = UNKNOWN_GRACE_S,
        interval: float = 0.25,
        phase: Callable[[], str] = lambda: "",
        active: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(daemon=True, name="pressure-watchdog")
        self.read = read
        self.on_trip = on_trip
        self.interval = interval
        self.phase = phase
        self.active = active
        self.clock = clock
        self.dog = CriticalWatchdog(grace_s=grace_s, unknown_grace_s=unknown_grace_s)
        self.armed = threading.Event()
        self.info: dict[str, Any] | None = None
        self._halt = threading.Event()

    @property
    def critical_readings(self) -> int:
        return self.dog.critical_readings

    @property
    def unknown_readings(self) -> int:
        return self.dog.unknown_readings

    def run(self) -> None:
        while not self._halt.wait(self.interval):
            if not self.armed.is_set():
                self.dog.critical_since = None
                self.dog.unknown_since = None
                continue
            try:
                reading = self.read()
            except Exception:  # a failed read is an unknown reading, never a dead watchdog
                reading = {}
            level = reading.get("pressure_level")
            if self.dog.observe(self.clock(), level, active=self.active()) and self.info is None:
                if self.dog.trip_kind == TRIP_UNKNOWN:
                    self.info = {
                        "reason": "memory pressure unknown",
                        "kind": TRIP_UNKNOWN,
                        "unknown_for_s": round(self.dog.longest_unknown_s, 2),
                        "unknown_grace_s": self.dog.unknown_grace_s,
                    }
                else:
                    self.info = {
                        "reason": TRIP_CRITICAL,
                        "kind": "critical",
                        "critical_for_s": round(self.dog.longest_critical_s, 2),
                        "grace_s": self.dog.grace_s,
                    }
                self.info |= {"phase": self.phase(), "reading": reading}
                self.on_trip(self.info)
                return

    def stats(self) -> dict[str, Any]:
        return self.dog.stats()

    def halt(self) -> None:
        self._halt.set()
        if self.is_alive():
            self.join(2)


# --- unload --------------------------------------------------------------------


class ChildLike(Protocol):
    """The parts of runner.Child the lifecycle needs."""

    @property
    def pid(self) -> int: ...
    def send(self, msg: dict[str, Any]) -> None: ...
    def events(self, timeout: float) -> Iterator[tuple[float, dict[str, Any]]]: ...
    def kill(self) -> float: ...


def unload_or_kill(child: ChildLike, timeout_s: float = 5.0) -> dict[str, Any]:
    """Ask the child to free its model; SIGKILL if it doesn't confirm within `timeout_s`.

    Only "unloaded" with `was_loaded: true` confirms: a child that says it had nothing
    loaded has not freed what the caller thinks it holds (a load still in progress, a
    lost model, a confused process), so it is killed too."""
    t0 = time.monotonic()
    try:
        child.send({"op": "unload"})
        events = [event for _, event in child.events(timeout_s)]
        event: dict[str, Any] = events[-1] if events else {}
        if event.get("ev") == "unloaded" and event.get("was_loaded") is True:
            return {
                "how": "unload",
                "confirm_s": round(time.monotonic() - t0, 4),
                **{k: v for k, v in event.items() if k != "ev"},
            }
        if event.get("ev") == "unloaded":
            reason = f"unload not confirmed (was_loaded {event.get('was_loaded')!r})"
        else:
            reason = f"unexpected reply {event.get('ev')!r}"
    except TimeoutError:
        reason = "no confirmation in time"
    except Exception as exc:  # child gone, broken pipe
        reason = type(exc).__name__
    kill_s = child.kill()
    return {"how": "kill", "why": reason, "kill_s": round(kill_s, 4)}


class IdleUnloader(threading.Thread):
    """Unloads (or kills) the child after `idle_s` seconds without `touch()`.

    `busy` must be set while a request is in flight; the clock only runs while it
    is clear. Calls `on_unload(result)` once."""

    def __init__(
        self,
        child: ChildLike,
        idle_s: float,
        on_unload: Callable[[dict[str, Any]], None] = lambda _: None,
        unload_timeout_s: float = 5.0,
        tick_s: float = 0.1,
    ) -> None:
        super().__init__(daemon=True, name="idle-unloader")
        self.child = child
        self.idle_s = idle_s
        self.on_unload = on_unload
        self.unload_timeout_s = unload_timeout_s
        self.tick_s = tick_s
        self.busy = threading.Event()
        self.result: dict[str, Any] | None = None
        self._last = time.monotonic()
        self._halt = threading.Event()

    def touch(self) -> None:
        self._last = time.monotonic()

    def run(self) -> None:
        while not self._halt.wait(self.tick_s):
            if self.busy.is_set():
                self._last = time.monotonic()
                continue
            idle = time.monotonic() - self._last
            if idle >= self.idle_s:
                result = unload_or_kill(self.child, self.unload_timeout_s)
                self.result = {"reason": "idle", "idle_s": round(idle, 2), **result}
                self.on_unload(self.result)
                return

    def halt(self) -> None:
        self._halt.set()
        if self.is_alive():
            self.join(self.unload_timeout_s + 2)
