"""The prefix cache's rules, with the fake engine (no model runtime)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from llm_spike import prefix_cache
from llm_spike.prefix_cache import (
    PINNED_VERSION,
    REQUIRED_FUNCTIONS,
    PrefixCache,
    Snapshot,
    SnapshotStore,
    prefix_end,
    reserve_mb,
    unsupported_reason,
    verify,
)
from llm_spike.worker import FakeEngine, fake_prompt, fake_tokenize


def ids(system: str, user: str) -> tuple[list[int], list[int]]:
    prompt = fake_prompt(system, user)
    end = prefix_end(prompt, system, ["<|im_end|>"])
    assert end is not None
    return fake_tokenize(prompt), fake_tokenize(prompt[:end])


def cache(fault: str = "", cap: int = 4) -> tuple[PrefixCache, FakeEngine]:
    engine = FakeEngine(fault)
    return PrefixCache(engine, cap=cap), engine


# --- the system turn's end ------------------------------------------------------------


def test_prefix_end_includes_the_marker_and_the_newline() -> None:
    prompt = "<|im_start|>system\nRules.<|im_end|>\n<|im_start|>user\nHi<|im_end|>\n"
    end = prefix_end(prompt, "Rules.", ["<|im_end|>", "<|endoftext|>"])
    assert prompt[:end] == "<|im_start|>system\nRules.<|im_end|>\n"


def test_prefix_end_without_a_newline_and_with_text_before_the_system_content() -> None:
    prompt = (
        "<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\nToday Date: x\n\n"
        "Rules.<|eot_id|><|start_header_id|>user<|end_header_id|>\n\nHi<|eot_id|>"
    )
    end = prefix_end(prompt, "Rules.", ["<|end_of_text|>", "<|eot_id|>"])
    assert end is not None and prompt[:end].endswith("Rules.<|eot_id|>")


def test_prefix_end_takes_the_first_marker_after_the_system_text() -> None:
    prompt = "<A>system S<B> user <A>"
    assert prefix_end(prompt, "S", ["<A>", "<B>"]) == prompt.index("<B>") + 3


def test_prefix_end_not_found() -> None:
    assert prefix_end("<|im_start|>system\nX<|im_end|>\n", "Rules.", ["<|im_end|>"]) is None
    assert prefix_end("<|im_start|>system\nRules.", "Rules.", ["<|im_end|>"]) is None
    assert prefix_end("anything", "", ["<|im_end|>"]) is None


# --- the store ------------------------------------------------------------------------


def test_store_cap_drops_the_least_recently_used() -> None:
    store = SnapshotStore(cap=2)
    a, b, c = (Snapshot((n,), bytes(10 * n), str(n)) for n in (1, 2, 3))
    store.add(a)
    store.add(b)
    assert store.get([1]) is a  # a is now the most recently used
    store.add(c)
    assert len(store) == 2 and store.evictions == 1
    assert store.get([2]) is None and store.get([1]) is a and store.get([3]) is c
    assert store.total_bytes == 40 and store.largest == 30 and store.saves == 3
    with pytest.raises(ValueError, match="already stored"):
        store.add(Snapshot((1,), b"x", ""))
    store.clear()
    assert len(store) == 0 and store.total_bytes == 0
    with pytest.raises(ValueError):
        SnapshotStore(cap=0)


def test_reserve_scales_with_the_snapshot_size() -> None:
    # The 582-token Qwen3.5-0.8B prefix measured 27.4e6 bytes: 4 of them, not 4 x 64 MB.
    assert reserve_mb(27_400_000) == pytest.approx(104.5, abs=0.1)
    assert reserve_mb(2 * 27_400_000) == pytest.approx(2 * 104.5, abs=0.1)
    assert reserve_mb(27_400_000, cap=1) == pytest.approx(26.1, abs=0.1)
    for bad in (0, -1):
        with pytest.raises(ValueError):
            reserve_mb(bad)


# --- snapshots larger than admission counted ------------------------------------------


def test_an_oversized_snapshot_is_refused_before_it_is_copied() -> None:
    full, prefix = ids("Rules.", "Hello")
    pc = PrefixCache(FakeEngine(), limit_bytes=4 * len(prefix) - 1)  # one byte short
    engine = pc.engine
    assert isinstance(engine, FakeEngine)
    info = pc.prepare(full, prefix, "chat/expression_first")
    assert info["outcome"] == "oversized" and info["oversized_bytes"] == 4 * len(prefix)
    assert "exceeds" in info["reason"] and info["snapshot_limit_bytes"] == 4 * len(prefix) - 1
    assert info["prompt_tokens_evaluated"] == len(full)  # the turn runs in full
    assert len(pc.store) == 0 and pc.store.saves == 0 and info["store_bytes"] == 0
    assert not any(c.startswith("save") for c in engine.calls)  # never copied
    assert engine.memory == [] and engine.input_ids == []  # reset: generate() starts over
    # The same prefix is not evaluated again on later turns.
    engine.calls.clear()
    again = pc.prepare(full, prefix)
    assert again["outcome"] == "oversized" and engine.calls == ["reset"]


def test_a_snapshot_at_the_limit_is_kept() -> None:
    full, prefix = ids("Rules.", "Hello")
    pc = PrefixCache(FakeEngine(), limit_bytes=4 * len(prefix))
    assert pc.prepare(full, prefix)["outcome"] == "miss_first"
    pc.finish()
    assert pc.prepare(full, prefix)["outcome"] == "hit"
    assert pc.store.largest <= 4 * len(prefix)


def test_an_oversized_copy_is_dropped_even_if_the_size_read_was_small() -> None:
    class Liar(FakeEngine):
        def state_size(self) -> int:
            return 1  # the runtime reports less than save() then copies

    full, prefix = ids("Rules.", "Hello")
    pc = PrefixCache(Liar(), limit_bytes=8)
    info = pc.prepare(full, prefix)
    assert info["outcome"] == "oversized" and len(pc.store) == 0
    assert pc.engine.memory == []  # type: ignore[attr-defined]


def test_only_the_oversized_prefix_is_refused() -> None:
    small_full, small = ids("Short.", "Hi")
    big_full, big = ids("A much longer system prompt than the other one.", "Hi")
    pc = PrefixCache(FakeEngine(), limit_bytes=4 * len(small))
    assert pc.prepare(big_full, big)["outcome"] == "oversized"
    pc.finish()
    assert pc.prepare(small_full, small)["outcome"] == "miss_first"
    pc.finish()
    assert pc.prepare(small_full, small)["outcome"] == "hit"
    assert set(pc.oversized) == {tuple(big)}


def test_warm_up_records_an_oversized_prefix_and_keeps_nothing() -> None:
    full, prefix = ids("Rules.", "Hello")
    pc = PrefixCache(FakeEngine("oversized"), limit_bytes=46_137_344)
    out = pc.warm(full, prefix, "chat/expression_first")
    assert out["outcome"] == "oversized" and out["oversized_bytes"] > 46_137_344
    assert len(pc.store) == 0 and pc.engine.memory == []  # type: ignore[attr-defined]
    assert pc.prepare(full, prefix)["outcome"] == "oversized"


def test_a_bad_limit_is_refused() -> None:
    for bad in (0, -5):
        with pytest.raises(ValueError):
            PrefixCache(FakeEngine(), limit_bytes=bad)


# --- prepare --------------------------------------------------------------------------


def test_first_turn_snapshots_then_later_turns_restore() -> None:
    pc, engine = cache()
    full, prefix = ids("Rules.", "Hello")
    first = pc.prepare(full, prefix, "chat/expression_first")
    assert first["outcome"] == "miss_first"
    assert first["prefix_tokens"] == len(prefix) and first["prompt_tokens"] == len(full)
    assert first["suffix_tokens"] == len(full) - len(prefix)
    assert first["prompt_tokens_evaluated"] == len(full)  # the prefix was evaluated too
    assert first["snapshot_bytes"] == 4 * len(prefix) and first["store_snapshots"] == 1
    assert engine.calls == ["reset", f"eval:{len(prefix)}", f"save:{len(prefix)}"]
    assert engine.memory == prefix  # the context holds exactly the prefix
    pc.finish()
    assert engine.memory == [] and engine.input_ids == []

    engine.calls.clear()
    full2, prefix2 = ids("Rules.", "Something else entirely")
    assert prefix2 == prefix
    hit = pc.prepare(full2, prefix2)
    assert hit["outcome"] == "hit" and hit["restore_ms"] is not None
    assert hit["prompt_tokens_evaluated"] == hit["suffix_tokens"] == len(full2) - len(prefix)
    assert engine.calls == ["reset", "restore", f"set_prefix:{len(prefix)}"]
    assert engine.memory == prefix and engine.input_ids == prefix
    assert pc.store.saves == 1


def test_snapshots_are_separate_per_system_prompt() -> None:
    pc, _ = cache()
    outcomes = []
    systems = ("Chat, expression first.", "Chat, text first.", "Proactive.", "Chat, text first.")
    for system in systems:
        full, prefix = ids(system, "Hi")
        outcomes.append(pc.prepare(full, prefix)["outcome"])
        pc.finish()
    assert outcomes == ["miss_first", "miss_first", "miss_first", "hit"]
    assert len(pc.store) == 3 and pc.store.saves == 3


def test_a_prompt_that_does_not_start_with_the_prefix_ids_runs_in_full() -> None:
    pc, engine = cache()
    full, prefix = ids("Rules.", "Hi")
    pc.prepare(full, prefix)
    pc.finish()
    # Same system text, but the full prompt tokenised differently at the boundary.
    other = list(full)
    other[len(prefix) - 1] = 9999
    out = pc.prepare(other, prefix)
    assert out["outcome"] == "mismatch" and "prefix ids" in out["reason"]
    assert out["prompt_tokens_evaluated"] == len(other) and out["suffix_tokens"] == len(other)
    assert engine.calls[-1] == "reset" and engine.memory == []
    assert pc.store.saves == 1  # nothing new saved
    # A mismatch on the very first turn saves nothing either.
    pc2, engine2 = cache()
    assert pc2.prepare(other, prefix)["outcome"] == "mismatch"
    assert len(pc2.store) == 0 and not any(c.startswith("save") for c in engine2.calls)


def test_no_system_turn_end_or_a_prompt_no_longer_than_the_prefix() -> None:
    pc, _ = cache()
    full, prefix = ids("Rules.", "Hi")
    assert pc.prepare(full, [])["reason"] == "system turn end not found"
    assert pc.prepare(prefix, prefix)["outcome"] == "mismatch"
    assert len(pc.store) == 0


def test_a_short_restore_falls_back_to_a_full_evaluation() -> None:
    pc, engine = cache("restore_short")
    full, prefix = ids("Rules.", "Hi")
    pc.prepare(full, prefix)
    pc.finish()
    out = pc.prepare(full, prefix)
    assert out["outcome"] == "restore_failed"
    assert out["reason"] == f"restore read {4 * len(prefix) - 1} of {4 * len(prefix)} bytes"
    assert out["prompt_tokens_evaluated"] == len(full)
    assert engine.calls[-1] == "reset" and engine.memory == [] and engine.input_ids == []


@pytest.mark.parametrize("fault", ["restore_raises", "save_raises"])
def test_an_exception_in_the_restore_path_falls_back(fault: str) -> None:
    pc, engine = cache(fault)
    full, prefix = ids("Rules.", "Hi")
    out = pc.prepare(full, prefix)
    if fault == "restore_raises":
        assert out["outcome"] == "miss_first"
        pc.finish()
        out = pc.prepare(full, prefix)
    assert out["outcome"] == "restore_failed" and "fake" in out["reason"]
    assert engine.calls[-1] == "reset" and engine.memory == []


def test_snapshots_only_come_from_a_freshly_reset_prefix() -> None:
    pc, engine = cache()
    prompts = [ids(s, u) for s in ("A.", "B.") for u in ("x", "yy", "zzz")]
    for full, prefix in prompts * 3:
        pc.prepare(full, prefix)
        assert engine.consume_prompt(full)  # generate() keeps the prefix
        pc.finish()
    saves = [i for i, call in enumerate(engine.calls) if call.startswith("save")]
    assert len(saves) == 2 == pc.store.saves  # one per prefix, never after a turn
    for i in saves:
        n = engine.calls[i].split(":")[1]
        assert engine.calls[i - 2 : i] == ["reset", f"eval:{n}"]


def test_the_store_is_capped() -> None:
    pc, _ = cache(cap=4)
    for n in range(6):
        full, prefix = ids(f"System {n}.", "Hi")
        pc.prepare(full, prefix)
        pc.finish()
    assert len(pc.store) == 4 and pc.store.evictions == 2
    full, prefix = ids("System 0.", "Hi")  # dropped: snapshotted again
    out = pc.prepare(full, prefix)
    assert out["outcome"] == "miss_first" and out["store_snapshots"] == 4
    assert out["evictions"] == 3


# --- version guard --------------------------------------------------------------------


def test_the_version_guard() -> None:
    low = SimpleNamespace(**dict.fromkeys(REQUIRED_FUNCTIONS, lambda *a: 0))
    llm = SimpleNamespace(
        input_ids=[],
        n_tokens=0,
        _requires_eval=True,
        _is_hybrid=True,
        _is_recurrent=False,
        _ctx=object(),
        reset=None,
        eval=None,
        cache=None,
        draft_model=None,
    )
    assert unsupported_reason(PINNED_VERSION, low, llm) == ""
    assert "not the pinned 0.3.38" in unsupported_reason("0.3.39", low, llm)
    partial = SimpleNamespace(llama_get_logits_ith=None)
    assert "llama_state_seq_set_data_ext" in unsupported_reason(PINNED_VERSION, partial, llm)
    bare = SimpleNamespace(reset=None, eval=None, _ctx=None)
    reason = unsupported_reason(PINNED_VERSION, low, bare)
    assert "Llama.input_ids" in reason and "Llama.n_tokens" in reason
    assert "Llama._is_hybrid" in reason and "Llama._requires_eval" in reason
    no_clear = SimpleNamespace(**{k: getattr(low, k) for k in REQUIRED_FUNCTIONS[:4]})
    assert "llama_memory_clear" in unsupported_reason(PINNED_VERSION, no_clear, llm)
    attention_only = SimpleNamespace(**{**vars(llm), "_is_hybrid": False})
    assert "neither hybrid nor recurrent" in unsupported_reason(PINNED_VERSION, low, attention_only)
    recurrent = SimpleNamespace(**{**vars(llm), "_is_hybrid": False, "_is_recurrent": True})
    assert unsupported_reason(PINNED_VERSION, low, recurrent) == ""
    cached = SimpleNamespace(**{**vars(llm), "cache": object()})
    assert "LlamaCache" in unsupported_reason(PINNED_VERSION, low, cached)
    drafted = SimpleNamespace(**{**vars(llm), "draft_model": object()})
    assert "draft model" in unsupported_reason(PINNED_VERSION, low, drafted)


# --- verification ---------------------------------------------------------------------


def _generate(engine: FakeEngine, full: list[int], canary: list[int], marker: str) -> Any:
    def generate() -> tuple[str, bool]:
        kept = engine.consume_prompt(full)
        return ("reply " + marker if engine.holds(canary) else "reply"), kept

    return generate


def test_verify_passes_when_the_restored_path_matches_the_clean_one() -> None:
    pc, engine = cache()
    full, prefix = ids("Rules.", "Hi")
    pc.prepare(full, prefix)
    pc.finish()
    marker = prefix_cache.canary_marker()
    canary = fake_tokenize(prefix_cache.canary_text(marker))
    out = verify(
        pc,
        full,
        prefix,
        _generate(engine, full, canary, marker),
        turn_text="reply",
        marker=marker,
        canary_ids=canary,
    )
    assert out["ran"] and out["ok"], out
    assert out["text_equal"] and out["turn_text_equal"] and out["logits_max_abs_diff"] == 0.0
    assert out["canary_marker_in_output"] is False and out["cached_reused_prefix"] is True
    assert out["reference"] == "split" and out["reference_reused_prefix"] is True
    assert out["tolerance"] == 0.0 and out["logits_ok"] is True
    assert out["split_drift_logits_max_abs_diff"] == 0.0 and out["split_drift_top1_agree"]
    assert out["text_equal_one_pass"] is True
    assert engine.memory == [] and pc.store.saves == 1  # reset after, nothing saved
    # The reference is split at the prefix boundary exactly as the cached path is.
    n, rest = len(prefix), len(full) - len(prefix)
    calls = engine.calls
    logits_ref = ["reset", f"eval:{n}", f"eval:{rest}"]
    text_ref = ["reset", f"eval:{n}", f"set_prefix:{n}", f"eval:{rest}"]
    assert any(calls[i : i + 3] == logits_ref for i in range(len(calls)))
    assert any(calls[i : i + 4] == text_ref for i in range(len(calls)))


class Drifting(FakeEngine):
    """Logits that depend on how the prompt was split: `restored` adds `bump` after a
    restore, and a context filled by a single evaluation (one pass) is off by 0.5, as a
    different kernel would make it."""

    def __init__(self, bump: float = 0.0, fault: str = "") -> None:
        super().__init__(fault)
        self.bump = bump
        self.restored = False
        self.evals_since_reset = 0

    def reset(self) -> None:
        super().reset()
        self.restored = False
        self.evals_since_reset = 0

    def eval(self, ids: Any) -> None:
        super().eval(ids)
        self.evals_since_reset += 1

    def restore(self, blob: Any) -> int:
        self.restored = True
        self.evals_since_reset = 1  # the prefix arrived as one piece
        return super().restore(blob)

    def last_logits(self) -> Any:
        base = super().last_logits()
        if base is None:
            return None
        one_pass = 0.5 if self.evals_since_reset == 1 else 0.0
        bump = self.bump if self.restored else 0.0
        return [base[0] + one_pass + bump, base[1]]


def _verify(engine: FakeEngine, turn_text: str | None = "reply") -> dict[str, Any]:
    pc = PrefixCache(engine)
    full, prefix = ids("Rules.", "Hi")
    pc.prepare(full, prefix)
    pc.finish()
    marker = prefix_cache.canary_marker()
    canary = fake_tokenize(prefix_cache.canary_text(marker))
    return verify(
        pc,
        full,
        prefix,
        _generate(engine, full, canary, marker),
        turn_text=turn_text,
        marker=marker,
        canary_ids=canary,
    )


def test_one_pass_drift_is_reported_but_is_not_a_failure() -> None:
    out = _verify(Drifting())
    assert out["ok"] is True and out["logits_max_abs_diff"] == 0.0
    assert out["split_drift_logits_max_abs_diff"] == 0.5
    assert out["split_drift_top1_agree"] is True and out["text_equal_one_pass"] is True


def test_any_logit_difference_from_the_split_reference_fails() -> None:
    out = _verify(Drifting(bump=1e-6))
    assert out["ok"] is False and out["logits_ok"] is False
    assert out["logits_max_abs_diff"] == pytest.approx(1e-6)


def test_a_reply_that_differs_from_the_split_reference_fails() -> None:
    engine = FakeEngine()
    pc = PrefixCache(engine)
    full, prefix = ids("Rules.", "Hi")
    pc.prepare(full, prefix)
    pc.finish()

    def generate() -> tuple[str, bool]:
        restored = "restore" in engine.calls[-3:]
        kept = engine.consume_prompt(full)
        return ("cached" if restored else "clean"), kept

    out = verify(pc, full, prefix, generate, turn_text=None, marker="Zq", canary_ids=[1])
    assert out["ok"] is False and out["text_equal"] is False and out["logits_ok"] is True
    assert out["turn_text_equal"] is None and out["text_equal_one_pass"] is False


def test_the_turn_text_must_match_the_split_reference() -> None:
    assert _verify(FakeEngine(), "reply")["ok"] is True
    out = _verify(FakeEngine(), "something else")
    assert out["ok"] is False and out["turn_text_equal"] is False
    assert _verify(FakeEngine(), None)["turn_text_equal"] is None


def test_missing_logits_fail_the_check() -> None:
    class NoLogits(FakeEngine):
        def last_logits(self) -> Any:
            return None

    out = _verify(NoLogits())
    assert out["ok"] is False and out["logits_max_abs_diff"] is None
    assert out["logits_ok"] is False and out["split_drift_top1_agree"] is None


def test_top1_agree() -> None:
    assert prefix_cache.top1_agree([0.1, 0.9], [0.2, 0.8]) is True
    assert prefix_cache.top1_agree([0.1, 0.9], [0.9, 0.1]) is False
    assert prefix_cache.top1_agree(None, [1.0]) is None
    assert prefix_cache.top1_agree([1.0], [1.0, 2.0]) is None


def test_verify_catches_a_leaking_restore_and_a_different_turn_text() -> None:
    pc, engine = cache("leak")
    full, prefix = ids("Rules.", "Hi")
    pc.prepare(full, prefix)
    pc.finish()
    marker = "Zqcanary"
    canary = fake_tokenize(prefix_cache.canary_text(marker))
    out = verify(
        pc,
        full,
        prefix,
        _generate(engine, full, canary, marker),
        turn_text="another reply",
        marker=marker,
        canary_ids=canary,
    )
    assert out["ran"] and not out["ok"]
    # The clean path leaks too in this engine, so only the marker and logits tell.
    assert out["canary_marker_in_output"] is True and out["turn_text_equal"] is False
    assert out["logits_ok"] is False and out["logits_max_abs_diff"] > 0


def test_verify_needs_a_snapshot_and_a_good_restore() -> None:
    pc, engine = cache("restore_short")
    full, prefix = ids("Rules.", "Hi")

    def never() -> tuple[str, bool]:
        raise AssertionError("not reached")

    common: dict[str, Any] = {"turn_text": None, "marker": "Zq", "canary_ids": [1, 2]}
    assert verify(pc, full, prefix, never, **common)["ran"] is False
    pc.prepare(full, prefix)
    pc.finish()
    out = verify(pc, full, prefix, never, **common)
    assert out["ran"] is False and "restore read" in out["reason"]
    assert engine.memory == []


def test_the_store_never_holds_more_than_its_cap_while_a_snapshot_is_taken() -> None:
    held: list[int] = []

    class Counting(FakeEngine):
        def save(self) -> bytes:
            held.append(len(pc.store))
            return super().save()

    pc = PrefixCache(Counting(), cap=2)
    for n in range(4):
        full, prefix = ids(f"System {n}.", "Hi")
        assert pc.prepare(full, prefix)["outcome"] == "miss_first"
        pc.finish()
    assert held == [0, 1, 1, 1]  # the oldest is dropped before the new state is copied
    assert len(pc.store) == 2 and pc.store.evictions == 2


# --- warm-up at load ------------------------------------------------------------------


def test_warm_takes_a_snapshot_from_a_reset_context_and_resets_after() -> None:
    pc, engine = cache()
    full, prefix = ids("Rules.", "Hi")
    out = pc.warm(full, prefix, "chat/text_first")
    assert out["outcome"] == "snapshot" and out["snapshot_bytes"] == 4 * len(prefix)
    assert out["snapshot_ms"] is not None and out["prefix_tokens"] == len(prefix)
    assert engine.calls == ["reset", f"eval:{len(prefix)}", f"save:{len(prefix)}", "reset"]
    assert engine.memory == [] and pc.store.saves == 1
    assert pc.warm(full, prefix, "again")["outcome"] == "present"
    assert pc.store.saves == 1
    assert pc.prepare(full, prefix)["outcome"] == "hit"


def test_warm_checks_the_prefix_like_prepare_and_never_raises() -> None:
    pc, engine = cache()
    full, prefix = ids("Rules.", "Hi")
    assert pc.warm(full, [], "x")["outcome"] == "mismatch"
    assert pc.warm(prefix, prefix, "x")["outcome"] == "mismatch"
    other = list(full)
    other[0] = 9999
    assert pc.warm(other, prefix, "x")["outcome"] == "mismatch"
    assert len(pc.store) == 0 and engine.memory == []
    pc2, engine2 = cache("save_raises")
    out = pc2.warm(full, prefix, "x")
    assert out["outcome"] == "failed" and "fake save failure" in out["reason"]
    assert engine2.memory == [] and len(pc2.store) == 0
