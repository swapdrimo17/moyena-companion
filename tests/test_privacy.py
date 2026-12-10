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


def test_dialogue_uses_no_network_microphone_storage_or_rich_text() -> None:
    assert len(DIALOGUE_SOURCES) >= 6  # the scan reaches the dialogue package
    hits = []
    for path in DIALOGUE_SOURCES:
        text = path.read_text(encoding="utf-8")
        hits += [f"{path.relative_to(SOURCE)}: {w}" for w in DIALOGUE_FORBIDDEN if w in text]
    assert hits == []
