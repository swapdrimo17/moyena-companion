"""Model lifecycle safety: admission before load, a pressure watchdog, unload and kill.

Written for the spike's runner but kept free of the runner (and of any model
runtime) so the same rules can later move into the app:

- `admit()` decides, from one system memory snapshot, whether loading a model
  of a given expected working set is safe now. It returns a structured
  decision with every reason it refuses.
- `CriticalWatchdog` decides, from a stream of pressure readings, when
  "critical" has lasted longer than a short grace period. `WatchdogThread`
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
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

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

    @property
    def total_mb(self) -> float:
        return round(self.weights_mb + self.kv_mb + self.compute_mb + self.overhead_mb, 1)

    def to_dict(self) -> dict[str, float]:
        return {**asdict(self), "total_mb": self.total_mb}


# Qwen3.5-0.8B (hybrid: 6 of 24 layers use a KV cache, the rest a fixed recurrent
# state). Measured with llama.cpp 0.3.38 verbose logs on the M3: KV f16 at n_ctx 2048
# is 24 MB (12 MB at 1024), the recurrent state about 19 MB, the Metal compute buffer
# about 300 MB at n_ubatch 512 and about 75 MB at 128. Overhead: the runtime and
# Python in the child (about 60 MB of footprint before load) plus the Metal library.
KV_MB_PER_1K_CTX_F16 = 12.0
RECURRENT_STATE_MB = 20.0
COMPUTE_MB_PER_UBATCH_TOKEN = 300.0 / 512
CHILD_OVERHEAD_MB = 120.0


def expected_working_set(
    model_bytes: int,
    n_ctx: int,
    n_ubatch: int = 512,
    kv_type: str = "f16",
) -> WorkingSet:
    """Estimate for Qwen3.5-0.8B-class models; conservative for the others (the
    compute buffer dominates, and it scales with the micro-batch, not the model)."""
    kv_scale = {"f16": 1.0, "q8_0": 0.53, "q4_0": 0.28}.get(kv_type, 1.0)
    return WorkingSet(
        weights_mb=round(model_bytes / MB, 1),
        kv_mb=round(KV_MB_PER_1K_CTX_F16 * n_ctx / 1024 * kv_scale + RECURRENT_STATE_MB, 1),
        compute_mb=round(COMPUTE_MB_PER_UBATCH_TOKEN * n_ubatch, 1),
        overhead_mb=CHILD_OVERHEAD_MB,
    )


# --- admission -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AdmissionPolicy:
    """Thresholds for `admit()` (see README.md, "Memory safety", for where they come from).

    available = free + speculative + purgeable
              + reclaimable_inactive_fraction x inactive
              + compressor headroom (min of the cap and what is left under the cap)
    """

    margin_mb: float = 400.0
    reclaimable_inactive_fraction: float = 0.5
    # The compressor may grow by this much without real harm (the pages it takes are
    # cold anonymous memory). Beyond it, the kernel starts swapping and raises pressure.
    compressor_headroom_mb: float = 256.0
    # Swap: refuse when the free part of the current swap files is this small AND the
    # free percentage is low enough that the kernel would need to grow swap. macOS
    # adds swap files on demand, so "near the limit" means little free swap plus little
    # free disk; free disk is checked by the caller if it wants (it's slow).
    min_swap_free_mb: float = 512.0
    # The kernel's own free percentage after the load must stay above this. Warn was
    # seen as low as 29 % and critical at 15-20 % free on the 8 GB M3.
    min_free_pct_after: float = 22.0
    require_normal: bool = True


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
    parts: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["reasons"] = list(self.reasons)
        return out

    def explain(self) -> str:
        if self.admit:
            return (
                f"admitted: {self.available_mb} MB available for {self.required_mb} MB "
                f"(free {self.free_pct}% -> about {self.predicted_free_pct_after}%)"
            )
        return "refused: " + "; ".join(self.reasons)


def available_estimate(
    snap: dict[str, Any], policy: AdmissionPolicy
) -> tuple[float, dict[str, float]]:
    """Memory the kernel can hand out without swapping or raising pressure, in MB."""
    parts = {
        "free_mb": float(snap.get("free_mb", 0.0)),
        "speculative_mb": float(snap.get("speculative_mb", 0.0)),
        "purgeable_mb": float(snap.get("purgeable_mb", 0.0)),
        "reclaimable_inactive_mb": round(
            policy.reclaimable_inactive_fraction * float(snap.get("inactive_mb", 0.0)), 1
        ),
        "compressor_headroom_mb": policy.compressor_headroom_mb,
    }
    return round(sum(parts.values()), 1), parts


def admit(
    snap: dict[str, Any],
    working_set: WorkingSet | float,
    policy: AdmissionPolicy | None = None,
) -> AdmissionDecision:
    """Decide whether to load now. `snap` is a `sysmem.snapshot()`-shaped dict."""
    policy = policy or AdmissionPolicy()
    required = working_set.total_mb if isinstance(working_set, WorkingSet) else working_set
    required = round(required + policy.margin_mb, 1)
    reasons: list[str] = []
    level = snap.get("pressure_level")
    if level is None:
        reasons.append("pressure level unknown")
    elif policy.require_normal and level != "normal":
        reasons.append(f"memory pressure is {level}, not normal")

    needed = ("free_mb", "inactive_mb")
    available: float | None = None
    parts: dict[str, float] = {}
    if all(k in snap for k in needed):
        available, parts = available_estimate(snap, policy)
        if available < required:
            reasons.append(
                f"available memory about {available:.0f} MB is below the "
                f"{required:.0f} MB needed (model plus {policy.margin_mb:.0f} MB margin)"
            )
    else:
        reasons.append("memory statistics unavailable")

    free_pct = snap.get("free_pct")
    ram = snap.get("ram_mb")
    after: float | None = None
    if isinstance(free_pct, int | float) and isinstance(ram, int | float) and ram > 0:
        after = round(float(free_pct) - 100.0 * required / float(ram), 1)
        if after < policy.min_free_pct_after:
            reasons.append(
                f"free memory would drop from {free_pct}% to about {after}% "
                f"(minimum {policy.min_free_pct_after:.0f}%)"
            )

    swap_free: float | None = None
    if "swap_total_mb" in snap and "swap_used_mb" in snap:
        swap_free = round(float(snap["swap_total_mb"]) - float(snap["swap_used_mb"]), 1)
        if swap_free < policy.min_swap_free_mb:
            reasons.append(
                f"swap nearly full: {swap_free:.0f} MB free of "
                f"{float(snap['swap_total_mb']):.0f} MB"
            )
    return AdmissionDecision(
        admit=not reasons,
        reasons=tuple(reasons),
        required_mb=required,
        available_mb=available,
        free_pct=float(free_pct) if isinstance(free_pct, int | float) else None,
        predicted_free_pct_after=after,
        pressure_level=level,
        swap_free_mb=swap_free,
        parts=parts,
    )


# --- watchdog ------------------------------------------------------------------


@dataclass(slots=True)
class CriticalWatchdog:
    """Trips once "critical" has been read continuously for `grace_s` seconds.

    Any non-critical reading resets it. A reading of None (unknown) neither starts nor
    resets the clock. After tripping it stays tripped."""

    grace_s: float = 2.5
    critical_since: float | None = None
    tripped_at: float | None = None
    longest_critical_s: float = 0.0

    def observe(self, t: float, level: str | None) -> bool:
        if self.tripped_at is not None:
            return True
        if level == "critical":
            if self.critical_since is None:
                self.critical_since = t
            held = t - self.critical_since
            self.longest_critical_s = max(self.longest_critical_s, held)
            if held >= self.grace_s:
                self.tripped_at = t
                return True
        elif level is not None:
            self.critical_since = None
        return False

    @property
    def tripped(self) -> bool:
        return self.tripped_at is not None


class WatchdogThread(threading.Thread):
    """Polls `read()` every `interval` s while armed; calls `on_trip(info)` once."""

    def __init__(
        self,
        read: Callable[[], dict[str, Any]],
        on_trip: Callable[[dict[str, Any]], None],
        *,
        grace_s: float = 2.5,
        interval: float = 0.25,
        phase: Callable[[], str] = lambda: "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(daemon=True, name="pressure-watchdog")
        self.read = read
        self.on_trip = on_trip
        self.interval = interval
        self.phase = phase
        self.clock = clock
        self.dog = CriticalWatchdog(grace_s=grace_s)
        self.armed = threading.Event()
        self.info: dict[str, Any] | None = None
        self.critical_readings = 0
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.wait(self.interval):
            if not self.armed.is_set():
                self.dog.critical_since = None
                continue
            reading = self.read()
            level = reading.get("pressure_level")
            self.critical_readings += level == "critical"
            if self.dog.observe(self.clock(), level) and self.info is None:
                self.info = {
                    "reason": "memory pressure critical",
                    "critical_for_s": round(self.dog.longest_critical_s, 2),
                    "grace_s": self.dog.grace_s,
                    "phase": self.phase(),
                    "reading": reading,
                }
                self.on_trip(self.info)
                return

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
    """Ask the child to free its model; SIGKILL if it doesn't confirm within `timeout_s`."""
    t0 = time.monotonic()
    try:
        child.send({"op": "unload"})
        events = [event for _, event in child.events(timeout_s)]
        event: dict[str, Any] = events[-1] if events else {}
        if event.get("ev") == "unloaded":
            return {
                "how": "unload",
                "confirm_s": round(time.monotonic() - t0, 4),
                **{k: v for k, v in event.items() if k != "ev"},
            }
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
