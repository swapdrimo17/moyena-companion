"""The child process: loads one backend and answers requests over a pipe.

As in the architecture (section 3), inference runs in a child process so that
its memory goes back to the system when it exits, it can be killed for a hard
cancel, and a native crash can't take the parent down. The parent never
imports a model runtime.

Parent to child: {"op": "load" | "generate" | "prefix_verify" | "grammar" | "unload"
                  | "exit", ...}
Child to parent: {"ev": "loaded" | "first_token" | "delta" | "done" | "cancelled"
                  | "prefix_verify" | "grammar" | "unloaded" | "error", ...}
A shared Event is the stop flag; the backend checks it between tokens.

`unload` frees the model but keeps the process (and its imported runtime), so a
later `load` is cheaper than a new child; it reports the child's own footprint
before and after. A kill remains the last resort (lifecycle.py).
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import ctypes
import gc
import importlib.metadata
import json
import mmap
import os
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Any, Protocol

from llm_spike import prefix_cache, sysmem
from llm_spike.prefix_cache import PrefixCache
from llm_spike.prompting import event_turn, proactive_system_prompt, system_prompt, user_turn
from llm_spike.prompts import EventPrompt
from llm_spike.schema import (
    ANIMATIONS,
    EXPRESSIONS,
    ORDERS,
    PROACTIVE_ORDERS,
    SUGGESTIONS,
    apple_schema,
    with_apple_order,
)
from llm_spike.thinking import NoThinkPrompt, prompt_tail, template_has_thinking

Emit = Callable[[dict[str, Any]], None]


class BackendError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class Backend(Protocol):
    def load(self, options: dict[str, Any]) -> dict[str, Any]: ...
    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]: ...
    def after_turn(self) -> None: ...
    def verify_prefix(self, req: dict[str, Any], turn_text: str | None) -> dict[str, Any]: ...
    def grammar(self, schema: dict[str, Any]) -> dict[str, Any]: ...
    def unload(self) -> bool: ...


# Optional llama.cpp load settings the parent may pass (memory experiments, lifecycle.py).
# KV cache types by name, so the parent never needs the runtime's enum values.
KV_TYPES = ("f16", "q8_0", "q4_0")
LLAMA_OPTIONAL = (
    "n_batch",
    "n_ubatch",
    "flash_attn",
    "use_mmap",
    "use_mlock",
    "type_k",
    "type_v",
    "n_threads",
    "n_threads_batch",
)
THREAD_OPTIONS = ("n_threads", "n_threads_batch")


def backend_label(n_gpu_layers: int) -> str:
    """ "cpu" when no layer is offloaded to the GPU, else "metal"."""
    return "cpu" if int(n_gpu_layers) == 0 else "metal"


def llama_kwargs(options: dict[str, Any], ggml_types: dict[str, int]) -> dict[str, Any]:
    """The llama_cpp.Llama keyword arguments for `options` (only the ones given)."""
    kwargs: dict[str, Any] = {
        "model_path": options["model_path"],
        "n_ctx": int(options["n_ctx"]),
        "n_gpu_layers": int(options["n_gpu_layers"]),
    }
    for key in LLAMA_OPTIONAL:
        value = options.get(key)
        if value is None:
            continue
        if key in ("type_k", "type_v"):
            if value not in KV_TYPES:
                raise BackendError("bad_option", f"{key} must be one of {KV_TYPES}")
            kwargs[key] = ggml_types[value]
        elif key in ("flash_attn", "use_mmap", "use_mlock"):
            kwargs[key] = bool(value)
        elif key in THREAD_OPTIONS:
            if int(value) < 1:
                raise BackendError("bad_option", f"{key} must be at least 1")
            kwargs[key] = int(value)
        else:
            kwargs[key] = int(value)
    if backend_label(kwargs["n_gpu_layers"]) == "cpu":
        # With no layers offloaded the weights and KV cache are already in CPU memory,
        # but llama.cpp may still run large batched ops (prompt processing) on the GPU:
        # op_offload off stops that, and offload_kqv off keeps attention on the CPU too.
        kwargs["offload_kqv"] = False
        kwargs["op_offload"] = False
    return kwargs


@contextlib.contextmanager
def weight_repacking(low_level: Any, enabled: bool) -> Iterator[None]:
    """With `enabled` False, models loaded inside this block keep no repacked copy of
    their weights (llama.cpp's use_extra_bufts). Llama() has no argument for it, so the
    default model parameters it starts from are changed for the duration of the load.
    `low_level` is the llama_cpp.llama_cpp module."""
    if enabled:
        yield
        return
    original = low_level.llama_model_default_params

    def without_repacking() -> Any:
        params = original()
        params.use_extra_bufts = False
        return params

    low_level.llama_model_default_params = without_repacking
    try:
        yield
    finally:
        low_level.llama_model_default_params = original


def _safe_detail(exc: BaseException) -> str:
    """Exception class and a short message with the home folder hidden."""
    text = f"{type(exc).__name__}: {exc}"[:300]
    return text.replace(str(Path.home()), "~")


def _rate(n_tokens: int, t_first: float | None, t_last: float | None) -> float | None:
    if n_tokens > 1 and t_first is not None and t_last is not None and t_last > t_first:
        return round((n_tokens - 1) / (t_last - t_first), 2)
    return None


# --- llama.cpp -----------------------------------------------------------------


class LlamaEngine:
    """The prefix cache's view of one `llama_cpp.Llama` context, sequence 0.

    Verified on llama-cpp-python 0.3.38 only (prefix_cache.unsupported_reason checks the
    version first): `set_prefix` writes the private `input_ids`, `n_tokens` and
    `_requires_eval`, so that `Llama.generate()` finds the restored prefix itself and
    evaluates only the rest.
    The state is copied with the `_ext` sequence functions and no flags: never
    LLAMA_STATE_SEQ_FLAGS_PARTIAL_ONLY (it would skip the attention KV cache), and never
    `Llama.save_state()` (it also copies a scores array of hundreds of MB)."""

    SEQ = 0
    FLAGS = 0

    def __init__(self, llm: Any, low_level: Any) -> None:
        self.llm = llm
        self.ll = low_level

    @property
    def ctx(self) -> Any:
        return self.llm._ctx.ctx

    def reset(self) -> None:
        # For hybrid and recurrent models (the only ones the cache runs on) Llama.reset()
        # already clears all of the context's memory, data included; the explicit clear
        # is a second guard that no cell of an earlier turn survives.
        self.llm.reset()
        mem = self.ll.llama_get_memory(self.ctx)
        if mem is not None:
            self.ll.llama_memory_clear(mem, True)

    def eval(self, ids: Sequence[int]) -> None:
        self.llm.eval(list(ids))

    def state_size(self) -> int:
        """Bytes the sequence's state takes now (nothing is copied)."""
        return int(self.ll.llama_state_seq_get_size_ext(self.ctx, self.SEQ, self.FLAGS))

    def save(self) -> ctypes.Array[ctypes.c_uint8]:
        """The state in one c_uint8 buffer, which is kept as the snapshot itself: no
        second copy (about 27 MB for a 582-token Qwen3.5-0.8B prefix) is made or left."""
        size = self.state_size()
        if size <= 0:
            raise RuntimeError("the runtime reports an empty state")
        buf = (ctypes.c_uint8 * size)()
        written = int(
            self.ll.llama_state_seq_get_data_ext(self.ctx, buf, size, self.SEQ, self.FLAGS)
        )
        if written != size:
            del buf  # a failed copy is not kept
            raise RuntimeError(f"state copy wrote {written} of {size} bytes")
        return buf

    def restore(self, blob: prefix_cache.Blob) -> int:
        # The snapshot's own c_uint8 buffer goes to llama.cpp as it is (the runtime only
        # reads it): no per-restore copy. Anything else (not produced by save) is copied.
        if isinstance(blob, ctypes.Array):
            src = blob
        else:
            src = (ctypes.c_uint8 * len(blob)).from_buffer_copy(blob)
        return int(
            self.ll.llama_state_seq_set_data_ext(self.ctx, src, len(src), self.SEQ, self.FLAGS)
        )

    def set_prefix(self, ids: Sequence[int]) -> None:
        n = len(ids)
        self.llm.input_ids[:n] = list(ids)
        self.llm.n_tokens = n
        # The logits in the context are not the prefix's (a restore carries none):
        # generate() must decode before it samples. load_state() sets the same flag.
        self.llm._requires_eval = True

    def last_logits(self) -> Sequence[float] | None:
        ptr = self.ll.llama_get_logits_ith(self.ctx, -1)
        if not ptr:
            return None
        n_vocab = int(self.llm.n_vocab())
        return array.array("f", ctypes.string_at(ptr, n_vocab * ctypes.sizeof(ctypes.c_float)))


@contextlib.contextmanager
def counting_resets(llm: Any) -> Iterator[list[int]]:
    """Count `llm.reset()` calls inside the block. `Llama.generate()` resets when it cannot
    keep the context's prefix, so a reset during a cached turn means the whole prompt was
    evaluated after all."""
    count = [0]
    had_own = "reset" in vars(llm)
    original = llm.reset

    def reset() -> None:
        count[0] += 1
        original()

    llm.reset = reset
    try:
        yield count
    finally:
        if had_own:
            llm.reset = original
        else:
            del llm.reset


def _not_reused(info: dict[str, Any]) -> None:
    """generate() reset the context: the prompt was evaluated in full after all."""
    info["prefix_reused"] = False
    extra = info["prefix_tokens"] if info["outcome"] == "miss_first" else 0
    info["suffix_tokens"] = info["prompt_tokens"]
    info["prompt_tokens_evaluated"] = info["prompt_tokens"] + extra


def _warm_requests(options: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The requests whose prefixes to snapshot at load (prefix_cache_warm), or None when
    warm-up is off."""
    if not options.get("prefix_cache_warm"):
        return None
    requests = options.get("prefix_warm_requests") or []
    return [r for r in requests if isinstance(r, dict)]


def warm_up(
    cache: PrefixCache,
    requests: list[dict[str, Any]],
    prompt_ids: Callable[[dict[str, Any]], tuple[list[int], list[int]]],
) -> dict[str, Any]:
    """Snapshot the prefixes of `requests` (one per system turn the run will send; at
    most the store's cap) at load. A prefix that fails here is taken by its first turn
    instead (the lazy path). The context is reset afterwards."""
    t0 = time.monotonic()
    entries: list[dict[str, Any]] = []
    for req in requests[: cache.store.cap]:
        label = f"{req.get('contract', '')}/{req.get('order', '')}"
        try:
            full, prefix = prompt_ids(req)
        except Exception as exc:
            entries.append({"label": label, "outcome": "failed", "reason": _safe_detail(exc)})
            continue
        entries.append(cache.warm(full, prefix, label))
    cache.finish()
    return {
        "requested": len(requests),
        "snapshots": sum(1 for e in entries if e["outcome"] == "snapshot"),
        "entries": entries,
        "warm_s": round(time.monotonic() - t0, 4),
    }


def snapshot_limit(options: dict[str, Any]) -> int | None:
    """The per-snapshot size admission counted (`prefix_snapshot_limit_bytes`, set by the
    runner), or None when the options carry none."""
    value = options.get("prefix_snapshot_limit_bytes")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise BackendError("bad_option", "prefix_snapshot_limit_bytes must be a positive int")
    return value


def prefix_status(mode: str, reason: str, cache: PrefixCache | None) -> dict[str, Any]:
    """The load info's prefix-cache entry."""
    return {
        "mode": mode,
        "enabled": cache is not None,
        "reason": reason,
        "max_snapshots": cache.store.cap if cache is not None else None,
        "snapshot_limit_bytes": cache.limit_bytes if cache is not None else None,
        "pinned_version": prefix_cache.PINNED_VERSION,
    }


class LlamaBackend:
    def __init__(self) -> None:
        self.llm: Any = None
        self.sampling: dict[str, float | int] = {}
        self.seed = 0
        self.end_tokens: list[int] | None = None
        self.shaper: NoThinkPrompt | None = None
        self.formatter: Any = None
        self.cache: PrefixCache | None = None
        self.end_markers: list[str] = []

    def load(self, options: dict[str, Any]) -> dict[str, Any]:
        if options.get("metal_residency") is False:
            # ggml reads this once, when the Metal device is first set up (the first
            # load in this process): the GPU buffers are then not wired between uses.
            os.environ["GGML_METAL_NO_RESIDENCY"] = "1"
        if backend_label(int(options["n_gpu_layers"])) == "cpu":
            # CPU-only: ggml registers no Metal device at all (read when the runtime
            # starts, so before the import below), so nothing of ours is on the GPU.
            os.environ["GGML_METAL_DEVICES"] = "0"
        try:
            import llama_cpp  # noqa: PLC0415 - only the child imports the runtime
        except ImportError as exc:
            raise BackendError("unavailable", "llama-cpp-python is not installed") from exc
        self.sampling = dict(options.get("sampling", {}))
        self.seed = int(options.get("seed", 0))
        types = {
            "f16": llama_cpp.GGML_TYPE_F16,
            "q8_0": llama_cpp.GGML_TYPE_Q8_0,
            "q4_0": llama_cpp.GGML_TYPE_Q4_0,
        }
        kwargs = llama_kwargs(options, types)
        repack = options.get("cpu_repack") is not False
        with weight_repacking(llama_cpp.llama_cpp, repack):
            self.llm = llama_cpp.Llama(**kwargs, seed=self.seed, verbose=False)
        self.end_tokens = None
        meta = getattr(self.llm, "metadata", {}) or {}
        thinking = self._install_no_think(meta, str(options.get("thinking", "off")))
        mode = str(options.get("prefix_cache") or "off")
        return {
            "runtime": "llama-cpp-python",
            "runtime_version": llama_cpp.__version__,
            "gpu_offload_supported": bool(llama_cpp.llama_supports_gpu_offload()),
            "n_ctx": self.llm.n_ctx(),
            "settings": {k: options[k] for k in LLAMA_OPTIONAL if options.get(k) is not None},
            "n_gpu_layers": kwargs["n_gpu_layers"],
            "backend": backend_label(kwargs["n_gpu_layers"]),
            # What the runtime uses (its own default when the option was not given).
            "n_threads": getattr(self.llm, "n_threads", None),
            "n_threads_batch": getattr(self.llm, "n_threads_batch", None),
            "metal_residency": os.environ.get("GGML_METAL_NO_RESIDENCY") != "1",
            "metal_device": os.environ.get("GGML_METAL_DEVICES") != "0",
            "offload_kqv": kwargs.get("offload_kqv", True),
            "op_offload": kwargs.get("op_offload", True),
            "cpu_repack": repack,
            "architecture": meta.get("general.architecture", ""),
            "has_chat_template": "tokenizer.chat_template" in meta,
            "thinking": thinking,
            "prefix_cache": self._install_prefix_cache(
                mode, llama_cpp, warm=_warm_requests(options), limit_bytes=snapshot_limit(options)
            ),
        }

    def _install_prefix_cache(
        self,
        mode: str,
        llama_cpp: Any,
        *,
        warm: list[dict[str, Any]] | None = None,
        limit_bytes: int | None = None,
    ) -> dict[str, Any]:
        """Set up the prefix cache (`state`): check support, find the end-of-turn markers
        (a scan of the vocabulary) and, with `warm`, snapshot those requests' prefixes
        now. Its time is `prefix_setup_s` in the status, part of the load time."""
        self.cache = None
        self.end_markers = []
        if mode not in prefix_cache.MODES:
            raise BackendError("bad_option", f"prefix_cache must be one of {prefix_cache.MODES}")
        if mode == "off":
            return prefix_status(mode, "", None)
        t0 = time.monotonic()
        reason = prefix_cache.unsupported_reason(llama_cpp.__version__, llama_cpp, self.llm)
        if not reason and self.formatter is None:
            reason = "the model has no chat template to render the prompt with"
        scan_s = None
        if not reason:
            model = self.llm._model
            t_scan = time.monotonic()
            texts = {model.token_get_text(t) for t in self._end_tokens()}
            scan_s = round(time.monotonic() - t_scan, 4)
            self.end_markers = sorted(t for t in texts if t)
            if not self.end_markers:
                reason = "no end-of-turn token text found"
        if not reason:
            self.cache = PrefixCache(LlamaEngine(self.llm, llama_cpp), limit_bytes=limit_bytes)
        warmed = None
        if self.cache is not None and warm is not None:
            warmed = warm_up(self.cache, warm, self._prompt_ids)
        return {
            **prefix_status(mode, reason, self.cache),
            "prefix_setup_s": round(time.monotonic() - t0, 4),
            "eog_scan_s": scan_s,
            "warm": warmed,
        }

    def unload(self) -> bool:
        """Free the model, its context, Metal buffers and prefix snapshots; the process
        stays."""
        if self.llm is None:
            return False
        if self.cache is not None:
            self.cache.clear()  # snapshots belong to this context only
        self.cache = None
        self.llm.close()
        self.llm = None
        self.shaper = None
        self.formatter = None
        self.end_tokens = None
        gc.collect()
        return True

    def _install_no_think(self, meta: dict[str, Any], mode: str) -> dict[str, Any]:
        """Render the GGUF's own template with enable_thinking=False and prefill an empty
        closed think block if the template would open one (see thinking.py)."""
        import llama_cpp.llama_chat_format as lcf  # noqa: PLC0415

        self.formatter = None
        template = meta.get("tokenizer.chat_template")
        if not template:
            return {"mode": mode, "method": "no_template"}
        eos_id, bos_id = int(self.llm.token_eos()), int(self.llm.token_bos())
        model = self.llm._model
        base = lcf.Jinja2ChatFormatter(
            template=template,
            eos_token=model.token_get_text(eos_id) if eos_id != -1 else "",
            bos_token=model.token_get_text(bos_id) if bos_id != -1 else "",
            stop_token_ids=[eos_id],
        )
        last: dict[str, Any] = {}

        def render(**kwargs: Any) -> str:
            last["response"] = base(**kwargs)
            prompt: str = last["response"].prompt
            return prompt

        shaper = NoThinkPrompt(render=render, template=template, mode=mode)

        def formatter(*, messages: Any, **kwargs: Any) -> Any:
            prompt = shaper(messages, **kwargs)
            response = last["response"]
            response.prompt = prompt
            return response

        handler: Any = formatter  # duck-typed ChatFormatter
        self.llm.chat_handler = lcf.chat_formatter_to_chat_completion_handler(handler)
        self.shaper = shaper
        self.formatter = formatter
        probe = shaper([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
        return {
            "mode": mode,
            "template_mentions_think": template_has_thinking(template),
            "method": shaper.last_method,
            "prompt_tail": prompt_tail(probe),
        }

    def _end_tokens(self) -> list[int]:
        """Every end-of-generation token (EOS, end of turn, ...), found once."""
        if self.end_tokens is None:
            import llama_cpp  # noqa: PLC0415

            vocab = llama_cpp.llama_model_get_vocab(self.llm._model.model)
            n_vocab = int(self.llm.n_vocab())
            self.end_tokens = [t for t in range(n_vocab) if llama_cpp.llama_vocab_is_eog(vocab, t)]
        return self.end_tokens

    def grammar(self, schema: dict[str, Any]) -> dict[str, Any]:
        from llama_cpp.llama_grammar import LlamaGrammar, json_schema_to_gbnf  # noqa: PLC0415

        t0 = time.monotonic()
        text = json_schema_to_gbnf(json.dumps(schema))
        LlamaGrammar.from_string(text, verbose=False)
        build_s = time.monotonic() - t0
        root = next((ln for ln in text.splitlines() if ln.startswith("root ::=")), "")
        keys = [k for k in ("expression", "text", "animation", "suggestion") if k in root]
        return {
            "build_s": round(build_s, 4),
            "grammar_chars": len(text),
            "enums_survive": all(
                f'"\\"{value}\\""' in text for value in (*EXPRESSIONS, *ANIMATIONS, *SUGGESTIONS)
            ),
            "length_bound_survives": "char)?" in text or "{0,240}" in text,
            "root_key_order": sorted(keys, key=root.index),
            "no_additional_properties": "additional" not in root,
        }

    def _completion_kwargs(self, req: dict[str, Any], *, stream: bool = True) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "messages": req["messages"],
            "max_tokens": int(req["max_tokens"]),
            "stream": stream,
            "seed": self.seed,
            **self.sampling,
        }
        if req.get("schema") is not None:
            kwargs["response_format"] = {"type": "json_object", "schema": req["schema"]}
        if req.get("suppress_eos"):
            # Cancellation trials: keep generating so the stop flag always lands mid-stream.
            kwargs["logit_bias"] = dict.fromkeys(self._end_tokens(), -1e9)
        return kwargs

    def _prompt_ids(self, req: dict[str, Any]) -> tuple[list[int], list[int]]:
        """The full prompt's token ids, exactly as the chat handler will tokenise them, and
        the system turn's ids tokenised on their own ([] if its end isn't found)."""
        response = self.formatter(
            messages=req["messages"],
            functions=None,
            function_call=None,
            tools=None,
            tool_choice=None,
        )
        prompt: str = response.prompt
        add_bos = not getattr(response, "added_special", False)

        def tokenize(text: str) -> list[int]:
            return list(self.llm.tokenize(text.encode("utf-8"), add_bos=add_bos, special=True))

        end = prefix_cache.prefix_end(prompt, str(req.get("system") or ""), self.end_markers)
        return tokenize(prompt), tokenize(prompt[:end]) if end else []

    def _prepare(self, req: dict[str, Any]) -> dict[str, Any]:
        """Restore (or take) the prefix snapshot before a turn; never raises."""
        assert self.cache is not None
        label = f"{req.get('contract', '')}/{req.get('order', '')}"
        try:
            full, prefix = self._prompt_ids(req)
        except Exception as exc:
            self.cache.finish()
            return {"outcome": "restore_failed", "reason": f"tokenise: {_safe_detail(exc)}"}
        return self.cache.prepare(full, prefix, label)

    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
        kwargs = self._completion_kwargs(req)
        cache_info: dict[str, Any] = {"outcome": "off"}
        resets = [0]
        with contextlib.ExitStack() as scope:
            if self.cache is not None:
                # Restore and prefix evaluation happen here, after the request
                # arrived: they count towards TTFT like any prompt evaluation.
                cache_info = self._prepare(req)
                resets = scope.enter_context(counting_resets(self.llm))
            pieces: list[str] = []
            t_first: float | None = None
            t_last: float | None = None
            n_chunks = 0
            finish: str | None = None
            cancelled = False
            stream = self.llm.create_chat_completion(**kwargs)
            try:
                for chunk in stream:
                    choice = chunk["choices"][0]
                    piece = choice.get("delta", {}).get("content")
                    if piece:
                        now = time.monotonic()
                        if t_first is None:
                            t_first = now
                            emit({"ev": "first_token"})
                        t_last = now
                        n_chunks += 1
                        pieces.append(piece)
                        emit({"ev": "delta", "text": piece})
                    finish = choice.get("finish_reason") or finish
                    if stop.is_set():
                        cancelled = True
                        break
            finally:
                stream.close()
        if cache_info.get("outcome") in ("hit", "miss_first"):
            cache_info["prefix_reused"] = resets[0] == 0
            if resets[0]:
                _not_reused(cache_info)
        text = "".join(pieces)
        n_tokens = len(self.llm.tokenize(text.encode("utf-8"), add_bos=False, special=True))
        result = {
            "ev": "cancelled" if cancelled else "done",
            "text": text,
            "completion_tokens": n_tokens,
            "chunks": n_chunks,
            "prompt_tokens_approx": max(0, int(self.llm.n_tokens) - n_tokens),
            "decode_tok_s": _rate(n_chunks, t_first, t_last),
            "stop_reason": "cancelled" if cancelled else (finish or ""),
            "thinking_method": self.shaper.last_method if self.shaper else "no_template",
            "prefix_cache": cache_info,
        }
        # The context is reset by after_turn(), once the result has been sent.
        return result

    def after_turn(self) -> None:
        """After every turn (done, cancelled or failed), once its result is on its way to
        the parent: nothing of the finished conversation stays in the context. Not part
        of the turn's measured time; the next turn's prepare() resets first anyway."""
        if self.cache is not None:
            self.cache.finish()

    def _stream_text(self, kwargs: dict[str, Any]) -> tuple[str, bool]:
        """A whole reply, streamed as a turn streams it, and whether generate() kept the
        context's prefix (it did not reset)."""
        pieces: list[str] = []
        with counting_resets(self.llm) as resets:
            stream = self.llm.create_chat_completion(**kwargs)
            try:
                for chunk in stream:
                    piece = chunk["choices"][0].get("delta", {}).get("content")
                    if piece:
                        pieces.append(piece)
            finally:
                stream.close()
        return "".join(pieces), resets[0] == 0

    def verify_prefix(self, req: dict[str, Any], turn_text: str | None) -> dict[str, Any]:
        """The request again through the cache (after a canary) and through a clean
        context split at the same prefix boundary; see prefix_cache.verify."""
        if self.cache is None:
            return {"ev": "prefix_verify", "ran": False, "reason": "prefix cache off"}
        kwargs = self._completion_kwargs(req)
        t0 = time.monotonic()
        try:
            full, prefix = self._prompt_ids(req)
            marker = prefix_cache.canary_marker()
            canary = self.llm.tokenize(
                prefix_cache.canary_text(marker).encode("utf-8"), add_bos=False, special=False
            )
            out = prefix_cache.verify(
                self.cache,
                full,
                prefix,
                lambda: self._stream_text(kwargs),
                turn_text=turn_text,
                marker=marker,
                canary_ids=list(canary),
            )
        finally:
            self.cache.finish()
        return {"ev": "prefix_verify", **out, "verify_s": round(time.monotonic() - t0, 3)}


# --- Apple Foundation Models ---------------------------------------------------

_APPLE_ERRORS = {
    "GuardrailViolationError": "refused",
    "RefusalError": "refused",
    "ExceededContextWindowSizeError": "context_exceeded",
    "InvalidGenerationSchemaError": "schema_unsupported",
    "UnsupportedGuideError": "schema_unsupported",
    "RateLimitedError": "rate_limited",
    "ConcurrentRequestsError": "rate_limited",
    "AssetsUnavailableError": "unavailable",
    "UnsupportedLanguageOrLocaleError": "unsupported_language",
    "DecodingFailureError": "decoding_failure",
}


class AppleBackend:
    """apple-fm-sdk 0.2.3: streaming is text only; guided generation is not streamed."""

    def __init__(self) -> None:
        self.fm: Any = None
        self.model: Any = None
        self.loop = asyncio.new_event_loop()
        self.temperature = 0.7

    def load(self, options: dict[str, Any]) -> dict[str, Any]:
        try:
            import apple_fm_sdk as fm  # noqa: PLC0415
        except ImportError as exc:
            raise BackendError("unavailable", "apple-fm-sdk is not installed") from exc
        except Exception as exc:  # the native library may fail to load
            raise BackendError("unavailable", _safe_detail(exc)) from exc
        self.fm = fm
        self.temperature = float(options.get("sampling", {}).get("temperature", 0.7))
        self.model = fm.SystemLanguageModel()
        available, reason = self.model.is_available()
        if not available:
            raise BackendError("unavailable", getattr(reason, "name", str(reason)))
        variant = getattr(self.model, "variant", None)
        mode = str(options.get("prefix_cache") or "off")
        return {
            "runtime": "apple-fm-sdk",
            "runtime_version": importlib.metadata.version("apple-fm-sdk"),
            "context_size": getattr(self.model, "context_size", None),
            "variant": getattr(variant, "display_name", None),
            "prefix_cache": prefix_status(mode, "llama.cpp only" if mode != "off" else "", None),
        }

    def verify_prefix(self, req: dict[str, Any], turn_text: str | None) -> dict[str, Any]:
        return {"ev": "prefix_verify", "ran": False, "reason": "llama.cpp only"}

    def after_turn(self) -> None:
        return None

    def grammar(self, schema: dict[str, Any]) -> dict[str, Any]:
        return {"note": "guided generation is done by the framework; no grammar to inspect"}

    def unload(self) -> bool:
        loaded = self.model is not None
        self.model = None
        gc.collect()
        return loaded

    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
        try:
            return self.loop.run_until_complete(self._generate(req, stop, emit))
        except BackendError:
            raise
        except Exception as exc:
            code = _APPLE_ERRORS.get(type(exc).__name__, f"error:{type(exc).__name__}")
            raise BackendError(code, _safe_detail(exc)) from exc

    async def _count(self, text: str) -> int | None:
        try:
            return int(await self.model.token_count(text))
        except Exception:
            return None

    async def _generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
        fm = self.fm
        session = fm.LanguageModelSession(instructions=req["system"], model=self.model)
        options = fm.GenerationOptions(
            temperature=self.temperature, maximum_response_tokens=int(req["max_tokens"])
        )
        state: dict[str, Any] = {"text": "", "t_first": None, "t_last": None, "chunks": 0}

        async def guided() -> None:
            schema = req.get("apple_schema") or apple_schema(req["order"])
            content = await session.respond(req["user"], json_schema=schema, options=options)
            state["text"] = content.to_json()

        async def streamed() -> None:
            async for snapshot in session.stream_response(req["user"], options=options):
                if not isinstance(snapshot, str) or len(snapshot) <= len(state["text"]):
                    continue
                now = time.monotonic()
                if state["t_first"] is None:
                    state["t_first"] = now
                    emit({"ev": "first_token"})
                emit({"ev": "delta", "text": snapshot[len(state["text"]) :]})
                state["text"], state["t_last"] = snapshot, now
                state["chunks"] += 1

        task = asyncio.ensure_future(guided() if req.get("guided") else streamed())
        cancelled = False
        busy_after_cancel: float | None = None
        while not task.done():
            if stop.is_set():
                cancelled = True
                task.cancel()
                t0 = time.monotonic()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
                # How long the framework still reports work after the cancel.
                while session.is_responding and time.monotonic() - t0 < 5:
                    await asyncio.sleep(0.01)
                busy_after_cancel = round(time.monotonic() - t0, 4)
                break
            await asyncio.wait({task}, timeout=0.01)
        if not cancelled:
            task.result()  # re-raise a framework error
        text: str = state["text"]
        n_tokens = await self._count(text) if text else 0
        rate = None
        if n_tokens and state["chunks"] > 1:
            span = state["t_last"] - state["t_first"]
            rate = round((n_tokens - 1) / span, 2) if span > 0 else None
        return {
            "ev": "cancelled" if cancelled else "done",
            "text": text,
            "completion_tokens": n_tokens,
            "chunks": state["chunks"],
            "prompt_tokens_approx": await self._count(req["system"] + "\n" + req["user"]),
            "decode_tok_s": rate,
            "stop_reason": "cancelled" if cancelled else "stop",
            "busy_after_cancel_s": busy_after_cancel,
        }


# --- Fake (tests and plumbing checks; no model) ----------------------------------

FAKE_SCRIPTS = ("good", "leak", "invent", "ungrounded", "garbage")
FAKE_PREFIX_FAULTS = ("", "restore_short", "restore_raises", "save_raises", "leak", "oversized")
FAKE_OVERSIZED_BYTES = 1 << 40  # what the oversized fault reports as the state's size
FAKE_END = "<|im_end|>"


def fake_prompt(system: str, user: str) -> str:
    """A ChatML-like rendering, so the fake has a system turn to cache."""
    return (
        f"<|im_start|>system\n{system}{FAKE_END}\n<|im_start|>user\n{user}{FAKE_END}\n"
        "<|im_start|>assistant\n"
    )


def fake_tokenize(text: str) -> list[int]:
    return [ord(c) for c in text]


class FakeEngine:
    """A stand-in model context for the prefix cache. `memory` is what the model has seen
    (cleared by reset, replaced by restore), `input_ids` the runtime's record of it (as
    Llama.input_ids[:n_tokens]); `calls` logs every operation. `fault` injects a failure:
    restore_short (reads one byte less), restore_raises, save_raises, leak (reset and
    restore keep what the model had seen: stale state survives), or oversized (the state
    reports FAKE_OVERSIZED_BYTES, more than any snapshot limit)."""

    def __init__(self, fault: str = "") -> None:
        if fault not in FAKE_PREFIX_FAULTS:
            raise BackendError(
                "bad_option", f"fake_prefix_fault must be one of {FAKE_PREFIX_FAULTS}"
            )
        self.fault = fault
        self.memory: list[int] = []
        self.input_ids: list[int] = []
        self.calls: list[str] = []

    def reset(self) -> None:
        self.calls.append("reset")
        if self.fault != "leak":
            self.memory = []
        self.input_ids = []

    def eval(self, ids: Sequence[int]) -> None:
        self.calls.append(f"eval:{len(ids)}")
        self.memory += list(ids)
        self.input_ids += list(ids)

    def state_size(self) -> int:
        if self.fault == "oversized":
            return FAKE_OVERSIZED_BYTES
        return 4 * len(self.memory)  # save() stores each id as 4 bytes

    def save(self) -> bytes:
        self.calls.append(f"save:{len(self.memory)}")
        if self.fault == "save_raises":
            raise RuntimeError("fake save failure")
        return array.array("i", self.memory).tobytes()

    def restore(self, blob: prefix_cache.Blob) -> int:
        self.calls.append("restore")
        if self.fault == "restore_raises":
            raise RuntimeError("fake restore failure")
        ids = array.array("i")
        ids.frombytes(blob)
        self.memory = (self.memory if self.fault == "leak" else []) + list(ids)
        return len(blob) - (1 if self.fault == "restore_short" else 0)

    def set_prefix(self, ids: Sequence[int]) -> None:
        self.calls.append(f"set_prefix:{len(ids)}")
        self.input_ids = list(ids)

    def last_logits(self) -> Sequence[float] | None:
        if not self.memory:
            return None
        return [float(sum(self.memory) % 1009), float(len(self.memory))]

    def consume_prompt(self, full: Sequence[int]) -> bool:
        """What Llama.generate() does with a prompt: keep a matching prefix already in the
        context and evaluate the rest, else reset and evaluate everything. True if kept."""
        n = len(self.input_ids)
        if 0 < n < len(full) and self.input_ids == list(full[:n]):
            self.eval(full[n:])
            return True
        self.reset()
        self.eval(full)
        return False

    def holds(self, ids: Sequence[int]) -> bool:
        """Whether `ids` appear, in order and contiguous, in what the model has seen."""
        n = len(ids)
        return n > 0 and any(self.memory[i : i + n] == list(ids) for i in range(len(self.memory)))


class FakeBackend:
    """Scripted replies with a fixed per-token delay. Exercises every runner path.

    `fake_script` picks a misbehaviour for tests: leak (reasoning before the JSON),
    invent (a feedback button that was not offered), ungrounded (a made-up duration
    and yesterday claim), garbage (no JSON at all). `fake_crash_every` N makes the
    process exit abruptly on every Nth generate (a crash, for the restart path)."""

    def __init__(self) -> None:
        self.delay = 0.002
        self.script = "good"
        self.ballast: mmap.mmap | None = None
        self.crash_every = 0
        self.generated = 0
        self.loaded = False
        self.cache: PrefixCache | None = None
        self.canary: list[int] = []

    def load(self, options: dict[str, Any]) -> dict[str, Any]:
        self.delay = float(options.get("fake_token_delay", 0.002))
        self.script = str(options.get("fake_script", "good"))
        self.crash_every = int(options.get("fake_crash_every", 0))
        if self.script not in FAKE_SCRIPTS:
            raise BackendError("bad_option", f"fake_script must be one of {FAKE_SCRIPTS}")
        # Optional stand-in for weights, so unload has something measurable to free.
        ballast_mb = int(options.get("fake_ballast_mb", 0))
        self.ballast = None
        if ballast_mb:
            self.ballast = mmap.mmap(-1, ballast_mb * 1024 * 1024)
            for offset in range(0, len(self.ballast), mmap.PAGESIZE):
                self.ballast[offset] = 1  # touch every page so it counts
        mode = str(options.get("prefix_cache") or "off")
        if mode not in prefix_cache.MODES:
            raise BackendError("bad_option", f"prefix_cache must be one of {prefix_cache.MODES}")
        engine = FakeEngine(str(options.get("fake_prefix_fault") or ""))
        limit = snapshot_limit(options)
        self.cache = PrefixCache(engine, limit_bytes=limit) if mode == "state" else None
        status = prefix_status(mode, "", self.cache)
        if self.cache is not None:
            t0 = time.monotonic()
            warm = _warm_requests(options)
            warmed = warm_up(self.cache, warm, self._ids) if warm is not None else None
            status.update(
                prefix_setup_s=round(time.monotonic() - t0, 4), eog_scan_s=None, warm=warmed
            )
        time.sleep(float(options.get("fake_load_s", 0.05)))
        self.loaded = True
        n_gpu_layers = int(options.get("n_gpu_layers", 0))
        return {
            "runtime": "fake",
            "runtime_version": "0",
            "settings": {k: options[k] for k in LLAMA_OPTIONAL if options.get(k) is not None},
            "n_gpu_layers": n_gpu_layers,
            "backend": backend_label(n_gpu_layers),
            "n_threads": options.get("n_threads"),
            "n_threads_batch": options.get("n_threads_batch"),
            "thinking": {"mode": "off", "method": "not_applicable", "prompt_tail": ""},
            "cpu_repack": options.get("cpu_repack") is not False,
            "prefix_cache": status,
        }

    def grammar(self, schema: dict[str, Any]) -> dict[str, Any]:
        return {"note": "fake backend"}

    def unload(self) -> bool:
        loaded = self.loaded
        if self.cache is not None:
            self.cache.clear()
        self.cache = None
        if self.ballast is not None:
            self.ballast.close()
        self.ballast = None
        self.loaded = False
        gc.collect()
        return loaded

    def _reply(self, req: dict[str, Any]) -> str:
        user = req["user"]
        if "long, gentle story" in user:
            return " ".join(["once upon a time"] * 400)
        if self.script == "garbage":
            return "Sure, here you go."
        if req.get("schema") is None and "Stop using JSON" in user:
            return "Okay, plain text it is."
        if req.get("contract") == "proactive":
            offered = req.get("feedback_options") or []
            text = "Little stretch? Your shoulders might like it."
            values: dict[str, Any] = {"expression": "happy", "text": text, "animation": "none"}
            if self.script == "ungrounded":
                values["text"] = "You've been working for 3 hours, longer than yesterday!"
            if offered:
                values["feedback"] = [offered[0]]
            if self.script == "invent":
                values["feedback"] = ["open_terminal"]
            body = json.dumps({k: values[k] for k in PROACTIVE_ORDERS[req["order"]] if k in values})
        else:
            values = {
                "expression": "happy",
                "text": "Hello! Nice to see you.",
                "animation": "none",
                "suggestion": "none",
            }
            body = json.dumps({k: values[k] for k in ORDERS[req["order"]]})
        if self.script == "leak":
            return "<think>The user wants a short reply.</think>" + body
        return body

    def _ids(self, req: dict[str, Any]) -> tuple[list[int], list[int]]:
        system = str(req.get("system") or "")
        prompt = fake_prompt(system, str(req.get("user") or ""))
        end = prefix_cache.prefix_end(prompt, system, [FAKE_END])
        return fake_tokenize(prompt), fake_tokenize(prompt[:end]) if end else []

    def _fake_text(self, req: dict[str, Any], marker: str = "") -> str:
        """The scripted reply; a canary still in the context shows up in it."""
        reply = self._reply(req)
        engine = self.cache.engine if self.cache is not None else None
        if marker and isinstance(engine, FakeEngine) and engine.holds(self.canary):
            return reply + " " + marker
        return reply

    def verify_prefix(self, req: dict[str, Any], turn_text: str | None) -> dict[str, Any]:
        if self.cache is None:
            return {"ev": "prefix_verify", "ran": False, "reason": "prefix cache off"}
        engine = self.cache.engine
        assert isinstance(engine, FakeEngine)
        full, prefix = self._ids(req)
        marker = prefix_cache.canary_marker()
        self.canary = fake_tokenize(prefix_cache.canary_text(marker))

        def generate() -> tuple[str, bool]:
            kept = engine.consume_prompt(full)
            return self._fake_text(req, marker)[: int(req["max_tokens"]) * 4], kept

        out = prefix_cache.verify(
            self.cache,
            full,
            prefix,
            generate,
            turn_text=turn_text,
            marker=marker,
            canary_ids=self.canary,
        )
        return {"ev": "prefix_verify", **out}

    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
        self.generated += 1
        if self.crash_every and self.generated % self.crash_every == 0:
            emit({"ev": "first_token"})
            os._exit(70)  # no reply, no clean shutdown: what a runtime crash looks like
        if self.cache is None:
            return self._generate(req, stop, emit, {"outcome": "off"})
        full, prefix = self._ids(req)
        info = self.cache.prepare(full, prefix, f"{req.get('contract')}/{req.get('order')}")
        engine = self.cache.engine
        assert isinstance(engine, FakeEngine)
        kept = engine.consume_prompt(full)
        if info["outcome"] in ("hit", "miss_first"):
            info["prefix_reused"] = kept
            if not kept:
                _not_reused(info)
        return self._generate(req, stop, emit, info)

    def after_turn(self) -> None:
        if self.cache is not None:
            self.cache.finish()

    def _generate(
        self, req: dict[str, Any], stop: Event, emit: Emit, cache_info: dict[str, Any]
    ) -> dict[str, Any]:
        reply = self._reply(req)
        pieces = [reply[i : i + 4] for i in range(0, len(reply), 4)][: int(req["max_tokens"])]
        out: list[str] = []
        t_first = t_last = None
        cancelled = False
        for piece in pieces:
            time.sleep(self.delay)
            now = time.monotonic()
            if t_first is None:
                t_first = now
                emit({"ev": "first_token"})
            t_last = now
            out.append(piece)
            emit({"ev": "delta", "text": piece})
            if stop.is_set():
                cancelled = True
                break
        return {
            "ev": "cancelled" if cancelled else "done",
            "text": "".join(out),
            "completion_tokens": len(out),
            "chunks": len(out),
            "prompt_tokens_approx": len(req["user"]) // 4,
            "decode_tok_s": _rate(len(out), t_first, t_last),
            "stop_reason": "cancelled" if cancelled else "stop",
            "thinking_method": "not_applicable",
            "prefix_cache": cache_info,
        }


BACKENDS: dict[str, type[LlamaBackend] | type[AppleBackend] | type[FakeBackend]] = {
    "llama": LlamaBackend,
    "apple": AppleBackend,
    "fake": FakeBackend,
}


def _request(
    system: str, user: str, order: str, schema: dict[str, Any] | None, contract: str
) -> dict[str, Any]:
    return {
        "contract": contract,
        "order": order,
        "system": system,
        "user": user,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "schema": schema,
        "apple_schema": with_apple_order(schema) if schema is not None else None,
        "guided": schema is not None,
    }


def build_request(message: str, order: str, *, schema: dict[str, Any] | None) -> dict[str, Any]:
    """A chat turn (section 8 contract), in both chat-message and split form."""
    return _request(system_prompt(order), user_turn(message), order, schema, "chat")


def build_event_request(
    event: EventPrompt, order: str, *, schema: dict[str, Any] | None
) -> dict[str, Any]:
    """A proactive message for one event context."""
    req = _request(proactive_system_prompt(order), event_turn(event), order, schema, "proactive")
    req["feedback_options"] = list(event.feedback_options)
    return req


def _unload(backend: Backend) -> dict[str, Any]:
    """Free the model and report the child's own memory before and after."""
    pid = os.getpid()
    before = sysmem.process_memory(pid)
    t0 = time.monotonic()
    freed = backend.unload()
    unload_s = time.monotonic() - t0
    after = sysmem.process_memory(pid)
    returned = {
        k: round(before[k] - after[k], 1)
        for k in ("footprint_mb", "rss_mb")
        if k in before and k in after
    }
    return {
        "ev": "unloaded",
        "was_loaded": freed,
        "unload_s": round(unload_s, 4),
        "before": before,
        "after": after,
        "returned_mb": returned,
    }


def worker_main(conn: Connection, stop: Event, provider: str) -> None:
    backend = BACKENDS[provider]()

    def emit(event: dict[str, Any]) -> None:
        conn.send(event)

    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            return
        op = msg.get("op")
        try:
            if op == "exit":
                conn.send({"ev": "bye"})
                return
            if op == "load":
                t0 = time.monotonic()
                info = backend.load(msg["options"])
                conn.send({"ev": "loaded", "load_s": time.monotonic() - t0, "info": info})
            elif op == "grammar":
                conn.send({"ev": "grammar", **backend.grammar(msg["schema"])})
            elif op == "unload":
                conn.send(_unload(backend))
            elif op == "generate":
                conn.send(backend.generate(msg["request"], stop, emit))
            elif op == "prefix_verify":
                conn.send(backend.verify_prefix(msg["request"], msg.get("turn_text")))
            else:
                conn.send({"ev": "error", "code": "bad_op", "detail": str(op)})
        except BackendError as exc:
            conn.send({"ev": "error", "code": exc.code, "detail": exc.detail})
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)
            where = f" at {Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else ""
            conn.send({"ev": "error", "code": "exception", "detail": _safe_detail(exc) + where})
        if op == "generate":
            # After the done, cancelled or error reply has been sent, so the parent's
            # total time and stop latency don't include it.
            with contextlib.suppress(Exception):
                backend.after_turn()
