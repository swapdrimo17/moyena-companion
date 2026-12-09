"""``scripts/check_movement_macos.py`` runs end to end under the offscreen
platform (--quick), and stays within the privacy rules it is meant to check.

On a Mac with the cocoa platform the script also checks focus; here (and in
any offscreen run) that one check reports SKIP and every other check must pass.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests.test_privacy import FORBIDDEN

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_movement_macos.py"
CHECKS = ("boundaries", "drag", "suppression", "focus", "expressions", "cleanup", "camera")
# Synthetic OS input, screen capture and Accessibility APIs: none may be used.
NOT_ALLOWED = (
    *FORBIDDEN,
    "CGEventPost",
    "CGEventCreate",
    "CGWarpMouseCursorPosition",
    "QCursor",
    "grabWindow",
    "CGWindowListCreateImage",
    "CGDisplayCreateImage",
    "ScreenCaptureKit",
    "AXUIElement",
    "AXIsProcessTrusted",
    "IOHIDCheckAccess",
    "IOHIDRequestAccess",
)


def test_quick_offscreen_run_passes() -> None:
    env = os.environ | {"QT_QPA_PLATFORM": "offscreen"}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--quick"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    out = proc.stdout
    assert proc.returncode == 0, out + proc.stderr
    assert out.rstrip().splitlines()[-1] == "RESULT: PASS"
    status = {}
    for line in out.splitlines():
        word, _, rest = line.partition(" ")
        if word in ("PASS", "FAIL", "SKIP"):
            status[rest.split(":", 1)[0]] = word
    assert set(status) == set(CHECKS), out
    # Only the focus check needs the real macOS window server.
    assert status.pop("focus") == "SKIP"
    assert set(status.values()) == {"PASS"}, out


def test_script_reads_no_identity_and_sends_no_input() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert [word for word in NOT_ALLOWED if word in text] == []
