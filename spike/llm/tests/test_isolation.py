"""The spike stays separate from the app: no app imports, no private paths."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).parents[1] / "src" / "llm_spike"


def test_spike_never_imports_the_app() -> None:
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+moyena\b", text, re.M), path.name


def test_parent_side_never_imports_a_runtime_at_module_level() -> None:
    for path in SRC.glob("*.py"):
        name = path.name
        text = (SRC / name).read_text(encoding="utf-8")
        top_level = [ln for ln in text.splitlines() if ln.startswith(("import ", "from "))]
        assert not any(rt in ln for ln in top_level for rt in ("llama_cpp", "apple_fm_sdk")), name


def test_runner_takes_no_free_text() -> None:
    """Only the fixed prompt files are ever sent; no option carries a message."""
    from llm_spike import runner  # noqa: PLC0415

    options = vars(runner.parse_args([]))
    assert not {"message", "text", "prompt_text", "user_text", "input"} & set(options)
