"""What Moyena says when she brings up an earlier day (Milestone 3A). No Qt.

``Topic.COMPANION_RECALL`` is the one topic whose lines state something from
memory. Memory picks the fact and hands over its values as ready phrases
(``Recollection``); the words are the reviewed lines here. No line is written
by a model, and none says more than its fact holds:

* An answer the user clicked is said as what it is, a choice ("You picked
  ..."), in the words of the button. It is never turned into how the user
  was, felt or worked.
* A figure Moyena worked out is said as an estimate twice over: the line says
  that it is her count, and the value itself starts with "about"
  (``ESTIMATED_FIELDS``). Every such line asks whether it is right.
* Every value comes through a placeholder. No line has a digit or a number
  word, and no line compares days, praises, blames or gives a reason.
* Every line is a question with two answers and "Not now". The way to end
  these for good ("No look-backs") takes the place of "Not now" once one was
  turned down (``BehaviourPolicy.offerable``), and is always in the menu.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType

from moyena.appearance.expressions import Expression
from moyena.dialogue.catalogue import Line, Tone, plain_text
from moyena.dialogue.feedback import Reply

E = Expression
R = Reply
W, C, P = Tone.WARM, Tone.CURIOUS, Tone.PLAYFUL


class Shape(Enum):
    """What kind of fact a line can carry."""

    ANSWER = "answer"  # one answer, on one day
    REPEATED = "repeated"  # the same answer on several days
    ACTIVE = "active"  # how long the computer was in use on a day
    LONGEST = "longest"  # the longest session of a day
    KIND = "kind"  # the kind of app that was in front most


# The placeholders each shape fills, all of them and no others.
OBSERVED_FIELDS: Mapping[Shape, frozenset[str]] = MappingProxyType(
    {
        Shape.ANSWER: frozenset({"said", "when"}),
        Shape.REPEATED: frozenset({"said", "times"}),
    }
)
ESTIMATED_FIELDS: Mapping[Shape, frozenset[str]] = MappingProxyType(
    {
        Shape.ACTIVE: frozenset({"about", "when"}),
        Shape.LONGEST: frozenset({"about", "when"}),
        Shape.KIND: frozenset({"about", "when", "apps"}),
    }
)

# Is it the same today? / Did she count right?
AGAIN = (R.SAME_AGAIN, R.DIFFERENT, R.NOT_NOW)
ROUGHLY = (R.SOUNDS_RIGHT, R.NOT_QUITE, R.NOT_NOW)

_PSST = "Psst\u2026"

RECOLLECTIONS: Mapping[Shape, tuple[Line, ...]] = MappingProxyType(
    {
        Shape.ANSWER: (
            Line('You picked "{said}" {when}. Same again today?', E.CURIOUS, AGAIN, tone=C),
            Line('Your answer {when} was "{said}". How about today?', E.HAPPY, AGAIN, tone=W),
            Line(f'{_PSST} {{when}} you chose "{{said}}". Today too?', E.PLAYFUL, AGAIN, _PSST, P),
            Line('"{said}" was your pick {when}. Still the one?', E.THINKING, AGAIN, tone=C),
            Line('My tiny notebook has "{said}" {when}. And today?', E.HAPPY, AGAIN, tone=W),
            Line('"{said}", you told me {when}. Any update?', E.CURIOUS, AGAIN, tone=C),
        ),
        Shape.REPEATED: (
            Line('You picked "{said}" {times} this past week. Today too?', E.HAPPY, AGAIN, tone=W),
            Line('"{said}" came up {times} in the last week. Again today?', E.CURIOUS, AGAIN),
            Line('"{said}", {times} in a week. The usual today?', E.THINKING, AGAIN, tone=P),
            Line('You and "{said}", {times} this past week. Today too?', E.HAPPY, AGAIN, tone=P),
            Line(
                'Hehe, "{said}" {times} in a week. Same again today?',
                E.PLAYFUL,
                AGAIN,
                "Hehe,",
                P,
            ),
        ),
        Shape.ACTIVE: (
            Line("I counted {about} on the computer {when}. Sound right?", E.THINKING, ROUGHLY),
            Line("My rough tally {when}: {about} active. Close?", E.CURIOUS, ROUGHLY, tone=C),
            Line("My tiny clock got {about} active {when}. Is it right?", E.HAPPY, ROUGHLY),
            Line("My abacus says {about} active {when}. Trust it?", E.PLAYFUL, ROUGHLY, tone=P),
            Line(
                "By my count, {when} had {about} of computer time. Is that right?", E.HAPPY, ROUGHLY
            ),
        ),
        Shape.LONGEST: (
            Line("I make the longest stretch {when} {about}. Close?", E.THINKING, ROUGHLY),
            Line(
                "By my rough count, {when}'s longest stretch was {about}. Right?",
                E.CURIOUS,
                ROUGHLY,
            ),
            Line("Checking my sums: longest stretch {when}, {about}?", E.PLAYFUL, ROUGHLY, tone=P),
            Line("My abacus says {when} peaked at {about} straight. Close?", E.PLAYFUL, ROUGHLY),
            Line("My clock's best run {when}: {about}. Sound right?", E.HAPPY, ROUGHLY, tone=C),
        ),
        Shape.KIND: (
            Line(
                "By my tally, {apps} led {when} at {about}. Sound right?",
                E.CURIOUS,
                ROUGHLY,
            ),
            Line("My count {when}: {apps} in front for {about}. Close?", E.THINKING, ROUGHLY),
            Line("My tally {when}: {apps} won, with {about}. Right?", E.PLAYFUL, ROUGHLY, tone=P),
            Line("My chart {when}: {apps} on top at {about}. Agree?", E.HAPPY, ROUGHLY, tone=C),
            Line(
                "In front the most {when}, by my count: {apps}, {about}. Right?", E.HAPPY, ROUGHLY
            ),
        ),
    }
)


@dataclass(frozen=True, slots=True)
class Recollection:
    """One fact, ready to be said: the shape of its line and the phrases for
    the placeholders. ``repr`` hides them: they are what memory holds."""

    shape: Shape
    values: Mapping[str, str] = field(repr=False)


def render_recollection(line: Line, recollection: Recollection) -> str:
    """The words of ``line`` with the fact's values, first letter capitalised.
    A value is plain text and never read as a template."""
    values = {name: plain_text(value, 40) for name, value in recollection.values.items()}
    text = line.text.format_map(values)
    return plain_text(text[:1].upper() + text[1:])
