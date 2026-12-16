"""Moyena must never read which apps the user runs, or what is in them.

Noticing an app or desktop switch uses only the fact that macOS posted a
switch notification, plus a check that the new frontmost process is not
Moyena itself. These names would read an app's or window's
identity or contents, so none may appear anywhere in the source.
"""

from __future__ import annotations

from pathlib import Path

SOURCE = Path(__file__).parents[1] / "src" / "moyena"
FORBIDDEN = (
    "localizedName",
    "bundleIdentifier",
    "bundleURL",
    "executableURL",
    "kCGWindowName",
    "CGWindowListCopyWindowInfo",
    "NSWorkspaceApplicationKey",  # the app inside a switch notification
)


def test_source_never_reads_app_or_window_identity() -> None:
    files = [p for p in SOURCE.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    assert any(p.name == "macos.py" for p in files)  # the scan reaches the macOS code
    hits = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        hits += [f"{path.relative_to(SOURCE)}: {word}" for word in FORBIDDEN if word in text]
    assert hits == []


# Phase 5C.1: proactive dialogue is predefined text only. It opens no network
# connection, uses no microphone or speech, stores nothing (feedback goes to a
# sink that keeps nothing until Phase 6A), and runs no language model.
DIALOGUE_SOURCES = (
    *sorted((SOURCE / "dialogue").glob("*.py")),
    SOURCE / "ui" / "speech.py",
    SOURCE / "ui" / "speech_bubble.py",
)
DIALOGUE_FORBIDDEN = (
    "import socket",
    "urllib",
    "http.client",
    "import requests",
    "QtNetwork",
    "QtMultimedia",
    "QtTextToSpeech",
    "sqlite3",
    "open(",
    "write_text",
    "write_bytes",
    "pickle",
    "shelve",
    "setOpenExternalLinks",
    "RichText",
)


# Milestone 1: the one file that may keep anything on disk is the opt-in
# aggregate feedback store (off by default, counts only; its own tests are in
# tests/test_feedback_store.py). No other file of the dialogue package may
# even touch a file.
FEEDBACK_STORE = SOURCE / "dialogue" / "feedback_store.py"
FILE_CALLS = ("tempfile", "os.replace", "os.write", "unlink", "read_text", "Path(")


def test_dialogue_uses_no_network_microphone_storage_or_rich_text() -> None:
    assert len(DIALOGUE_SOURCES) >= 6  # the scan reaches the dialogue package
    assert FEEDBACK_STORE in DIALOGUE_SOURCES
    hits = []
    for path in DIALOGUE_SOURCES:
        text = path.read_text(encoding="utf-8")
        forbidden: tuple[str, ...] = DIALOGUE_FORBIDDEN
        if path.parent.name == "dialogue" and path != FEEDBACK_STORE:
            forbidden = (*forbidden, *FILE_CALLS)
        hits += [f"{path.relative_to(SOURCE)}: {w}" for w in forbidden if w in text]
    assert hits == []
