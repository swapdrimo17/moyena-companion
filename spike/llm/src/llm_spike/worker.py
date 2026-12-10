"""The child process: loads one backend and answers requests over a pipe.

As in the architecture (section 3), inference runs in a child process so that
its memory goes back to the system when it exits, it can be killed for a hard
cancel, and a native crash can't take the parent down. The parent never
imports a model runtime.

Parent to child: {"op": "load" | "generate" | "grammar" | "exit", ...}
Child to parent: {"ev": "loaded" | "first_token" | "delta" | "done" | "cancelled"
                  | "grammar" | "error", ...}
A shared Event is the stop flag; the backend checks it between tokens.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata
import json
import time
import traceback
from collections.abc import Callable
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Any, Protocol

from llm_spike.prompting import system_prompt, user_turn
from llm_spike.schema import ANIMATIONS, EXPRESSIONS, ORDERS, SUGGESTIONS, apple_schema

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
        self.sampling: dict[str, float] = {}
        self.seed = 0
        self.end_tokens: list[int] | None = None

    def load(self, options: dict[str, Any]) -> dict[str, Any]:
        try:
            import llama_cpp  # noqa: PLC0415 - only the child imports the runtime
        except ImportError as exc:
            raise BackendError("unavailable", "llama-cpp-python is not installed") from exc
        self.sampling = dict(options.get("sampling", {}))
        self.seed = int(options.get("seed", 0))
        self.llm = llama_cpp.Llama(
            model_path=options["model_path"],
            n_ctx=int(options["n_ctx"]),
            n_gpu_layers=int(options["n_gpu_layers"]),
            seed=self.seed,
            verbose=False,
        )
        meta = getattr(self.llm, "metadata", {}) or {}
        return {
            "runtime": "llama-cpp-python",
            "runtime_version": llama_cpp.__version__,
            "gpu_offload_supported": bool(llama_cpp.llama_supports_gpu_offload()),
            "n_ctx": self.llm.n_ctx(),
            "architecture": meta.get("general.architecture", ""),
            "has_chat_template": "tokenizer.chat_template" in meta,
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
            content = await session.respond(
                req["user"], json_schema=apple_schema(req["order"]), options=options
            )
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


class FakeBackend:
    """Scripted replies with a fixed per-token delay. Exercises every runner path."""

    def __init__(self) -> None:
        self.delay = 0.002

    def load(self, options: dict[str, Any]) -> dict[str, Any]:
        self.delay = float(options.get("fake_token_delay", 0.002))
        time.sleep(0.05)
        return {"runtime": "fake", "runtime_version": "0"}

    def grammar(self, schema: dict[str, Any]) -> dict[str, Any]:
        return {"note": "fake backend"}

    def _reply(self, req: dict[str, Any]) -> str:
        user = req["user"]
        if "long, gentle story" in user:
            return " ".join(["once upon a time"] * 400)
        if req.get("schema") is None and "Stop using JSON" in user:
            return "Okay, plain text it is."
        values = {
            "expression": "happy",
            "text": "Hello! Nice to see you.",
            "animation": "none",
            "suggestion": "none",
        }
        return json.dumps({k: values[k] for k in ORDERS[req["order"]]})

    def generate(self, req: dict[str, Any], stop: Event, emit: Emit) -> dict[str, Any]:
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
        }


BACKENDS: dict[str, type[LlamaBackend] | type[AppleBackend] | type[FakeBackend]] = {
    "llama": LlamaBackend,
    "apple": AppleBackend,
    "fake": FakeBackend,
}


def build_request(message: str, order: str, *, schema: dict[str, Any] | None) -> dict[str, Any]:
    """Everything a backend needs for one turn, in both chat-message and split form."""
    system, user = system_prompt(order), user_turn(message)
    return {
        "order": order,
        "system": system,
        "user": user,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "schema": schema,
        "guided": schema is not None,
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
