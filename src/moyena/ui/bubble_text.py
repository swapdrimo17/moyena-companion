"""The bubble's lettering: fonts, the lead-in and balanced line breaks.

The message is set in Fredoka (bundled, SIL Open Font License; Nunito,
also bundled, and then a rounded system face are the fallbacks). A line
from the catalogue may name a lead-in (``Line.lead``: "Psst…", "Hi
again!"), which is drawn in the bubble kind's own style: bigger on a line of
its own, or whispered smaller, or in an accent colour. The lead-in comes
from the catalogue's data, never from parsing the text, and the text is
still drawn as the plain characters it is.

Line breaks are lettered, not filled: one sentence per line where every
sentence fits and they are not too unequal ("Hi again! / Nice to see
you."), otherwise the fewest lines that fit, as evenly long as they can be
(no orphan word on a line of its own).
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources

from PySide6.QtCore import QByteArray, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QPainter

log = logging.getLogger(__name__)

FONT_FILE = "fredoka/Fredoka-Variable.ttf"  # the bubble's face (SIL OFL, fredoka/OFL.txt)
FALLBACK_FILE = "Nunito-Variable.ttf"  # the earlier face, also bundled (SIL OFL, OFL.txt)
ROUNDED_FAMILIES: tuple[str, ...] = ("SF Pro Rounded", "Varela Round", "Quicksand")
_HIDDEN_MAC_FAMILIES: tuple[str, ...] = (".SF NS Rounded",)
_bundled: dict[str, str | None] = {}  # file -> family, loaded once per process

SENTENCE_ENDS = frozenset(".?!")
UNEVEN = 2.6  # one sentence per line only if the longest is at most this x the shortest


def font_data(name: str = FONT_FILE) -> bytes | None:
    """A bundled font file's bytes, or None if it is missing."""
    try:
        path = resources.files("moyena") / "assets" / "fonts"
        for part in name.split("/"):
            path = path / part
        return path.read_bytes()
    except OSError:
        return None


def bundled_family(name: str = FONT_FILE) -> str | None:
    """Register a bundled font with Qt (once per process) and return its
    family name; None if it could not be loaded."""
    if name in _bundled:
        return _bundled[name]
    if QGuiApplication.instance() is None:
        return None  # Qt cannot load fonts yet; try again later
    family: str | None = None
    data = font_data(name)
    if data is not None:
        fid = QFontDatabase.addApplicationFontFromData(QByteArray(data))
        families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        family = families[0] if families else None
    if family is None:
        log.warning("The bubble's font (%s) could not be loaded; using a fallback", name)
    _bundled[name] = family
    return family


def bubble_font(px: float, weight: int, spacing: float = 0.0) -> QFont:
    """Fredoka at ``px`` pixels and ``weight`` (its variable weight axis),
    else Nunito, else a rounded system face, else the system font."""
    font = QFont()
    default = font.family()
    installed = set(QFontDatabase.families())
    families = [f for f in ROUNDED_FAMILIES if f in installed]
    if sys.platform == "darwin":
        families[1:1] = _HIDDEN_MAC_FAMILIES
    bundled = [f for f in (bundled_family(FONT_FILE), bundled_family(FALLBACK_FILE)) if f]
    font.setFamilies([*bundled, *families, default])
    font.setPixelSize(round(px))
    # DemiBold, not Bold: a Bold request would make Qt embolden the variable
    # font's default instance on top of the weight axis.
    font.setWeight(QFont.Weight.DemiBold)
    if bundled:
        font.setVariableAxis(QFont.Tag("wght"), float(weight))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setKerning(True)
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


@dataclass(frozen=True, slots=True)
class Run:
    text: str  # with its leading space, if it follows another run on the line
    lead: bool  # drawn in the lead-in's font and colour


@dataclass(frozen=True, slots=True)
class TextLine:
    runs: tuple[Run, ...]
    width: float
    height: float  # the line's pitch: the leading, or more for a big lead-in
    ascent: float

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)


Token = tuple[str, bool]  # a word, and whether it belongs to the lead-in


class Lettering:
    """Measures and breaks one message in a body font and a lead-in font."""

    def __init__(self, body: QFont, lead: QFont, leading: float) -> None:
        self.body, self.lead_font, self.leading = body, lead, leading
        self._fm = (QFontMetricsF(body), QFontMetricsF(lead))

    def fm(self, lead: bool) -> QFontMetricsF:
        return self._fm[1] if lead else self._fm[0]

    def tokens(self, text: str, lead: str) -> list[Token]:
        if lead and text.startswith(lead):
            rest = text[len(lead) :]
            return [(w, True) for w in lead.split()] + [(w, False) for w in rest.split()]
        return [(w, False) for w in text.split()]

    def width(self, line: Sequence[Token]) -> float:
        total = 0.0
        for i, (word, lead) in enumerate(line):
            fm = self.fm(lead)
            total += fm.horizontalAdvance(word) + (fm.horizontalAdvance(" ") if i else 0.0)
        return total

    def _greedy(self, tokens: Sequence[Token], limit: float) -> list[list[Token]]:
        lines: list[list[Token]] = [[]]
        for token in tokens:
            if lines[-1] and self.width([*lines[-1], token]) > limit:
                lines.append([])
            lines[-1].append(token)
        return lines

    def _sentences(self, tokens: Sequence[Token], limit: float, most: int) -> list[list[Token]]:
        lines: list[list[Token]] = [[]]
        for i, (word, lead) in enumerate(tokens):
            lines[-1].append((word, lead))
            # An ellipsis is a pause, not the end of a sentence.
            if word[-1] in SENTENCE_ENDS and i < len(tokens) - 1 and not word.endswith("..."):
                lines.append([])
        if not 2 <= len(lines) <= most:
            return []
        widths = [self.width(x) for x in lines]
        if max(widths) > limit or max(widths) > UNEVEN * min(widths):
            return []
        return lines

    def _balanced(self, tokens: Sequence[Token], limit: float, most: int) -> list[list[Token]]:
        """The fewest lines within ``limit`` (at most ``most`` if they fit),
        then the narrowest width that needs no more of them."""
        lines = self._greedy(tokens, limit)
        if len(lines) > most:
            return lines
        n = len(lines)
        lo = max(self.fm(lead).horizontalAdvance(w) for w, lead in tokens)
        hi = limit
        for _ in range(16):
            mid = (lo + hi) / 2.0
            if len(self._greedy(tokens, mid)) <= n:
                hi = mid
            else:
                lo = mid
        return self._greedy(tokens, hi + 0.5)

    def wrap(
        self,
        text: str,
        lead: str,
        limit: float,
        most: int,
        *,
        own_line: bool,
        one_line_first: bool,
    ) -> list[TextLine]:
        """``text`` broken into at most ``most`` lines of at most ``limit``
        px where it fits (a longer text just wraps at ``limit``). A lead-in
        with ``own_line`` gets a line of its own when the rest then fits on
        one line; ``one_line_first`` keeps a text that fits on one line."""
        tokens = self.tokens(text, lead)
        if not tokens:
            return [self._line([])]
        if own_line and lead and text.startswith(lead) and most >= 2:
            head = [t for t in tokens if t[1]]
            rest = [t for t in tokens if not t[1]]
            if rest and self.width(head) <= limit and self.width(rest) <= limit:
                return [self._line(head), self._line(rest)]
        if one_line_first and self.width(tokens) <= limit:
            return [self._line(tokens)]
        lines = self._sentences(tokens, limit, most) or self._balanced(tokens, limit, most)
        return [self._line(x) for x in lines]

    def _line(self, tokens: Sequence[Token]) -> TextLine:
        runs: list[Run] = []
        for i, (word, lead) in enumerate(tokens):
            piece = (" " if i else "") + word
            if runs and runs[-1].lead == lead:
                runs[-1] = Run(runs[-1].text + piece, lead)
            else:
                runs.append(Run(piece, lead))
        fms = [self.fm(r.lead) for r in runs] or [self._fm[0]]
        ascent = max(fm.ascent() for fm in fms)
        descent = max(fm.descent() for fm in fms)
        height = max(self.leading, ascent + descent)
        return TextLine(tuple(runs), self.width(tokens), height, ascent)


@dataclass(frozen=True, slots=True)
class Drawn:
    """A run of text as drawn (tight box, window coordinates), for checks."""

    rect: QRectF
    colour: QColor
    text: str


def draw_lines(
    p: QPainter | None,
    lettering: Lettering,
    lines: Sequence[TextLine],
    origin: QPointF,
    box_width: float,
    *,
    centred: bool,
    ink: QColor,
    lead_ink: QColor,
) -> list[Drawn]:
    """Draw (or, with ``p`` None, only place) ``lines`` from the top-left
    ``origin``: each line left-aligned, or centred in ``box_width``."""
    drawn: list[Drawn] = []
    y = origin.y()
    for line in lines:
        x = origin.x() + ((box_width - line.width) / 2.0 if centred else 0.0)
        base = y + (line.height - (line.ascent + lettering.fm(False).descent())) / 2.0
        base += line.ascent
        for run in line.runs:
            font = lettering.lead_font if run.lead else lettering.body
            fm = lettering.fm(run.lead)
            colour = lead_ink if run.lead else ink
            if p is not None:
                p.setFont(font)
                p.setPen(colour)
                p.drawText(QPointF(x, base), run.text)
            tight = fm.tightBoundingRect(run.text).translated(x, base)
            drawn.append(Drawn(tight, colour, run.text.strip()))
            x += fm.horizontalAdvance(run.text)
        y += line.height
    return drawn
