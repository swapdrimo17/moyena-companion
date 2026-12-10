"""llama.cpp end to end on a tiny random-weight GGUF. Needs: uv sync --extra llama.

The model is random noise, so this checks plumbing only: load, chat template, grammar,
streaming, stop flag and kill. On a Mac it also proves the Metal build loads.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("llama_cpp")
pytest.importorskip("gguf")

from llm_spike import runner
from llm_spike.synthetic import make_tiny_gguf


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
            "--cancel-trials",
            "2",
            "--out",
            str(out),
            "--force",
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
