"""LlamaBackend's prefix cache against a mock Llama and a mock llama_cpp module.

The mock Llama behaves like llama-cpp-python 0.3.38 with a hybrid model: reset() clears
the whole memory, eval() appends after n_tokens, and generate() keeps the context only
when its record (input_ids[:n_tokens]) is a prefix of the new prompt and the memory ends
exactly there (a recurrent state cannot be cut back); otherwise it resets and evaluates
everything. The mock module copies the state through real ctypes buffers.
"""

from __future__ import annotations

import array
import ctypes
import multiprocessing as mp
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from llm_spike import worker
from llm_spike.worker import (
    LlamaBackend,
    LlamaEngine,
    build_event_request,
    build_request,
    counting_resets,
)

IM_START, IM_END, NEWLINES = 100001, 100002, 100003
HEADER = b"STATE-v1"


def tokenize(text: bytes, add_bos: bool = True, special: bool = False) -> list[int]:
    """Characters as ids; with `special`, the two ChatML markers as single ids; "\\n\\n"
    as one id (so a cut inside it tokenises differently from the whole)."""
    s = text.decode("utf-8")
    out = [1] if add_bos else []
    i = 0
    while i < len(s):
        if special and s.startswith("<|im_start|>", i):
            out.append(IM_START)
            i += len("<|im_start|>")
        elif special and s.startswith("<|im_end|>", i):
            out.append(IM_END)
            i += len("<|im_end|>")
        elif s.startswith("\n\n", i):
            out.append(NEWLINES)
            i += 2
        else:
            out.append(ord(s[i]))
            i += 1
    return out


def chatml(gap: str = "\n") -> Any:
    def formatter(*, messages: Any, **_: Any) -> Any:
        system, user = messages[0]["content"], messages[1]["content"]
        prompt = (
            f"<|im_start|>system\n{system}<|im_end|>{gap}<|im_start|>user\n{user}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        return SimpleNamespace(prompt=prompt, added_special=True)

    return formatter


class MockLlama:
    def __init__(self, formatter: Any) -> None:
        self.formatter = formatter
        self.memory: list[int] = []
        self.input_ids = [0] * 8192
        self.n_tokens = 0
        self._requires_eval = True
        self._is_hybrid = True  # Qwen3.5: attention plus recurrent layers
        self._is_recurrent = False
        self.cache: Any = None
        self.draft_model: Any = None
        self.evals: list[int] = []
        self._ctx = SimpleNamespace(ctx=self)
        self._model = SimpleNamespace(token_get_text=lambda t: {IM_END: "<|im_end|>"}.get(t, ""))
        self.reply = '{"expression": "happy", "text": "Hi there."}'
        self.fail_completion = False
        self.keeps_prefix = True  # False: generate() always starts over
        self.closed = False
        self.calls: list[dict[str, Any]] = []

    def reset(self) -> None:
        self.n_tokens = 0
        self._requires_eval = True
        self.memory = []

    def eval(self, tokens: list[int]) -> None:
        # A decode at positions the memory already holds fails in llama.cpp.
        assert len(self.memory) == self.n_tokens, "memory beyond n_tokens"
        n = self.n_tokens
        self.memory += list(tokens)
        self.input_ids[n : n + len(tokens)] = tokens
        self.n_tokens += len(tokens)
        self._requires_eval = False
        self.evals.append(len(tokens))

    def tokenize(self, text: bytes, add_bos: bool = True, special: bool = False) -> list[int]:
        return tokenize(text, add_bos, special)

    def n_vocab(self) -> int:
        return 8

    def close(self) -> None:
        self.closed = True

    def create_chat_completion(self, **kwargs: Any) -> Iterator[dict[str, Any]]:
        self.calls.append(kwargs)
        if self.fail_completion:
            raise RuntimeError("completion failed")
        response = self.formatter(messages=kwargs["messages"])
        prompt = tokenize(
            response.prompt.encode(), add_bos=not response.added_special, special=True
        )

        def generate() -> Iterator[dict[str, Any]]:
            tokens = prompt
            reset = True
            if self.n_tokens > 0 and self.keeps_prefix:
                n = 0
                for a, b in zip(self.input_ids[: self.n_tokens], prompt[:-1], strict=False):
                    if a != b:
                        break
                    n += 1
                if n > 0 and n == len(self.memory):  # seq_rm at the very end only
                    reset = False
                    tokens = prompt[n:]
                    self.n_tokens = n
            if reset:
                self.reset()  # an instance attribute when counting_resets is active
            self.eval(tokens)
            for i in range(0, len(self.reply), 6):
                yield {"choices": [{"delta": {"content": self.reply[i : i + 6]}}]}
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

        return generate()


class LowLevel:
    """The llama_cpp functions the cache uses, over the mock's memory."""

    def __init__(self, version: str = "0.3.38") -> None:
        self.__version__ = version
        self.short = 0
        self.saves = 0
        self.flags: list[int] = []
        self._logits: Any = None
        self.clears: list[bool] = []
        self.sources: list[Any] = []
        self.one_pass_drift = 0.0

    def llama_get_memory(self, ctx: MockLlama) -> MockLlama:
        return ctx

    def llama_memory_clear(self, mem: MockLlama, data: bool) -> None:
        self.clears.append(data)
        mem.memory = []

    def _blob(self, ctx: MockLlama) -> bytes:
        return HEADER + array.array("i", ctx.memory).tobytes()

    def llama_state_seq_get_size_ext(self, ctx: MockLlama, seq: int, flags: int) -> int:
        self.flags.append(flags)
        assert seq == 0
        return len(self._blob(ctx))

    def llama_state_seq_get_data_ext(
        self, ctx: MockLlama, buf: Any, size: int, seq: int, flags: int
    ) -> int:
        self.flags.append(flags)
        self.saves += 1
        data = self._blob(ctx)
        ctypes.memmove(buf, data, size)
        return size

    def llama_state_seq_set_data_ext(
        self, ctx: MockLlama, src: Any, size: int, seq: int, flags: int
    ) -> int:
        self.flags.append(flags)
        self.sources.append(src)
        data = ctypes.string_at(src, size)
        assert data.startswith(HEADER)
        ids = array.array("i")
        ids.frombytes(data[len(HEADER) :])
        ctx.memory = list(ids)  # the sequence is replaced, never appended to
        return size - self.short

    def llama_get_logits_ith(self, ctx: MockLlama, i: int) -> Any:
        assert i == -1
        values = [float((sum(ctx.memory) * (k + 1)) % 97) for k in range(ctx.n_vocab())]
        if self.one_pass_drift and ctx.evals and ctx.evals[-1] == len(ctx.memory):
            # The whole context from one evaluation: another kernel, slightly other logits.
            values = [v + self.one_pass_drift for v in values]
        self._logits = (ctypes.c_float * len(values))(*values)
        return ctypes.cast(self._logits, ctypes.POINTER(ctypes.c_float))


def make(
    mode: str = "state", low: LowLevel | None = None, gap: str = "\n"
) -> tuple[LlamaBackend, MockLlama, LowLevel]:
    backend = LlamaBackend()
    llm = MockLlama(chatml(gap))
    backend.llm = llm
    backend.formatter = llm.formatter
    backend.end_tokens = [2, IM_END]
    low = low or LowLevel()
    backend.status = backend._install_prefix_cache(mode, low)  # type: ignore[attr-defined]
    return backend, llm, low


def turn(backend: LlamaBackend, req: dict[str, Any], stop: Any = None) -> dict[str, Any]:
    """One turn as worker_main runs it: generate, then (reply sent) after_turn."""
    stop = stop or mp.get_context("spawn").Event()
    events: list[dict[str, Any]] = []
    try:
        out = backend.generate({**req, "max_tokens": 64}, stop, events.append)
    finally:
        backend.after_turn()
    return {**out, "events": events}


def chat(message: str = "Hello", order: str = "expression_first") -> dict[str, Any]:
    return build_request(message, order, schema=None)


def full_and_prefix(backend: LlamaBackend, req: dict[str, Any]) -> tuple[list[int], list[int]]:
    return backend._prompt_ids(req)


def test_first_turn_snapshots_later_turns_evaluate_only_the_suffix() -> None:
    backend, llm, low = make()
    assert backend.status["enabled"] is True  # type: ignore[attr-defined]
    first = turn(backend, chat("Hello"))
    full, prefix = full_and_prefix(backend, chat("Hello"))
    info = first["prefix_cache"]
    assert info["outcome"] == "miss_first" and info["prefix_reused"] is True
    assert info["prefix_tokens"] == len(prefix) and info["suffix_tokens"] == len(full) - len(prefix)
    assert llm.evals == [len(prefix), len(full) - len(prefix)]
    assert first["text"] == llm.reply and first["events"][0] == {"ev": "first_token"}
    assert llm.memory == [] and llm.n_tokens == 0  # reset after the turn
    assert "reset" not in vars(llm)  # the reset counter is removed again

    llm.evals.clear()
    second = turn(backend, chat("Something quite different"))
    full2, _ = full_and_prefix(backend, chat("Something quite different"))
    info = second["prefix_cache"]
    assert info["outcome"] == "hit" and info["prefix_reused"] is True
    assert info["prompt_tokens_evaluated"] == len(full2) - len(prefix)
    assert info["snapshot_bytes"] == len(HEADER) + 4 * len(prefix)
    assert info["restore_ms"] is not None and info["store_snapshots"] == 1
    assert llm.evals == [len(full2) - len(prefix)]  # the restore evaluated nothing
    assert second["text"] == llm.reply
    assert set(low.flags) == {0}  # never a partial-state flag
    assert low.saves == 1
    # Same grammar, sampling and seed as without the cache.
    assert llm.calls[0].keys() == llm.calls[1].keys()
    assert llm.calls[1]["seed"] == backend.seed and llm.calls[1]["stream"] is True


def test_snapshots_are_separate_by_key_order_and_contract() -> None:
    from llm_spike.prompts import EventPrompt  # noqa: PLC0415

    event = EventPrompt("d-1", "dev", "activity_checkin", (("event", "activity_checkin"),), ())
    backend, _, low = make()
    reqs = [
        chat("Hi", "expression_first"),
        chat("Hi", "text_first"),
        build_event_request(event, "expression_first", schema=None),
        build_event_request(event, "text_first", schema=None),
    ]
    outcomes = [turn(backend, r)["prefix_cache"]["outcome"] for r in reqs + reqs]
    assert outcomes == ["miss_first"] * 4 + ["hit"] * 4
    assert backend.cache is not None and len(backend.cache.store) == 4 and low.saves == 4


def test_a_boundary_that_tokenises_differently_runs_in_full() -> None:
    backend, llm, low = make(gap="\n\n")  # "\n\n" is one token in the full prompt
    out = turn(backend, chat())
    full, prefix = full_and_prefix(backend, chat())
    assert full[: len(prefix)] != prefix
    info = out["prefix_cache"]
    assert info["outcome"] == "mismatch" and "prefix ids" in info["reason"]
    assert llm.evals == [len(full)] and low.saves == 0
    assert out["text"] == llm.reply and llm.memory == []


def test_a_short_restore_resets_and_runs_in_full() -> None:
    backend, llm, low = make()
    turn(backend, chat())
    low.short = 1
    llm.evals.clear()
    out = turn(backend, chat("Again"))
    full, _ = full_and_prefix(backend, chat("Again"))
    info = out["prefix_cache"]
    assert info["outcome"] == "restore_failed" and "restore read" in info["reason"]
    assert info["prompt_tokens_evaluated"] == len(full)
    assert llm.evals == [len(full)] and out["text"] == llm.reply
    assert llm.memory == [] and llm.n_tokens == 0


def test_a_tokeniser_failure_falls_back_without_failing_the_turn() -> None:
    backend, _, _ = make()

    def broken(**_: Any) -> Any:
        raise ValueError("template error")

    backend.formatter = broken
    out = turn(backend, chat())
    assert out["ev"] == "done" and out["prefix_cache"]["outcome"] == "restore_failed"
    assert "template error" in out["prefix_cache"]["reason"]


def test_reset_after_a_cancelled_turn() -> None:
    backend, llm, _ = make()
    turn(backend, chat())
    stop = mp.get_context("spawn").Event()
    stop.set()
    out = turn(backend, chat("Stop me"), stop)
    assert out["ev"] == "cancelled" and out["prefix_cache"]["outcome"] == "hit"
    assert llm.memory == [] and llm.n_tokens == 0 and "reset" not in vars(llm)


def test_reset_after_a_failed_turn() -> None:
    backend, llm, _ = make()
    turn(backend, chat())
    llm.fail_completion = True
    with pytest.raises(RuntimeError, match="completion failed"):
        turn(backend, chat("Fail"))
    assert llm.memory == [] and llm.n_tokens == 0 and "reset" not in vars(llm)


def test_a_snapshot_is_never_saved_again_after_a_turn() -> None:
    backend, _, low = make()
    for n in range(5):
        for order in ("expression_first", "text_first"):
            turn(backend, chat(f"Message {n}", order))
    assert low.saves == 2


def test_generate_starting_over_is_recorded() -> None:
    backend, llm, _ = make()
    turn(backend, chat())
    llm.keeps_prefix = False
    out = turn(backend, chat("Again"))
    full, _ = full_and_prefix(backend, chat("Again"))
    info = out["prefix_cache"]
    assert info["outcome"] == "hit" and info["prefix_reused"] is False
    assert info["prompt_tokens_evaluated"] == info["suffix_tokens"] == len(full)


def test_off_leaves_generation_unchanged() -> None:
    backend, llm, low = make("off")
    assert backend.cache is None
    assert backend.status == {  # type: ignore[attr-defined]
        "mode": "off",
        "enabled": False,
        "reason": "",
        "max_snapshots": None,
        "snapshot_limit_bytes": None,
        "pinned_version": "0.3.38",
    }
    out = turn(backend, chat())
    full, _ = full_and_prefix(backend, chat())
    assert out["prefix_cache"] == {"outcome": "off"}
    assert llm.evals == [len(full)] and low.saves == 0
    assert llm.n_tokens == len(full)  # no extra reset: exactly as before the cache existed


def test_the_version_guard_disables_the_cache() -> None:
    backend, _, _ = make(low=LowLevel("0.3.39"))
    status = backend.status  # type: ignore[attr-defined]
    assert status["enabled"] is False and "not the pinned 0.3.38" in status["reason"]
    assert turn(backend, chat())["prefix_cache"] == {"outcome": "off"}
    assert backend.verify_prefix({**chat(), "max_tokens": 8}, None)["ran"] is False


def test_no_chat_template_disables_the_cache() -> None:
    backend = LlamaBackend()
    backend.llm = MockLlama(chatml())
    backend.end_tokens = [IM_END]
    status = backend._install_prefix_cache("state", LowLevel())
    assert status["enabled"] is False and "chat template" in status["reason"]


def test_unknown_mode_is_refused() -> None:
    from llm_spike.worker import BackendError  # noqa: PLC0415

    with pytest.raises(BackendError):
        make("disk")


def test_unload_drops_the_snapshots() -> None:
    backend, llm, _ = make()
    turn(backend, chat())
    cache = backend.cache
    assert cache is not None and len(cache.store) == 1
    assert backend.unload() is True
    assert llm.closed and backend.cache is None and len(cache.store) == 0


def test_verify_compares_the_cached_and_clean_paths() -> None:
    backend, llm, _ = make()
    first = turn(backend, chat())
    out = backend.verify_prefix({**chat(), "max_tokens": 64}, first["text"])
    assert out["ev"] == "prefix_verify" and out["ran"] and out["ok"], out
    assert out["logits_max_abs_diff"] == 0.0 and out["turn_text_equal"] is True
    assert out["reference"] == "split" and out["reference_reused_prefix"] is True
    assert out["canary_marker_in_output"] is False and out["canary_tokens"] > 0
    assert llm.memory == [] and llm.n_tokens == 0 and "reset" not in vars(llm)
    assert backend.cache is not None and backend.cache.store.saves == 1


def test_counting_resets_restores_the_method() -> None:
    llm = MockLlama(chatml())
    llm.memory = [1]
    with counting_resets(llm) as count:
        llm.reset()
        llm.reset()
    assert count == [2] and "reset" not in vars(llm) and llm.memory == []


def test_engine_reads_logits_and_round_trips_the_state() -> None:
    llm = MockLlama(chatml())
    low = LowLevel()
    engine = LlamaEngine(llm, low)
    engine.eval([5, 6, 7])
    blob = engine.save()
    logits = engine.last_logits()
    assert logits is not None and len(logits) == 8
    engine.reset()
    assert engine.restore(blob) == len(blob) and llm.memory == [5, 6, 7]
    engine.set_prefix([5, 6, 7])
    assert llm.n_tokens == 3 and llm.input_ids[:3] == [5, 6, 7]
    assert list(engine.last_logits() or []) == list(logits)


def test_engine_reset_also_clears_the_memory_with_its_data() -> None:
    llm = MockLlama(chatml())
    low = LowLevel()
    engine = LlamaEngine(llm, low)
    engine.eval([5, 6, 7])
    engine.reset()
    assert low.clears == [True] and llm.memory == [] and llm.n_tokens == 0


def test_set_prefix_requires_a_decode_before_sampling() -> None:
    llm = MockLlama(chatml())
    engine = LlamaEngine(llm, LowLevel())
    engine.eval([5, 6, 7])
    assert llm._requires_eval is False
    blob = engine.save()
    engine.reset()
    engine.restore(blob)
    llm._requires_eval = False  # as if something had cleared it
    engine.set_prefix([5, 6, 7])
    assert llm._requires_eval is True


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"_is_hybrid": False}, "neither hybrid nor recurrent"),
        ({"cache": object()}, "LlamaCache"),
        ({"draft_model": object()}, "draft model"),
    ],
)
def test_the_cache_needs_a_hybrid_model_no_llama_cache_and_no_draft_model(
    change: dict[str, Any], reason: str
) -> None:
    backend = LlamaBackend()
    llm = MockLlama(chatml())
    for key, value in change.items():
        setattr(llm, key, value)
    backend.llm = llm
    backend.formatter = llm.formatter
    backend.end_tokens = [IM_END]
    status = backend._install_prefix_cache("state", LowLevel())
    assert status["enabled"] is False and reason in status["reason"]
    assert backend.cache is None


def test_a_recurrent_model_is_supported() -> None:
    backend = LlamaBackend()
    llm = MockLlama(chatml())
    llm._is_hybrid, llm._is_recurrent = False, True
    backend.llm = llm
    backend.formatter = llm.formatter
    backend.end_tokens = [IM_END]
    assert backend._install_prefix_cache("state", LowLevel())["enabled"] is True


def test_a_restore_passes_the_stored_buffer_without_copying_it() -> None:
    backend, _, low = make()
    turn(backend, chat())
    assert backend.cache is not None
    (snap,) = backend.cache.store._items.values()
    assert isinstance(snap.blob, ctypes.Array) and snap.size == len(snap.blob)
    turn(backend, chat("Again"))
    turn(backend, chat("And again"))
    assert len(low.sources) == 2 and all(src is snap.blob for src in low.sources)


def test_engine_save_keeps_its_own_buffer() -> None:
    llm = MockLlama(chatml())
    engine = LlamaEngine(llm, LowLevel())
    engine.eval([5, 6, 7])
    blob = engine.save()
    assert isinstance(blob, ctypes.Array) and bytes(blob).startswith(HEADER)
    engine.reset()
    assert engine.restore(bytes(blob)) == len(blob)  # plain bytes still work (copied)
    assert llm.memory == [5, 6, 7]


def test_generate_leaves_the_reset_to_after_turn() -> None:
    backend, llm, _ = make()
    turn(backend, chat())
    stop = mp.get_context("spawn").Event()
    out = backend.generate({**chat("Again"), "max_tokens": 64}, stop, lambda _: None)
    assert out["prefix_cache"]["outcome"] == "hit"
    assert llm.memory and llm.n_tokens > 0  # the turn's context, until after_turn
    backend.after_turn()
    assert llm.memory == [] and llm.n_tokens == 0


class _Pipe:
    """worker_main's end of the pipe: scripted requests, and every reply logged."""

    def __init__(self, messages: list[dict[str, Any]], log: list[str]) -> None:
        self.messages = messages
        self.log = log

    def recv(self) -> dict[str, Any]:
        if not self.messages:
            raise EOFError
        return self.messages.pop(0)

    def send(self, event: dict[str, Any]) -> None:
        if event.get("ev") not in ("delta", "first_token"):
            self.log.append(f"send:{event['ev']}")


@pytest.mark.parametrize("ending", ["done", "cancelled", "error"])
def test_the_reset_after_a_turn_comes_after_its_reply_is_sent(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    backend, llm, low = make()
    turn(backend, chat())  # takes the snapshot
    log: list[str] = []
    clear = low.llama_memory_clear

    def logged_clear(mem: MockLlama, data: bool) -> None:
        log.append("reset")
        clear(mem, data)

    low.llama_memory_clear = logged_clear  # type: ignore[method-assign]
    monkeypatch.setitem(worker.BACKENDS, "mock", lambda: backend)
    stop = mp.get_context("spawn").Event()
    if ending == "cancelled":
        stop.set()
    llm.fail_completion = ending == "error"
    request = {"op": "generate", "request": {**chat("Again"), "max_tokens": 64}}
    worker.worker_main(_Pipe([request], log), stop, "mock")  # type: ignore[arg-type]
    # prepare() resets before the restore; after_turn() resets once the reply is out.
    assert log == ["reset", f"send:{ending}", "reset"]
    assert llm.memory == [] and llm.n_tokens == 0


def test_verify_passes_with_one_pass_drift_and_reports_it() -> None:
    backend, llm, low = make()
    first = turn(backend, chat())
    low.one_pass_drift = 1.08  # what a short last micro-batch did on the target Mac
    llm.evals.clear()
    out = backend.verify_prefix({**chat(), "max_tokens": 64}, first["text"])
    assert out["ok"] is True and out["logits_max_abs_diff"] == 0.0, out
    assert out["split_drift_logits_max_abs_diff"] == pytest.approx(1.08, abs=1e-4)
    assert out["split_drift_top1_agree"] is True and out["text_equal_one_pass"] is True
    full, prefix = full_and_prefix(backend, chat())
    # The reference's reply: the prefix, then generate() evaluates the suffix; then the
    # one-pass logits and reply each evaluate the whole prompt.
    suffix = len(full) - len(prefix)
    assert llm.evals[-4:] == [len(prefix), suffix, len(full), len(full)]
    assert llm.memory == [] and llm.n_tokens == 0


def test_warm_up_at_load_snapshots_every_configured_prefix() -> None:
    backend = LlamaBackend()
    llm = MockLlama(chatml())
    backend.llm = llm
    backend.formatter = llm.formatter
    backend.end_tokens = [2, IM_END]
    low = LowLevel()
    warm = [chat("x", "expression_first"), chat("x", "text_first")]
    status = backend._install_prefix_cache("state", low, warm=warm)
    assert status["enabled"] is True and status["prefix_setup_s"] >= 0
    assert status["eog_scan_s"] is not None
    w = status["warm"]
    assert w["requested"] == 2 and w["snapshots"] == 2 and low.saves == 2
    assert [e["label"] for e in w["entries"]] == ["chat/expression_first", "chat/text_first"]
    assert llm.memory == [] and llm.n_tokens == 0  # reset after the warm-up
    for order in ("expression_first", "text_first"):
        assert turn(backend, chat("Hello", order))["prefix_cache"]["outcome"] == "hit"
    assert low.saves == 2


def test_warm_up_failures_leave_the_lazy_path() -> None:
    backend = LlamaBackend()
    llm = MockLlama(chatml())
    backend.llm = llm
    backend.end_tokens = [IM_END]
    calls = [0]

    def flaky(**kwargs: Any) -> Any:
        calls[0] += 1
        if calls[0] == 1:
            raise ValueError("template error")
        return llm.formatter(**kwargs)

    backend.formatter = flaky
    status = backend._install_prefix_cache("state", LowLevel(), warm=[chat()])
    (entry,) = status["warm"]["entries"]
    assert entry["outcome"] == "failed" and "template error" in entry["reason"]
    assert status["warm"]["snapshots"] == 0
    assert turn(backend, chat())["prefix_cache"]["outcome"] == "miss_first"


def test_warm_up_is_capped_and_skips_what_is_stored() -> None:
    backend, _, low = make()
    assert backend.cache is not None
    reqs = [chat("x", o) for o in ("expression_first", "text_first")] * 3
    out = worker.warm_up(backend.cache, reqs, backend._prompt_ids)
    assert out["requested"] == 6 and len(out["entries"]) == backend.cache.store.cap
    assert [e["outcome"] for e in out["entries"]] == ["snapshot", "snapshot", "present", "present"]
    assert low.saves == 2


def test_no_warm_up_without_the_option() -> None:
    assert worker._warm_requests({"prefix_warm_requests": [chat()]}) is None
    assert worker._warm_requests({"prefix_cache_warm": True}) == []
    backend, _, _ = make()
    assert backend.status["warm"] is None  # type: ignore[attr-defined]


def test_engine_reads_the_state_size_without_copying() -> None:
    llm = MockLlama(chatml())
    low = LowLevel()
    engine = LlamaEngine(llm, low)
    engine.eval([5, 6, 7])
    assert engine.state_size() == len(HEADER) + 3 * 4 and low.saves == 0
    assert len(engine.save()) == engine.state_size() and low.saves == 1


def test_a_snapshot_over_the_admitted_size_is_never_copied() -> None:
    backend = LlamaBackend()
    llm = MockLlama(chatml())
    backend.llm = llm
    backend.formatter = llm.formatter
    backend.end_tokens = [2, IM_END]
    low = LowLevel()
    status = backend._install_prefix_cache("state", low, limit_bytes=64)
    assert status["enabled"] is True and status["snapshot_limit_bytes"] == 64
    out = turn(backend, chat())
    info = out["prefix_cache"]
    assert info["outcome"] == "oversized" and info["oversized_bytes"] > 64
    assert out["ev"] == "done" and out["text"]  # the turn ran, in full
    assert low.saves == 0  # the size was read, nothing was copied
    assert backend.cache is not None and len(backend.cache.store) == 0
    assert llm.memory == []  # reset after the turn
    assert turn(backend, chat("Again"))["prefix_cache"]["outcome"] == "oversized"
    assert low.saves == 0


def test_the_limit_comes_from_the_load_options() -> None:
    assert worker.snapshot_limit({}) is None
    assert worker.snapshot_limit({"prefix_snapshot_limit_bytes": 46_137_344}) == 46_137_344
    for bad in (0, -1, 1.5, "44", True):
        with pytest.raises(worker.BackendError):
            worker.snapshot_limit({"prefix_snapshot_limit_bytes": bad})
    fake = worker.FakeBackend()
    info = fake.load({"prefix_cache": "state", "prefix_snapshot_limit_bytes": 1000})
    assert info["prefix_cache"]["snapshot_limit_bytes"] == 1000
    fake.unload()
