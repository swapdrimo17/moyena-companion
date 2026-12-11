"""Shared stage for art directions B: Liquid jelly and Animated fantasy.

Exploration only (branch ``exp/art-dir-b``); nothing here is used by the app.

What it provides to the two direction modules:

* fonts: the bundled Nunito plus the OFL fonts in ``_fonts_b/`` (each with its
  OFL.txt), loaded into the application font database;
* the four kinds of bubble (greeting, check-in, break offer, acknowledgement)
  with the same lines and reply labels as the Mochi Cloud v3 previews;
* balanced line wrapping for short messages with an optional styled lead-in
  ("Psst…", "Hehe,");
* synthetic desktops (light, dark, busy, warm, dusk): gradients and shapes
  from a fixed seed, never a capture;
* Moyena herself (``jelly_mochi``, the app's own ``CharacterRenderer``) at the
  real window size, 102 x 120 logical px, beside the bubble;
* preview rows at 1x and 2x, a contact sheet, hero sheets;
* honest measurement: WCAG contrast of every text run against the pixels
  actually under it (bubble composited over each desktop, text left out), and
  cost (cold backdrop render, cached paint, pixmap memory, path elements).

A direction implements :class:`Design` (``build``) returning a
:class:`BubbleArt`.
"""

from __future__ import annotations

import math
import random
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

from moyena.appearance.expressions import FACES, Expression, apply_pose_eyes
from moyena.appearance.skins import skin_named
from moyena.character.pose import Pose
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.ui.renderer import CharacterRenderer

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FONT_DIR = HERE / "_fonts_b"
NUNITO = ROOT / "src" / "moyena" / "assets" / "fonts" / "Nunito-Variable.ttf"
OUT_ROOT = Path("/mnt/project-files/moyena-art/directions")

CHAR_W, CHAR_H = 102, 120  # the character's window (config.window.height, WIDTH_RATIO)
PANEL = (600, 230)  # one background panel, logical px (as the v3 previews)
BACKGROUNDS = ("light", "dark", "busy")
THEMES = ("light", "dark")


# -- the four kinds ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    text: str
    lead: str  # a short lead-in drawn in its own style ("" for none)
    replies: tuple[str, ...]
    expression: Expression


def _labels(*names: str) -> tuple[str, ...]:
    return tuple(REPLY_LABELS[Reply[n]] for n in names)


CASES = (
    Case("greeting", "Hi again! Nice to see you.", "Hi again!", (), Expression.HAPPY),
    Case(
        "check-in",
        "Psst… 25 minutes already. Still at it?",
        "Psst…",
        _labels("STILL_WORKING", "JUST_BROWSING", "DONT_DISTURB"),
        Expression.CURIOUS,
    ),
    Case(
        "break-offer",
        "A little breather? It's been an hour.",
        "A little breather?",
        _labels("TAKE_BREAK", "REMIND_LATER", "SKIP"),
        Expression.HAPPY,
    ),
    Case("acknowledgement", "Hehe, okay. I'll be right here.", "Hehe,", (), Expression.PLAYFUL),
)


# -- fonts ------------------------------------------------------------------------

_FAMILIES: dict[str, str] = {}


def load_fonts() -> dict[str, str]:
    """Register Nunito and every font under ``_fonts_b``; returns key -> family."""
    if _FAMILIES:
        return _FAMILIES
    files = {"nunito": NUNITO}
    for sub in sorted(FONT_DIR.iterdir()) if FONT_DIR.is_dir() else []:
        for f in sub.glob("*.ttf"):
            if (sub / "OFL.txt").is_file():  # only fonts that ship their licence
                files[sub.name] = f
    for key, f in files.items():
        fid = QFontDatabase.addApplicationFont(str(f))
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        if fams:
            _FAMILIES[key] = fams[0]
    return _FAMILIES


def font(key: str, px: float, weight: int = 500, spacing: float = 0.0) -> QFont:
    fam = load_fonts().get(key, "Nunito")
    f = QFont(fam)
    f.setPixelSize(round(px))
    # DemiBold, not Bold, as the app does: a Bold request makes Qt embolden
    # the variable font's default instance on top of the weight axis.
    f.setWeight(QFont.Weight.DemiBold)
    f.setVariableAxis(QFont.Tag("wght"), float(weight))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    f.setKerning(True)
    return f


# -- text layout ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Run:
    text: str
    font: QFont
    colour: QColor


@dataclass(slots=True)
class TextLine:
    runs: list[Run]
    width: float
    ascent: float
    descent: float


def _tokens(text: str, lead: str, body: QFont, lead_font: QFont) -> list[tuple[str, QFont]]:
    out: list[tuple[str, QFont]] = []
    rest = text
    if lead and text.startswith(lead):
        out += [(w, lead_font) for w in lead.split()]
        rest = text[len(lead) :]
    out += [(w, body) for w in rest.split()]
    return out


def _greedy(tokens: list[tuple[str, QFont]], width: float) -> list[list[tuple[str, QFont]]]:
    lines: list[list[tuple[str, QFont]]] = [[]]
    used = 0.0
    for word, f in tokens:
        fm = QFontMetricsF(f)
        w = fm.horizontalAdvance(word)
        sp = fm.horizontalAdvance(" ") if lines[-1] else 0.0
        if lines[-1] and used + sp + w > width:
            lines.append([])
            used, sp = 0.0, 0.0
        lines[-1].append((word, f))
        used += sp + w
    return lines


def _line_width(line: list[tuple[str, QFont]]) -> float:
    total = 0.0
    for i, (word, f) in enumerate(line):
        fm = QFontMetricsF(f)
        total += fm.horizontalAdvance(word) + (fm.horizontalAdvance(" ") if i else 0.0)
    return total


def balanced_wrap(  # noqa: PLR0917
    text: str,
    lead: str,
    body: QFont,
    lead_font: QFont,
    max_width: float,
    colour: QColor,
    lead_colour: QColor,
    max_lines: int = 3,
) -> list[TextLine]:
    """Wrap like CSS ``text-wrap: balance``: the fewest lines that fit in
    ``max_width``, then the narrowest width that still needs no more lines,
    so the lines come out about equally long (no orphan word). A lead-in that
    fits on its own line breaks before the rest when that is no wider."""
    toks = _tokens(text, lead, body, lead_font)
    by_sentence = _sentence_lines(toks, max_width, max_lines)
    if by_sentence is not None:
        return _text_lines(by_sentence, lead, lead_font, colour, lead_colour)
    lines = _greedy(toks, max_width)
    n = min(len(lines), max_lines) if len(lines) <= max_lines else len(lines)
    lo = max(QFontMetricsF(f).horizontalAdvance(w) for w, f in toks)
    hi = max_width
    for _ in range(18):
        mid = (lo + hi) / 2.0
        if len(_greedy(toks, mid)) <= n:
            hi = mid
        else:
            lo = mid
    return _text_lines(_greedy(toks, hi + 0.5), lead, lead_font, colour, lead_colour)


def _sentence_lines(
    toks: list[tuple[str, QFont]], max_width: float, max_lines: int
) -> list[list[tuple[str, QFont]]] | None:
    """One sentence per line, when every sentence fits, there are at most
    ``max_lines`` of them and they are not too unequal: a break after "?",
    "!" or "." reads far better than a balanced break inside a phrase."""
    lines: list[list[tuple[str, QFont]]] = [[]]
    for i, (word, f) in enumerate(toks):
        lines[-1].append((word, f))
        # an ellipsis is a pause, not the end of a sentence
        if word[-1] in ".?!" and i < len(toks) - 1 and not word.endswith("..."):
            lines.append([])
    if not 2 <= len(lines) <= max_lines:
        return None
    widths = [_line_width(line) for line in lines]
    if max(widths) > max_width or max(widths) > 2.6 * min(widths):
        return None
    return lines


def _text_lines(
    lines: list[list[tuple[str, QFont]]],
    lead: str,
    lead_font: QFont,
    colour: QColor,
    lead_colour: QColor,
) -> list[TextLine]:
    out: list[TextLine] = []
    for line in lines:
        runs: list[Run] = []
        for i, (word, f) in enumerate(line):
            c = lead_colour if f is lead_font and lead else colour
            txt = (" " if i else "") + word
            if runs and runs[-1].font is f:
                runs[-1] = Run(runs[-1].text + txt, f, c)
            else:
                runs.append(Run(txt, f, c))
        fms = [QFontMetricsF(r.font) for r in runs]
        out.append(
            TextLine(
                runs,
                _line_width(line),
                max(fm.ascent() for fm in fms),
                max(fm.descent() for fm in fms),
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class TextRun:
    """A piece of text as drawn, for the contrast check."""

    rect: QRectF  # tight, in bubble coordinates
    colour: QColor
    label: str


def draw_lines(  # noqa: PLR0917
    p: QPainter | None,
    lines: Sequence[TextLine],
    x: float,
    y: float,
    leading: float,
    align: str = "left",
    box_w: float = 0.0,
) -> tuple[list[TextRun], float]:
    """Draw (or only measure, with ``p`` None) wrapped lines from the top-left
    ``(x, y)``. Returns the runs' tight rects and the block's height."""
    runs: list[TextRun] = []
    top = y
    for line in lines:
        lx = x + (box_w - line.width) / 2.0 if align == "center" else x
        base = y + line.ascent
        for r in line.runs:
            fm = QFontMetricsF(r.font)
            adv = fm.horizontalAdvance(r.text)
            if p is not None:
                p.setFont(r.font)
                p.setPen(r.colour)
                p.drawText(QPointF(lx, base), r.text)
            tight = fm.tightBoundingRect(r.text).translated(lx, base)
            runs.append(TextRun(tight, r.colour, r.text.strip()))
            lx += adv
        y += max(leading, line.ascent + line.descent)
    return runs, y - top


# -- the design interface ---------------------------------------------------------


@dataclass(slots=True)
class Cost:
    paths: int = 0  # QPainterPath elements built for the backdrop
    cached_images: int = 0
    notes: list[str] = field(default_factory=list)


class BubbleArt(Protocol):
    """One laid-out bubble (a kind, a theme) as a window would show it."""

    size: QSizeF  # logical window size
    anchor: QPointF  # the point of her silhouette the tail/bridge reaches for
    runs: list[TextRun]  # every text run, bubble coordinates
    cost: Cost

    def silhouette(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Signed distance of the bubble's own shape (no tail, bridge, aura
        or motes), logical px, for the proportion check."""
        ...

    def render_backdrop(self, dpr: float) -> QImage:
        """The cached layer: everything that does not change while shown."""
        ...

    def paint(
        self, p: QPainter, dpr: float, *, hover: int | None = None, text: bool = True
    ) -> None:
        """A paint event: the cached backdrop plus text and buttons."""
        ...


class Design(Protocol):
    name: str
    title: str

    def build(self, case: Case, dark: bool) -> BubbleArt: ...


# -- backgrounds ------------------------------------------------------------------


def paint_background(  # noqa: PLR0915 (five synthetic desktops)
    p: QPainter, kind: str, w: float, h: float, seed: int = 5
) -> None:
    """A synthetic desktop: never a capture of a real one."""
    rng = random.Random(seed)
    p.setPen(Qt.PenStyle.NoPen)
    if kind == "light":
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor(232, 236, 242))
        g.setColorAt(1, QColor(205, 214, 228))
        p.fillRect(QRectF(0, 0, w, h), g)
        return
    if kind == "dark":
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor(30, 33, 46))
        g.setColorAt(1, QColor(13, 15, 22))
        p.fillRect(QRectF(0, 0, w, h), g)
        return
    if kind in ("warm", "dusk"):
        g = QLinearGradient(0, 0, w * 0.3, h)
        if kind == "warm":
            g.setColorAt(0, QColor(251, 236, 220))
            g.setColorAt(1, QColor(236, 214, 204))
            blot = QColor(255, 248, 236, 150)
        else:
            g.setColorAt(0, QColor(92, 86, 150))
            g.setColorAt(0.6, QColor(150, 120, 170))
            g.setColorAt(1, QColor(214, 160, 160))
            blot = QColor(255, 220, 240, 70)
        p.fillRect(QRectF(0, 0, w, h), g)
        for _ in range(int(w * h / 9000)):
            x, y, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(20, 80)
            rad = QRadialGradient(QPointF(x, y), r)
            rad.setColorAt(0, blot)
            rad.setColorAt(1, QColor(blot.red(), blot.green(), blot.blue(), 0))
            p.setBrush(rad)
            p.drawEllipse(QPointF(x, y), r, r)
        return
    # busy: saturated gradient, blobs, cards and "text" bars
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0, QColor(250, 140, 60))
    g.setColorAt(0.45, QColor(220, 60, 140))
    g.setColorAt(1, QColor(40, 120, 220))
    p.fillRect(QRectF(0, 0, w, h), g)
    for _ in range(int(26 * w * h / 138000) + 4):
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
    for _ in range(int(18 * w * h / 138000) + 4):
        c = QColor(255, 255, 255, 210) if rng.random() < 0.5 else QColor(10, 10, 20, 200)
        p.setBrush(c)
        x, y = rng.uniform(0, w - 60), rng.uniform(0, h)
        p.drawRoundedRect(QRectF(x, y, rng.uniform(30, 140), 5), 2, 2)


# -- the character ----------------------------------------------------------------

_RENDERER: CharacterRenderer | None = None


def renderer() -> CharacterRenderer:
    global _RENDERER  # noqa: PLW0603
    if _RENDERER is None:
        _RENDERER = CharacterRenderer(skin_named("jelly_mochi"))
    return _RENDERER


def body_rect() -> QRectF:
    """jelly_mochi's body at rest, in its window's coordinates."""
    return renderer().body_rect(CHAR_W, CHAR_H)


def paint_character(p: QPainter, x: float, y: float, expression: Expression, look: float) -> None:
    p.save()
    p.translate(x, y)
    pose = Pose(lift=0.0, squash=1.0, eyes="open", look=look)
    face = apply_pose_eyes(FACES[expression], "open", expression)
    renderer().draw(p, CHAR_W, CHAR_H, pose, face)
    p.restore()


# -- composition ------------------------------------------------------------------

EDGE_IN = 2.2  # her silhouette at 40 % height is this far inside her body box


@dataclass(frozen=True, slots=True)
class Placed:
    char: QPointF  # the character window's top-left
    bubble: QPointF  # the bubble window's top-left


def place(art: BubbleArt, panel_w: float, panel_h: float, char_x: float | None = None) -> Placed:
    """Moyena near the panel's right edge, the bubble to her left with its
    tip at her body's edge, a third of the way down the body (level with
    her eyes), as the app's placement puts it (beside, facing the middle)."""
    cx = panel_w - CHAR_W - 60 if char_x is None else char_x
    cy = panel_h - CHAR_H - 14
    body = body_rect().translated(cx, cy)
    tip = QPointF(body.left() + EDGE_IN, body.top() + body.height() * 0.40)
    bx = tip.x() - art.anchor.x()
    by = tip.y() - art.anchor.y()
    # keep the bubble on the panel (the app's placement would move it)
    by = min(max(by, 4.0), panel_h - art.size.height() - 2)
    return Placed(QPointF(cx, cy), QPointF(bx, by))


def compose(
    art: BubbleArt,
    case: Case,
    bg: str,
    dpr: float,
    *,
    size: tuple[int, int] = PANEL,
    hover: int | None = None,
    text: bool = True,
    character: bool = True,
) -> QImage:
    w, h = size
    img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    pl = place(art, w, h)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        paint_background(p, bg, w, h)
        if character:
            paint_character(p, pl.char.x(), pl.char.y(), case.expression, -0.7)
        p.translate(pl.bubble)
        art.paint(p, dpr, hover=hover, text=text)
    finally:
        p.end()
    return img


def row(images: Sequence[QImage], dpr: float, gap: int = 8) -> QImage:
    w = sum(round(i.width() / dpr) for i in images) + gap * (len(images) - 1)
    h = max(round(i.height() / dpr) for i in images)
    out = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(dpr)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    x = 0
    for i in images:
        p.drawImage(QPointF(x, 0), i)
        x += round(i.width() / dpr) + gap
    p.end()
    return out


def sheet(rows: Sequence[tuple[str, QImage]], dpr: float, title: str) -> QImage:
    label_h, gap, pad = 18, 10, 12
    w = max(round(i.width() / dpr) for _, i in rows) + 2 * pad
    h = 32 + sum(label_h + round(i.height() / dpr) + gap for _, i in rows) + pad
    out = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(dpr)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setFont(font("nunito", 14, 700))
    p.setPen(QColor(50, 56, 70))
    p.drawText(QRectF(pad, 6, w, 22), title)
    p.setFont(font("nunito", 11, 600))
    y = 32
    for label, image in rows:
        p.drawText(QRectF(pad, y, w, label_h), label)
        y += label_h
        p.drawImage(QPointF(pad, y), image)
        y += round(image.height() / dpr) + gap
    p.end()
    return out


# -- measurement ------------------------------------------------------------------


def _lin(c: np.ndarray) -> np.ndarray:
    c = c / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def luminance(rgb: np.ndarray) -> np.ndarray:
    lin = _lin(rgb.astype(np.float64))
    return 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]


def contrast(l1: np.ndarray | float, l2: np.ndarray | float) -> np.ndarray:
    a, b = np.maximum(l1, l2), np.minimum(l1, l2)
    return np.asarray((a + 0.05) / (b + 0.05))


def image_rgb(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return buf[:, : w * 3].reshape(h, w, 3).copy()


@dataclass(frozen=True, slots=True)
class ContrastRow:
    case: str
    theme: str
    bg: str
    label: str
    minimum: float  # the worst pixel under the text's tight box
    p05: float  # 5th percentile


def measure_contrast(design: Design, dpr: float = 1.0) -> list[ContrastRow]:
    """For every kind x theme x desktop: composite the bubble *without its
    text* over the desktop, then compare each text colour with every pixel
    under that run's tight box. The minimum is what we report."""
    out: list[ContrastRow] = []
    for case in CASES:
        for theme in THEMES:
            art = design.build(case, theme == "dark")
            for bg in BACKGROUNDS:
                img = compose(art, case, bg, dpr, text=False, character=False)
                rgb = image_rgb(img)
                pl = place(art, *PANEL)
                for run in art.runs:
                    r = run.rect.translated(pl.bubble)
                    x0, y0 = math.floor(r.left() * dpr), math.floor(r.top() * dpr)
                    x1, y1 = math.ceil(r.right() * dpr), math.ceil(r.bottom() * dpr)
                    patch = rgb[max(0, y0) : y1, max(0, x0) : x1]
                    if patch.size == 0:
                        continue
                    lum = luminance(patch)
                    tc = run.colour
                    tl = float(luminance(np.array([[tc.red(), tc.green(), tc.blue()]]))[0])
                    cr = contrast(lum, tl)
                    out.append(
                        ContrastRow(
                            case.name,
                            theme,
                            bg,
                            run.label,
                            float(cr.min()),
                            float(np.percentile(cr, 5)),
                        )
                    )
    return out


@dataclass(frozen=True, slots=True)
class CostRow:
    case: str
    theme: str
    size: str
    cold_1x_ms: float
    cold_2x_ms: float
    paint_1x_ms: float
    paint_2x_ms: float
    mem_1x_kb: float
    mem_2x_kb: float
    paths: int
    images: int


def _time(fn: Callable[[], object], n: int) -> float:
    ts = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        ts.append(time.perf_counter() - t0)
    return statistics.median(ts) * 1000.0


def measure_cost(design: Design, repeats: int = 7, paints: int = 40) -> list[CostRow]:
    out: list[CostRow] = []
    for case in CASES:
        for theme in THEMES:
            dark = theme == "dark"
            cold = {}
            paint = {}
            mem = {}
            art = design.build(case, dark)
            for dpr in (1.0, 2.0):
                # cold: lay out the bubble and render its cached backdrop

                def cold_once(d: float = dpr, c: Case = case, k: bool = dark) -> QImage:
                    return design.build(c, k).render_backdrop(d)

                cold[dpr] = _time(cold_once, repeats)
                bd = art.render_backdrop(dpr)
                mem[dpr] = bd.sizeInBytes() / 1024.0
                target = QImage(bd.width(), bd.height(), QImage.Format.Format_ARGB32_Premultiplied)
                target.setDevicePixelRatio(dpr)

                def one(t: QImage = target, d: float = dpr, a: BubbleArt = art) -> None:
                    t.fill(Qt.GlobalColor.transparent)
                    q = QPainter(t)
                    q.setRenderHint(QPainter.RenderHint.Antialiasing)
                    a.paint(q, d)
                    q.end()

                one()  # warm the cache
                paint[dpr] = _time(one, paints)
            out.append(
                CostRow(
                    case.name,
                    theme,
                    f"{art.size.width():.0f}x{art.size.height():.0f}",
                    cold[1.0],
                    cold[2.0],
                    paint[1.0],
                    paint[2.0],
                    mem[1.0],
                    mem[2.0],
                    art.cost.paths,
                    art.cost.cached_images,
                )
            )
    return out


def path_elements(*paths: QPainterPath) -> int:
    return sum(p.elementCount() for p in paths)


def app() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication(["art-b"])


# -- outputs ----------------------------------------------------------------------


def render_all(
    design: Design, out: Path, hero: Callable[[Path], list[str]] | None = None
) -> list[str]:
    """Every kind x theme row (three desktops) at 1x and 2x, a hover row, and
    a contact sheet per scale."""
    out.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    for dpr in (1.0, 2.0):
        tag = f"@{round(dpr)}x"
        rows: list[tuple[str, QImage]] = []
        for case in CASES:
            for theme in THEMES:
                art = design.build(case, theme == "dark")
                panels = [compose(art, case, bg, dpr) for bg in BACKGROUNDS]
                image = row(panels, dpr)
                path = out / f"{case.name}-{theme}{tag}.png"
                image.save(str(path))
                saved.append(str(path))
                size = f"{art.size.width():.0f}x{art.size.height():.0f}"
                rows.append((f"{case.name} / {theme} theme  (bubble window {size} px)", image))
        hovers = []
        for theme in THEMES:
            art = design.build(CASES[1], theme == "dark")
            hovers.append(
                compose(art, CASES[1], "light" if theme == "light" else "dark", dpr, hover=1)
            )
        image = row(hovers, dpr)
        path = out / f"check-in-hover{tag}.png"
        image.save(str(path))
        saved.append(str(path))
        rows.append(("check-in, pointer on the second answer (light theme, dark theme)", image))
        title = (
            f"{design.title}: actual size at {tag}; desktops light, dark, busy "
            "(all synthetic); Moyena (jelly_mochi) at her real 102 x 120 window"
        )
        path = out / f"contact-sheet{tag}.png"
        sheet(rows, dpr, title).save(str(path))
        saved.append(str(path))
    if hero is not None:
        saved += hero(out)
    return saved


HERO_CELL = (430, 210)


def hero(design: Design, out: Path, name: str = "hero") -> list[str]:
    """Four vignettes (one per kind) at 2x: light theme over a warm desktop,
    dark theme over a dusk one. Every bubble at its real size."""
    saved = []
    for theme, bg in (("light", "warm"), ("dark", "dusk")):
        dpr = 2.0
        arts = {c.name: design.build(c, theme == "dark") for c in CASES}
        cw = round(max(a.size.width() for a in arts.values()) + CHAR_W + 90)
        ch = round(max(HERO_CELL[1], max(a.size.height() for a in arts.values()) + 40))
        order = (CASES[0], CASES[3], CASES[1], CASES[2])  # small ones on top
        cells = [compose(arts[c.name], c, bg, dpr, size=(cw, ch)) for c in order]
        top, bottom = row(cells[:2], dpr, gap=0), row(cells[2:], dpr, gap=0)
        w, h = round(top.width() / dpr), round(top.height() / dpr) * 2
        img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        p = QPainter(img)
        p.drawImage(QPointF(0, 0), top)
        p.drawImage(QPointF(0, h / 2), bottom)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(font("nunito", 12, 700))
        tag = QRectF(10, 8, 0, 0)
        label = f"{design.title} · {theme} theme · actual size @2x"
        fm = QFontMetricsF(p.font())
        tag.setWidth(fm.horizontalAdvance(label) + 16)
        tag.setHeight(22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 170) if theme == "light" else QColor(20, 18, 40, 170))
        p.drawRoundedRect(tag, 11, 11)
        p.setPen(QColor(60, 50, 50) if theme == "light" else QColor(240, 234, 255))
        p.drawText(tag, Qt.AlignmentFlag.AlignCenter, label)
        p.end()
        path = out / f"{name}-{theme}@2x.png"
        img.save(str(path))
        saved.append(str(path))
    return saved


@dataclass(frozen=True, slots=True)
class Proportion:
    case: str
    width: float
    height: float
    w_ratio: float  # bubble width / body width
    h_ratio: float
    box_area_ratio: float  # bounding boxes, as the v3 critique measures
    ink_area_ratio: float  # drawn areas


def proportions(design: Design) -> list[Proportion]:
    """The bubble's own shape against jelly_mochi's body (86 x 77 at rest).
    The v3 critique's budget: height <= 1.5x, box area <= 4.5x."""
    body = body_rect()
    out = []
    for case in CASES:
        art = design.build(case, False)
        xs = np.arange(math.ceil(art.size.width()), dtype=np.float32) + 0.5
        ys = np.arange(math.ceil(art.size.height()), dtype=np.float32) + 0.5
        x, y = np.meshgrid(xs, ys)
        inside = art.silhouette(x, y) < 0
        rows, cols = np.where(inside.any(axis=1))[0], np.where(inside.any(axis=0))[0]
        w = float(cols[-1] - cols[0] + 1)
        h = float(rows[-1] - rows[0] + 1)
        # her body's drawn area: the mochi silhouette, about 0.77 of its box
        body_ink = body.width() * body.height() * 0.77
        out.append(
            Proportion(
                case.name,
                w,
                h,
                w / body.width(),
                h / body.height(),
                w * h / (body.width() * body.height()),
                float(inside.sum()) / body_ink,
            )
        )
    return out
