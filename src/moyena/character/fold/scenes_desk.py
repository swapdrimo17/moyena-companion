"""FOLD's scenes, work, films, tea and music. No Qt.

Written like ``performances``: see there and in ``stage``. All of them begin
and end the same way: she turns to one side, reaches behind her, and what she
wants comes round with her hand (``_fetch`` and ``_carry``).
"""

from __future__ import annotations

import math
import random
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import lru_cache

from moyena.character.fold.performances import seat
from moyena.character.fold.pose import HIP, Effect, FoldPose, Prop
from moyena.character.fold.stage import Stage, arc, gate, pulse, ramp
from moyena.character.pose import clamp01, smoothstep

_Pt = tuple[float, float]
_Move = tuple[float, float, float, float]  # when, how long, and where to


@dataclass(frozen=True, slots=True)
class _Bit:
    """One small thing in a long scene, and when."""

    kind: str
    start: float
    end: float
    pose: float = 0.0  # how she sits for it, -1 to 1: nobody holds one pose
    hand: int = 0  # which hands rest meanwhile: 1 the one that leads, 2 the other, 3 both


# -- hands and things ----------------------------------------------------------------------


def _hand(s: Stage, d: float, at: _Pt, w: float) -> None:
    """The hand on side ``d`` goes ``w`` of the way to a place; x is outwards."""
    if d < 0.0:
        s.hands((-at[0], at[1]), None, w)
    else:
        s.hands(None, at, w)


def _look(p: FoldPose, x: float, y: float, w: float) -> None:
    """Her eyes go ``w`` of the way to a place. What lies in her lap is far
    down: at the size of the screen a small glance would still meet yours."""
    y = min(1.9 * y, 6.4) if y > 0.0 else y
    p.look += (x - p.look) * w
    p.look_y += (y - p.look_y) * w


def _at_you(s: Stage, bit: _Bit, size: float) -> float:
    """She looks up at you and smiles: company, nothing more."""
    p, u, a, b = s.pose, s.u, bit.start, bit.end
    _look(p, 0.0, -0.8, gate(u, a, b, 0.05, 0.1))
    w = gate(u, a + 0.08, b, 0.35, 0.5)
    size *= s.take.size
    p.head_y -= 4.0 * size * w
    p.head += 6.6 * size * s.take.side * w
    if a + 0.52 < u < b - 0.57:
        s.eyes = "joy"
    s.blush = 0.7 * gate(u, a + 0.4, b + 0.3, 0.3, 0.5)
    return w


def _moves(u: float, first: _Pt, moves: Iterable[_Move]) -> _Pt:
    """From place to place, each move easing out of the one before."""
    x, y = first
    for at, seconds, to_x, to_y in moves:
        w = ramp(u, at, seconds)
        x, y = x + (to_x - x) * w, y + (to_y - y) * w
    return x, y


def _round(near: float) -> float:
    """How far a hand swings out on its way to her face and back. Straight past
    her shoulder the elbow would whip round."""
    return 56.0 * near * (1.0 - near)


def _cheek(s: Stage, d: float, w: float) -> None:
    """Her cheek in her hand: far enough out for the elbow to hang below it."""
    _hand(s, d, (34.0 + 0.8 * _round(w), 113.0), w)


RISE = 1.35  # seconds before the end that she gets up


def _linger(s: Stage, d: float, up_at: float) -> None:
    """On her feet again, but not yet done with it: her weight on one leg,
    sometimes a hand down her front, a look at where it went or at you."""
    u, p, size = s.u, s.pose, s.take.size
    w = gate(u, up_at + 0.2, s.length + 0.1, 0.45, 0.35)
    p.x += 3.4 * d * w
    p.torso += 2.2 * d * w
    p.head -= 8.0 * size * d * w
    if s.take.dice[4] > 0.5:
        _hand(s, d, (27.0, 143.0), gate(u, up_at + 0.3, s.length + 0.1, 0.35, 0.3))
    if s.take.dice[5] < 0.5:
        _look(p, 4.0 * d, 1.4, gate(u, up_at + 0.35, s.length, 0.06, 0.1))
    elif up_at + 0.4 < u < s.length - 0.05:
        s.eyes = "joy"


@dataclass(frozen=True, slots=True)
class _Way:
    """How far a thing has come, 0 to 1 each: her hand is behind her, it is
    out at her side, it is in front of her."""

    reach: float
    out: float
    front: float


FETCH = 1.6  # seconds from the first glance to the thing in front of her


def _fetch(s: Stage, d: float, at: float, back: float, side: _Pt = (64.0, 126.0)) -> _Way:
    """She takes something from behind her on side ``d``, from ``at`` on, and
    has put it back by ``back``. Eyes, head, body, hand."""
    u, p = s.u, s.pose
    way = _Way(
        gate(u, at + 0.12, back, 0.42, 0.4),
        gate(u, at + 0.55, back - 0.36, 0.5, 0.5),
        gate(u, at + 1.0, back - 0.86, 0.6, 0.6),
    )
    eyes = gate(u, at - 0.1, at + 1.05, 0.05, 0.2) + gate(u, back - 1.3, back - 0.25, 0.05, 0.2)
    head = gate(u, at, at + 1.35, 0.35, 0.5) + gate(u, back - 1.25, back, 0.4, 0.45)
    _look(p, 4.6 * d, 2.4, eyes)
    p.head_yaw += 27.0 * d * head
    p.head += 4.0 * d * head
    # Turned far enough for the arm to pass behind her, before it does.
    turned = gate(u, at + 0.05, at + 1.5, 0.42, 0.5) + gate(u, back - 1.4, back + 0.05, 0.5, 0.35)
    p.yaw += 42.0 * d * turned * (1.0 - 0.55 * gate(u, at + 0.6, back - 0.72, 0.45, 0.4))
    p.torso += 3.6 * d * turned
    p.x += 1.6 * d * turned
    _hand(s, d, (24.0, 149.0), way.reach)
    _hand(s, d, side, way.out)
    return way


def _bring(s: Stage, d: float, to: _Pt, way: _Way) -> None:
    """Her hand comes round to the front, over her knee."""
    _hand(s, d, (to[0], to[1] - 44.0 * way.front * (1.0 - way.front)), way.front)


@dataclass(frozen=True, slots=True)
class _Shape:
    """How she carries a thing: the place she holds it by, from its middle,
    how it hangs at her side, and how far it is unfolded there."""

    kind: str
    grip: _Pt
    hang: float = 0.0
    side: float = 0.6


def _carry(
    shape: _Shape,
    d: float,
    way: _Way,
    *,
    held: float = 1.0,
    rest: _Pt = (0.0, 0.0),
    high: float = 1.0,
    angle: float = 0.0,
    turn: float = 0.0,
    ground: bool = False,
) -> Prop | None:
    """The thing on its way. ``held`` 1 is pinned to her hand, 0 is at ``rest``;
    ``high`` is how much of its height is seen."""
    amount = 0.3 * ramp(way.reach, 0.55, 0.45) + (shape.side - 0.3) * way.out
    amount += (1.0 - shape.side) * way.front
    if amount <= 0.01:
        return None
    angle += shape.hang * d * (1.0 - way.front)
    size, a = smoothstep(amount), math.radians(angle)
    gx, gy = shape.grip[0] * d * size, shape.grip[1] * high * size
    x, y = gy * math.sin(a) - gx * math.cos(a), -gx * math.sin(a) - gy * math.cos(a)
    return Prop(
        shape.kind,
        amount,
        angle,
        turn,
        rest[0] * (1.0 - held) + x * held,
        rest[1] * (1.0 - held) + y * held,
        held,
        1 if d > 0.0 else -1,
        ground,
        "hands" if way.front > 0.0 else "behind",
    )


def _lit(p: FoldPose, amount: float, warm: float = 0.0) -> Prop:
    """The light of a screen on her, wherever she leans or turns."""
    aside = 8.0 * math.sin(math.radians(p.yaw))
    return Prop("glow", amount, p.torso, warm, x=aside, y=HIP)


# -- 15 Typing away ------------------------------------------------------------------------

LAPTOP = _Shape("laptop", (31.0, -14.0), -84.0)
KEYS = 154.0  # height of her hands on the keys: only their backs show over the lid
_Tap = tuple[float, float, float]  # when, where from the middle of that hand's keys, how deep
_Row = tuple[float, float, int]  # a line she reads: when, how long, and in how many stops


@dataclass(frozen=True, slots=True)
class _Work:
    """An afternoon at the desk, in small: what she does when, how she sits
    for it, every key, and every line she reads."""

    bits: tuple[_Bit, ...]
    sits: tuple[_Bit, ...]
    keys: tuple[tuple[_Tap, ...], tuple[_Tap, ...]]  # the hand that leads, the other
    lines: tuple[_Row, ...]


_ASIDES = {"neck": 3.6, "nod": 1.9, "reread": 3.0, "slip": 3.2}
_SIT = 22.0  # nobody changes how she sits more often than that


def _spells(rng: random.Random, start: float, end: float) -> tuple[_Bit, ...]:
    """How she sits: leaning in, leaning back, her cheek in her hand. Never
    the same twice running, and both hands are free at either end."""
    out: list[_Bit] = []
    t = start
    while t < end - 1.0:
        left = end - t
        long = rng.uniform(_SIT, 2.0 * _SIT)
        if left < 2.0 * _SIT:
            long = left
        elif left - long < _SIT:
            long = rng.uniform(_SIT, left - _SIT)
        before = out[-1].kind if out else ""
        ends = not out or long >= left
        kinds = [k for k in ("in", "back", "prop") if k != before and not (ends and k == "prop")]
        if len(kinds) > 1 and len(out) > 1 and "prop" not in {sit.kind for sit in out[-2:]}:
            kinds = ["prop"]  # high time for it; otherwise as it comes, never in turns
        way = rng.choice((-1.0, 1.0)) * rng.uniform(0.6, 1.0)
        out.append(_Bit(rng.choice(kinds), t, t + long, way))
        t += long
    return tuple(out)


class _Planner:
    """Writes down one afternoon: typing, reading what stands there with her
    hands at rest, and now and then something small in between."""

    def __init__(self, dice: tuple[float, ...], start: float, end: float) -> None:
        self.rng = random.Random(repr(dice))
        self.t, self.end = start, end
        self.bits: list[_Bit] = []
        self.keys: tuple[list[_Tap], list[_Tap]] = ([], [])
        self.hand = 1
        self.deck: list[str] = []
        self.frown = start + self.rng.uniform(4.0, 20.0)
        # One look at you in a minute and a half, or three. The last key has its own.
        self.glance = start + self.rng.uniform(45.0, 100.0)
        self.sits = _spells(self.rng, start, end)

    def word(self, t: float, count: int, *, alone: bool = False) -> float:
        rng = self.rng
        pace = rng.uniform(0.85, 1.15) * (1.5 if alone else 1.0)
        for _ in range(count):
            if rng.random() < 0.68:  # two in a row with one hand, now and then
                self.hand = 1 - self.hand
            where = rng.uniform(-8.0, 6.0), rng.uniform(5.0, 9.0)
            self.keys[1 if alone else self.hand].append((t, *where))
            t += rng.uniform(0.12, 0.25) * pace
        return t

    def write(self, until: float) -> None:
        rng = self.rng
        while until - self.t > 4.4:
            begin = self.t
            for i in range(rng.randint(1, 3)):
                if until - self.t > 4.4:
                    self.t = self.word(self.t, rng.randint(4, 13 if i == 0 else 8))
                    self.t += rng.uniform(0.2, 0.42)
            hard = begin > self.frown and self.t - begin > 2.4
            if hard:
                self.frown = self.t + rng.uniform(35.0, 70.0)
            sway = rng.uniform(-1.0, 1.0)
            self.bits.append(_Bit("focus" if hard else "work", begin, self.t, sway))
            self.t += rng.uniform(0.6, 1.4)

    def read(self, until: float) -> None:
        """Only her eyes move. Sometimes a hand lies on her knee meanwhile."""
        if until - self.t < 7.0:
            return
        hand = self.rng.choice((0, 1, 1, 2, 3))
        self.bits.append(_Bit("read", self.t, until, self.swayed(), hand))
        self.t = until + self.rng.uniform(0.2, 0.6)

    def swayed(self) -> float:
        return self.bits[-1].pose if self.bits else 0.0

    def aside(self, until: float) -> None:
        rng = self.rng
        if self.t > self.glance and self.end - self.t > 35.0:
            kind, long = "glance", 2.4
            self.glance = self.t + rng.uniform(90.0, 180.0)
        elif rng.random() < 0.6:
            if not self.deck:
                self.deck = list(_ASIDES)
                rng.shuffle(self.deck)
            kind = self.deck.pop()
            long = _ASIDES[kind] * rng.uniform(0.9, 1.2)
        else:
            return
        a = self.t
        if a + long + 1.0 > until:
            return
        self.bits.append(_Bit(kind, a, a + long, self.swayed()))
        self.t = a + long
        if kind == "slip":
            # Back again with one finger, evenly, and the word once more.
            count = rng.randint(3, 4)
            self.keys[1].extend((a + 0.95 + 0.24 * i, 9.0, 8.0) for i in range(count))
            self.t = max(self.t, self.word(a + 1.25 + 0.24 * count, count))
        self.t += rng.uniform(0.2, 0.5)

    def spell(self, sit: _Bit) -> None:
        """One way of sitting, from settling into it to the end of it."""
        rng, until = self.rng, min(sit.end, self.end - 3.4)
        self.t = max(self.t, sit.start) + 1.5
        while until - self.t > 4.5:
            if sit.kind == "prop":  # she reads, and one finger moves the page
                self.read(min(self.t + rng.uniform(8.0, 17.0), until))
                if until - self.t < 7.0:
                    break
                self.t = self.word(self.t, rng.randint(2, 6), alone=True) + 0.5
                continue
            self.write(min(self.t + rng.uniform(9.0, 22.0), until))
            self.aside(until)
            self.read(min(self.t + rng.uniform(8.0, 20.0), until))

    def lines(self, start: float) -> tuple[_Row, ...]:
        rng, out, t = self.rng, [], start
        while t < self.end:
            out.append((t, rng.uniform(1.1, 2.6), rng.randint(4, 7)))
            t += out[-1][1] + (rng.uniform(0.5, 1.8) if rng.random() < 0.25 else 0.05)
        return tuple(out)

    def done(self, start: float) -> _Work:
        for sit in self.sits:
            self.spell(sit)
        self.bits.append(_Bit("reread", self.end - 3.0, self.end, self.swayed()))
        keys = tuple(self.keys[0]), tuple(self.keys[1])
        return _Work(tuple(self.bits), self.sits, keys, self.lines(start))


@lru_cache(maxsize=8)
def _work(dice: tuple[float, ...], start: float, end: float) -> _Work:
    return _Planner(dice, start, end).done(start)


def _latest(bits: tuple[_Bit, ...], u: float) -> int:
    """Which bit began last, -1 before the first."""
    return bisect_right(bits, u, key=_begins) - 1


def _begins(bit: _Bit) -> float:
    return bit.start


def _settled(bits: tuple[_Bit, ...], i: int, u: float) -> float:
    """How she sits, from the way of the bit before into that of bit ``i``."""
    if i < 0:
        return 0.0
    before = bits[i - 1].pose if i else 0.0
    return before + (bits[i].pose - before) * ramp(u, bits[i].start, 1.2)


def _on_keys(taps: tuple[_Tap, ...], u: float) -> _Pt:
    """Where a typing hand is, from its place on the keys: it travels to the
    next key, rises, and comes down on it."""
    i = bisect_right(taps, (u, math.inf, math.inf))
    x, _deep = taps[i - 1][1:] if i else (0.0, 0.0)
    y = 2.4 * pulse(u, taps[i - 1][0] + 0.03, 0.05) if i else 0.0
    if i < len(taps):
        at, to_x, deep = taps[i]
        gap = min(at - taps[i - 1][0], 0.27) if i else 0.27
        x += (to_x - x) * ramp(u, at - gap, gap * 0.8)
        y -= deep * arc(u, at - gap, at + 0.02)
    return x, y


def _steps(x: float, stops: int) -> float:
    """0 to 1 in jumps, as eyes go along a line."""
    return min(math.floor(clamp01(x) * stops) / (stops - 1), 1.0)


def _posture(s: Stage, sits: tuple[_Bit, ...], w: float) -> tuple[float, float, float]:
    """Leaning in, leaning back, or her cheek in her hand. Returns how far her
    body went, across and down, and how much of her cheek is in that hand."""
    p, u, d = s.pose, s.u, s.take.side
    i = _latest(sits, u)
    if i < 0:
        return 0.0, 0.0, 0.0
    come = ramp(u, sits[i].start, 1.5)
    x, y, propped = p.x, p.y, 0.0
    for sit, share in ((sits[i], come), (sits[i - 1], 1.0 - come) if i else (sits[i], 0.0)):
        k, way = share * w, sit.pose
        if sit.kind == "in":
            p.y += 3.2 * k
            p.head_y += 4.6 * k
            p.x += 2.4 * way * k
            p.torso += 2.6 * way * k
            p.head += 2.0 * way * k
        elif sit.kind == "back":
            p.y -= 1.6 * k
            p.head_y -= 4.4 * k
            p.x -= 3.6 * way * k
            p.torso -= 5.0 * way * k
            p.yaw += 13.0 * way * k
            p.head_yaw += 9.0 * way * k
            p.head -= 5.0 * way * k
        else:
            p.y += 2.0 * k
            p.head_y += 2.6 * k
            p.x += 3.0 * d * k
            p.torso += 6.5 * d * k
            p.head += 9.0 * d * k
            propped = k
    return p.x - x, p.y - y, propped


def _at_work(s: Stage, bit: _Bit) -> None:
    """What her face and body do in one bit. The hands are in ``typing_away``."""
    p, u, a, b = s.pose, s.u, bit.start, bit.end
    long, kind, d = b - a, bit.kind, s.take.side
    if kind in ("work", "focus"):
        p.head += 1.6 * math.sin(math.tau * (u - a) / long)
        if kind == "focus" and u < a + 2.4:
            s.eyes = "focus"
            p.head_y += 1.4 * gate(u, a, a + 2.4, 0.5, 0.5)
    elif kind == "reread":
        lean = gate(u, a, b, 0.7, 0.6)
        p.y += 1.4 * lean
        p.head_y += 3.0 * lean
        p.head += 3.0 * d * lean
    elif kind == "slip":
        oh = gate(u, a, a + 0.95, 0.06, 0.3)
        s.eye_scale = 1.0 + 0.13 * oh
        p.head_y -= 1.8 * oh
        p.head += 5.0 * d * gate(u, a + 0.25, b, 0.4, 0.6)
        p.look = 2.4 if u < a + 1.9 else 0.6
    elif kind == "glance":
        _at_you(s, bit, 0.9)
    elif kind == "neck":
        over = gate(u, a, a + 0.55 * long, 0.5, 0.45) - gate(u, a + 0.45 * long, b, 0.6, 0.45)
        p.head += 13.0 * d * over
        p.head_y -= 1.0 * abs(over)
        p.torso -= 2.0 * d * over
        p.y -= 1.6 * gate(u, a, b, 0.5, 0.5)
        if a + 0.25 < u < b - 0.35:
            s.eyes = "closed"
    elif kind == "nod":  # yes, like that. To herself: no smile
        dip = arc(u, a + 0.35, a + 0.8) + 0.55 * arc(u, a + 0.95, a + 1.35)
        p.head_y += 5.0 * dip


def typing_away(s: Stage) -> None:
    """She sits down with her laptop and stays: words, thoughts, long pages
    read with her hands at rest, a slip. One last key, and it is done."""
    u, d, p, end = s.u, s.take.side, s.pose, s.length
    up_at = end - RISE
    back = up_at - 0.15
    shut = back - 3.45  # her hand is on the lid
    seat(s, up_at)
    way = _fetch(s, d, 0.95, back)
    ready = 0.95 + FETCH

    # Laid down flat, its lid opened; and the other way round.
    flat = gate(u, ready + 0.05, back - 1.5, 0.5, 0.45)
    lid = gate(u, ready + 1.0, shut + 0.85, 0.65, 0.6)
    held = 1.0 - gate(u, ready - 0.1, back - 1.45, 0.35, 0.4)
    turn = lid if lid > 0.0 else flat - 1.0
    high = 0.3 + 0.7 * abs(turn)
    s.prop = _carry(
        LAPTOP,
        d,
        way,
        held=held,
        rest=(0.0, 188.0 + 12.0 * flat),
        high=high,
        turn=turn,
        ground=True,
    )
    # The hands leave its sides before they go behind the lid.
    if s.prop is not None and ready + 0.8 < u < shut + 1.2:
        s.prop = replace(s.prop, layer="over")

    begin, enter = ready + 2.35, shut - 1.75
    work = _work(s.take.dice, begin, enter - 0.5)
    at_it = gate(u, ready, shut + 1.6, 0.5, 0.6)
    _look(p, 0.0, 2.7, at_it)
    p.head_y += 2.6 * at_it
    p.head += 4.2 * at_it  # level: she reads
    p.head_yaw -= 3.0 * at_it
    i = _latest(work.bits, u)
    bit = work.bits[i] if i >= 0 and u < work.bits[i].end else None
    if begin <= u < enter:
        _along_the_line(s, work.lines)
    dx, dy, propped = _posture(s, work.sits, gate(u, begin, shut + 0.1, 0.1, 0.9))
    sway = _settled(work.bits, i, u) * at_it
    p.torso += 1.2 * sway
    p.x += 1.2 * sway
    dx += 1.2 * sway

    after = gate(u, enter + 0.22, shut + 0.1, 0.35, 0.4)
    # The last key gets the whole hand.
    blow = 17.0 * gate(u, enter - 0.45, enter, 0.3, 0.09) + 3.0 * after
    _typing_hands(s, work, bit, way, _Desk(ready, begin, shut, back, dx, dy, propped, blow))
    if bit is not None:
        _at_work(s, bit)
    _done(s, enter, shut, after)
    _linger(s, d, up_at)
    glow = gate(u, ready + 1.25, shut + 0.75, 0.6, 0.4)
    s.other = _lit(p, glow * (0.8 + 0.06 * math.sin(0.9 * u)))
    s.blink = s.at(ready + 1.5)


_KNEE = (41.0, 160.0)


@dataclass(frozen=True, slots=True)
class _Desk:
    """What her hands have to know: the moments, and how her body sits."""

    ready: float  # the laptop is in front of her
    begin: float  # the first word
    shut: float
    back: float
    dx: float  # how far her body went: the keys stay where they are
    dy: float
    propped: float  # how much of her cheek is in the hand that leads
    blow: float  # that hand off the keys, before the last one and after


def _typing_hands(s: Stage, work: _Work, bit: _Bit | None, way: _Way, at: _Desk) -> None:
    """To the lid and round it, onto the keys, onto her knees, to her cheek."""
    u, d, p = s.u, s.take.side, s.pose
    mine, other = (_on_keys(taps, u) for taps in work.keys)
    # Her shoulders go along with whichever hand is at it.
    p.torso += 0.14 * (mine[1] - other[1]) * d
    x, y = _moves(
        u,
        (31.0, 152.0),
        (
            (at.ready + 0.05, 0.5, 33.0, 170.0),
            (at.ready + 0.48, 0.3, 46.0, 166.0),
            (at.ready + 0.72, 0.36, 13.0, 164.0),
            (at.ready + 1.0, 0.6, 17.0, KEYS - 6.0),
            (at.ready + 1.75, 0.4, 17.0, KEYS),
            (at.shut + 0.25, 0.6, 13.0, 164.0),
            (at.shut + 0.87, 0.34, 46.0, 166.0),
            (at.shut + 1.24, 0.3, 33.0, 170.0),
            (at.back - 1.95, 0.45, 31.0, 152.0),
        ),
    )
    busy = gate(u, at.begin - 0.3, at.shut, 0.2, 0.2)
    knee = gate(u, bit.start, bit.end, 0.6, 0.6) if bit is not None and bit.kind == "read" else 0.0
    rests = bit.hand if bit is not None else 0
    x, y = x + (mine[0] - d * at.dx) * busy, y + (mine[1] - at.dy) * busy - at.blow
    _bring(s, d, (x, y), way)
    _hand(s, d, _KNEE, knee * (rests & 1) * (1.0 - at.propped))
    _cheek(s, d, at.propped)
    x, y = _moves(
        u,
        (31.0, 152.0),
        (
            (at.ready + 0.05, 0.5, 33.0, 170.0),
            (at.ready + 0.6, 0.35, 46.0, 166.0),
            (at.ready + 1.45, 0.5, 17.0, KEYS),
            (at.shut + 0.5, 0.5, 46.0, 166.0),
            (at.shut + 1.32, 0.3, 33.0, 170.0),
            (at.back - 1.95, 0.45, 31.0, 152.0),
        ),
    )
    both = gate(u, 0.95 + 1.2, at.back - 1.0, 0.42, 0.4)
    _hand(s, -d, (x + (other[0] + d * at.dx) * busy, y + (other[1] - at.dy) * busy), both)
    _hand(s, -d, _KNEE, knee * (rests >> 1))


def _along_the_line(s: Stage, lines: tuple[_Row, ...]) -> None:
    """Her eyes on what stands there, and back to the next line."""
    i = bisect_right(lines, (s.u, math.inf, 0)) - 1
    if i >= 0:
        at, long, stops = lines[i]
        s.pose.look = -3.2 + 6.4 * _steps((s.u - at) / long, stops)
        s.pose.look_y += 0.45 * (i % 3) - 0.4


def _done(s: Stage, enter: float, shut: float, after: float) -> None:
    """She sits back, looks at it, looks at you."""
    u, d, p = s.u, s.take.side, s.pose
    p.head_y += 2.4 * arc(u, enter - 0.06, enter + 0.3)
    p.y -= 1.6 * after
    p.head_y -= 3.0 * after
    p.head -= 4.0 * d * after
    if enter + 0.45 < u < shut + 0.05:
        s.eyes = "joy"
        p.look_y = -0.4 if u > enter + 0.95 else 2.0


# -- 37 Watching along -----------------------------------------------------------------------

TABLET = _Shape("tablet", (24.0, 1.0), -80.0, 0.72)
_SEEN = {"lean": 3.8, "smile": 2.6, "tilt": 6.0, "shift": 1.8, "laugh": 2.4, "wide": 1.8}
_ARMS = {"floor": (49.0, 170.0), "knee": (39.0, 161.0), "cheek": (39.0, 161.0)}


@dataclass(frozen=True, slots=True)
class _Held:
    """How she has it from ``start`` on: on which knee (1 where she took it
    out, -1 the other), and what the arm that is free does."""

    start: float
    knee: float
    arm: str
    swap: bool = False


@dataclass(frozen=True, slots=True)
class _Film:
    looks: tuple[tuple[float, float, float], ...]  # when, and where to on the picture
    bits: tuple[_Bit, ...]
    holds: tuple[_Held, ...]


def _changes(rng: random.Random, start: float, end: float) -> tuple[_Held, ...]:
    """One arm tires, or the other: once in a short film, two or three times
    in a long one."""
    long = end - start
    n = 1 if long < 100.0 else 2 if long < 240.0 else 3
    out = [_Held(start - 0.6, 1.0, rng.choice(("floor", "knee", "cheek")))]
    swap = rng.random() < 0.6
    for i in range(n):
        last = out[-1]
        at = start + long * (i + rng.uniform(0.8, 1.2)) / (n + 1)
        arm = rng.choice([a for a in _ARMS if a != last.arm])
        out.append(_Held(at, -last.knee if swap else last.knee, arm, swap))
        swap = not swap
    return tuple(out)


@lru_cache(maxsize=8)
def _film(dice: tuple[float, ...], start: float, end: float) -> _Film:
    rng = random.Random(repr(dice))
    looks, t = [], start
    while t < end:
        looks.append((t, rng.uniform(-2.4, 2.4), rng.uniform(1.9, 3.2)))
        t += rng.choice((rng.uniform(0.35, 0.9), rng.uniform(1.0, 3.2)))
    holds = _changes(rng, start, end)
    bits: list[_Bit] = []
    deck: list[str] = []
    t = start + rng.uniform(6.0, 12.0)
    share = start + rng.uniform(28.0, 60.0)  # she has to forget herself first
    while True:
        for held in holds[1:]:
            if held.start - 7.0 < t < held.start + 5.0:
                t = held.start + rng.uniform(8.0, 13.0)
        if t > share:
            kind, share = "share", t + rng.uniform(70.0, 130.0)
        else:
            if not deck:
                deck = list(_SEEN)
                rng.shuffle(deck)
                if bits and deck[-1] == bits[-1].kind:
                    deck.reverse()
            kind = deck.pop()
        long = _SEEN.get(kind, 2.4) * rng.uniform(0.85, 1.2)
        if t + long > end - 1.5:
            break
        bits.append(_Bit(kind, t, t + long, rng.uniform(-1.0, 1.0)))
        t += rng.uniform(12.0, 25.0)
    return _Film(tuple(looks), tuple(bits), holds)


def _seen(s: Stage, bit: _Bit) -> float:
    """What the film does to her. Returns how far the tablet leans back for it."""
    p, u, a, b = s.pose, s.u, bit.start, bit.end
    kind, d = bit.kind, s.take.side
    w = gate(u, a, b, 0.6, 0.7)
    if kind == "lean":
        p.y += 1.8 * w
        p.head_y += 4.0 * w
        p.head += 2.0 * d * w
        s.eye_scale = 1.0 + 0.07 * w
        return -0.3 * w
    if kind == "smile":
        p.head -= 3.5 * d * w
        if a + 0.5 < u < b - 0.4:
            s.eyes = "joy"
    elif kind == "tilt":
        p.head += 9.0 * d * gate(u, a, b, 0.8, 0.9)
        p.torso += 1.5 * d * w
    elif kind == "shift":
        p.y -= 3.0 * arc(u, a + 0.1, a + 0.8)
        p.x += 3.0 * d * gate(u, a + 0.15, b, 0.5, 0.7)
        p.torso -= 3.0 * d * arc(u, a, a + 1.0)
        p.head += 3.0 * d * arc(u, a + 0.1, a + 1.1)
    elif kind == "laugh":
        t = (u - a - 0.45) * 4.4
        beat = math.sin(math.pi * (t % 1.0)) ** 2 * 0.8 ** math.floor(t) if 0.0 < t < 4.0 else 0.0
        s.quiver_y = -1.7 * beat
        s.quiver_head = 1.3 * beat * d
        p.head -= 4.0 * d * w
        p.head_y -= 1.0 * w
        if a + 0.3 < u < b - 0.3:
            s.eyes = "joy"
        s.blush = 0.5 * w
    elif kind == "wide":
        w = gate(u, a, b, 0.12, 0.6)
        s.eye_scale = 1.0 + 0.2 * w
        p.head_y -= 2.6 * w
        p.y -= 1.4 * w
        return -0.15 * w
    elif kind == "share":
        return 0.35 * _at_you(s, bit, 1.0)  # did you see that?
    return 0.0


# How she slumps for each arm, away from the tablet (> 0 towards it): across,
# down, her body's lean, her head's tilt, and how far that sinks.
_SLUMP = {
    "floor": (-4.5, 3.6, -8.0, 7.0, 3.6),
    "knee": (-1.5, 4.4, -3.0, 5.0, 5.0),
    "cheek": (-3.5, 4.0, -6.5, -7.0, 4.6),
}


@dataclass(slots=True)
class _Lap:
    """Where the tablet is and which hands are at it, this frame."""

    knee: float = 0.0  # -1 to 1: 0 in the middle
    up: float = 0.0  # 1 on a knee, 0 in her lap
    dip: float = 0.0
    on: list[float] = field(default_factory=lambda: [1.0, 1.0])  # the hand that leads, the other
    cheek: list[float] = field(default_factory=lambda: [0.0, 0.0])
    rest: list[_Pt] = field(default_factory=lambda: [_ARMS["knee"], _ARMS["knee"]])
    slump: list[float] = field(default_factory=lambda: [0.0] * 5)
    shake: list[float] = field(default_factory=lambda: [0.0, 0.0])


def _in_her_lap(holds: tuple[_Held, ...], u: float) -> _Lap:
    """The hand that takes over is there before the other lets go. When it
    does, the tablet sinks a little and is caught."""
    lap = _Lap()
    for i, held in enumerate(holds):
        if u < held.start:
            break
        t = u - held.start
        free = 1 if held.knee > 0.0 else 0
        if i == 0 or held.swap:
            comes, goes = (0.1, 1.0) if i == 0 else (1.0, 2.3)
            lap.on[1 - free] += (1.0 - lap.on[1 - free]) * ramp(t, 0.25, 0.85)
            lap.cheek[1 - free] *= 1.0 - ramp(t, 0.0, 0.9)
            lap.knee += (held.knee - lap.knee) * ramp(t, comes, 1.3)
            lap.up = max(lap.up, ramp(t, comes, 1.1))
            lap.on[free] *= 1.0 - ramp(t, goes, 0.8)
            lap.dip += arc(t, goes + 0.1, goes + 0.55) - 0.35 * arc(t, goes + 0.55, goes + 1.0)
            if held.swap:  # that one was tired
                lap.shake[free] = math.sin(17.0 * t) * gate(t, goes + 0.7, goes + 1.6, 0.2, 0.3)
        else:
            goes = 0.0
        x, y = lap.rest[free]
        to, w = _ARMS[held.arm], ramp(t, goes, 1.0)
        lap.rest[free] = x + (to[0] - x) * w, y + (to[1] - y) * w
        settles = ramp(t, goes + 0.5, 1.2)
        lap.cheek[free] += (float(held.arm == "cheek") - lap.cheek[free]) * settles
        come = ramp(t, goes, 1.8)
        for j, value in enumerate(_SLUMP[held.arm]):
            aim = value if j in (1, 4) else value * held.knee
            lap.slump[j] += (aim - lap.slump[j]) * come
    return lap


def watching_along(s: Stage) -> None:
    """She sits down with a tablet, props it on one knee, sinks into herself
    and is gone: only her eyes move. Now and then the film gets through to
    her, an arm gets tired, or she remembers that you are there."""
    u, d, p, end, dice = s.u, s.take.side, s.pose, s.length, s.take.dice
    up_at = end - RISE
    back = up_at - 0.15
    over = back - 4.0  # the film has ended
    seat(s, up_at)
    way = _fetch(s, d, 0.95, back, (62.0, 124.0))
    ready = 0.95 + FETCH
    film = _film(dice, ready + 1.9, over)

    watching = gate(u, ready - 0.2, over + 2.4, 0.5, 0.6)
    lap = _in_her_lap(film.holds, u)
    # Both hands at it again, and down into the middle of her lap.
    last = ramp(u, over + 0.35, 0.95)
    for i in (0, 1):
        lap.on[i] += (1.0 - lap.on[i]) * last
        lap.cheek[i] *= 1.0 - ramp(u, over, 0.95)
    centre = ramp(u, over + 1.05, 0.9)
    lap.knee *= 1.0 - centre
    lap.up *= 1.0 - centre
    _slumped(s, lap, 1.0 - ramp(u, over + 0.6, 1.4), watching)

    p.head_y += 1.6 * watching
    p.head += 3.6 * watching
    i = bisect_right(film.looks, (u, math.inf, math.inf))
    look = film.looks[i - 1][1:] if i else (0.0, 2.4)
    _look(p, look[0] + 1.8 * d * lap.knee, look[1], watching)

    # Too far, too near, and like this.
    lean = 0.9 * gate(u, ready, ready + 1.0, 0.45, 0.45)
    lean += (0.2 + 0.2 * dice[0]) * ramp(u, ready + 1.1, 0.4) + 0.5 * lap.dip
    now = _latest(film.bits, u)
    if now >= 0 and u < film.bits[now].end:
        lean += _seen(s, film.bits[now])
    p.head += 2.0 * _settled(film.bits, now, u) * watching
    down = gate(u, over + 1.2, back - 1.0, 0.8, 0.5)
    lean += (1.0 - lean) * down
    p.head_y += 1.6 * down
    if over + 2.0 < u < over + 2.8:  # that was nice
        s.eyes = "joy"
        p.look, p.look_y = 0.0, -0.4
    s.blink = s.at(over + 0.55) or s.at(over + 1.05) or s.at(ready + 1.5)

    tilt = 10.0 * lap.knee * (1.0 + 0.5 * lap.dip)
    place = 19.0 * lap.knee, 156.0 - 12.0 * lap.up + 5.0 * down + 3.4 * lap.dip
    _at_the_tablet(s, lap, place, tilt, way)
    held = 1.0 - gate(u, ready - 0.05, back - 1.4, 0.3, 0.35)
    rest = place[0] * d, place[1]
    s.other = _carry(TABLET, d, way, held=held, rest=rest, angle=tilt * d, turn=lean)
    light = gate(u, ready + 0.2, over + 1.2, 0.7, 0.8)
    slow = math.sin(0.43 * u + 6.0 * dice[1]) * math.sin(0.19 * u + 6.0 * dice[2])
    _linger(s, d, up_at)
    s.prop = _lit(p, light * (0.68 + 0.16 * math.sin(0.7 * u)), 0.5 + 0.7 * slow)


def _slumped(s: Stage, lap: _Lap, stays: float, watching: float) -> None:
    """Her weight goes away from the tablet, onto the arm that is free."""
    p, d = s.pose, s.take.side
    x, y, torso, head, head_y = (v * stays for v in lap.slump)
    p.x += x * d
    p.y += y
    p.torso += torso * d
    p.head += head * d
    p.head_y += head_y
    p.yaw += 8.0 * d * lap.knee
    p.head_yaw += (9.0 * d * lap.knee - 3.0) * watching


def _at_the_tablet(s: Stage, lap: _Lap, place: _Pt, tilt: float, way: _Way) -> None:
    """Each hand on its edge of it, or where that arm rests."""
    d, a = s.take.side, math.radians(tilt)
    both = gate(s.u, 0.95 + 1.2, s.length - RISE - 1.15, 0.42, 0.4)
    for i, side in enumerate((1.0, -1.0)):
        on = lap.on[i]
        edge = (
            side * place[0] + 25.0 * math.cos(a),
            place[1] + side * 25.0 * math.sin(a) + 2.0,
        )
        x, y = lap.rest[i]
        x, y = x + (edge[0] - x) * on + 2.6 * lap.shake[i], y + (edge[1] - y) * on
        if i == 0:
            _bring(s, d, (x, y), way)
        else:
            _hand(s, -d, (x, y), both)
        _cheek(s, side * d, lap.cheek[i])


# -- 14 Pencil notes -------------------------------------------------------------------------

NOTEBOOK = _Shape("notebook", (22.0, 3.0), -76.0, 0.72)
PAGE_TILT = 5.0
_LINES: tuple[tuple[float, float, float], ...] = (
    # Where the point goes on the page, as ``fold_props.desk`` draws it.
    (-14.0, 16.0, -9.0),
    (-14.0, 8.0, -2.0),
    (-3.0, 8.0, -3.0),
    (-14.0, 14.0, 5.0),
    (-14.0, 3.0, 12.0),
    (5.0, 5.5, 12.0),
)
_CROSSED, _STOP = 2, 5
_WRITES = (2.3, 1.7, 0.55, 2.5, 1.4, 0.18)


@lru_cache(maxsize=8)
def _notes(dice: tuple[float, ...], start: float, end: float) -> tuple[_Bit, ...]:
    """Her lines and what comes between them, in the time there is: the lines
    a little slower when there is more of it, the pauses longer."""
    first, second = ("away", "shift") if dice[0] > 0.5 else ("shift", "away")
    pauses = {"think": 0.7 + 0.8 * dice[1], "frown": 0.95, first: 0.0, second: 0.0, "rest": 0.3}
    pauses["away"], pauses["shift"] = 2.6, 1.3
    slow = min(max((end - start) / 15.4, 1.0), 1.3)
    spare = end - start - slow * sum(_WRITES) - sum(pauses.values())
    pauses["think"] += 0.45 * spare
    pauses["away"] += 0.35 * spare
    pauses["shift"] += 0.2 * spare
    bits, t = [], start
    for i, kind in enumerate((*pauses, "")):
        bits.append(_Bit("write", t, t + slow * _WRITES[i], float(i)))
        t = bits[-1].end
        if kind:
            bits.append(_Bit(kind, t, t + pauses[kind], float(i)))
            t = bits[-1].end
    return tuple(bits)


def _writing(
    bits: tuple[_Bit, ...], now: _Bit | None, u: float
) -> tuple[float, float, float, float]:
    """Where the point of the pencil is on the page, how much stands there, and
    how far she has moved the page along."""
    x, y, lift, ink = _LINES[0][0], _LINES[0][2], 1.0, 0.0
    moved = 0.0
    for bit in bits:
        i = int(bit.pose)
        if bit.kind == "shift":
            moved = 4.0 * ramp(u, bit.start + 0.35, 0.5)
        if bit.kind != "write":
            continue
        ax, bx, row = _LINES[i]
        go = ramp(u, bit.start - 0.42, 0.36)
        x, y = x + (ax - x) * go, y + (row - y) * go
        if u >= bit.start:
            share = clamp01((u - bit.start) / (bit.end - bit.start))
            if i == _CROSSED:
                share = 0.5 - 0.5 * math.cos(3.0 * math.pi * share)
            x = ax + (bx - ax) * share
            ink = i + clamp01((u - 0.06 - bit.start) / (bit.end - bit.start))
        lift += (0.0 - lift) * ramp(u, bit.start - 0.16, 0.14)
        lift += (1.0 - lift) * ramp(u, bit.end + 0.05, 0.25)
    if now is not None and now.kind == "write" and now.pose not in (_CROSSED, _STOP):
        y -= 2.6 * abs(math.sin(10.4 * u)) * (0.65 + 0.35 * math.sin(4.3 * u))
        x += 1.2 * math.sin(20.8 * u)
    return x, y - 5.0 * lift, ink, moved


def _on_page(x: float, y: float) -> _Pt:
    a = math.radians(PAGE_TILT)
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def pencil_notes(s: Stage) -> None:
    """A notebook, and the pencil from behind her ear. She writes, crosses a
    word out, looks for a better one in the air, and ends with a full stop."""
    u, up_at = s.u, s.length - RISE
    back = up_at - 0.15
    seat(s, up_at)
    way = _fetch(s, -1.0, 0.95, back)
    ready = 0.95 + FETCH
    ear, home = ready - 0.15, back - 3.1  # the pencil comes out, and goes back
    begin, stop = ear + 1.75, home - 1.9
    bits = _notes(s.take.dice, begin, stop)

    now = next((b for b in bits if b.start <= u < b.end), None)
    x, y, ink, moved = _writing(bits, now, u)

    # The notebook lies on her lap, one hand on its edge.
    calm = gate(u, home + 0.9, back - 1.0, 0.4, 0.3)
    leaf = (-2.0 - moved * (1.0 - calm), 161.0)
    held = 1.0 - gate(u, ready - 0.05, back - 1.4, 0.3, 0.35)
    _bring(s, -1.0, (24.0 - leaf[0] - 2.0, 163.0), way)
    s.prop = _carry(
        NOTEBOOK, -1.0, way, held=held, rest=leaf, angle=PAGE_TILT * way.front, turn=ink
    )

    # Up to the side of her head, down to the page, and the same way back.
    dx, dy = _on_page(x, y)
    tap = 0.0
    if now is not None and now.kind == "away":
        middle = 0.5 * (now.start + now.end)
        tap = pulse(u, middle, 0.08) + pulse(u, middle + 0.32, 0.08)
    page = (leaf[0] + dx + 6.6, leaf[1] + dy - 13.0 + 5.0 * tap)
    # By her side first: straight across her shoulder the elbow would whip.
    at_ear, beside = gate(u, ear, home + 1.15, 0.6, 0.6), gate(u, ear + 0.7, home + 0.2, 0.5, 0.5)
    off_ear = gate(u, ear + 1.05, home - 0.15, 0.6, 0.55)
    s.hands(None, (53.0, 96.0), at_ear)
    s.hands(None, (42.0, 139.0), beside)
    s.hands(None, page, off_ear)
    there = gate(u, ear + 0.62, home + 0.68, 0.22, 0.2)
    if there > 0.0:
        s.other = Prop("pencil", there, 26.0 + 50.0 * (1.0 - off_ear), grip=1.0, side=1)

    _bent_over(s, x, ear, home)
    if now is not None:
        _over_notes(s, now)
    _read_again(s, stop, home)
    _linger(s, -1.0, up_at)
    s.blink = s.at(ear + 1.2) or s.at(stop + 1.0)


def _bent_over(s: Stage, x: float, ear: float, home: float) -> None:
    """Up to the pencil, then down over the page, along with the line."""
    u, p = s.u, s.pose
    reach = gate(u, ear - 0.05, ear + 0.85, 0.3, 0.35) + gate(u, home + 0.1, home + 1.0, 0.3, 0.35)
    p.look += (4.0 - p.look) * reach
    p.look_y -= 1.0 * reach
    p.head -= 5.0 * reach
    w = gate(u, ear + 0.95, home + 0.15, 0.5, 0.4)
    _look(p, -1.6 + 0.17 * x, 3.7, w)
    p.head_y += 3.4 * w
    p.head += (8.0 + 0.17 * x) * w
    p.torso += 1.2 * w


def _read_again(s: Stage, stop: float, home: float) -> None:
    """The full stop is firm. She sits back to see how it reads."""
    u, p = s.u, s.pose
    after = gate(u, stop + 0.12, home + 0.1, 0.5, 0.5)
    p.y -= 1.8 * after
    p.head_y -= 3.6 * after
    p.head -= 6.0 * after
    p.head_y += 2.6 * arc(u, stop - 0.15, stop + 0.2)
    if after > 0.3:
        p.look = -3.0 + 5.0 * _steps((u - stop - 0.3) / 0.9, 5)
        if u > stop + 1.15:
            s.eyes = "joy"


def _over_notes(s: Stage, bit: _Bit) -> None:
    """Her face over the page."""
    p, u, a, b = s.pose, s.u, bit.start, bit.end
    if bit.kind == "write":
        if bit.pose in (0.0, 3.0) and u < a + 1.7:
            s.eyes = "focus"
    elif bit.kind == "frown":  # that is not the word
        w = gate(u, a, b + 0.3, 0.25, 0.4)
        p.head -= 7.0 * w
        p.head_y -= 1.0 * w
        s.eyes = "doubt"
    elif bit.kind == "away":
        w = gate(u, a + 0.08, b, 0.45, 0.45)
        eyes = gate(u, a, b - 0.25, 0.06, 0.06)
        _look(p, -4.4, -3.6, eyes)
        p.look += 5.6 * gate(u, 0.5 * (a + b) + 0.55, b - 0.25, 0.06, 0.06)  # or over there
        p.head -= 9.0 * w
        p.head_y -= 4.6 * w
        p.head_yaw -= 16.0 * w
        if u > b - 0.55:  # there it is
            s.eye_scale = 1.12
    elif bit.kind == "shift":
        p.head -= 3.0 * gate(u, a, b, 0.4, 0.4)
        p.look -= 1.4 * gate(u, a, b, 0.06, 0.1)
    elif bit.kind == "think" and b - a > 1.6:
        w = gate(u, a, b, 0.5, 0.5)
        p.head_y += 1.6 * w
        p.head -= 5.0 * w
        p.look = -3.4 + 5.2 * _steps(((u - a) / 1.4) % 1.0, 6)


# -- 17 Tea break ------------------------------------------------------------------------------

MUG = _Shape("mug", (16.0, 1.0), 0.0, 0.8)
_LAP, _CHEST, _LIPS = (30.0, 153.0), (26.0, 137.0), (25.0, 116.0)


def tea_break(s: Stage) -> None:
    """A mug of something hot. Steam first, then a sip that is too early,
    sometimes, then the one she sat down for."""
    u, d, p, end, dice = s.u, s.take.side, s.pose, s.length, s.take.dice
    up_at = end - RISE
    back = up_at - 0.15
    seat(s, up_at)
    way = _fetch(s, d, 0.95, back, (58.0, 134.0))
    ready = 0.95 + FETCH
    hot = dice[0] < 1.0 / 3.0
    lift = ready + 0.25
    first = lift + 3.1 + 0.5 * dice[1]  # the cup starts for her lips
    second = first + 3.6 + 0.8 * dice[2]
    third = max(second + 5.2, back - 5.4 - 1.2 * dice[3])

    sips = ((first, 0.6, 0.3), (second, 0.7, 1.15), (third, 0.7, 0.9))
    x, y = _moves(u, _LAP, ((lift, 0.75, *_CHEST), (third + 2.7, 0.8, *_LAP)))
    near = drinks = 0.0
    for i, (at, rise, stay) in enumerate(sips):
        fall = 0.34 if i == 0 and hot else 0.85
        w = gate(u, at, at + rise + stay + fall, rise, fall)
        near = max(near, w)
        drinks = max(drinks, gate(u, at + rise - 0.2, at + rise + stay + 0.3, 0.3, 0.35))
    x, y = x + (_LIPS[0] - x) * near + _round(near), y + (_LIPS[1] - y) * near
    _bring(s, d, (x, y), way)
    # Later the other hand joins, round the warm side of it.
    both = gate(u, second + 2.7, third - 0.25, 0.6, 0.5)
    _hand(s, -d, (6.0, 140.0), both)
    slosh = 2.0 * math.sin(7.0 * u) * arc(u, first + 0.85, first + 1.7) * hot
    clock = u + 1.3 * (ramp(u, lift + 1.5, 0.5) + ramp(u, lift + 2.3, 0.5))
    s.prop = _carry(MUG, d, way, angle=d * (-13.0 * drinks + slosh), turn=clock)

    w = gate(u, ready, back - 1.3, 0.5, 0.5)
    _look(p, 0.9 * d, 3.2, w)
    p.head += 3.0 * w
    p.head_y += 5.0 * near  # the head comes to meet the cup
    p.head_x += 5.0 * d * near
    p.head -= 5.0 * d * drinks
    if second + 0.55 < u < second + 2.35 or third + 0.6 < u < third + 1.7:
        s.eyes = "closed"
    _too_hot(s, lift, first, hot)
    _content(s, second, third)
    _linger(s, d, up_at)
    s.blink = s.at(second + 3.72) or s.at(ready + 0.3)


def _too_hot(s: Stage, lift: float, first: float, hot: bool) -> None:
    """Two small breaths over it: back a little, then forward. When that was
    not enough, she starts back and blows once more."""
    u, d, p = s.u, s.take.side, s.pose
    for at in (lift + 1.35, lift + 2.15, *((first + 2.2,) if hot else ())):
        p.head_y += 3.4 * arc(u, at + 0.18, at + 0.62) - 1.4 * arc(u, at - 0.12, at + 0.2)
        p.chest += 0.7 * arc(u, at - 0.25, at + 0.25)
        s.lids = max(s.lids, 0.45 * arc(u, at + 0.12, at + 0.66))
    burnt = gate(u, first + 0.84, first + 2.0, 0.12, 0.6) * hot
    p.head_y -= 6.0 * burnt
    p.y -= 2.0 * burnt
    p.head += 6.0 * d * burnt
    if hot and first + 0.84 < u < first + 1.45:
        s.eyes = "effort"


def _content(s: Stage, second: float, third: float) -> None:
    """That is what she wanted: everything comes down a little."""
    u, d, p = s.u, s.take.side, s.pose
    ease = gate(u, second + 1.9, third + 0.2, 0.9, 0.8)
    p.y += 1.8 * ease
    p.ly += 1.4 * ease
    p.ry += 1.4 * ease
    p.head += 4.0 * s.take.size * d * ease
    if second + 2.35 < u < second + 3.7:
        s.eyes = "joy"
    s.blush = 0.6 * gate(u, second + 1.6, third, 0.5, 1.2)
    # Then she looks at nothing for a while, and once at you.
    far = gate(u, second + 3.7, third - 0.4, 0.06, 0.1)
    _look(p, -3.2 * d, -1.6, far)
    p.head_yaw -= (15.0 if d > 0.0 else 0.0) * gate(u, second + 3.75, third - 0.2, 0.7, 0.7)
    you = gate(u, third + 1.9, third + 3.2, 0.06, 0.1)
    _look(p, 0.0, -0.5, you)
    if third + 2.1 < u < third + 3.1:
        s.eyes = "joy"


# -- 28 Water break ------------------------------------------------------------------------------

GLASS = _Shape("glass", (9.0, 3.0), 0.0, 0.85)


def water_break(s: Stage) -> None:
    """Three good gulps, a wipe with the back of her hand, and the glass goes
    up to you: you too?"""
    u, d, p, end, dice = s.u, s.take.side, s.pose, s.length, s.take.dice
    size, spare = s.take.size, clamp01((end - 9.0) / 1.5)
    back = end - 0.35 - 0.5 * spare
    way = _fetch(s, d, 0.15, back, (56.0, 136.0))
    up = 0.15 + FETCH + 0.1 + 0.35 * dice[1] * spare
    # No two gulps the same distance apart, and not always three.
    gulps = [up + 0.72, up + 1.24 + 0.14 * dice[2], up + 1.84 + 0.2 * dice[3]]
    if dice[4] < 0.3:
        gulps = gulps[:2]
    down = gulps[-1] + 0.68
    offer = back - 1.46 - 1.35
    again = dice[0] > 0.5 and offer - down > 2.3
    last = offer - 1.35  # one more small sip
    level = 0.92 - sum(0.17 * ramp(u, at - 0.1, 0.4) for at in gulps)
    level -= 0.08 * ramp(u, last + 0.5, 0.3) * again
    near = gate(u, up, down + 0.6, 0.6, 0.6)
    tip = gate(u, up + 0.45, down + 0.25, 0.3, 0.35) * (0.55 + 0.45 * ramp(u, gulps[0], 1.3))
    if again:
        near += gate(u, last, last + 1.35, 0.5, 0.5)
        tip += 0.62 * gate(u, last + 0.35, last + 1.05, 0.25, 0.3)
    rest, lips, show = (27.0, 140.0), (17.0, 107.0), (56.0, 112.0)
    x, y = rest[0] + (lips[0] - rest[0]) * near + _round(near), rest[1] + (lips[1] - rest[1]) * near
    cheers = gate(u, offer, back - 1.2, 0.5, 0.4)
    clink = arc(u, offer + 0.5, offer + 0.85)
    x, y = x + (show[0] - x) * cheers, y + (show[1] - 4.0 * clink - y) * cheers
    _bring(s, d, (x, y), way)
    s.prop = _carry(GLASS, d, way, angle=d * (-46.0 * tip + 6.0 * cheers), turn=level)

    w = gate(u, 0.15 + FETCH - 0.2, up + 0.5, 0.2, 0.3)
    _look(p, 1.5 * d, 3.4, w)
    p.head -= 11.0 * size * d * tip
    p.head_y -= 3.0 * size * tip
    p.torso -= 2.2 * d * tip
    for i, at in enumerate(gulps):
        p.head_y += (2.7 - 0.35 * i) * size * arc(u, at, at + 0.34)
        p.y += 0.9 * arc(u, at + 0.05, at + 0.4)
    if up + 0.5 < u < down + 0.3 or (again and last + 0.4 < u < last + 1.0):
        s.eyes = "closed"
    _refreshed(s, down, offer)
    _you_too(s, offer, back - 1.2, cheers)
    _linger(s, d, back - 0.25)


def _refreshed(s: Stage, down: float, offer: float) -> None:
    """Ah. The shoulders come down with her breath, and a wipe."""
    u, d, p = s.u, s.take.side, s.pose
    sigh = gate(u, down + 0.35, down + 1.7, 0.45, 0.7)
    p.y += 2.4 * sigh
    p.head_y += 1.8 * sigh
    wipe = gate(u, down + 0.45, down + 2.1, 0.55, 0.75)
    across = gate(u, down + 0.9, down + 1.52, 0.32, 0.3)
    _hand(s, -d, (25.0 - 25.0 * across + 1.8 * _round(wipe), 107.0), wipe)
    p.head += 4.0 * d * (across - 0.4) * wipe
    if down + 0.3 < u < down + 0.95:
        s.lids = 0.4
    left = gate(u, down + 1.7, offer - 0.05, 0.06, 0.1)
    _look(p, 2.6 * d, 3.4, left)
    p.head += 5.0 * d * left


def _you_too(s: Stage, offer: float, until: float, cheers: float) -> None:
    u, d, p = s.u, s.take.side, s.pose
    at_you = gate(u, offer - 0.05, until - 0.05, 0.06, 0.1)
    _look(p, 0.0, -0.6, at_you)
    p.head += 8.0 * d * cheers
    p.torso += 2.0 * d * cheers
    p.y -= 1.4 * cheers
    if offer + 0.4 < u < until - 0.1:
        s.eyes = "joy"
    s.blush = 0.6 * cheers


# -- 31 Headphones ---------------------------------------------------------------------------------

BEAT = 0.62
_EAR = (54.0, 84.0)


def _music(s: Stage, start: float, end: float) -> None:
    """The beat gets into one hand, then into her head, and then, for a while,
    into all of her."""
    u, d, p, dice = s.u, s.take.side, s.pose, s.take.dice
    beat = (u - start) / (BEAT / s.take.tempo)
    if beat < 0.0 or u > end + 0.6:
        return
    n = math.floor(beat)
    down = (0.5 - 0.5 * math.cos(math.tau * beat)) ** 1.6
    # She misses one now and then, and comes in again.
    missed = n % 16 in (6 + int(4.0 * dice[2]), 13)
    accent = 1.0 if n % 4 == 0 else 0.72
    stop = 1.0 - ramp(u, end - 0.5, 0.6)
    into = ramp(u, start + 2.0 * BEAT, 5.0) * stop
    good_at = start + (0.38 + 0.16 * dice[3]) * (end - start)
    good = gate(u, good_at, good_at + 0.3 * (end - start), 1.6, 1.4) * stop
    taps = 0.0 if missed else down * accent
    _hand(s, d, (37.0, 160.0 - 6.5 * taps * stop), stop)
    p.head_y += (0.0 if missed else 5.2 * down * accent) * into
    sway = math.sin(math.pi * beat) * d
    p.x += (0.5 + 2.6 * good) * sway * into
    p.torso += (0.5 + 2.4 * good) * sway * into
    p.head -= (1.0 + 4.0 * good) * sway * into
    p.y += 1.5 * down * into * (0.4 + good)
    if good > 0.4:
        s.eyes = "closed"
        s.blush = 0.5 * good
    # In the good part one hand holds the cup closer; it goes up as it came down.
    near = gate(u, good_at + 0.6, good_at + 0.27 * (end - start), 0.95, 0.95)
    wide = 40.0 * near * (1.0 - near)
    x, y = 36.0 + (_EAR[0] - 36.0) * near + wide, 162.0 + (_EAR[1] - 162.0) * near
    _hand(s, d, (x, y), ramp(near, 0.0, 0.05))
    # And before and after it, the other comes up and plays along on a drum
    # that is not there.
    solos = (
        (start + (0.17 + 0.08 * dice[4]) * (end - start), 6.0),
        (good_at + 0.36 * (end - start), 9.0),
    )
    for at, beats in solos:
        w = gate(u, at, at + beats * BEAT, 0.6, 0.7) * stop
        if w > 0.0:
            hit = (1.0 - down) * (1.0 if n % 2 else 0.7)
            _hand(s, -d, (52.0 + 3.0 * (n % 2), 141.0 - 17.0 * hit), w)
            s.eyes = "joy" if w > 0.6 and beats > 6.0 else s.eyes
    for i in range(5):
        since = u - (start + (0.12 + 0.17 * i + 0.05 * dice[i]) * (end - start))
        if 0.0 < since < 2.8:
            k, side = since / 2.8, d if i % 2 else -d
            x = side * (67.0 + 9.0 * k + 3.0 * math.sin(4.0 * k + i))
            shown = math.sin(math.pi * k) ** 0.7
            lean = 9.0 * math.sin(5.0 * k + i)
            s.effects.append(
                Effect("note", x - 4.0, 92.0 - 42.0 * k, lean, shown, float(i % 3 == 0))
            )


def headphones(s: Stage) -> None:
    """She puts them on, sets one cup straight, and listens. The music finds
    her a little at a time."""
    u, d, p, end = s.u, s.take.side, s.pose, s.length
    up_at = end - RISE
    back = up_at - 0.15
    seat(s, up_at)
    way = _fetch(s, d, 0.95, back, (60.0, 124.0))
    ready = 0.95 + FETCH
    on = ready + 0.25  # the hands start for her head
    off = back - 2.75  # and come down from it
    you = off - 2.6
    music = on + 3.9

    front = (21.0, 148.0)
    _bring(s, d, front, way)
    _hand(s, -d, front, gate(u, 0.95 + 1.25, back - 1.0, 0.42, 0.4))
    # From her lap to her ears: wide, past her shoulders. One hand leads.
    for side, late in ((d, 0.0), (-d, 0.16)):
        fetch_up = gate(u, on + late, off + 0.75 + late, 0.75, 0.75)
        wide = 40.0 * fetch_up * (1.0 - fetch_up)
        x = front[0] + (_EAR[0] - front[0]) * fetch_up + wide
        _hand(s, side, (x, front[1] + (_EAR[1] - front[1]) * fetch_up), ramp(fetch_up, 0.0, 0.05))
    tug = gate(u, on + 1.35, on + 2.25, 0.3, 0.3)
    peel = gate(u, you + 0.95, off - 0.05, 0.45, 0.4)
    # In between they lie on her knees; the one that leads stays for the tug.
    for side, a, b in ((d, on + 2.3, you + 0.3), (-d, on + 1.25, off - 0.75)):
        lap = gate(u, a, b + 0.7, 0.75, 0.7)
        wide = 36.0 * lap * (1.0 - lap)
        x = _EAR[0] + (36.0 - _EAR[0]) * lap + wide * 0.4
        _hand(s, side, (x, _EAR[1] + (162.0 - _EAR[1]) * lap), ramp(lap, 0.0, 0.05))
    _music(s, music, you)
    pull = 0.35 * tug + 0.9 * peel
    if pull > 0.0:
        _hand(s, d, (_EAR[0] + 13.0 * pull, _EAR[1] + 3.0 * pull), min(1.0, 4.0 * pull))
    worn = gate(u, on + 0.72, off + 0.32, 0.3, 0.3)
    amount = 0.3 * ramp(way.reach, 0.55, 0.45) + 0.35 * way.out + 0.35 * way.front
    if amount > 0.01:
        s.prop = Prop(
            "headphones",
            amount,
            turn=worn + (pull if worn >= 1.0 else 0.0),
            grip=1.0 - way.front,
            side=1 if d > 0.0 else -1,
            layer="hands" if way.front > 0.0 else "behind",
        )

    w = gate(u, ready - 0.1, on + 0.5, 0.3, 0.3)
    p.look_y += (3.4 - p.look_y) * w
    p.head_y += 2.4 * gate(u, on + 0.3, on + 1.1, 0.35, 0.4)  # she ducks into them
    p.head += 7.0 * d * tug
    p.look += (4.0 * d - p.look) * tug
    # Is it on? She does not move at all.
    still = gate(u, on + 2.5, music + 0.6, 0.3, 0.5)
    _look(p, -1.8 * d, -1.4, still)
    p.head += 3.0 * still
    seen = gate(u, you, off + 0.2, 0.06, 0.1)
    _look(p, 0.0, -0.6, seen)
    p.head += 7.0 * d * gate(u, you + 0.1, off, 0.45, 0.5)
    if you < u < you + 0.5:
        s.eye_scale = 1.08
    if you + 0.75 < u < off - 0.1:
        s.eyes = "joy"
    _linger(s, d, up_at)
    s.blink = s.at(you - 0.05) or s.at(on + 1.0)
