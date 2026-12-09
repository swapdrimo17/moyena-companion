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
