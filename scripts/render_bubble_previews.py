"""Render the speech bubble at real desktop scale, for review.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/render_bubble_previews.py OUT_DIR
            [--scale 1|2] [--skin jelly_mochi] [--motion] [--fps 60]
            [--reference CONCEPT.png]

Run once per device pixel ratio (``--scale 2`` sets ``QT_SCALE_FACTOR=2`` before
Qt starts, as a Retina screen would): every pixel in the output is the size it
would be on such a screen. Nothing is enlarged.

For each kind (greeting, check-in, break offer, acknowledgement) and each
bubble theme (light, dark) it writes one PNG with three panels side by side:
a plain light desktop, a dark desktop and a busy, colourful one. All three
backgrounds are drawn here (gradients and shapes from a fixed seed); nothing
is captured from any screen. Moyena (the real renderer and overlay, offscreen)
sits beside the bubble, which is placed by the real placement code with her
real click area kept clear. Only Moyena's own windows are painted
(``QWidget.grab()``), the bubble inside its window mask. Also: a hover and
press sheet (the pointer on an answer; a pressed answer, squashed and
ringed in ink; the Reduce Motion press, colour only), a placement sheet
(the bubble on all four sides), a contact sheet, a sheet with the approved
concept above the bubble as built (``--reference``), and ``metrics.json``
(sizes, proportions against Moyena's body, the worst text contrast over
each desktop, the cold build and paint times, the cache's memory and how
often following Moyena repaints).

``--motion`` instead records one clip per motion variant (normal, calm,
reduced): the check-in's entrance, a press on its first answer, the
acknowledgement taking over, and its exit, at ``--fps`` frames a second on
a virtual clock (MP4 through ffmpeg if it is installed, else PNG frames).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

import moyena.ui.overlay as overlay_module
from moyena.appearance.skins import skin_named
from moyena.character.movement import Point, Rect
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.dialogue.catalogue import Durations, reply_label
from moyena.dialogue.feedback import Reply
from moyena.ui import bubble_motion as bm
from moyena.ui.bubble_art import (
    HEAD_R,
    HEAD_R_LEAST,
    PIC_R,
    page_shape,
    paint_picture,
    paper_for,
    silhouette,
)
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import BubbleTone, SpeechBubble

PANEL = (700, 230)  # logical pixels per background panel
HEIGHT = 120  # the character's default window height (config.window.height)
BACKGROUNDS = ("light desktop", "dark desktop", "busy desktop")


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    tone: BubbleTone
    text: str
    lead: str
    replies: tuple[tuple[Reply, str], ...]


def _labels(*names: str) -> tuple[tuple[Reply, str], ...]:
    """The replies' labels as the app shows them (the catalogue's)."""
    return tuple((Reply[name], reply_label(Reply[name], Durations())) for name in names)


CASES = (
    Case("greeting", BubbleTone.GREETING, "Hi again! Nice to see you.", "Hi again!", ()),
    Case(
        "check-in",
        BubbleTone.CHECK_IN,
        "Psst… 25 minutes already. Still at it?",
        "Psst…",
        _labels("STILL_WORKING", "JUST_BROWSING", "NOT_NOW"),
    ),
    Case(
        "break-offer",
        BubbleTone.BREAK,
        "A little breather? It's been an hour.",
        "A little breather?",
        _labels("TAKE_BREAK", "REMIND_LATER", "SKIP"),
    ),
    Case("acknowledgement", BubbleTone.ACK, "Hehe, okay. I'll be right here.", "Hehe,", ()),
)


# Plain backdrops: (diagonal?, gradient stops).
PLAIN_BACKDROPS = {
    "light desktop": (True, ((0, (226, 232, 240)), (1, (203, 214, 228)))),
    "warm desktop": (True, ((0, (250, 232, 214)), (1, (238, 214, 200)))),
    # The approved concept's own backdrop, roughly.
    "concept light": (False, ((0, (238, 230, 246)), (0.6, (246, 236, 226)), (1, (214, 230, 196)))),
    "dark desktop": (True, ((0, (28, 32, 46)), (1, (14, 16, 24)))),
}


def paint_background(p: QPainter, kind: str, w: int, h: int, seed: int = 5) -> None:
    """A synthetic desktop: never a capture of a real one."""
    if kind in PLAIN_BACKDROPS:
        diagonal, stops = PLAIN_BACKDROPS[kind]
        g = QLinearGradient(0, 0, w if diagonal else 0, h)
        for at, rgb in stops:
            g.setColorAt(at, QColor(*rgb))
        p.fillRect(0, 0, w, h, g)
        if kind == "warm desktop":  # soft peach glows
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

    def __init__(self, skin: str) -> None:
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
        self.bubble = SpeechBubble(animate=False)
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

    def show(self, case: Case, dark: bool, bubble: SpeechBubble | None = None) -> None:
        b = bubble or self.bubble
        b.set_dark(dark)
        b.present(
            case.text,
            case.replies,
            anchor=self.anchor(),
            areas=[self.area],
            clear=self.click_area(),
            tone=case.tone,
            lead=case.lead,
        )
        QApplication.processEvents()

    def panel(
        self,
        background: str,
        scale: float,
        bubble: SpeechBubble | None = None,
        text: bool = True,
        character: bool = True,
    ) -> QImage:
        w, h = self.area.width, self.area.height
        image = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32)
        image.setDevicePixelRatio(scale)
        p = QPainter(image)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_background(p, background, w, h)
            if character:
                p.drawPixmap(QPoint(self.overlay.x(), self.overlay.y()), self.overlay.grab())
            draw_window(p, bubble or self.bubble, scale, text=text)
        finally:
            p.end()
        return image


def draw_window(p: QPainter, window: SpeechBubble, scale: float, *, text: bool = True) -> None:
    """The bubble's window as the screen shows it: only inside its mask."""
    if not window.isVisible():
        return
    p.save()
    try:
        mask = window.mask()
        if not mask.isEmpty():
            p.setClipRegion(mask.translated(window.pos()))
        p.translate(window.pos())
        window._paint_text = text
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        window.paint_into(p, scale)
    finally:
        window._paint_text = True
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
    ("right half of the screen", (760, 260), (585, 124)),
    ("left half of the screen", (760, 260), (40, 124)),
    ("narrow screen, no room beside", (440, 300), (170, 164)),
    ("narrow screen, at its top", (440, 300), (170, 0)),
)


def placement_sheet(stage: Stage, scale: float, tag: str) -> QImage:
    """Where the bubble goes, by the real placement code (light theme)."""
    rows: list[tuple[str, QImage]] = []
    for case in (CASES[1], CASES[0]):
        for label, (w, h), (x, y) in PLACEMENTS:
            stage.scene(Rect(0, 0, w, h), Point(x, y))
            stage.show(case, False)
            p = stage.bubble.placement
            where = p.side.name.lower() if p is not None else "?"
            rows.append((f"{case.name}: {label}: {where}", stage.panel("light desktop", scale)))
    stage.scene(Rect(0, 0, *PANEL), Point(PANEL[0] - 175, PANEL[1] - HEIGHT - 16))
    return sheet(rows, scale, f"Where the bubble goes, actual size at {tag} (synthetic screens)")


def press_sheet(stage: Stage, scale: float) -> QImage:
    """The answers: pointer on one, one pressed (squashed, glowing), and the
    Reduce Motion press (colour only); light and dark."""
    rows: list[tuple[str, QImage]] = []
    b = stage.bubble
    for theme in ("light", "dark"):
        bg = "light desktop" if theme == "light" else "dark desktop"
        panels = []
        stage.show(CASES[1], theme == "dark")
        b._hover = 1
        panels.append(stage.panel(bg, scale))
        b._hover = None
        b._pressed, b._press = 0, bm.press(bm.PRESS_MS, bm.Motion.NORMAL)
        panels.append(stage.panel(bg, scale))
        b._press = bm.press(bm.PRESS_MS + 110, bm.Motion.NORMAL)
        panels.append(stage.panel(bg, scale))
        b._pressed, b._press = 2, bm.press(20, bm.Motion.REDUCED)
        panels.append(stage.panel(bg, scale))
        b._pressed, b._press = None, bm.RELEASED
        rows.append(
            (
                f"{theme}: pointer on the 2nd answer | 1st pressed into the page (75 ms) | "
                "its release (185 ms, inked ring) | Reduce Motion press (colour only)",
                row(panels, scale),
            )
        )
    return sheet(rows, scale, "Answers (bookplates): hover, press, release")


def pictures_sheet(scale: float) -> QImage:
    """Each kind's picture at the sizes it is drawn (single page, chapter
    head, the smallest chapter head), on its page, at actual size; then the
    same pixels four times bigger, to judge them."""
    sizes = (PIC_R, HEAD_R, HEAD_R_LEAST)
    cell = 44
    w, h = cell * len(sizes) * len(BubbleTone) + 8, cell
    rows: list[tuple[str, QImage]] = []
    for dark in (False, True):
        img = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32)
        img.setDevicePixelRatio(scale)
        img.fill(paper_for(dark).page)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = 4.0
        for tone in BubbleTone:
            for r in sizes:
                paint_picture(p, tone, (x + cell / 2, cell / 2, r), dark)
                x += cell
        p.end()
        big = img.scaled(
            img.width() * 4, img.height() * 4, mode=Qt.TransformationMode.FastTransformation
        )
        big.setDevicePixelRatio(scale)
        rows.append((f"{'dark' if dark else 'light'} page: actual size", img))
        rows.append(("the same pixels x4 (nearest)", big))
    return sheet(rows, scale, "Pictures per kind at radius 16, 13.5 and 11 px")


REFERENCE_SCENES = (
    # (case, panel size, Moyena's window, backdrop, dark bubble)
    (1, (610, 210), (30, 70), "concept light", False),
    (0, (390, 210), (270, 70), "concept light", False),
    (3, (420, 210), (40, 70), "dark desktop", True),
    (2, (580, 210), (460, 70), "dark desktop", True),
)


def reference_sheet(stage: Stage, scale: float, concept: Path) -> QImage:
    """The approved concept (an exploration's hero image) above the same
    four scenes as the production bubble draws them, at the same size."""
    panels = []
    for index, (w, h), (x, y), bg, dark in REFERENCE_SCENES:
        stage.scene(Rect(0, 0, w, h), Point(x, y))
        stage.show(CASES[index], dark)
        panels.append(stage.panel(bg, scale))
    ours = _stack([row(panels[:2], scale, gap=0), row(panels[2:], scale, gap=0)], scale)
    stage.scene(Rect(0, 0, *PANEL), Point(PANEL[0] - 175, PANEL[1] - HEIGHT - 16))
    ref = QImage(str(concept))
    ref.setDevicePixelRatio(2.0 if scale == 2 else 1.0)
    if scale != 2:
        ref = ref.scaled(
            ref.width() // 2, ref.height() // 2, mode=Qt.TransformationMode.SmoothTransformation
        )
        ref.setDevicePixelRatio(1.0)
    rows = [
        ("Approved concept (exploration, synthetic scenes)", ref),
        ("Production bubble, the same scenes", ours),
    ]
    return sheet(rows, scale, "Reference vs. ours, actual size")


def _stack(images: list[QImage], scale: float) -> QImage:
    w = max(round(i.width() / scale) for i in images)
    h = sum(round(i.height() / scale) for i in images)
    out = QImage(round(w * scale), round(h * scale), QImage.Format.Format_ARGB32)
    out.setDevicePixelRatio(scale)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    y = 0
    for i in images:
        p.drawImage(QPoint(0, y), i)
        y += round(i.height() / scale)
    p.end()
    return out


# -- measurements ------------------------------------------------------------------------


def _luminance(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float64) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.asarray(0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2])


def _rgb(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return buf[:, : w * 3].reshape(h, w, 3).copy()


def contrast_rows(stage: Stage, scale: float) -> list[dict[str, Any]]:
    """For every kind x theme x desktop: the bubble without its text over
    the desktop, each text colour against every pixel under its run."""
    out = []
    for case in CASES:
        for theme in ("light", "dark"):
            stage.show(case, theme == "dark")
            runs = stage.bubble.text_runs()
            for bg in BACKGROUNDS:
                img = stage.panel(bg, scale, text=False, character=False)
                rgb = _rgb(img)
                pos = stage.bubble.pos()
                for run in runs:
                    r = run.rect.translated(pos.x(), pos.y())
                    x0, y0 = math.floor(r.left() * scale), math.floor(r.top() * scale)
                    x1, y1 = math.ceil(r.right() * scale), math.ceil(r.bottom() * scale)
                    patch = rgb[max(0, y0) : y1, max(0, x0) : x1]
                    if patch.size == 0:
                        continue
                    c = run.colour
                    lt = float(_luminance(np.array([[c.red(), c.green(), c.blue()]]))[0])
                    lum = _luminance(patch)
                    ratio = (np.maximum(lum, lt) + 0.05) / (np.minimum(lum, lt) + 0.05)
                    out.append(
                        {
                            "case": case.name,
                            "theme": theme,
                            "desktop": bg,
                            "text": run.text,
                            "min": round(float(ratio.min()), 2),
                        }
                    )
    return out


def proportions(stage: Stage) -> list[dict[str, Any]]:
    """The bubble as drawn without its tail (the page, the page beneath it
    and the bookmark) against Moyena's body at rest."""
    body = stage.anchor()
    out = []
    for case in CASES:
        stage.show(case, False)
        b = stage.bubble
        box = QRectF()
        for path in silhouette(b._plan):
            box = box.united(path.boundingRect())
        page = b.page_rect()
        body_area = body.width * body.height
        out.append(
            {
                "case": case.name,
                "drawn": [round(box.width(), 1), round(box.height(), 1)],
                "page": [round(page.width(), 1), round(page.height(), 1)],
                "window": [b.width(), b.height()],
                "body": [body.width, body.height],
                "w_ratio": round(box.width() / body.width, 2),
                "h_ratio": round(box.height() / body.height, 2),
                "page_h_ratio": round(page.height() / body.height, 2),
                "area_ratio": round(box.width() * box.height() / body_area, 2),
            }
        )
    return out


class _Paints(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.paints = 0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt API)
        if event.type() is QEvent.Type.Paint:
            self.paints += 1
        return False


def follow_paints() -> dict[str, int]:
    """How often following Moyena repaints the bubble: 200 pure moves (the
    window only moves: none), and 200 steps held at the screen's top while
    she bobs (only those where the tail slid)."""
    area = Rect(0, 24, 1280, 720)
    replies = CASES[1].replies
    out: dict[str, int] = {}

    def step(name: str, i: int) -> Rect:
        if name == "pure_moves":
            return Rect(300 + i, 400 + i % 7, 80, 70)
        return Rect(200, 28 + i % 80, 80, 70)  # held against the top: the tail slides

    for name in ("pure_moves", "held_at_top"):
        start = step(name, 0)
        b = SpeechBubble(animate=False)
        b.set_dark(False)
        b.present(CASES[1].text, replies, anchor=start, areas=[area], lead=CASES[1].lead)
        for _ in range(5):
            QApplication.processEvents()
        counter = _Paints()
        b.installEventFilter(counter)
        tails = 0
        for i in range(1, 201):
            before = b.tail()
            b.follow(step(name, i), [area])
            QApplication.processEvents()
            tails += b.tail() != before
        out[f"{name}_steps"] = 200
        out[f"{name}_paints"] = counter.paints
        out[f"{name}_tail_changes"] = tails
        b.close()
    return out


def _median_ms(fn: Callable[[], object], n: int) -> float:
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(times), 2)


def costs(stage: Stage, scale: float) -> list[dict[str, Any]]:
    """Cold: from ``present`` (layout, shapes, mask) to the first full
    paint (page, tail, answers, text) of a new bubble. Warm: a paint with
    everything cached. Memory: the cached page image and the window-sized
    backdrop."""
    from moyena.ui import speech_bubble  # noqa: PLC0415

    out = []
    for case in CASES:
        for theme in ("light", "dark"):

            def cold(c: Case = case, t: str = theme) -> None:
                speech_bubble._art_mask.cache_clear()
                page_shape.cache_clear()
                b = SpeechBubble(animate=False)
                stage.show(c, t == "dark", b)
                img = QImage(
                    round(b.width() * scale), round(b.height() * scale), QImage.Format.Format_ARGB32
                )
                img.setDevicePixelRatio(scale)
                p = QPainter(img)
                b.paint_into(p, scale)
                p.end()
                b.close()

            cold()
            cold_ms = _median_ms(cold, 5)
            stage.show(case, theme == "dark")
            b = stage.bubble
            img = QImage(
                round(b.width() * scale), round(b.height() * scale), QImage.Format.Format_ARGB32
            )
            img.setDevicePixelRatio(scale)

            def warm(b: SpeechBubble = b, img: QImage = img) -> None:
                p = QPainter(img)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                b.paint_into(p, scale)
                p.end()

            warm()
            out.append(
                {
                    "case": case.name,
                    "theme": theme,
                    "cold_ms": cold_ms,
                    "paint_ms": _median_ms(warm, 30),
                    "window": [b.width(), b.height()],
                    "page_kb": round(
                        b.body_size().width * b.body_size().height * scale * scale * 4 / 1024, 1
                    ),
                    "backdrop_kb": round(b.width() * b.height() * scale * scale * 4 / 1024, 1),
                }
            )
    return out


def render(out: Path, scale: float, skin: str, concept: Path | None = None) -> list[str]:
    QApplication.instance() or QApplication(sys.argv[:1])
    out.mkdir(parents=True, exist_ok=True)
    stage = Stage(skin)
    tag = f"@{round(scale)}x"
    saved: list[str] = []
    rows: list[tuple[str, QImage]] = []
    for case in CASES:
        for theme in ("light", "dark"):
            stage.show(case, theme == "dark")
            panels = [stage.panel(bg, scale) for bg in BACKGROUNDS]
            image = row(panels, scale)
            path = out / f"{case.name}-{theme}{tag}.png"
            image.save(str(path))
            saved.append(str(path))
            size = f"{stage.bubble.width()}x{stage.bubble.height()}"
            rows.append((f"{case.name} / {theme} bubble (window {size} px)", image))
    path = out / f"hover-press{tag}.png"
    press = press_sheet(stage, scale)
    press.save(str(path))
    saved.append(str(path))
    path = out / f"placement{tag}.png"
    placement_sheet(stage, scale, tag).save(str(path))
    saved.append(str(path))
    path = out / f"pictures{tag}.png"
    pictures_sheet(scale).save(str(path))
    saved.append(str(path))
    if concept is not None and concept.is_file():
        path = out / f"reference-vs-ours{tag}.png"
        reference_sheet(stage, scale, concept).save(str(path))
        saved.append(str(path))
    title = (
        f"Speech bubble, Illustrated storybook, actual size at {tag} "
        "(desktops: light, dark, busy; all synthetic; Moyena at her real size)"
    )
    path = out / f"contact-sheet{tag}.png"
    sheet(rows, scale, title).save(str(path))
    saved.append(str(path))
    contrast = contrast_rows(stage, scale)
    worst: dict[str, float] = {}
    for r in contrast:
        key = f"{r['theme']} bubble / {r['desktop']}"
        worst[key] = min(worst.get(key, 99.0), r["min"])
    metrics = {
        "scale": scale,
        "proportions": proportions(stage),
        "contrast_min": worst,
        "contrast": contrast,
        "cost": costs(stage, scale),
        "follow": follow_paints(),
    }
    path = out / f"metrics{tag}.json"
    path.write_text(json.dumps(metrics, indent=1), encoding="utf-8")
    saved.append(str(path))
    stage.bubble.close()
    stage.overlay.shutdown()
    return saved


# -- motion clips --------------------------------------------------------------------------


def _step(anim: QVariantAnimation, dt: float) -> None:
    """Advance a running (or paused) animation by ``dt`` ms on a virtual clock."""
    if anim.state() is QAbstractAnimation.State.Running:
        anim.pause()
    if anim.state() is not QAbstractAnimation.State.Paused:
        return
    t = anim.currentTime() + dt
    if t >= anim.duration():
        anim.resume()
        anim.setCurrentTime(anim.duration())
    else:
        anim.setCurrentTime(round(t))


def _press(bubble: SpeechBubble, at: QPointF) -> None:
    for kind in (QMouseEvent.Type.MouseButtonPress, QMouseEvent.Type.MouseButtonRelease):
        held = Qt.MouseButton.LeftButton
        buttons = held if kind is QMouseEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton
        event = QMouseEvent(kind, at, at, held, buttons, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(bubble, event)


def record_motion(  # noqa: PLR0912, PLR0915 (one linear recording script)
    out: Path, scale: float, skin: str, fps: int
) -> list[str]:
    """Entrance, a press, the acknowledgement taking over, its exit: one clip
    per motion variant, light and dark side by side, on a virtual clock."""
    QApplication.instance() or QApplication(sys.argv[:1])
    out.mkdir(parents=True, exist_ok=True)
    stage = Stage(skin)
    stage.bubble.close()
    saved = []
    variants = {"normal": (False, False), "calm": (True, False), "reduced": (False, True)}
    ack = Case("acknowledgement", BubbleTone.ACK, "Gotcha. I'll keep you company.", "", ())
    ffmpeg = shutil.which("ffmpeg")
    for name, (calm, reduced) in variants.items():
        bubbles = []
        for dark in (False, True):
            b = SpeechBubble(calm=calm, reduce_motion=reduced)
            b.set_dark(dark)
            b.replied.connect(lambda _r, b=b, dark=dark: stage.show(ack, dark, b))
            bubbles.append(b)
        dt = 1000.0 / fps
        frames: list[QImage] = []
        script = [(250.0, "show"), (1150.0, "press"), (2700.0, "dismiss"), (3300.0, "end")]
        t, k = 0.0, 0
        pressed_at: float | None = None
        while k < len(script):
            when, what = script[k]
            if t >= when:
                k += 1
                for b, dark in zip(bubbles, (False, True), strict=True):
                    if what == "show":
                        stage.show(CASES[1], dark, b)
                        b._anim.pause()
                    elif what == "press":
                        at = b.chip_center(Reply.STILL_WORKING)
                        if at is not None:
                            _press(b, at)
                            b._press_anim.pause()
                        pressed_at = t
                    elif what == "dismiss":
                        b.dismiss()
                        b._anim.pause()
                continue
            for b in bubbles:
                if pressed_at is not None and b._handoff.isActive() and t - pressed_at >= 200:
                    b._handoff.stop()
                    b._swap()
                    b._anim.pause()
                if b._entering or b._exiting or b._swapping:
                    was = b._anim.state()
                    _step(b._anim, dt)
                    if was is not QAbstractAnimation.State.Stopped and b._entering:
                        b._anim.pause()  # a new entrance started by the swap
                _step(b._press_anim, dt)
            panels = [
                stage.panel(bg, scale, bubble=b)
                for b, bg in zip(bubbles, ("light desktop", "dark desktop"), strict=True)
            ]
            frames.append(row(panels, scale))
            t += dt
        for b in bubbles:
            b.close()
        path = out / f"motion-{name}@{round(scale)}x.mp4"
        if ffmpeg is not None:
            first = frames[0]
            w, h = first.width(), first.height()
            cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"]
            cmd += ["-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libx264"]
            cmd += ["-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart", str(path)]
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
            assert proc.stdin is not None
            for f in frames:
                proc.stdin.write(_rgb(f).tobytes())
            proc.stdin.close()
            proc.wait()
            saved.append(str(path))
        else:
            folder = out / f"motion-{name}@{round(scale)}x"
            folder.mkdir(exist_ok=True)
            for i, f in enumerate(frames):
                f.save(str(folder / f"{i:04d}.png"))
            saved.append(str(folder))
        # A strip of every fourth frame of the first second, for a quick look.
        strip = row(frames[15 : 15 + 24 : 4], scale, gap=4)
        path = out / f"motion-{name}-strip@{round(scale)}x.png"
        strip.save(str(path))
        saved.append(str(path))
    stage.overlay.shutdown()
    return saved


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path, help="output folder")
    ap.add_argument("--scale", type=int, default=1, choices=(1, 2), help="device pixel ratio")
    ap.add_argument("--skin", default="jelly_mochi")
    ap.add_argument("--motion", action="store_true", help="record the motion clips instead")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--reference", type=Path, help="the approved concept, to compare with")
    args = ap.parse_args()
    if args.scale != 1 and "QT_SCALE_FACTOR" not in os.environ:
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    if args.motion:
        paths = record_motion(args.out, float(args.scale), args.skin, args.fps)
    else:
        paths = render(args.out, float(args.scale), args.skin, args.reference)
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
