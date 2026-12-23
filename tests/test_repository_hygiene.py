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
    # Personal notes and private local data
    "PROGRESS_SUMMARY.md",
    "*.local.md",
    "*.trace.json",
    "*.private.json",
    "measurements/*",
    "private/*",
    "recordings/*",
    # Internal development documents: phase reports, verifications, review
    # submissions, backlogs. They live in the private project archive.
    "PHASE_*.md",
    "*/PHASE_*.md",
    "*_VERIFICATION.md",
    "*_REVIEW_SUBMISSION.md",
    "*_BACKLOG.md",
    "internal/*",
    "*/internal/*",
    "*.internal.md",
    # Raw benchmark and evaluation output (timestamped files from scripts/)
    "docs/phase*/*",
    "*-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9].json",
    "*-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9].txt",
    # Diagnostic captures and logs
    "*diagnostics-*.png",
    "*/screenshots/*",
    "*.log",
    # Local databases
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    "*.db-wal",
    "*.db-shm",
    # Model weights
    "*.task",
    "*.gguf",
    "*.safetensors",
    "*.onnx",
    "*.tflite",
    "*.h5",
    "*.pt",
    "*.pth",
    "*.mlmodel",
    # Private recordings. Public demo media is GIF, WebP or PNG in docs/media/.
    "*.mov",
    "*.mp4",
    "*.m4a",
    "*.wav",
)
# PDFs are refused unless reviewed and listed here.
APPROVED_PDFS: frozenset[str] = frozenset()
# Only these Markdown files may sit in the repository root. Public
# documentation goes under docs/.
ROOT_MARKDOWN = frozenset(
    {
        "README.md",
        "LICENSE.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "CODE_OF_CONDUCT.md",
    }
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


def test_only_public_markdown_in_the_root() -> None:
    bad = [f for f in tracked() if "/" not in f and f.endswith(".md") and f not in ROOT_MARKDOWN]
    assert bad == []


def test_no_unapproved_pdfs() -> None:
    bad = [f for f in tracked() if f.lower().endswith(".pdf") and f not in APPROVED_PDFS]
    assert bad == []


# One example path per kind of private file: .gitignore must keep each out
# of `git add .`, so the hook and this test are the second line, not the first.
IGNORED_EXAMPLES = (
    "PHASE_09_REPORT.md",
    "docs/PHASE_09_DESIGN.md",
    "NEW_FEATURE_VERIFICATION.md",
    "SOMETHING_REVIEW_SUBMISSION.md",
    "POLISH_BACKLOG.md",
    "internal/notes.md",
    "notes.internal.md",
    "docs/phase9/measurements/run.json",
    "scripts/run-20261211-101010.json",
    "docs/screenshots/diagnostics-1.png",
    "moyena.log",
    "memory.db",
    "memory.sqlite3",
    "model.gguf",
    "model.safetensors",
    "face_landmarker.task",
    "session.mov",
    "clip.mp4",
    "voice.m4a",
    "paper.pdf",
    "DESIGN_NOTES.md",
)


@pytest.mark.parametrize("path", IGNORED_EXAMPLES)
def test_private_kinds_are_ignored(path: str) -> None:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT, check=False
    )
    assert result.returncode == 0, path


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/architecture.md",
        "docs/media/architecture-light.svg",
        "docs/media/moyena-demo.gif",
        "LICENSE",
    ],
)
def test_public_files_are_not_ignored(path: str) -> None:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT, check=False
    )
    assert result.returncode == 1, path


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
        if f in ALLOWED_TO_MENTION or f.endswith(
            (".png", ".gif", ".webp", ".lock", ".icns", ".ico")
        ):
            continue
        try:
            text = (ROOT / f).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        if HOME_PATH.search(text):
            hits.append(f)
    assert hits == []
