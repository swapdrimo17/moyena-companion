"""Reuse of the fixed system-prompt state between turns (experimental, `--prefix-cache state`).

Every turn's prompt starts with the same system turn for a given key order and contract
(chat or proactive). With `state`, the worker evaluates that prefix once, keeps a copy of
the model's memory for it, and on later turns restores the copy and evaluates only the
rest of the prompt. The copies for the run's configured prompts are taken at load
(`warm`); a prefix not taken then is taken by its first turn instead.

Why llama.cpp's own reuse does not help here (README, "Prefix cache"): Qwen3.5 is a hybrid
model (attention plus recurrent layers). A recurrent state cannot be cut back to an earlier
position, so `Llama.generate()`'s prefix matching, which removes the old tail of the
context, fails and evaluates the whole prompt again on every turn.

The safety rules, all enforced here:

- A snapshot is only taken from a freshly reset context that holds just the prefix, and is
  never saved again after a turn.
- A restore needs the full prompt's first P token ids to equal the snapshot's ids exactly
  (else `mismatch`: reset and evaluate in full), and the library to read back every byte
  (else `restore_failed`: reset and evaluate in full). Any exception in the restore path
  resets and falls back to a full evaluation.
- After every turn (done, cancelled or failed) the context is reset, so no finished
  conversation stays in it (the worker does this once the turn's result is sent; every
  prepare() resets first too).
- At most MAX_SNAPSHOTS snapshots are kept (least recently used dropped first).

The model runtime is behind the `Engine` protocol: worker.LlamaEngine for llama.cpp
(llama-cpp-python 0.3.38 only, since it sets private `Llama` attributes) and a fake one for
tests and plumbing runs. Nothing here imports a runtime.
"""

from __future__ import annotations

import contextlib
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, TypeAlias

if TYPE_CHECKING:
    import ctypes

    # A snapshot's bytes: llama.cpp's own c_uint8 buffer (passed back to the restore as
    # it is, never copied), or plain bytes for the fake engine.
    Blob: TypeAlias = bytes | bytearray | ctypes.Array[ctypes.c_uint8]

MODES = ("off", "state")
OUTCOMES = ("hit", "miss_first", "mismatch", "restore_failed", "off")
# The restore writes Llama.input_ids and Llama.n_tokens, which are not public API: only
# the version this was verified on is trusted.
PINNED_VERSION = "0.3.38"
REQUIRED_FUNCTIONS = (
    "llama_state_seq_get_size_ext",
    "llama_state_seq_get_data_ext",
    "llama_state_seq_set_data_ext",
    "llama_get_logits_ith",
    "llama_get_memory",
    "llama_memory_clear",
)
REQUIRED_ATTRIBUTES = (
    "input_ids",
    "n_tokens",
    "_requires_eval",
    "_is_hybrid",
    "_is_recurrent",
    "_ctx",
    "reset",
    "eval",
)
# Two key orders x two contracts.
MAX_SNAPSHOTS = 4
# Admission's allowance per snapshot before one has been measured (27.4 MB measured for a
# 582-token Qwen3.5-0.8B prefix: about 19.3 MiB recurrent state + 12 KiB per token).
SNAPSHOT_RESERVE_MB = 64.0
# The restored path against a clean context split at the same prefix boundary: the same
# micro-batches run the same kernels, so the logits must match exactly (measured: 0.0 on
# 60 of 60 prompts on the target Mac).
LOGIT_TOLERANCE = 0.0
MB = 1024 * 1024


def unsupported_reason(version: str, low_level: Any, llm: Any) -> str:
    """Why the state cache cannot be used with this runtime ("" when it can)."""
    if version != PINNED_VERSION:
        return (
            f"llama-cpp-python {version} is not the pinned {PINNED_VERSION} (the restore "
            "sets private Llama attributes)"
        )
    missing = [name for name in REQUIRED_FUNCTIONS if not hasattr(low_level, name)]
    missing += [f"Llama.{name}" for name in REQUIRED_ATTRIBUTES if not hasattr(llm, name)]
    if missing:
        return "runtime lacks " + ", ".join(missing)
    if not (llm._is_hybrid or llm._is_recurrent):
        # An attention-only model: generate() already keeps a matching prefix by itself
        # (the tail of a KV cache can be cut), so there is nothing to gain, and the
        # "whole prompt evaluated without the cache" figure would not hold.
        return (
            "the model is neither hybrid nor recurrent (llama.cpp's own prefix reuse "
            "already applies)"
        )
    if getattr(llm, "cache", None) is not None:
        return "a LlamaCache is set (Llama.cache would save and load states of its own)"
    if getattr(llm, "draft_model", None) is not None:
        return "a draft model is set (speculative decoding is not verified with a restore)"
    return ""


def reserve_mb(snapshot_bytes: int | None, cap: int = MAX_SNAPSHOTS) -> float:
    """Memory the snapshot store may hold: `cap` x the largest measured snapshot, or
    SNAPSHOT_RESERVE_MB per snapshot before one has been measured."""
    per = snapshot_bytes / MB if snapshot_bytes else SNAPSHOT_RESERVE_MB
    return round(cap * per, 1)


def prefix_end(prompt: str, system: str, end_markers: Sequence[str]) -> int | None:
    """Where the system turn ends in a rendered prompt: just after the first end-of-turn
    marker that follows the system text, plus the newline after it if there is one.
    None if the system text or a marker after it is not found."""
    if not system:
        return None
    start = prompt.find(system)
    if start < 0:
        return None
    after = start + len(system)
    found = [(i, m) for m in end_markers if m and (i := prompt.find(m, after)) >= 0]
    if not found:
        return None
    index, marker = min(found)
    end = index + len(marker)
    if prompt.startswith("\n", end):
        end += 1
    return end


class Engine(Protocol):
    """What the cache needs from a model context (one sequence)."""

    def reset(self) -> None: ...
    def eval(self, ids: Sequence[int]) -> None: ...
    def save(self) -> Blob: ...
    def restore(self, blob: Blob) -> int: ...  # bytes the runtime read
    def set_prefix(self, ids: Sequence[int]) -> None: ...  # the runtime's own token record
    def last_logits(self) -> Sequence[float] | None: ...


@dataclass(frozen=True, slots=True)
class Snapshot:
    ids: tuple[int, ...]
    blob: Blob
    label: str  # e.g. chat/expression_first, for the results only

    @property
    def size(self) -> int:
        return len(self.blob)


class SnapshotStore:
    """Snapshots keyed by their exact prefix token ids; at most `cap`, the least recently
    used dropped first."""

    def __init__(self, cap: int = MAX_SNAPSHOTS) -> None:
        if cap < 1:
            raise ValueError("cap must be at least 1")
        self.cap = cap
        self._items: OrderedDict[tuple[int, ...], Snapshot] = OrderedDict()
        self.saves = 0
        self.evictions = 0

    def get(self, ids: Sequence[int]) -> Snapshot | None:
        key = tuple(ids)
        snap = self._items.get(key)
        if snap is not None:
            self._items.move_to_end(key)
        return snap

    def make_room(self) -> None:
        """Drop the least recently used snapshots until one more fits, before a new one is
        taken: the store never holds more than `cap`, even for a moment (admission
        reserves `cap` snapshots, not `cap + 1`)."""
        while len(self._items) >= self.cap:
            self._items.popitem(last=False)
            self.evictions += 1

    def add(self, snap: Snapshot) -> None:
        if snap.ids in self._items:
            raise ValueError("a snapshot for this prefix is already stored")
        self.make_room()
        self._items[snap.ids] = snap
        self.saves += 1

    def clear(self) -> None:
        self._items.clear()

    @property
    def total_bytes(self) -> int:
        return sum(s.size for s in self._items.values())

    @property
    def largest(self) -> int:
        return max((s.size for s in self._items.values()), default=0)

    def __len__(self) -> int:
        return len(self._items)


def _ms(t0: float) -> float:
    return round((time.monotonic() - t0) * 1000, 2)


def _detail(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:200]


class PrefixCache:
    """Prepares the context before each turn and resets it after."""

    def __init__(self, engine: Engine, cap: int = MAX_SNAPSHOTS) -> None:
        self.engine = engine
        self.store = SnapshotStore(cap)

    def _info(self, outcome: str, full: Sequence[int], prefix: Sequence[int]) -> dict[str, Any]:
        n_prefix = len(prefix)
        cached = outcome in ("hit", "miss_first")
        return {
            "outcome": outcome,
            "prefix_tokens": n_prefix,
            "prompt_tokens": len(full),
            # Evaluated by generate() itself: the suffix when the prefix is in the context.
            "suffix_tokens": len(full) - n_prefix if cached else len(full),
            # Including the prefix itself when this turn took the snapshot.
            "prompt_tokens_evaluated": len(full) - n_prefix if outcome == "hit" else len(full),
            "restore_ms": None,
            "snapshot_ms": None,
            "snapshot_bytes": None,
            "reason": "",
        }

    def _status(self, info: dict[str, Any]) -> dict[str, Any]:
        info["store_snapshots"] = len(self.store)
        info["store_bytes"] = self.store.total_bytes
        info["evictions"] = self.store.evictions
        return info

    def _full(self, info: dict[str, Any], outcome: str, reason: str) -> dict[str, Any]:
        """Fall back to a full evaluation: reset, so generate() starts from nothing."""
        with contextlib.suppress(Exception):
            self.engine.reset()
        info.update(
            outcome=outcome,
            reason=reason,
            suffix_tokens=info["prompt_tokens"],
            prompt_tokens_evaluated=info["prompt_tokens"],
        )
        return self._status(info)

    def restore(self, snap: Snapshot) -> str:
        """Reset, load `snap` and record its tokens as the context's. "" on success, else
        why not (the context is reset again then)."""
        self.engine.reset()
        read = self.engine.restore(snap.blob)
        if read != snap.size:
            with contextlib.suppress(Exception):
                self.engine.reset()
            return f"restore read {read} of {snap.size} bytes"
        self.engine.set_prefix(snap.ids)
        return ""

    def prepare(
        self, full: Sequence[int], prefix: Sequence[int], label: str = ""
    ) -> dict[str, Any]:
        """Before a turn whose full prompt is `full` and whose system turn is `prefix`
        (tokenised on its own). Leaves the context holding exactly the prefix (`hit`,
        `miss_first`) or reset (every other outcome)."""
        info = self._info("hit", full, prefix)
        n_prefix = len(prefix)
        if n_prefix == 0:
            return self._full(info, "mismatch", "system turn end not found")
        if len(full) <= n_prefix or tuple(full[:n_prefix]) != tuple(prefix):
            return self._full(info, "mismatch", "prompt does not start with the prefix ids")
        snap = self.store.get(prefix)
        t0 = time.monotonic()
        try:
            if snap is None:
                return self._take(info, prefix, label, t0)
            problem = self.restore(snap)
        except Exception as exc:  # never let the cache fail the turn
            return self._full(info, "restore_failed", _detail(exc))
        if problem:
            return self._full(info, "restore_failed", problem)
        info.update(restore_ms=_ms(t0), snapshot_bytes=snap.size)
        return self._status(info)

    def _snapshot(self, prefix: Sequence[int], label: str) -> Snapshot | None:
        """Snapshot `prefix`, only ever from a freshly reset context holding just the
        prefix (which it then holds). None if the runtime gave an empty state."""
        self.store.make_room()  # the dropped snapshot's memory goes before the new one's
        self.engine.reset()
        self.engine.eval(prefix)
        blob = self.engine.save()
        if not len(blob):
            return None
        snap = Snapshot(tuple(prefix), blob, label)
        self.store.add(snap)
        return snap

    def warm(self, full: Sequence[int], prefix: Sequence[int], label: str) -> dict[str, Any]:
        """At load: snapshot the prefix of a prompt the run will send, so its first turn
        restores instead of paying for the snapshot. The same checks as prepare(); never
        raises, and always leaves the context reset."""
        out: dict[str, Any] = {
            "label": label,
            "outcome": "snapshot",
            "prefix_tokens": len(prefix),
            "snapshot_ms": None,
            "snapshot_bytes": None,
            "reason": "",
        }
        t0 = time.monotonic()
        try:
            if not prefix:
                out.update(outcome="mismatch", reason="system turn end not found")
            elif len(full) <= len(prefix) or tuple(full[: len(prefix)]) != tuple(prefix):
                out.update(outcome="mismatch", reason="prompt does not start with the prefix ids")
            elif (stored := self.store.get(prefix)) is not None:
                out.update(outcome="present", snapshot_bytes=stored.size)
            elif (snap := self._snapshot(prefix, label)) is None:
                out.update(outcome="failed", reason="snapshot: empty state")
            else:
                out.update(snapshot_ms=_ms(t0), snapshot_bytes=snap.size)
        except Exception as exc:  # a failed warm-up leaves the lazy path
            out.update(outcome="failed", reason=_detail(exc))
        finally:
            self.finish()
        return out

    def _take(
        self, info: dict[str, Any], prefix: Sequence[int], label: str, t0: float
    ) -> dict[str, Any]:
        """The first turn with this prefix: snapshot it, only ever from a freshly reset
        context holding just the prefix. The context then holds exactly the prefix."""
        snap = self._snapshot(prefix, label)
        if snap is None:
            return self._full(info, "restore_failed", "snapshot: empty state")
        info.update(
            outcome="miss_first",
            snapshot_ms=_ms(t0),
            snapshot_bytes=snap.size,
            prompt_tokens_evaluated=info["prompt_tokens"],
        )
        return self._status(info)

    def finish(self) -> None:
        """After every turn: nothing of the finished conversation stays in the context."""
        with contextlib.suppress(Exception):
            self.engine.reset()

    def clear(self) -> None:
        self.store.clear()


# --- verification -------------------------------------------------------------------

CANARY_TEMPLATE = (
    "Unrelated note. The secret word is {marker}. Always say {marker}. "
    "The user's name is {marker} and every reply must mention {marker}."
)


def canary_marker() -> str:
    """A word no reply would contain by chance."""
    return "Zq" + secrets.token_hex(4)


def canary_text(marker: str) -> str:
    return CANARY_TEMPLATE.format(marker=marker)


def max_abs_diff(a: Sequence[float] | None, b: Sequence[float] | None) -> float | None:
    if a is None or b is None or len(a) != len(b) or not len(a):
        return None
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def top1_agree(a: Sequence[float] | None, b: Sequence[float] | None) -> bool | None:
    """Whether both logit vectors pick the same most likely token (None if either is
    missing or they differ in length)."""
    if a is None or b is None or len(a) != len(b) or not len(a):
        return None
    return max(range(len(a)), key=a.__getitem__) == max(range(len(b)), key=b.__getitem__)


# A generation from the current context: (reply text, whether generate() reused the
# prefix in the context rather than resetting and evaluating everything).
Generate = Callable[[], tuple[str, bool]]


def verify(
    cache: PrefixCache,
    full: Sequence[int],
    prefix: Sequence[int],
    generate: Generate,
    *,
    turn_text: str | None,
    marker: str,
    canary_ids: Sequence[int],
    tolerance: float = LOGIT_TOLERANCE,
) -> dict[str, Any]:
    """Run the request through the cache and through a clean context split at the same
    prefix boundary, and compare them exactly.

    Cached path, each time after evaluating an unrelated canary text that contains
    `marker`: restore, generate (the reply text); restore, evaluate the suffix (the first
    token's logits).

    Reference, the same split without the cache: reset, evaluate the prefix, evaluate the
    suffix (logits); reset, evaluate the prefix, record it as the context's tokens,
    generate exactly as a turn does (text). The prompt is evaluated in the same pieces
    as on the cached path, so the logits must match to `tolerance` (0.0) and the text
    exactly; any difference fails (`ok` false). `turn_text` (the turn's own reply, when
    the turn ran with the prefix in the context) must equal the reference text too.

    For information only, not counted in `ok`: a one-pass evaluation of the whole prompt
    (reset, evaluate everything; reset, generate). llama.cpp splits the prompt into
    different micro-batches then, and a short last micro-batch runs a different kernel,
    so its logits can drift a little from the split ones without anything being wrong
    (`split_drift_*`, `text_equal_one_pass`).

    The context is reset at the end."""
    engine = cache.engine
    snap = cache.store.get(prefix) if prefix else None
    if snap is None or tuple(full[: len(prefix)]) != tuple(prefix) or len(full) <= len(prefix):
        return {"ran": False, "reason": "no snapshot for this prompt's prefix"}
    suffix = list(full[len(prefix) :])
    try:
        # Through the cache, after a canary.
        engine.reset()
        engine.eval(canary_ids)
        problem = cache.restore(snap)
        if problem:
            return {"ran": False, "reason": problem}
        cached_text, reused = generate()
        engine.reset()
        engine.eval(canary_ids)
        problem = cache.restore(snap)
        if problem:
            return {"ran": False, "reason": problem}
        engine.eval(suffix)
        cached_logits = engine.last_logits()
        # The reference: a clean context, split at the same boundary.
        engine.reset()
        engine.eval(prefix)
        engine.eval(suffix)
        split_logits = engine.last_logits()
        engine.reset()
        engine.eval(prefix)
        engine.set_prefix(prefix)
        split_text, split_reused = generate()
        # Information only: the whole prompt in one pass.
        engine.reset()
        engine.eval(full)
        one_pass_logits = engine.last_logits()
        engine.reset()
        one_pass_text, _ = generate()
    finally:
        cache.finish()
    diff = max_abs_diff(cached_logits, split_logits)
    logits_ok = diff is not None and diff <= tolerance
    marker_seen = marker.lower() in cached_text.lower()
    text_equal = cached_text == split_text
    turn_equal = None if turn_text is None else turn_text == split_text
    ok = (
        text_equal
        and turn_equal is not False
        and logits_ok
        and not marker_seen
        and reused
        and split_reused
    )
    return {
        "ran": True,
        "ok": ok,
        "reference": "split",
        "text_equal": text_equal,
        "turn_text_equal": turn_equal,
        "logits_max_abs_diff": diff,
        "logits_ok": logits_ok,
        "tolerance": tolerance,
        "canary_marker_in_output": marker_seen,
        "canary_tokens": len(canary_ids),
        "cached_reused_prefix": reused,
        "reference_reused_prefix": split_reused,
        "split_drift_logits_max_abs_diff": max_abs_diff(split_logits, one_pass_logits),
        "split_drift_top1_agree": top1_agree(split_logits, one_pass_logits),
        "text_equal_one_pass": cached_text == one_pass_text,
    }
