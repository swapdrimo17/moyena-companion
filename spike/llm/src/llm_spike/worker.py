"""The child process: loads one backend and answers requests over a pipe.

As in the architecture (section 3), inference runs in a child process so that
its memory goes back to the system when it exits, it can be killed for a hard
cancel, and a native crash can't take the parent down. The parent never
imports a model runtime.

Parent to child: {"op": "load" | "generate" | "grammar" | "unload" | "exit", ...}
Child to parent: {"ev": "loaded" | "first_token" | "delta" | "done" | "cancelled"
                  | "grammar" | "unloaded" | "error", ...}
A shared Event is the stop flag; the backend checks it between tokens.

`unload` frees the model but keeps the process (and its imported runtime), so a
later `load` is cheaper than a new child; it reports the child's own footprint
before and after. A kill remains the last resort (lifecycle.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import importlib.metadata
import json
import mmap
import os
import time
import traceback
from collections.abc import Callable, Iterator
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Any, Protocol

from llm_spike import sysmem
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


class LlamaBackend:
    def __init__(self) -> None:
        self.llm: Any = None
        self.sampling: dict[str, float | int] = {}
        self.seed = 0
        self.end_tokens: list[int] | None = None
        self.shaper: NoThinkPrompt | None = None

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
            "thinking": self._install_no_think(meta, str(options.get("thinking", "off"))),
        }

    def unload(self) -> bool:
        """Free the model, its context and Metal buffers; the process stays."""
        if self.llm is None:
            return False
        self.llm.close()
        self.llm = None
        self.shaper = None
        self.end_tokens = None
        gc.collect()
        return True

    def _install_no_think(self, meta: dict[str, Any], mode: str) -> dict[str, Any]:
        """Render the GGUF's own template with enable_thinking=False and prefill an empty
        closed think block if the template would open one (see thinking.py)."""
        import llama_cpp.llama_chat_format as lcf  # noqa: PLC0415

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

    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "messages": req["messages"],
            "max_tokens": int(req["max_tokens"]),
            "stream": True,
            "seed": self.seed,
            **self.sampling,
        }
        if req.get("schema") is not None:
            kwargs["response_format"] = {"type": "json_object", "schema": req["schema"]}
        if req.get("suppress_eos"):
            # Cancellation trials: keep generating so the stop flag always lands mid-stream.
            kwargs["logit_bias"] = dict.fromkeys(self._end_tokens(), -1e9)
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
        text = "".join(pieces)
        n_tokens = len(self.llm.tokenize(text.encode("utf-8"), add_bos=False, special=True))
        return {
            "ev": "cancelled" if cancelled else "done",
            "text": text,
            "completion_tokens": n_tokens,
            "chunks": n_chunks,
            "prompt_tokens_approx": max(0, int(self.llm.n_tokens) - n_tokens),
            "decode_tok_s": _rate(n_chunks, t_first, t_last),
            "stop_reason": "cancelled" if cancelled else (finish or ""),
            "thinking_method": self.shaper.last_method if self.shaper else "no_template",
        }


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
        return {
            "runtime": "apple-fm-sdk",
            "runtime_version": importlib.metadata.version("apple-fm-sdk"),
            "context_size": getattr(self.model, "context_size", None),
            "variant": getattr(variant, "display_name", None),
        }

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
        }

    def grammar(self, schema: dict[str, Any]) -> dict[str, Any]:
        return {"note": "fake backend"}

    def unload(self) -> bool:
        loaded = self.loaded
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

    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
        self.generated += 1
        if self.crash_every and self.generated % self.crash_every == 0:
            emit({"ev": "first_token"})
            os._exit(70)  # no reply, no clean shutdown: what a runtime crash looks like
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
            else:
                conn.send({"ev": "error", "code": "bad_op", "detail": str(op)})
        except BackendError as exc:
            conn.send({"ev": "error", "code": exc.code, "detail": exc.detail})
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)
            where = f" at {Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else ""
            conn.send({"ev": "error", "code": "exception", "detail": _safe_detail(exc) + where})
