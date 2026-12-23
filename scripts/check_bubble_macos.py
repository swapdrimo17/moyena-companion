"""Check on a Mac that the speech bubble never takes focus, even when clicked.

Usage:  uv run python scripts/check_bubble_macos.py [--seconds 20] [--delay 5]

Phase 5C.1. Shows a real speech bubble with two reply buttons in the middle
of the screen (no character, camera, config folder or policy), then reads back from
the bubble's NSWindow, through the Objective-C runtime: whether it is an
NSPanel, whether its style mask has the non-activating-panel bit, its level
and hidesOnDeactivate. It also checks, as the overlay check does, that
showing it left the frontmost app alone (compared by process id only, never
by name), that Moyena is not the active app and that the bubble is not the
key window.

It launches the way the app does (``create_qt_app`` plus the launch focus
guard) and, like the app, shows the bubble only after launch (``--delay``,
5 s by default). The guard's outcome is printed: a hand-back at launch is
the guard working, not the bubble taking focus; focus taken while the
bubble shows is a failure.

Then the part only a person can do: while it runs, click into a text editor
and start typing, then click one of the bubble's buttons. Typing must carry
on in the editor without clicking it again. Each click is printed with the
focus state right after it. Exit code 0 when every automatic check passes.
"""

from __future__ import annotations

import argparse
import os
import sys

from check_overlay_macos import focus_state, frontmost_pid, read_window
from PySide6.QtCore import QTimer

from moyena.app import create_qt_app
from moyena.character.movement import Rect
from moyena.dialogue.feedback import Reply
from moyena.ui.macos import (
    IS_MACOS,
    NS_WINDOW_STYLE_MASK_NONACTIVATING_PANEL,
    LaunchFocusGuard,
    _objc,
    make_accessory_app,
)
from moyena.ui.overlay import available_areas, primary_area
from moyena.ui.speech_bubble import SpeechBubble


def panel_state(win_id: int) -> dict[str, bool | int] | None:
    objc = _objc()
    if objc is None or objc.get_ulong is None or objc.send_bool_ptr is None:
        return None
    window = objc.send0(win_id, objc.sel(b"window"))
    if not window:
        return None
    mask = int(objc.get_ulong(window, objc.sel(b"styleMask")))
    return {
        "is NSPanel": bool(
            objc.send_bool_ptr(window, objc.sel(b"isKindOfClass:"), objc.cls(b"NSPanel"))
        ),
        "non-activating": bool(mask & NS_WINDOW_STYLE_MASK_NONACTIVATING_PANEL),
        "styleMask": mask,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the speech bubble's focus behaviour.")
    parser.add_argument("--seconds", type=float, default=20.0, help="how long to show it")
    parser.add_argument(
        "--delay", type=float, default=5.0, help="seconds after launch before it shows"
    )
    args = parser.parse_args()
    if not IS_MACOS:
        print("This check needs macOS.")
        return 1
    before = frontmost_pid()
    qt = create_qt_app(sys.argv[:1])
    make_accessory_app()
    guard = LaunchFocusGuard()  # as MoyenaApp starts it
    guard.start(qt)
    bubble = SpeechBubble()
    area = primary_area()
    anchor = Rect(area.x + area.width // 2, area.y + area.height // 2, 80, 70)
    replies = [(Reply.STILL_WORKING, "Still at it"), (Reply.SKIP, "Not now")]
    shown_from: list[int | None] = []

    def show() -> None:
        shown_from.append(frontmost_pid())
        bubble.present(
            "Click a button while typing elsewhere.",
            replies,
            anchor=anchor,
            areas=available_areas(),
        )

    QTimer.singleShot(round(args.delay * 1000), show)

    def clicked(reply: object) -> None:
        print(f"clicked {getattr(reply, 'value', reply)}: {focus_state(int(bubble.winId()))}")

    bubble.replied.connect(clicked)
    bubble.closed.connect(lambda: clicked("text"))
    result: list[bool] = []

    def check() -> None:
        win = int(bubble.winId())
        panel = panel_state(win)
        print(f"NSWindow: {read_window(win)}")
        print(f"Panel: {panel}")
        after = frontmost_pid()
        focus = focus_state(win)
        at_show = shown_from[0] if shown_from else None
        kept = at_show is not None and after == at_show and after != os.getpid()
        print(f"launch guard: {guard.outcome or f'{guard.handbacks} hand-back(s)'}")
        print(f"frontmost at launch {before}, when shown {at_show}, at the end {after}")
        print(f"frontmost app unchanged while shown: {kept}; focus: {focus}")
        result.append(
            kept and not any(focus.values()) and panel is not None and bool(panel["non-activating"])
        )
        bubble.close()
        qt.quit()

    QTimer.singleShot(round((args.delay + args.seconds) * 1000), check)
    qt.exec()
    ok = bool(result) and all(result)
    print("PASS (automatic checks; the typing check is yours)" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
