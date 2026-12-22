"""``moyena --self-check`` proves that memory works in the build it runs in.

The first packaged build with memory in it left the whole store out: the
service was named in a string, which PyInstaller cannot follow, and the
check never touched memory.
"""

from __future__ import annotations

import ast
import tempfile
from pathlib import Path
from typing import Any

import pytest

import moyena
from moyena import __main__ as entry
from moyena import memory_check
from moyena.app import _real_memory_service, _why_not

SRC = Path(moyena.__file__).parent


def test_memory_works_from_consent_to_delete_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    ok, line = memory_check.run(_real_memory_service)
    assert ok, line
    assert line.startswith("stored, reopened, read back and deleted")
    assert list(tmp_path.iterdir()) == []


def test_a_build_without_the_store_fails_and_names_what_is_missing() -> None:
    def factory(*_: Any, **__: Any) -> Any:
        raise ModuleNotFoundError("No module named '_sqlite3'", name="_sqlite3")

    assert memory_check.run(factory) == (False, "FAILED (this build has no module _sqlite3)")


def test_a_store_that_never_answers_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_check, "WAIT_S", 0.05)

    def factory(*args: Any, **kwargs: Any) -> Any:
        kwargs["post"] = lambda _: None  # what the memory thread says is lost
        return _real_memory_service(*args, **kwargs)

    ok, line = memory_check.run(factory)
    assert not ok and line == "FAILED (turning on was not answered)"


@pytest.mark.parametrize(
    ("memory", "perception", "code"), [(0, 0, 0), (5, 0, 5), (0, 2, 2), (5, 2, 5)]
)
def test_either_half_failing_fails_the_check(
    memory: int, perception: int, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def half(name: str, result: int) -> int:
        ran.append(name)
        return result

    monkeypatch.setattr(entry, "_check_memory", lambda: half("memory", memory))
    monkeypatch.setattr(entry, "_check_perception", lambda: half("perception", perception))
    assert entry.self_check() == code
    assert ran == ["memory", "perception"]


def test_no_module_is_loaded_by_a_name_in_a_string() -> None:
    """PyInstaller reads import statements. A module named in a string is
    missing from the packaged app, and only there."""
    found = [
        f"{path.relative_to(SRC)}:{node.lineno}"
        for path in sorted(SRC.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", ""))
        in ("import_module", "__import__")
    ]
    assert found == []


def test_only_a_missing_module_is_named_in_the_log() -> None:
    assert _why_not(ModuleNotFoundError("x", name="sqlite3")) == "ModuleNotFoundError: sqlite3"
    assert _why_not(OSError("a private path")) == "OSError"
