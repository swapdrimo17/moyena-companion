"""Check on a Mac that the character window stays over all apps, on every Space.

Usage:  uv run python scripts/check_overlay_macos.py

Shows the real character window (no camera, no config folder) for about two
seconds, then reads back from the NSWindow, through the Objective-C runtime,
the settings Moyena applies: collection behaviour, window level and
hidesOnDeactivate. Prints them next to the expected values.

It also checks that showing and animating the window never takes focus: the
frontmost app (compared by process id only, never by name) is the same before
and after, Moyena is not the active app, and its window is not the key
window. And that the window sits inside one screen's available area (menu
bar and Dock excluded), on every connected display.

Exit code 0 when everything matches, 1 otherwise (or when not run on macOS).

To check by eye as well, pass --seconds 30 and, while it runs, switch to a
full-screen app or another desktop Space: the character should stay visible.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys

from PySide6.QtCore import QTimer

from moyena.app import create_qt_app
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.ui.macos import (
    FOREGROUND_TRANSFORM_VAR,
    IS_MACOS,
    WINDOW_MODE_SETTINGS,
    LaunchFocusGuard,
    _objc,
    make_accessory_app,
)
from moyena.ui.overlay import OverlayWindow, available_areas, primary_area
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


def frontmost_pid() -> int | None:
    """Process id of the frontmost app. Only the pid: no name or bundle id."""
    objc = _objc()
    if objc is None:
        return None
    ws = objc.send0(objc.cls(b"NSWorkspace"), objc.sel(b"sharedWorkspace"))
    front = objc.send0(ws, objc.sel(b"frontmostApplication"))
    return int(objc.send_int(front, objc.sel(b"processIdentifier"))) if front else None


def focus_state(win_id: int) -> dict[str, bool]:
    """Whether Moyena is the active app and its window the key window."""
    objc = _objc()
    assert objc is not None
    addr = ctypes.cast(objc.lib.objc_msgSend, ctypes.c_void_p).value
    assert addr is not None
    get_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(addr)
    ns_app = objc.send0(objc.cls(b"NSApplication"), objc.sel(b"sharedApplication"))
    window = objc.send0(win_id, objc.sel(b"window"))
    return {
        "app active": bool(get_bool(ns_app, objc.sel(b"isActive"))),
        "key window": bool(get_bool(window, objc.sel(b"isKeyWindow"))) if window else False,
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

    before = frontmost_pid()
    # The app's own launch path (MoyenaApp): create_qt_app tells Qt not to
    # activate Moyena; the guard hands focus back, and checks, should it
    # happen anyway. The check then confirms that nothing after launch
    # (showing, animating) takes focus either.
    preset = os.environ.get(FOREGROUND_TRANSFORM_VAR)
    qt = create_qt_app(sys.argv[:1])
    print(f"{FOREGROUND_TRANSFORM_VAR}={os.environ.get(FOREGROUND_TRANSFORM_VAR)!r}", end="")
    print(" (set by the user)" if preset is not None else " (set by create_qt_app)")
    make_accessory_app()
    guard = LaunchFocusGuard()
    guard.start(qt)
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
        after = frontmost_pid()
        focus = focus_state(int(window.winId()))
        kept = before is not None and after == before and after != os.getpid()
        print("Focus:")
        outcome = guard.outcome or f"no outcome yet, {guard.handbacks} hand-back(s)"
        print(f"  launch guard: {outcome}")
        print(f"  frontmost app unchanged {kept!s:<6} {'ok' if kept else 'MISMATCH'}")
        for key, value in focus.items():
            print(f"  {key:<23} {value!s:<6} {'ok' if not value else 'MISMATCH'}")
        g = window.frameGeometry()
        areas = available_areas()
        inside = any(
            a.x <= g.x() and a.y <= g.y() and g.right() < a.right and g.bottom() < a.bottom
            for a in areas
        )
        print(f"Screens: {len(areas)} connected")
        verdict = "ok" if inside else "MISMATCH"
        print(f"  inside one screen's available area {inside!s:<6} {verdict}")
        result.append(kept and not any(focus.values()) and inside)
        window.shutdown()
        qt.quit()

    QTimer.singleShot(round(args.seconds * 1000), check)
    qt.exec()
    ok = bool(result) and all(result)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
