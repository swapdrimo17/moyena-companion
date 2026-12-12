"""The bubble's lettering: fonts, the lead-in and balanced line breaks.

The message is set in Fraunces, a soft old-style serif (bundled, SIL Open
Font License; its variable axes give it a book's voice: optical size for
small text, SOFT rounded terminals and its WONK forms). The answers are set
in Nunito (also bundled, SIL OFL). If a bundled face cannot be loaded the
message falls back to a book serif of the system, the answers to a rounded
face, then the system font.

A line from the catalogue may name a lead-in (``Line.lead``: "Psst…", "Hi
again!"), which is set heavier, in the kind's own ink, the way a picture
book sets the first words of a page. The lead-in comes from the catalogue's
data, never from parsing the text. The text is drawn as the plain characters
it is, with one typographic substitution: an apostrophe inside a word is
drawn as a typographer's one (U+2019), which a serif needs (a straight one
reads as a tick).

Line breaks are lettered, not filled: every way of breaking a short message
into at most a few lines is tried, and the one kept has even lines, ends a
line at a sentence or a clause where it can, never leaves one word alone on
the last line and keeps a number with its unit ("25 minutes"). Long text
(not in the catalogue) falls back to filling lines.
"""

from __future__ import annotations

import logging
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from itertools import combinations, pairwise

from PySide6.QtCore import QByteArray, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QPainter

log = logging.getLogger(__name__)

FONT_FILE = "fraunces/Fraunces-Variable.ttf"  # the message (SIL OFL, fraunces/OFL.txt)
LABEL_FILE = "Nunito-Variable.ttf"  # the answers (SIL OFL, OFL.txt)
SERIF_FAMILIES: tuple[str, ...] = ("Iowan Old Style", "Palatino", "Georgia", "Noto Serif")
ROUNDED_FAMILIES: tuple[str, ...] = ("SF Pro Rounded", "Varela Round", "Quicksand")
_HIDDEN_MAC_FAMILIES: tuple[str, ...] = (".SF NS Rounded",)
_bundled: dict[str, str | None] = {}  # file -> family, loaded once per process

# Fraunces' own axes, besides its weight: a text optical size, rounded
# terminals and its wonky forms.
BOOK_AXES = {"opsz": 24.0, "SOFT": 100.0, "WONK": 1.0}

CLAUSE_ENDS = ".?!…,:"
SENTENCE_ENDS = ".?!…"
# Small words that lean on the next one: a line should not end with them
# ("for / a moment", "Good to / have company").
_CLINGING = "a an the to for of and or in on at with by from your my our when so as"
CLINGING = frozenset(_CLINGING.split())
COMFORTABLE = 230.0  # px: a line longer than this reads slowly
BRUTE_WORDS = 16  # more words than this: fill lines instead of trying every break
ADVANCES_KEPT = 1024  # words whose advance is remembered (the catalogue has far fewer)

_APOSTROPHE = re.compile(r"(?<=\w)'(?=\w)")


def curly(text: str) -> str:
    """Typographer's apostrophes (U+2019) inside words ("It's")."""
    return _APOSTROPHE.sub("\u2019", text)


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


def _font(
    bundled: str | None,
    others: Sequence[str],
    px: float,
    axes: dict[str, float],
    spacing: float,
) -> QFont:
    font = QFont()
    default = font.family()
    installed = set(QFontDatabase.families())
    families = [f for f in others if f in installed or f.startswith(".")]
    font.setFamilies([*([bundled] if bundled else []), *families, default])
    font.setPixelSize(round(px))
    # The weight goes through the variable axis. Asking for Normal never
    # makes Qt embolden the face on top of it.
    font.setWeight(QFont.Weight.Normal if bundled else _weight(axes.get("wght", 400.0)))
    if bundled:
        for tag, value in axes.items():
            font.setVariableAxis(QFont.Tag(tag), float(value))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setKerning(True)
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def _weight(wght: float) -> QFont.Weight:
    if wght >= 650:
        return QFont.Weight.Bold
    return QFont.Weight.DemiBold if wght >= 560 else QFont.Weight.Normal


def message_font(px: float, weight: float, spacing: float = 0.0) -> QFont:
    """Fraunces at ``px`` pixels and ``weight``, else a book serif."""
    axes = {"wght": weight, **BOOK_AXES}
    others = list(SERIF_FAMILIES)
    return _font(bundled_family(FONT_FILE), others, px, axes, spacing)


def label_font(px: float, weight: float, spacing: float = 0.0) -> QFont:
    """Nunito at ``px`` pixels and ``weight``, else a rounded system face."""
    others = list(ROUNDED_FAMILIES)
    if sys.platform == "darwin":
        others[1:1] = _HIDDEN_MAC_FAMILIES
    return _font(bundled_family(LABEL_FILE), others, px, {"wght": weight}, spacing)


@dataclass(frozen=True, slots=True)
class Run:
    text: str  # with its leading space, if it follows another run on the line
    lead: bool  # drawn in the lead-in's font and colour


@dataclass(frozen=True, slots=True)
class TextLine:
    runs: tuple[Run, ...]
    width: float
    height: float  # the line's pitch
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
        # Each word's advance, asked of Qt once: trying every way of breaking
        # a line measures the same words many times over.
        self._advances: dict[tuple[str, bool], float] = {}

    def fm(self, lead: bool) -> QFontMetricsF:
        return self._fm[1] if lead else self._fm[0]

    def advance(self, word: str, lead: bool) -> float:
        """``word``'s advance in the body (or the lead-in's) font."""
        key = (word, lead)
        found = self._advances.get(key)
        if found is None:
            if len(self._advances) >= ADVANCES_KEPT:
                self._advances.clear()
            found = self._advances[key] = self.fm(lead).horizontalAdvance(word)
        return found

    def tokens(self, text: str, lead: str) -> list[Token]:
        if lead and text.startswith(lead):
            rest = text[len(lead) :]
            return [(w, True) for w in lead.split()] + [(w, False) for w in rest.split()]
        return [(w, False) for w in text.split()]

    def width(self, line: Sequence[Token]) -> float:
        total = 0.0
        for i, (word, lead) in enumerate(line):
            total += self.advance(word, lead) + (self.advance(" ", lead) if i else 0.0)
        return total

    def _greedy(self, tokens: Sequence[Token], limit: float) -> list[list[Token]]:
        lines: list[list[Token]] = [[]]
        for token in tokens:
            if lines[-1] and self.width([*lines[-1], token]) > limit:
                lines.append([])
            lines[-1].append(token)
        return lines

    def _cost(self, lines: Sequence[Sequence[Token]], widths: Sequence[float]) -> float:
        longest = max(widths)
        # Lines should be even, except a whole short sentence on its own.
        cost = 0.02 * sum(
            (longest - w) ** 2
            for line, w in zip(lines[:-1], widths, strict=False)
            if line[-1][0][-1] not in SENTENCE_ENDS
        )
        cost += 200.0 * (len(lines) - 1)  # fewer lines, all else equal
        cost += max(0.0, longest - COMFORTABLE) * 3.0
        if len(lines) > 1:
            ends = [line[-1][0][-1] in CLAUSE_ENDS for line in lines[:-1]]
            widow = max(0.0, longest * 0.55 - widths[-1]) ** 2 * 0.08
            cost += widow * (0.3 if ends[-1] else 1.0)
            if len(lines[-1]) == 1:
                cost += 900.0  # one word alone on the last line
            for line, end in zip(lines[:-1], ends, strict=True):
                word = line[-1][0]
                if end:
                    cost -= 120.0 if word[-1] in ",:" else 260.0
                if word.isdigit():  # keep "25 minutes" together
                    cost += 400.0
                if word.lower() in CLINGING:
                    cost += 200.0
        return cost

    def _best(
        self, tokens: Sequence[Token], limit: float, most: int
    ) -> tuple[float, list[list[Token]]]:
        """Every way of breaking ``tokens`` into at most ``most`` lines within
        ``limit``; the best by ``_cost``, with its cost. Empty if none fits."""
        n = len(tokens)
        span = {(i, j): self.width(tokens[i:j]) for i in range(n) for j in range(i + 1, n + 1)}
        best: tuple[float, list[list[Token]]] | None = None
        for k in range(1, min(most, n) + 1):
            for cuts in combinations(range(1, n), k - 1):
                bounds = (0, *cuts, n)
                widths = [span[a, b] for a, b in pairwise(bounds)]
                if max(widths) > limit:
                    continue
                lines = [list(tokens[a:b]) for a, b in pairwise(bounds)]
                cost = self._cost(lines, widths)
                if best is None or cost < best[0]:
                    best = (cost, lines)
        return (math.inf, []) if best is None else best

    def wrap(self, text: str, lead: str, limit: float, most: int) -> list[TextLine]:
        """``text`` broken into at most ``most`` lines of at most ``limit``
        px where it fits (a longer text just fills lines of ``limit``)."""
        return self.wrap_scored(text, lead, limit, most)[1]

    def wrap_scored(
        self, text: str, lead: str, limit: float, most: int
    ) -> tuple[float, list[TextLine]]:
        """``wrap``, with how good the breaks are (lower is better; infinite
        when the lines had to be filled instead)."""
        tokens = self.tokens(text, lead)
        if not tokens:
            return 0.0, [self._line([])]
        cost, lines = math.inf, list[list[Token]]()
        if len(tokens) <= BRUTE_WORDS:
            cost, lines = self._best(tokens, limit, most)
        if not lines:
            lines = self._greedy(tokens, limit)
        return cost, [self._line(x) for x in lines]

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
        return TextLine(tuple(runs), self.width(tokens), self.leading, ascent)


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
    ``origin``: each line left-aligned, or centred in ``box_width``. The
    baseline sits so that the x-height is optically centred in the pitch."""
    drawn: list[Drawn] = []
    y = origin.y()
    body = lettering.fm(False)
    for line in lines:
        x = origin.x() + ((box_width - line.width) / 2.0 if centred else 0.0)
        base = y + (line.height + body.capHeight()) / 2.0 - 0.5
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
