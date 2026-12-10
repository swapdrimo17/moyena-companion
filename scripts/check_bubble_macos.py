"""Check on a Mac that the speech bubble never takes focus, even when clicked.

Usage:  uv run python scripts/check_bubble_macos.py [--seconds 20]

Phase 5C.1. Shows a real speech bubble with two reply buttons in the middle
of the screen (no character, camera, config folder or policy), then reads back from
the bubble's NSWindow, through the Objective-C runtime: whether it is an
NSPanel, whether its style mask has the non-activating-panel bit, its level
and hidesOnDeactivate. It also checks, as the overlay check does, that
showing it left the frontmost app alone (compared by process id only, never
by name), that Moyena is not the active app and that the bubble is not the
key window.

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
    args = parser.parse_args()
    if not IS_MACOS:
        print("This check needs macOS.")
        return 1
    before = frontmost_pid()
    qt = create_qt_app(sys.argv[:1])
    make_accessory_app()
    bubble = SpeechBubble()
    area = primary_area()
    anchor = Rect(area.x + area.width // 2, area.y + area.height // 2, 80, 70)
    replies = [(Reply.STILL_WORKING, "Still working"), (Reply.SKIP, "Skip")]
    bubble.present(
        "Click a button while typing elsewhere.", replies, anchor=anchor, areas=available_areas()
    )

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
        kept = before is not None and after == before and after != os.getpid()
        print(f"frontmost app unchanged: {kept}; focus: {focus}")
        result.append(
            kept and not any(focus.values()) and panel is not None and bool(panel["non-activating"])
        )
        bubble.close()
        qt.quit()

    QTimer.singleShot(round(args.seconds * 1000), check)
    qt.exec()
    ok = bool(result) and all(result)
    print("PASS (automatic checks; the typing check is yours)" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
