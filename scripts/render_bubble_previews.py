"""Render the speech bubble at real desktop scale, for review.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/render_bubble_previews.py OUT_DIR
            [--scale 1|2] [--before] [--skin jelly_mochi] [--reference IMAGE]

Run once per device pixel ratio (``--scale 2`` sets ``QT_SCALE_FACTOR=2`` before
Qt starts, as a Retina screen would): every pixel in the output is the size it
would be on such a screen. Nothing is enlarged.

For each tone (greeting, check-in, break offer, acknowledgement) and each
bubble theme (light, dark) it writes one PNG with three panels side by side:
a plain light desktop, a dark desktop and a busy, colourful one. All three
backgrounds are drawn here (gradients and shapes from a fixed seed); nothing
is captured from any screen. Moyena (the real renderer and overlay, offscreen)
sits beside the bubble, which is placed by the real placement code. Only
Moyena's own windows are painted (``QWidget.grab()``). A contact sheet puts
every panel on one page. A placement sheet shows where the bubble goes with
Moyena at the left, the right, the top and in a corner of a small screen.

``--reference IMAGE`` (with ``--scale 2``) also writes a side-by-side sheet:
the Mochi Cloud row cropped from the owner's reference art next to ours,
three bubbles beside Moyena over a warm synthetic background, scaled to the
same width. It is only for comparing; the reference is never part of Moyena.

``--before`` renders the bubble as it is, with no tone or theme (for the
before/after comparison on an older checkout).
"""

from __future__ import annotations

import argparse
import os
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtWidgets import QApplication

import moyena.ui.overlay as overlay_module
from moyena.appearance.skins import skin_named
from moyena.character.movement import Point, Rect
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.ui import speech_bubble
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import SpeechBubble

PANEL = (600, 230)  # logical pixels per background panel
HEIGHT = 120  # the character's default window height (config.window.height)
BACKGROUNDS = ("light desktop", "dark desktop", "busy desktop")
# The Mochi Cloud row of the reference art (concept-2.png, 1536 x 1024).
REFERENCE_CROP = QRect(0, 0, 1536, 340)


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    tone: str  # BubbleTone member name
    text: str
    replies: tuple[tuple[str, str], ...]  # (Reply member name, label)


def _labels(*names: str) -> tuple[tuple[str, str], ...]:
    """The replies' labels as the app shows them (the catalogue's)."""
    return tuple((name, REPLY_LABELS[Reply[name]]) for name in names)


CASES = (
    Case("greeting", "GREETING", "Hi again! Nice to see you.", ()),
    Case(
        "check-in",
        "CHECK_IN",
        "Psst… 25 minutes already. Still at it?",
        _labels("STILL_WORKING", "JUST_BROWSING", "DONT_DISTURB"),
    ),
    Case(
        "break-offer",
        "BREAK",
        "A little breather? It's been an hour.",
        _labels("TAKE_BREAK", "REMIND_LATER", "SKIP"),
    ),
    Case("acknowledgement", "ACK", "Hehe, okay. I'll be right here.", ()),
)


def paint_background(p: QPainter, kind: str, w: int, h: int, seed: int = 5) -> None:
    """A synthetic desktop: never a capture of a real one."""
    if kind == "light desktop":
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor(226, 232, 240))
        g.setColorAt(1, QColor(203, 214, 228))
        p.fillRect(0, 0, w, h, g)
        return
    if kind == "warm desktop":  # soft peach, like the reference art's backdrop
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor(250, 232, 214))
        g.setColorAt(1, QColor(238, 214, 200))
        p.fillRect(0, 0, w, h, g)
        rng = random.Random(seed)
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(14):
            x, y, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(20, 70)
            rad = QRadialGradient(QPointF(x, y), r)
            rad.setColorAt(0, QColor(255, 246, 232, 150))
            rad.setColorAt(1, QColor(255, 246, 232, 0))
            p.setBrush(rad)
            p.drawEllipse(QPointF(x, y), r, r)
        return
    if kind == "dark desktop":
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor(28, 32, 46))
        g.setColorAt(1, QColor(14, 16, 24))
        p.fillRect(0, 0, w, h, g)
        return
    rng = random.Random(seed)
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0, QColor(250, 140, 60))
    g.setColorAt(0.45, QColor(220, 60, 140))
    g.setColorAt(1, QColor(40, 120, 220))
    p.fillRect(0, 0, w, h, g)
    p.setPen(Qt.PenStyle.NoPen)
    for _ in range(26):
        c = QColor.fromHsv(rng.randrange(360), rng.randrange(120, 255), rng.randrange(90, 255))
        c.setAlpha(rng.randrange(120, 230))
        r = rng.uniform(10, 70)
        x, y = rng.uniform(-20, w), rng.uniform(-20, h)
        if rng.random() < 0.5:
            rad = QRadialGradient(QPointF(x, y), r)
            rad.setColorAt(0, c)
            rad.setColorAt(1, QColor(c.red(), c.green(), c.blue(), 0))
            p.setBrush(rad)
            p.drawEllipse(QPointF(x, y), r, r)
        else:
            p.setBrush(c)
            p.drawRoundedRect(QRectF(x, y, r * 2.2, r * 0.7), 6, 6)
    # Text-like bars, as on a busy window behind the bubble.
    for _ in range(18):
        c = QColor(255, 255, 255, 200) if rng.random() < 0.5 else QColor(10, 10, 20, 190)
        p.setBrush(c)
        x, y = rng.uniform(0, w - 60), rng.uniform(0, h)
        p.drawRoundedRect(QRectF(x, y, rng.uniform(30, 140), 5), 2, 2)


class Stage:
    """Moyena's overlay (offscreen) and a bubble, at real scale."""

    def __init__(self, skin: str, *, before: bool) -> None:
        self.before = before
        w, h = PANEL
        self.area = Rect(0, 0, w, h)
        overlay_module.available_areas = lambda: [self.area]
        overlay_module.primary_area = lambda: self.area
        bus = EventBus()
        model = CharacterModel(bus, clock=lambda: 1000.0, ambient=False, seed=3)
        self.renderer = CharacterRenderer()
        self.renderer.set_skin(skin_named(skin))
        self.overlay = OverlayWindow(model, self.renderer, height=HEIGHT, idle_fps=1, active_fps=1)
        self.overlay.place(Point(w - 175, h - HEIGHT - 16))
        self.overlay.show()
        kwargs: dict[str, Any] = {} if before else {"animate": False}
        self.bubble = SpeechBubble(**kwargs)
        for _ in range(3):
            QApplication.processEvents()

    def scene(self, area: Rect, at: Point) -> None:
        """Another screen size, with Moyena at ``at``."""
        self.area = area
        self.overlay.place(at)
        QApplication.processEvents()

    def anchor(self) -> Rect:
        o = self.overlay
        body = self.renderer.body_rect(o.width(), o.height())
        return Rect(
            o.x() + round(body.x()),
            o.y() + round(body.y()),
            max(1, round(body.width())),
            max(1, round(body.height())),
        )

    def click_area(self) -> Rect:
        """Where Moyena takes clicks (body and hop room), as the app passes it."""
        o = self.overlay
        r = self.renderer.hit_rect(o.width(), o.height()).toAlignedRect()
        return Rect(o.x() + r.x(), o.y() + r.y(), r.width(), r.height())

    def show(self, case: Case, dark: bool) -> None:
        replies = [(Reply[r], label) for r, label in case.replies]
        kwargs: dict[str, Any] = {}
        if not self.before:
            # Looked up by name, so --before also runs on a checkout from
            # before the tones existed.
            kwargs["tone"] = getattr(speech_bubble, "BubbleTone")[case.tone]  # noqa: B009
            self.bubble.set_dark(dark)
            if hasattr(self.renderer, "hit_rect"):  # not on an older checkout
                kwargs["clear"] = self.click_area()
        self.bubble.present(case.text, replies, anchor=self.anchor(), areas=[self.area], **kwargs)
        QApplication.processEvents()

    def panel(
        self,
        background: str,
        scale: float,
        hover: int | None = None,
        extra: tuple[SpeechBubble, ...] = (),
    ) -> QImage:
        w, h = self.area.width, self.area.height
        image = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32)
        image.setDevicePixelRatio(scale)
        p = QPainter(image)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_background(p, background, w, h)
            p.drawPixmap(QPoint(self.overlay.x(), self.overlay.y()), self.overlay.grab())
            if hover is not None and not self.before:
                self.bubble._hover = hover
            draw_window(p, self.bubble)
            if hover is not None and not self.before:
                self.bubble._hover = None
            for b in extra:
                draw_window(p, b)
        finally:
            p.end()
        return image


def draw_window(p: QPainter, window: SpeechBubble) -> None:
    """The bubble's window as the screen shows it: only inside its mask
    (``grab`` alone would include the faint glow past it)."""
    p.save()
    mask = window.mask()
    if not mask.isEmpty():
        p.setClipRegion(mask.translated(window.pos()))
    p.drawPixmap(QPoint(window.x(), window.y()), window.grab())
    p.restore()


def row(images: list[QImage], scale: float, gap: int = 8) -> QImage:
    w = sum(round(i.width() / scale) for i in images) + gap * (len(images) - 1)
    h = max(round(i.height() / scale) for i in images)
    out = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32)
    out.setDevicePixelRatio(scale)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    x = 0
    for i in images:
        p.drawImage(QPoint(x, 0), i)
        x += round(i.width() / scale) + gap
    p.end()
    return out


def sheet(rows: list[tuple[str, QImage]], scale: float, title: str) -> QImage:
    label_h, gap, pad = 18, 10, 12
    w = max(round(i.width() / scale) for _, i in rows) + 2 * pad
    h = 30 + sum(label_h + round(i.height() / scale) + gap for _, i in rows) + pad
    out = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32)
    out.setDevicePixelRatio(scale)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    font = QFont()
    font.setPixelSize(13)
    p.setFont(font)
    p.setPen(QColor(60, 66, 80))
    p.drawText(QRectF(pad, 6, w, 20), title)
    font.setPixelSize(11)
    p.setFont(font)
    y = 30
    for label, image in rows:
        p.drawText(QRectF(pad, y, w, label_h), label)
        y += label_h
        p.drawImage(QPoint(pad, y), image)
        y += round(image.height() / scale) + gap
    p.end()
    return out


PLACEMENTS = (
    # (label, screen size, where Moyena's window is)
    ("right half of the screen: bubble on its left", (760, 260), (585, 124)),
    ("left half of the screen: bubble on its right", (760, 260), (40, 124)),
    ("narrow screen, no room beside: above", (470, 300), (175, 164)),
    ("narrow screen, at the top: below", (470, 300), (175, 0)),
)


def placement_sheet(stage: Stage, scale: float, tag: str) -> QImage:
    """Where the bubble goes, by the real placement code (check-in, light)."""
    rows: list[tuple[str, QImage]] = []
    for label, (w, h), (x, y) in PLACEMENTS:
        stage.scene(Rect(0, 0, w, h), Point(x, y))
        stage.show(CASES[1], False)
        rows.append((label, stage.panel("light desktop", scale)))
    return sheet(rows, scale, f"Where the bubble goes, actual size at {tag} (synthetic screens)")


def comparison(stage: Stage, reference: Path) -> QImage:
    """The Mochi Cloud row of the reference art over ours, at the same width.
    Ours: Moyena and three bubbles over a warm synthetic background, the
    first placed by the real placement code, the other two lined up after
    it as in the reference (their tails point at nothing)."""
    w, h = 1190, 240
    stage.scene(Rect(0, 0, w, h), Point(6, h - HEIGHT - 18))
    stage.show(CASES[1], False)
    extra: list[SpeechBubble] = []
    x = stage.bubble.x() + stage.bubble.width() - 8
    for case in (CASES[2], CASES[3]):
        b = SpeechBubble(animate=False)
        b.set_dark(False)
        replies = [(Reply[r], label) for r, label in case.replies]
        a = stage.anchor()
        fake = Rect(x - a.width - 2, a.y, a.width, a.height)  # an invisible "character"
        b.present(
            case.text,
            replies,
            anchor=fake,
            areas=[Rect(fake.x - 100, 0, 4000, h)],  # facing right, as in the reference
            tone=speech_bubble.BubbleTone[case.tone],
        )
        extra.append(b)
        x = b.x() + b.width() - 8
    ours = stage.panel("warm desktop", 2.0, extra=tuple(extra))
    for b in extra:
        b.close()
    ref = QImage(str(reference)).copy(REFERENCE_CROP)
    width = ref.width()
    ours.setDevicePixelRatio(1.0)
    # Only as wide as Moyena and the three bubbles (plus a margin), with the
    # reference's aspect, so both rows show the bubbles at a similar size.
    used = min(w, x + 8 + 24)
    crop_h = min(h, round(used * ref.height() / ref.width()))
    ours = ours.copy(QRect(0, 2 * (h - crop_h), 2 * used, 2 * crop_h))
    ours = ours.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    pad, label_h = 16, 30
    out = QImage(
        width + 2 * pad,
        ref.height() + ours.height() + 2 * label_h + 3 * pad,
        QImage.Format.Format_ARGB32,
    )
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    font = QFont()
    font.setPixelSize(20)
    p.setFont(font)
    p.setPen(QColor(60, 66, 80))
    y = pad
    p.drawText(QRectF(pad, y, width, label_h), "Reference: Mochi Cloud row of concept-2.png")
    y += label_h
    p.drawImage(QPoint(pad, y), ref)
    y += ref.height() + pad
    p.drawText(
        QRectF(pad, y, width, label_h),
        "Ours (Mochi Cloud v3): rendered at @2x by the app's own code "
        "(synthetic background), scaled to the same width",
    )
    y += label_h
    p.drawImage(QPoint(pad, y), ours)
    p.end()
    return out


def render(
    out: Path, scale: float, skin: str, *, before: bool, reference: Path | None = None
) -> list[str]:
    QApplication.instance() or QApplication(sys.argv[:1])
    out.mkdir(parents=True, exist_ok=True)
    stage = Stage(skin, before=before)
    tag = f"@{round(scale)}x"
    saved: list[str] = []
    rows: list[tuple[str, QImage]] = []
    themes = ("light",) if before else ("light", "dark")
    cases = CASES[:3] if before else CASES
    for case in cases:
        for theme in themes:
            stage.show(case, theme == "dark")
            panels = [stage.panel(bg, scale) for bg in BACKGROUNDS]
            image = row(panels, scale)
            stem = f"before-{case.name}" if before else f"{case.name}-{theme}"
            path = out / f"{stem}{tag}.png"
            image.save(str(path))
            saved.append(str(path))
            rows.append((f"{case.name} / {theme} bubble", image))
            size = f"{stage.bubble.width()}x{stage.bubble.height()}"
            print(f"{path.name}: bubble window {size} logical px")
    if not before:
        # Hover on the second chip of the check-in, light and dark, light desktop.
        hovers = []
        for theme in ("light", "dark"):
            stage.show(CASES[1], theme == "dark")
            hovers.append(stage.panel("light desktop", scale, hover=1))
            hovers.append(stage.panel("dark desktop", scale, hover=1))
        image = row(hovers, scale)
        path = out / f"check-in-hover{tag}.png"
        image.save(str(path))
        saved.append(str(path))
        rows.append(("check-in, hover on the second chip (light, dark bubble)", image))
    if not before:
        path = out / f"placement{tag}.png"
        placement_sheet(stage, scale, tag).save(str(path))
        saved.append(str(path))
        if reference is not None:
            path = out / "reference-vs-ours.png"
            comparison(stage, reference).save(str(path))
            saved.append(str(path))
        stage.scene(Rect(0, 0, *PANEL), Point(PANEL[0] - 175, PANEL[1] - HEIGHT - 16))
    name = "before-contact-sheet" if before else "contact-sheet"
    title = (
        f"Speech bubble {'before' if before else 'Mochi Cloud v3'}, actual size at {tag} "
        "(backgrounds: light, dark, busy; all synthetic)"
    )
    path = out / f"{name}{tag}.png"
    sheet(rows, scale, title).save(str(path))
    saved.append(str(path))
    stage.bubble.close()
    stage.overlay.shutdown()
    return saved


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path, help="output folder")
    ap.add_argument("--scale", type=int, default=1, choices=(1, 2), help="device pixel ratio")
    ap.add_argument("--before", action="store_true", help="the bubble as it is (no tones)")
    ap.add_argument("--skin", default="jelly_mochi")
    ap.add_argument("--reference", type=Path, help="the reference art, for a comparison sheet")
    args = ap.parse_args()
    if args.scale != 1 and "QT_SCALE_FACTOR" not in os.environ:
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    reference = args.reference if args.scale == 2 else None
    for path in render(
        args.out, float(args.scale), args.skin, before=args.before, reference=reference
    ):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
