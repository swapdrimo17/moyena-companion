"""Check on a Mac that the character window stays over all apps, on every Space.

Usage:  uv run python scripts/check_overlay_macos.py

Shows the real character window (no camera, no config folder) for about two
seconds, then reads back from the NSWindow, through the Objective-C runtime,
the settings Moyena applies: collection behaviour, window level and
hidesOnDeactivate. Prints them next to the expected values.

Exit code 0 when they match, 1 otherwise (or when not run on macOS).

To check by eye as well, pass --seconds 30 and, while it runs, switch to a
full-screen app or another desktop Space: the character should stay visible.
"""

from __future__ import annotations

import argparse
import ctypes
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.ui.macos import (
    IS_MACOS,
    WINDOW_MODE_SETTINGS,
    _objc,
    make_accessory_app,
)
from moyena.ui.overlay import OverlayWindow, primary_area
from moyena.ui.renderer import CharacterRenderer


def read_window(win_id: int) -> dict[str, int | bool] | None:
    """collectionBehavior, level and hidesOnDeactivate of the view's NSWindow."""
    objc = _objc()
    if objc is None:
        return None
    window = objc.send0(win_id, objc.sel(b"window"))
    if not window:
        return None
    addr = ctypes.cast(objc.lib.objc_msgSend, ctypes.c_void_p).value
    if addr is None:
        return None
    vp = ctypes.c_void_p
    get_ulong = ctypes.CFUNCTYPE(ctypes.c_ulong, vp, vp)(addr)
    get_long = ctypes.CFUNCTYPE(ctypes.c_long, vp, vp)(addr)
    get_bool = ctypes.CFUNCTYPE(ctypes.c_bool, vp, vp)(addr)
    return {
        "collectionBehavior": int(get_ulong(window, objc.sel(b"collectionBehavior"))),
        "level": int(get_long(window, objc.sel(b"level"))),
        "hidesOnDeactivate": bool(get_bool(window, objc.sel(b"hidesOnDeactivate"))),
    }


def expected(mode: str) -> dict[str, int | bool]:
    behavior, level = WINDOW_MODE_SETTINGS[mode]
    return {"collectionBehavior": behavior, "level": level, "hidesOnDeactivate": False}


def report(label: str, values: dict[str, int | bool] | None, want: dict[str, int | bool]) -> bool:
    print(f"{label}:")
    if values is None:
        print("  could not read the NSWindow")
        return False
    ok = True
    for key, value in want.items():
        actual = values[key]
        match = actual == value
        ok = ok and match
        print(f"  {key:<20} {actual!s:<6} expected {value!s:<6} {'ok' if match else 'MISMATCH'}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the overlay's macOS window settings.")
    parser.add_argument("--seconds", type=float, default=2.0, help="how long to show the window")
    parser.add_argument(
        "--mode", choices=sorted(WINDOW_MODE_SETTINGS), default="always_visible", help="window mode"
    )
    args = parser.parse_args()
    if not IS_MACOS:
        print("This check needs macOS.")
        return 1

    qt = QApplication(sys.argv[:1])
    make_accessory_app()
    model = CharacterModel(EventBus(), ambient=False, seed=1)
    window = OverlayWindow(
        model, CharacterRenderer(), height=120, idle_fps=24, active_fps=60, window_mode=args.mode
    )
    want = expected(args.mode)
    area = primary_area()
    window.move(area.x + area.width // 2, area.y + area.height // 2)
    window.show()
    window.set_animating(True)
    report("Right after show (before Qt finished showing)", read_window(int(window.winId())), want)

    result: list[bool] = []

    def check() -> None:
        result.append(report(f"After {args.seconds:g} s", read_window(int(window.winId())), want))
        window.shutdown()
        qt.quit()

    QTimer.singleShot(round(args.seconds * 1000), check)
    qt.exec()
    ok = bool(result) and result[0]
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
