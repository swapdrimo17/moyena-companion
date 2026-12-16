"""Moyena must never read what is in the user's apps, and reads which app
is in front only in one place, only with App Awareness on.

Noticing an app or desktop switch uses only the fact that macOS posted a
switch notification, plus a check that the new frontmost process is not
Moyena itself. Milestone 1 adds one exception: the app sensor
(``awareness/apps.py``) may read the frontmost app's bundle identifier and
localised name, and only there. Window titles, URLs, the clipboard, screen
images and keystrokes stay out of reach everywhere, the sensor included, and
the app bundle asks for no new permission.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
SOURCE = ROOT / "src" / "moyena"
APP_SENSOR = SOURCE / "awareness" / "apps.py"
# The app sensor alone may use these two selectors.
APP_IDENTITY = ("localizedName", "bundleIdentifier")
FORBIDDEN = (
    *APP_IDENTITY,
    "bundleURL",
    "executableURL",
    "kCGWindowName",
    "CGWindowListCopyWindowInfo",
    "NSWorkspaceApplicationKey",  # the app inside a switch notification
)
# Window titles and contents, URLs, the clipboard, screen images and
# keystrokes. None of these may appear anywhere in the source.
CONTENT_APIS = (
    # window lists, titles and contents
    "CGWindowListCopyWindowInfo",
    "kCGWindowName",
    "kCGWindowOwnerName",
    "AXUIElement",
    "kAXTitleAttribute",
    "kAXURLAttribute",
    "AXIsProcessTrusted",
    # browser URLs through scripting
    "NSAppleScript",
    "osascript",
    "NSAppleEventDescriptor",
    # clipboard
    "NSPasteboard",
    "QClipboard",
    "pbpaste",
    # screen images
    "CGDisplayCreateImage",
    "CGWindowListCreateImage",
    "SCShareableContent",
    "SCScreenshotManager",
    "SCStream",
    "screencapture",
    "grabWindow",
    # keystrokes and input events
    "CGEventTapCreate",
    "CGEventSourceKeyState",
    "addGlobalMonitorForEvents",
    "IOHIDManager",
)


def _source_files() -> list[Path]:
    return [p for p in SOURCE.rglob("*") if p.is_file() and "__pycache__" not in p.parts]


def _text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def test_source_never_reads_app_or_window_identity() -> None:
    files = _source_files()
    assert any(p.name == "macos.py" for p in files)  # the scan reaches the macOS code
    hits = []
    for path in files:
        text = _text(path)
        if text is None:
            continue
        allowed = APP_IDENTITY if path == APP_SENSOR else ()
        hits += [
            f"{path.relative_to(SOURCE)}: {word}"
            for word in FORBIDDEN
            if word in text and word not in allowed
        ]
    assert hits == []


def test_only_the_app_sensor_reads_app_identity() -> None:
    text = APP_SENSOR.read_text(encoding="utf-8")
    assert all(word in text for word in APP_IDENTITY)  # the exemption is in use
    users = sorted(
        str(p.relative_to(SOURCE))
        for p in _source_files()
        if (t := _text(p)) is not None and any(word in t for word in APP_IDENTITY)
    )
    assert users == ["awareness/apps.py"]


def test_source_never_reads_titles_urls_clipboard_screen_or_keys() -> None:
    hits = []
    for path in _source_files():
        text = _text(path)
        if text is None:
            continue
        hits += [f"{path.relative_to(SOURCE)}: {word}" for word in CONTENT_APIS if word in text]
    assert hits == []


def test_the_app_bundles_ask_for_the_camera_only() -> None:
    """App Awareness needs no permission: no new usage string in Info.plist."""
    specs = sorted((ROOT / "packaging" / "macos").glob("*.spec"))
    assert specs
    keys = {k for spec in specs for k in re.findall(r"NS\w+UsageDescription", spec.read_text())}
    assert keys == {"NSCameraUsageDescription"}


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
