"""The repository is public: nothing personal or private may be tracked.

Added after the Phase 3.1 incident, where the personal progress summary was
committed by mistake. This runs with every test suite, so it protects clones
that have not enabled .githooks/pre-commit.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
FORBIDDEN = (
    "PROGRESS_SUMMARY.md",
    "*.local.md",
    "*.trace.json",
    "*.private.json",
    "measurements/*",
    "private/*",
    "recordings/*",
    "*.task",
)
# Absolute home-folder paths. This file and the hook spell out the pattern only.
HOME_PATH = re.compile(r"/Users/[A-Za-z0-9._-]+/|/home/(?!claude/)[a-z][A-Za-z0-9._-]*/")
ALLOWED_TO_MENTION = {"tests/test_repository_hygiene.py", ".githooks/pre-commit"}


def tracked() -> list[str]:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return [line for line in out.splitlines() if line]


def test_no_private_files_are_tracked() -> None:
    bad = [f for f in tracked() if any(fnmatch.fnmatch(f, pat) for pat in FORBIDDEN)]
    assert bad == []


def test_progress_summary_is_ignored() -> None:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(
        ["git", "check-ignore", "-q", "PROGRESS_SUMMARY.md"], cwd=ROOT, check=False
    )
    assert result.returncode == 0


def test_no_absolute_home_paths_in_tracked_text() -> None:
    hits = []
    for f in tracked():
        if f in ALLOWED_TO_MENTION or f.endswith((".png", ".lock", ".icns", ".ico")):
            continue
        try:
            text = (ROOT / f).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        if HOME_PATH.search(text):
            hits.append(f)
    assert hits == []
