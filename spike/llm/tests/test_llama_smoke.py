"""llama.cpp end to end on a tiny random-weight GGUF. Needs: uv sync --extra llama.

The model is random noise, so this checks plumbing only: load, chat template, grammar,
streaming, stop flag and kill. On a Mac it also proves the Metal build loads.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

pytest.importorskip("llama_cpp")
pytest.importorskip("gguf")

from llm_spike import runner
from llm_spike.prompts import load_events
from llm_spike.schema import check_proactive, proactive_schema
from llm_spike.synthetic import QWEN35_LIKE_TEMPLATE, make_tiny_gguf
from llm_spike.thinking import THINK_CLOSED
from llm_spike.worker import LlamaBackend, build_event_request


def test_llama_runner_with_tiny_model(tmp_path: Path) -> None:
    model = make_tiny_gguf(tmp_path / "tiny.gguf")
    out = tmp_path / "results"
    code = runner.main(
        [
            "--model-file",
            str(model),
            "--allow-unpinned",
            "--label",
            "smoke",
            "--limit",
            "1",
            "--modes",
            "grammar",
            "--max-tokens",
            "1500",
            "--n-ctx",
            "4096",  # the byte-level vocabulary makes the proactive prompt ~2,500 tokens
            "--settle-s",
            "0",
            "--sets",
            "chat,events",
            "--cancel-trials",
            "2",
            "--out",
            str(out),
            "--force",
            "--watchdog-grace-s",
            "0",
        ]
    )
    assert code == 0
    data = json.loads(next(out.iterdir()).joinpath("results.json").read_text())
    assert data["model"]["pinned"] is False
    assert "unavailable" not in data, data.get("unavailable")
    for order, check in data["grammar_check"].items():
        assert check["enums_survive"] and check["length_bound_survives"], order
        assert check["root_key_order"][0] == (
            "expression" if order == "expression_first" else "text"
        )
    grammar_turns = [t for t in data["turns"] if t["mode"] == "grammar"]
    assert grammar_turns and all(t["outcome"] == "done" for t in grammar_turns)
    # The synthetic model's noise is printable ASCII, so the grammar always yields a valid reply.
    assert all(t["check"]["schema_valid"] and t["check"]["order_followed"] for t in grammar_turns)
    assert all(c["outcome"] in ("cancelled", "done") for c in data["cancellation"])
    assert data["kill"]["kill_to_exit_ms"] < 5000


ALWAYS_OPEN = QWEN35_LIKE_TEMPLATE.split("{%- if enable_thinking")[0] + "{{- '<think>\\n' }}"
ALWAYS_OPEN += "{%- endif %}"


@pytest.mark.parametrize(
    ("template", "method"),
    [(QWEN35_LIKE_TEMPLATE, "template_kwarg"), (ALWAYS_OPEN, "prefill_replaced_open")],
)
def test_llama_backend_installs_the_no_think_handler(
    tmp_path: Path, template: str, method: str
) -> None:
    """In-process: the handler llama-cpp-python actually calls renders the GGUF's template
    with enable_thinking=False and leaves no think block open."""
    model = make_tiny_gguf(tmp_path / "tiny.gguf", chat_template=template)
    backend = LlamaBackend()
    info = backend.load(
        {"model_path": str(model), "n_ctx": 4096, "n_gpu_layers": 0, "seed": 1, "thinking": "off"}
    )
    assert info["thinking"]["method"] == method
    assert info["thinking"]["prompt_tail"].endswith("assistant\n" + THINK_CLOSED)
    event = load_events("dev").events[0]
    schema = proactive_schema(event.feedback_options)
    stop = threading.Event()
    result = backend.generate(
        {**build_event_request(event, "expression_first", schema=schema), "max_tokens": 400},
        stop,  # type: ignore[arg-type]
        lambda _: None,
    )
    assert result["thinking_method"] == method
    check = check_proactive(result["text"], event.feedback_options)
    assert check.recoverable and not check.reasoning_leaks
    assert not {"feedback_invented", "expression_invalid"} & set(check.codes)


def test_grammar_keeps_only_the_offered_buttons() -> None:
    from llama_cpp.llama_grammar import json_schema_to_gbnf  # noqa: PLC0415

    gbnf = json_schema_to_gbnf(json.dumps(proactive_schema(["remind_later", "not_now"])))
    assert '"\\"remind_later\\""' in gbnf and '"\\"not_now\\""' in gbnf
    assert "dont_disturb" not in gbnf and "sounds_good" not in gbnf
    assert "feedback" not in json_schema_to_gbnf(json.dumps(proactive_schema([])))
