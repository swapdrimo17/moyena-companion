"""No language-model runtime is part of the app until Phase 5C.2 is approved.

The 5C.0 measurement spike lives in spike/llm/ as its own uv project. This
test keeps it separate: nothing in src/moyena may import a model runtime or the
spike, and the app's dependencies may not name one. Changing this is an
explicit step of an approved phase, not a side effect.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]
RUNTIMES = ("llama_cpp", "apple_fm_sdk", "mlx", "mlx_lm", "llm_spike", "transformers", "torch")
PACKAGES = ("llama-cpp-python", "apple-fm-sdk", "mlx", "mlx-lm", "transformers", "torch")


def test_app_source_imports_no_model_runtime() -> None:
    pattern = re.compile(rf"^\s*(from|import)\s+({'|'.join(RUNTIMES)})\b", re.M)
    hits = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "src" / "moyena").rglob("*.py")
        if pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert hits == []


def test_app_dependencies_name_no_model_runtime() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    groups = project.get("dependency-groups", {})
    deps = [*project["project"]["dependencies"], *(d for g in groups.values() for d in g)]
    names = {re.split(r"[<>=!~;\[ ]", d, maxsplit=1)[0].lower() for d in deps}
    assert names.isdisjoint(PACKAGES)
