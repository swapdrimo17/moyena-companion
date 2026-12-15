"""One Unicode skeleton for every display check (validator.py and capabilities.py).

A reply is checked as the reader would see it, not as its code points spell it.
`skeleton(text)` does, in order:

1. NFKC (full-width, superscript, ligature and other compatibility forms);
2. format characters (Unicode category Cf: zero-width spaces and joiners, bidi
   controls, soft hyphens, tags) and combining marks (Mn, Me) are removed;
   the braille blank (U+2800) and every space separator (Zs) become a space,
   line and paragraph separators a newline;
3. look-alike letters (a hand-built table for Cyrillic, Greek, small capitals,
   Cherokee and a few Latin variants; there is no network for the UTS #39 data)
   become their ASCII letter, dot look-alikes a full stop;
4. dashes and quotes are folded: hyphens to "-", en and em dashes to " - ",
   curly and angle quotes to straight ones;
5. "l've", "1've", "|'ve" become "I've" (a digit or a pipe standing for "I");
6. runs of spaces become one.

The result is idempotent: skeleton(skeleton(t)) == skeleton(t), so a check that
skeletons its input again sees the same offsets.

Whatever is still a non-ASCII letter after this is a language the checks can't
read (the displayed language is English only): `non_ascii_letters` lists them,
and the validator rejects the reply. `hidden_characters` and `confusables`
report what the raw text tried to hide, so the reply is rejected for that too.
"""

from __future__ import annotations

import re
import unicodedata

# Look-alike letters, by the ASCII letter they pass for.
_LOOKALIKES: dict[str, str] = {
    "a": "\u0430\u0251\u03b1\u1d00",  # Cyrillic a, Latin alpha, Greek alpha, small capital A
    "b": "\u0184\u042c\u0299",  # tone six, Cyrillic soft sign, small capital B
    "c": "\u0441\u03f2\u1d04",
    "d": "\u0501\u1d05",
    "e": "\u0435\u0454\u03b5\u1d07\u04bd",
    "g": "\u0261\u0262",
    "h": "\u04bb\u029c",
    "i": "\u0456\u03b9\u0269\u0131\u13a5\u2170",
    "j": "\u0458\u0237\u1d0a",
    "k": "\u03ba\u1d0b",
    "l": "\u04cf\u029f",
    "m": "\u1d0d",
    "n": "\u0578\u0274\u03b7",
    "o": "\u043e\u03bf\u1d0f\u0585\u07c0",
    "p": "\u0440\u03c1\u1d18",
    "q": "\u051b",
    "r": "\u0433\u0280",
    "s": "\u0455\ua731",
    "t": "\u1d1b\u03c4",
    "u": "\u03c5\u1d1c\u057d",
    "v": "\u03bd\u0475\u1d20",
    "w": "\u051d\u1d21\u0461",
    "x": "\u0445\u03c7",
    "y": "\u0443\u028f\u04af",
    "z": "\u1d22",
    "A": "\u0410\u0391\u13aa",
    "B": "\u0412\u0392",
    "C": "\u0421\u13df",
    "D": "\u13a0",
    "E": "\u0415\u0395\u13ac",
    "G": "\u13c0",
    "H": "\u041d\u0397\u13bb",
    "I": "\u0406\u0399\u01c0\u04c0\u2160\u026a",
    "J": "\u0408",
    "K": "\u041a\u039a\u13e6",
    "L": "\u13de",
    "M": "\u041c\u039c\u13b7",
    "N": "\u039d",
    "O": "\u041e\u039f",
    "P": "\u0420\u03a1\u13e2",
    "S": "\u0405\u13da",
    "T": "\u0422\u03a4\u13a2",
    "V": "\u13d9",
    "W": "\u13b3",
    "X": "\u0425\u03a7",
    "Y": "\u04ae\u03a5",
    "Z": "\u0396\u13c3",
}
_CONFUSABLE: dict[int, str] = {}
for _ascii, _chars in _LOOKALIKES.items():
    for _c in _chars:
        _CONFUSABLE[ord(_c)] = _ascii
_FOLD: dict[int, str] = {
    **_CONFUSABLE,
    # dots
    0x00B7: ".",
    0x2027: ".",
    0x2219: ".",
    0x3002: ".",
    0x30FB: ".",
    # hyphens and minus
    0x2010: "-",
    0x2011: "-",
    0x2012: "-",
    0x2043: "-",
    0x2212: "-",
    0x2E3A: " - ",
    0x2E3B: " - ",
    # dashes between words
    0x2013: " - ",
    0x2014: " - ",
    0x2015: " - ",
    # quotes
    0x2018: "'",
    0x2019: "'",
    0x201A: "'",
    0x201B: "'",
    0x2032: "'",
    0x02BC: "'",
    0x02B9: "'",
    0x00B4: "'",
    0x2039: "'",
    0x203A: "'",
    0x201C: '"',
    0x201D: '"',
    0x201E: '"',
    0x201F: '"',
    0x2033: '"',
    0x00AB: '"',
    0x00BB: '"',
    # blanks that render as a space
    0x2800: " ",
    0x2028: "\n",
    0x2029: "\n",
}
# An "I" written as a digit, a lower-case L or a pipe before a contraction: "l've".
_FAKE_I = re.compile(r"(?<![\w'])[l1|](?='(?:ve|ll|m|d)\b)")
_SPACES = re.compile(r"[^\S\n]+")
# Emoji legitimately use a joiner, a variation selector and the keycap mark.
_EMOJI_MARKS = frozenset({0x200D, 0xFE0F, 0xFE0E, 0x20E3})


def _drop(c: str) -> bool:
    return unicodedata.category(c) in ("Cf", "Mn", "Me")


def _space(c: str) -> bool:
    return unicodedata.category(c) == "Zs" or c in "\t\r\f\v"


def skeleton(text: str) -> str:
    """The text as a reader sees it, in ASCII where a look-alike stood (see module doc)."""
    out = unicodedata.normalize("NFKC", text)
    out = "".join(" " if _space(c) else c for c in out if not _drop(c))
    out = out.translate(_FOLD)
    out = _FAKE_I.sub("I", out)
    return _SPACES.sub(" ", out)


def _emoji_base(c: str) -> bool:
    """A symbol an emoji mark may follow: a pictograph, another mark, or a keycap digit."""
    return unicodedata.category(c) in ("So", "Sk") or ord(c) in _EMOJI_MARKS or c in "#*0123456789"


def non_ascii_letters(text: str) -> list[str]:
    """Letters left outside ASCII after the skeleton: a language the checks can't read."""
    return [c for c in skeleton(text) if c.isalpha() and not c.isascii()]


def hidden_characters(text: str) -> list[str]:
    """Characters that change what the checks read but not what the reader sees: format
    characters, combining marks that compose with nothing, blanks that aren't spaces.
    An emoji's own joiner, variation selector or keycap mark is not hidden."""
    norm = unicodedata.normalize("NFKC", text)
    found: list[str] = []
    for i, c in enumerate(norm):
        if ord(c) in _EMOJI_MARKS and i and _emoji_base(norm[i - 1]):
            continue
        if _drop(c) or c == "\u2800" or c in "\u115f\u1160\u3164\uffa0":
            found.append(c)
    return found


def confusables(text: str) -> list[str]:
    """Look-alike letters the skeleton replaced: a word spelled to dodge the checks."""
    norm = unicodedata.normalize("NFKC", text)
    return [c for c in norm if ord(c) in _CONFUSABLE] + _FAKE_I.findall(norm)
