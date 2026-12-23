"""The props of the ambient activities: a stub that draws nothing.

The artwork is made on its own branch and replaces this file; the signature
and the ids are the contract between the two. ``draw_prop`` is called twice a
frame, for the "back" layer before the body and the "front" layer after the
face, only while an activity with a prop is on screen.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter

PROP_IDS: frozenset[str] = frozenset(
    {
        "newspaper",
        "phone_chat",
        "handheld",
        "popcorn",
        "tea",
        "book",
        "headphones",
        "laptop",
        "ball",
        "bubbles",
        "plant",
        "nightcap",
        "paper_plane",
        "sketch",
        "telescope",
        "clock",
    }
)


def draw_prop(
    painter: QPainter,
    prop: str,
    *,
    body: QRectF,
    width: float,
    height: float,
    progress: float,
    t: float,
    mirrored: bool,
    look: float,
    layer: str,
) -> None:
    """Draw ``prop`` around the posed ``body``. The stub draws nothing."""
