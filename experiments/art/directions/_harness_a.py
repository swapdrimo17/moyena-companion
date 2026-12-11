"""Shared preview and measurement harness for art directions A (hand-drawn,
storybook). Experimental only: nothing here is used by the app.

A direction supplies a ``BubbleArt`` factory. The harness places the bubble
beside the real ``jelly_mochi`` character (``moyena.ui.renderer``, drawn
offscreen at its real 102 x 120 window size), over the same synthetic light,
dark and busy backgrounds as ``scripts/render_bubble_previews.py`` (imported
from that file, read-only), at 1x and 2x device pixel ratio, and writes:

* ``<kind>-<theme>@<n>x.png``: three panels (light, dark, busy desktop),
* ``check-in-hover@<n>x.png``, ``wrap-stress@<n>x.png``,
* ``contact-sheet@<n>x.png`` and ``hero@2x.png``,
* ``metrics.json``: WCAG contrast of every text run against every pixel
  behind it (rendered without the text), and the cost measurements.

Nothing is captured from a screen; everything is painted here.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import math
import random
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QPointF, QRectF, Qt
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

from moyena.appearance.expressions import Expression
from moyena.appearance.skins import skin_named
from moyena.core.events import CharacterState
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.ui.renderer import CharacterRenderer

REPO = Path(__file__).resolve().parents[3]
FONTS = REPO / "src" / "moyena" / "assets" / "fonts"

# -- the cases -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    kind: str  # greeting, check-in, break-offer, acknowledgement
    text: str
    replies: tuple[Reply, ...]
    expression: Expression

    @property
    def labels(self) -> list[str]:
        return [REPLY_LABELS[r] for r in self.replies]


_CHECK = (Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.DONT_DISTURB)
_BREAK = (Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP)

CASES = (
    Case("greeting", "Hi again! Nice to see you.", (), Expression.HAPPY),
    Case("check-in", "Psst… 25 minutes already. Still at it?", _CHECK, Expression.CURIOUS),
    Case("break-offer", "A little breather? It's been an hour.", _BREAK, Expression.CURIOUS),
    Case("acknowledgement", "Hehe, okay. I'll be right here.", (), Expression.HAPPY),
)
# The longest check-in line in the catalogue, to see how wrapping copes.
STRESS = Case(
    "check-in",
    "It's been 25 minutes. Still working, or just browsing?",
    _CHECK,
    Expression.CURIOUS,
)

# -- fonts -----------------------------------------------------------------------------

_loaded: dict[Path, str] = {}


def load_family(path: Path) -> str:
    """Register a bundled font file once; its family name."""
    if path not in _loaded:
        fid = QFontDatabase.addApplicationFont(str(path))
        families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        if not families:
            raise RuntimeError(f"font did not load: {path}")
        _loaded[path] = families[0]
    return _loaded[path]


def make_font(family: str, px: float, axes: dict[str, float] | None = None) -> QFont:
    f = QFont(family)
    f.setPixelSize(round(px))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    for tag, value in (axes or {}).items():
        t = QFont.Tag.fromString(tag)
        if t is not None:
            f.setVariableAxis(t, value)
    return f


def nunito(px: float, weight: float) -> QFont:
    return make_font(load_family(FONTS / "Nunito-Variable.ttf"), px, {"wght": weight})


# -- wrapping --------------------------------------------------------------------------

SENTENCE_END = ".?!…,"
COMFORTABLE = 230.0  # px: a line longer than this in a bubble is a long line


def wrap(text: str, measure: Callable[[str], float], max_width: float, max_lines: int) -> list[str]:
    """Break ``text`` into at most ``max_lines`` lines no wider than
    ``max_width``, choosing the break that keeps the lines most even and
    prefers to end a line at a sentence or clause end. No single-word last
    line unless it is the only option. Brute force: messages are short."""
    words = text.split()
    n = len(words)
    best: tuple[float, list[str]] | None = None
    for k in range(1, max_lines + 1):
        for breaks in _combinations(n, k):
            lines = [" ".join(words[a:b]) for a, b in breaks]
            widths = [measure(s) for s in lines]
            if max(widths) > max_width:
                continue
            cost = 0.0
            longest = max(widths)
            cost += sum((longest - w) ** 2 for w in widths[:-1]) * 0.02
            # A last line a lot shorter than the others reads like a widow.
            ends = [words[b - 1][-1] in SENTENCE_END for _, b in breaks[:-1]]
            if k > 1:
                # A last line a lot shorter than the others reads like a
                # widow, unless the line before ended a sentence.
                widow = max(0.0, longest * 0.55 - widths[-1]) ** 2 * 0.08
                cost += widow * (0.3 if ends[-1] else 1.0)
                if breaks[-1][1] - breaks[-1][0] == 1:
                    cost += 900.0
            for (_, b), end in zip(breaks[:-1], ends, strict=True):
                if end:
                    cost -= 260.0 if words[b - 1][-1] != "," else 120.0
                if words[b - 1].isdigit():  # keep "25 minutes" together
                    cost += 400.0
            cost += 140.0 * (k - 1)  # fewer lines if all else is equal
            cost += max(0.0, longest - COMFORTABLE) * 3.0  # long lines read slowly
            if best is None or cost < best[0]:
                best = (cost, lines)
    if best is None:  # nothing fits: allow another line (then give up)
        return wrap(text, measure, max_width, max_lines + 1) if max_lines < 5 else [text]
    return best[1]


def _combinations(n: int, k: int) -> list[list[tuple[int, int]]]:
    """All ways to cut ``n`` words into ``k`` non-empty consecutive runs."""
    if k == 1:
        return [[(0, n)]]
    out: list[list[tuple[int, int]]] = []

    def rec(start: int, left: int, acc: list[tuple[int, int]]) -> None:
        if left == 1:
            out.append([*acc, (start, n)])
            return
        for end in range(start + 1, n - left + 2):
            rec(end, left - 1, [*acc, (start, end)])

    rec(0, k, [])
    return out


# -- variable-width ink ----------------------------------------------------------------


def catmull_rom(path: QPainterPath, pts: Sequence[QPointF], closed: bool, start: bool) -> None:
    """Append a smooth curve through ``pts`` (Catmull-Rom as cubics)."""
    n = len(pts)
    if n < 2:
        return
    if start:
        path.moveTo(pts[0])
    else:
        path.lineTo(pts[0])
    last = n if closed else n - 1
    for i in range(last):
        p0 = pts[(i - 1) % n] if (closed or i > 0) else pts[i]
        p1 = pts[i % n]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n] if (closed or i + 2 < n) else p2
        c1 = p1 + (p2 - p0) / 6.0
        c2 = p2 - (p3 - p1) / 6.0
        path.cubicTo(c1, c2, p2)


def resample(pts: Sequence[QPointF], step: float) -> list[QPointF]:
    """Points along the polyline ``pts``, ``step`` apart (the last one kept)."""
    out = [pts[0]]
    carry = 0.0
    for a, b in itertools.pairwise(pts):
        seg = math.hypot(b.x() - a.x(), b.y() - a.y())
        if seg <= 0:
            continue
        d = step - carry
        while d <= seg:
            t = d / seg
            out.append(QPointF(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t))
            d += step
        carry = seg - (d - step)
    if math.hypot(out[-1].x() - pts[-1].x(), out[-1].y() - pts[-1].y()) > step * 0.3:
        out.append(pts[-1])
    return out


def normals(pts: Sequence[QPointF], closed: bool) -> list[QPointF]:
    n = len(pts)
    out = []
    for i in range(n):
        a = pts[(i - 1) % n] if (closed or i > 0) else pts[i]
        b = pts[(i + 1) % n] if (closed or i < n - 1) else pts[i]
        dx, dy = b.x() - a.x(), b.y() - a.y()
        d = math.hypot(dx, dy) or 1.0
        out.append(QPointF(dy / d, -dx / d))
    return out


def ink_stroke(pts: Sequence[QPointF], widths: Sequence[float]) -> QPainterPath:
    """An open stroke of varying width along ``pts`` as one filled outline
    (left edge out, a round cap, right edge back, a round cap): a pen line
    with pressure, drawn with ``fillPath``, never ``QPen``."""
    ns = normals(pts, closed=False)
    left = [p + n * (w / 2) for p, n, w in zip(pts, ns, widths, strict=True)]
    right = [p - n * (w / 2) for p, n, w in zip(pts, ns, widths, strict=True)]
    path = QPainterPath()
    catmull_rom(path, left, closed=False, start=True)
    _cap(path, pts[-1], ns[-1], widths[-1], ahead=_dir(pts[-2], pts[-1]))
    catmull_rom(path, right[::-1], closed=False, start=False)
    _cap(path, pts[0], -ns[0], widths[0], ahead=_dir(pts[1], pts[0]))
    path.closeSubpath()
    path.setFillRule(Qt.FillRule.WindingFill)
    return path


def _dir(a: QPointF, b: QPointF) -> QPointF:
    d = math.hypot(b.x() - a.x(), b.y() - a.y()) or 1.0
    return QPointF((b.x() - a.x()) / d, (b.y() - a.y()) / d)


def _cap(path: QPainterPath, at: QPointF, n: QPointF, w: float, ahead: QPointF) -> None:
    """A round cap from the left edge to the right one around ``at``."""
    r = w / 2
    k = 0.5523 * r
    a = at + n * r
    b = at - n * r
    tip = at + ahead * r
    path.cubicTo(a + ahead * k, tip + n * k, tip)
    path.cubicTo(tip - n * k, b + ahead * k, b)


def smooth_noise(seed: int, harmonics: int = 4) -> Callable[[float], float]:
    """A seeded periodic function of ``s`` in [0, 1) with values in about
    [-1, 1]: a few low sine harmonics with random phases. Stable: the same
    seed always gives the same function."""
    rng = random.Random(seed)
    terms = [
        (k, rng.uniform(0, 2 * math.pi), rng.uniform(0.4, 1.0) / k**0.7)
        for k in range(2, 2 + harmonics)
    ]
    norm = sum(a for _, _, a in terms) or 1.0

    def f(s: float) -> float:
        total: float = sum(a * math.sin(2 * math.pi * k * s + ph) for k, ph, a in terms)
        return total / norm

    return f


# -- the direction interface -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextRun:
    rect: QRectF  # logical px in the bubble window
    colour: QColor
    label: str


def ink_box(font: QFont, text: str, baseline: QPointF) -> QRectF:
    """The box the glyphs' ink covers (plus a pixel), for the contrast
    check: every pixel behind the letters is in it."""
    return QFontMetricsF(font).tightBoundingRect(text).translated(baseline).adjusted(-1, -1, 1, 1)


class BubbleArt(Protocol):
    """One bubble as a direction draws it. Logical px; the window is
    ``size``; ``tail_tip`` is where the tail ends (towards the character)."""

    size: QRectF
    body: QRectF  # the bubble's body (no tail), for the size ratios
    tail_tip: QPointF
    path_elements: int

    def backdrop(self, dpr: float) -> QImage: ...

    def paint(self, p: QPainter, hover: int | None = None, text: bool = True) -> None: ...

    def text_runs(self) -> list[TextRun]: ...


Factory = Callable[[Case, bool, str, float | None], BubbleArt]
# (case, dark, tail side "left"/"right", tail tip y or None) -> art

# -- the stage -------------------------------------------------------------------------

PANEL = (600, 230)
CHAR_H = 120
CHAR_W = round(CHAR_H * 0.85)
BACKGROUNDS = ("light desktop", "dark desktop", "busy desktop")


def _production_backgrounds() -> Callable[[QPainter, str, int, int], None]:
    path = REPO / "scripts" / "render_bubble_previews.py"
    spec = importlib.util.spec_from_file_location("_moyena_previews", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    fn: Callable[[QPainter, str, int, int], None] = mod.paint_background
    return fn


paint_background: Callable[[QPainter, str, int, int], None] = lambda *a: None  # noqa: E731


def paint_scene_background(p: QPainter, kind: str, w: int, h: int) -> None:
    if kind == "meadow":
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor(236, 226, 244))
        g.setColorAt(0.65, QColor(246, 228, 214))
        g.setColorAt(1, QColor(214, 226, 190))
        p.fillRect(0, 0, w, h, g)
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(9):
            x = (i * 157.0) % w
            r = 60 + (i * 37) % 70
            rad = QRadialGradient(QPointF(x, h * 0.35), r)
            rad.setColorAt(0, QColor(255, 250, 240, 110))
            rad.setColorAt(1, QColor(255, 250, 240, 0))
            p.setBrush(rad)
            p.drawEllipse(QPointF(x, h * 0.35), r, r)
        return
    paint_background(p, kind, w, h)


@dataclass
class Character:
    renderer: CharacterRenderer = field(default_factory=CharacterRenderer)

    def __post_init__(self) -> None:
        self.renderer.set_skin(skin_named("jelly_mochi"))

    def body(self, at: QPointF) -> QRectF:
        return self.renderer.body_rect(CHAR_W, CHAR_H).translated(at)

    def paint(self, p: QPainter, at: QPointF, expression: Expression) -> None:
        self.renderer.speech_expression = expression
        p.save()
        p.translate(at)
        # t far from 0: the idle pose's eyes are open (at 0 it starts a blink).
        self.renderer.paint(p, CHAR_W, CHAR_H, CharacterState.IDLE, t=1000.0)
        p.restore()


GAP = 3.0  # between the tail's tip and the character's body
LOOK_AT = 0.38  # the tail aims at this height of the body


def place(
    factory: Factory, case: Case, *, dark: bool, side: str, body: QRectF, area: QRectF
) -> tuple[BubbleArt, QPointF]:
    """The bubble beside the character, its tail pointing sideways at the
    body; kept inside ``area`` (the tail moves along the edge if it must)."""
    tip = QPointF(
        body.left() - GAP if side == "right" else body.right() + GAP,
        body.top() + body.height() * LOOK_AT,
    )
    art = factory(case, dark, side, None)
    top = tip.y() - art.tail_tip.y()
    h = art.size.height()
    clamped = min(max(top, area.top() + 4), area.bottom() - 4 - h)
    if abs(clamped - top) > 0.5:
        art = factory(case, dark, side, tip.y() - clamped)
    left = tip.x() - art.tail_tip.x()
    return art, QPointF(left, clamped)


def new_image(w: float, h: float, dpr: float) -> QImage:
    img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.GlobalColor.transparent)
    return img


CHAR_AT = QPointF(PANEL[0] - 175, PANEL[1] - CHAR_H - 16)


def panel(
    factory: Factory,
    case: Case,
    dark: bool,
    background: str,
    dpr: float,
    *,
    hover: int | None = None,
    text: bool = True,
    character: Character,
) -> tuple[QImage, BubbleArt, QPointF]:
    w, h = PANEL
    img = new_image(w, h, dpr)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    paint_scene_background(p, background, w, h)
    character.paint(p, CHAR_AT, case.expression)
    art, at = place(
        factory,
        case,
        dark=dark,
        side="right",
        body=character.body(CHAR_AT),
        area=QRectF(0, 0, w, h),
    )
    p.translate(at)
    art.paint(p, hover=hover, text=text)
    p.end()
    return img, art, at


def row(images: Sequence[QImage], dpr: float, gap: int = 8) -> QImage:
    w = sum(i.width() / dpr for i in images) + gap * (len(images) - 1)
    h = max(i.height() / dpr for i in images)
    out = new_image(w, h, dpr)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    x = 0.0
    for i in images:
        p.drawImage(QPointF(x, 0), i)
        x += i.width() / dpr + gap
    p.end()
    return out


def sheet(rows: Sequence[tuple[str, QImage]], dpr: float, title: str) -> QImage:
    label_h, gap, pad = 18, 10, 12
    w = max(i.width() / dpr for _, i in rows) + 2 * pad
    h = 30 + sum(label_h + i.height() / dpr + gap for _, i in rows) + pad
    out = new_image(w, h, dpr)
    out.fill(QColor(250, 250, 250))
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setFont(nunito(13, 700))
    p.setPen(QColor(60, 66, 80))
    p.drawText(QRectF(pad, 6, w, 20), title)
    p.setFont(nunito(11, 600))
    y = 30.0
    for label, image in rows:
        p.drawText(QRectF(pad, y, w, label_h), label)
        y += label_h
        p.drawImage(QPointF(pad, y), image)
        y += image.height() / dpr + gap
    p.end()
    return out


# -- contrast --------------------------------------------------------------------------


def luminance(c: QColor) -> float:
    def ch(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(c.redF()) + 0.7152 * ch(c.greenF()) + 0.0722 * ch(c.blueF())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def worst_contrast(image: QImage, rect: QRectF, colour: QColor, dpr: float) -> float:
    """The lowest contrast between ``colour`` and any pixel in ``rect``
    (logical px) of ``image``, which was rendered without the text."""
    worst = 99.0
    x0, y0 = math.floor(rect.left() * dpr), math.floor(rect.top() * dpr)
    x1, y1 = math.ceil(rect.right() * dpr), math.ceil(rect.bottom() * dpr)
    for y in range(max(0, y0), min(image.height(), y1)):
        for x in range(max(0, x0), min(image.width(), x1)):
            px = image.pixelColor(x, y)
            worst = min(worst, contrast(colour, px))
    return worst


def contrast_report(
    factory: Factory, character: Character, cases: Sequence[Case]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    states = [(c, None) for c in cases] + [(c, 1) for c in cases if c.replies]
    for case, hover in states:
        for dark in (False, True):
            for bg in BACKGROUNDS:
                img, art, at = panel(
                    factory, case, dark, bg, 1.0, hover=hover, text=False, character=character
                )
                img = img.convertToFormat(QImage.Format.Format_ARGB32)
                for run in art.text_runs():
                    r = run.rect.translated(at)
                    out.append(
                        {
                            "kind": case.kind,
                            "theme": "dark" if dark else "light",
                            "background": bg,
                            "run": run.label + (" (pointer on answer 2)" if hover else ""),
                            "ratio": round(worst_contrast(img, r, run.colour, 1.0), 2),
                        }
                    )
    return out


# -- cost ------------------------------------------------------------------------------


def _ms(fn: Callable[[], object], n: int) -> float:
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(times)


def measure_cost(factory: Factory, cases: Sequence[Case]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for case in cases:
        for dark in (False, True):
            row_: dict[str, Any] = {"kind": case.kind, "theme": "dark" if dark else "light"}
            for dpr in (1.0, 2.0):
                tag = f"{round(dpr)}x"

                def cold(d: float = dpr, c: Case = case, k: bool = dark) -> QImage:
                    return factory(c, k, "right", None).backdrop(d)

                row_[f"cold_{tag}_ms"] = round(_ms(cold, 7), 2)
                art = factory(case, dark, "right", None)
                bd = art.backdrop(dpr)
                row_[f"pixmap_{tag}_kib"] = round(bd.sizeInBytes() / 1024)
                target = new_image(art.size.width(), art.size.height(), dpr)

                def paint_once(a: BubbleArt = art, t: QImage = target) -> None:
                    p = QPainter(t)
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                    a.paint(p, hover=None)
                    p.end()

                paint_once()
                row_[f"paint_{tag}_ms"] = round(_ms(paint_once, 60), 3)
                row_["window"] = f"{art.size.width():.0f}x{art.size.height():.0f}"
                body: QRectF = art.body
                char = Character().renderer.body_rect(CHAR_W, CHAR_H)
                row_["body"] = f"{body.width():.0f}x{body.height():.0f}"
                row_["ratio_w_h_area"] = [
                    round(body.width() / char.width(), 2),
                    round(body.height() / char.height(), 2),
                    round(body.width() * body.height() / (char.width() * char.height()), 2),
                ]
                row_["path_elements"] = art.path_elements
            out.append(row_)
    return out


# -- the whole run ---------------------------------------------------------------------


def render_direction(
    name: str, title: str, factory: Factory, out: Path, *, quick: bool = False
) -> dict[str, Any]:
    """Every preview, the contact sheets, the hero and the metrics
    (``quick``: only the 2x contact sheet and the hero, for iterating)."""
    global paint_background  # noqa: PLW0603
    QApplication.instance() or QApplication(sys.argv[:1])
    paint_background = _production_backgrounds()
    out.mkdir(parents=True, exist_ok=True)
    character = Character()
    written: list[str] = []
    for dpr in (2.0,) if quick else (1.0, 2.0):
        tag = f"@{round(dpr)}x"
        rows: list[tuple[str, QImage]] = []
        for case in CASES:
            for dark in (False, True):
                theme = "dark" if dark else "light"
                panels = [
                    panel(factory, case, dark, bg, dpr, character=character)[0]
                    for bg in BACKGROUNDS
                ]
                image = row(panels, dpr)
                path = out / f"{case.kind}-{theme}{tag}.png"
                image.save(str(path))
                written.append(str(path))
                rows.append((f"{case.kind} / {theme} bubble", image))
        hovers = [
            panel(factory, CASES[1], dark, bg, dpr, hover=1, character=character)[0]
            for dark in (False, True)
            for bg in ("light desktop", "busy desktop")
        ]
        image = row(hovers, dpr)
        path = out / f"check-in-hover{tag}.png"
        image.save(str(path))
        rows.append(("check-in, pointer on the second answer (light, dark bubble)", image))
        stress = [
            panel(factory, STRESS, dark, "light desktop", dpr, character=character)[0]
            for dark in (False, True)
        ]
        image = row(stress, dpr)
        path = out / f"wrap-stress{tag}.png"
        image.save(str(path))
        rows.append(("longest check-in line (wrapping)", image))
        path = out / f"contact-sheet{tag}.png"
        sheet(
            rows,
            dpr,
            f"{title}: actual size at {tag} beside jelly_mochi "
            "(backgrounds light, dark, busy; all synthetic)",
        ).save(str(path))
        written.append(str(path))
    hero(factory, character, out / "hero@2x.png", title)
    written.append(str(out / "hero@2x.png"))
    if quick:
        return {}
    metrics: dict[str, Any] = {
        "direction": name,
        "contrast": contrast_report(factory, character, CASES),
        "cost": measure_cost(factory, CASES),
    }
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1))
    lows = sorted(metrics["contrast"], key=lambda r: r["ratio"])[:5]
    for r in lows:
        print("low contrast:", r)
    for c in metrics["cost"]:
        print("cost:", c)
    return metrics


def hero(factory: Factory, character: Character, path: Path, title: str) -> None:
    """A wider scene at 2x: Moyena on the left, the check-in placed on its
    right (tail on the bubble's left), the break offer and the
    acknowledgement on a second scene in the dark theme, mirrored."""
    w, h, dpr = 980, 420, 2.0
    img = new_image(w, h, dpr)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    paint_scene_background(p, "meadow", w, h // 2)
    p.save()
    p.translate(0, h // 2)
    paint_scene_background(p, "dark desktop", w, h // 2)
    p.restore()
    top = QRectF(0, 0, w, h / 2)
    at = QPointF(70, top.bottom() - CHAR_H - 18)
    character.paint(p, at, CASES[1].expression)
    art, pos = place(factory, CASES[1], dark=False, side="left", body=character.body(at), area=top)
    p.save()
    p.translate(pos)
    art.paint(p)
    p.restore()
    x = pos.x() + art.size.width() + 26
    art2, pos2 = place(
        factory,
        CASES[0],
        dark=False,
        side="left",
        body=QRectF(x - 40, at.y() + 20, 30, 60),
        area=top,
    )
    p.save()
    p.translate(pos2)
    art2.paint(p)
    p.restore()
    bottom = QRectF(0, h / 2, w, h / 2)
    at = QPointF(w - 170, bottom.bottom() - CHAR_H - 18)
    character.paint(p, at, CASES[2].expression)
    art3, pos3 = place(
        factory, CASES[2], dark=True, side="right", body=character.body(at), area=bottom
    )
    p.save()
    p.translate(pos3)
    art3.paint(p, hover=0)
    p.restore()
    x = pos3.x() - 26
    art4, pos4 = place(
        factory,
        CASES[3],
        dark=True,
        side="right",
        body=QRectF(x + 10, at.y() + 20, 30, 60),
        area=bottom,
    )
    p.save()
    p.translate(pos4)
    art4.paint(p)
    p.restore()
    p.setFont(nunito(12, 700))
    p.setPen(QColor(90, 80, 100))
    p.drawText(QPointF(12, 20), f"{title} (exploration, actual size @2x, synthetic scenes)")
    p.end()
    img.save(str(path))
