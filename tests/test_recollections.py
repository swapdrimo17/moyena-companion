"""The words of a recollection (Milestone 3A): what each line may say of a
fact from memory, whatever the fact is."""

from __future__ import annotations

import re
import string

import pytest

from moyena.dialogue.catalogue import CATALOGUE, REPLY_LABELS, Line
from moyena.dialogue.feedback import SILENCERS, Reply, silencers_for
from moyena.dialogue.recall_talk import _APPS, _QUESTIONS, about
from moyena.dialogue.recollections import (
    ESTIMATED_FIELDS,
    OBSERVED_FIELDS,
    RECOLLECTIONS,
    Recollection,
    Shape,
    render_recollection,
)
from moyena.state.schema import Topic
from tests.test_dialogue_catalogue import CLAIMS, NUMBER_WORDS, RETURN_WORDS

FIELDS = {**OBSERVED_FIELDS, **ESTIMATED_FIELDS}
LINES = [(shape, line) for shape, lines in RECOLLECTIONS.items() for line in lines]
SAID = [REPLY_LABELS[reply] for replies in _QUESTIONS for reply in replies]
# The longest phrase each placeholder can be given.
LONGEST = {
    "said": max(SAID, key=len),
    "when": "on Wednesday",
    "times": "20 times",
    "about": about(14 * 60 + 30),
    "apps": max(_APPS.values(), key=len),
}


def _said(shape: Shape, line: Line) -> str:
    values = {name: LONGEST[name] for name in FIELDS[shape]}
    if shape in ESTIMATED_FIELDS:
        values["when"] = "yesterday"
    return render_recollection(line, Recollection(shape, values))


def test_the_topic_has_its_own_lines_and_every_shape_has_some() -> None:
    assert Topic.COMPANION_RECALL not in CATALOGUE  # never a line with no fact behind it
    assert set(RECOLLECTIONS) == set(Shape) == set(FIELDS)
    assert not set(OBSERVED_FIELDS) & set(ESTIMATED_FIELDS)
    for lines in RECOLLECTIONS.values():
        assert len({line.text for line in lines}) == len(lines) >= 3


@pytest.mark.parametrize(("shape", "line"), LINES, ids=lambda x: str(x)[:40])
def test_a_line_says_the_whole_fact_and_nothing_else(shape: Shape, line: Line) -> None:
    fields = {name for _t, name, spec, conv in string.Formatter().parse(line.text) if name}
    assert fields == FIELDS[shape]
    bare = re.sub(r"\{\w+\}", " ", line.text).lower()
    assert not re.search(r"\d", bare) and not re.search(NUMBER_WORDS, bare.replace("the one", ""))
    for pattern in (*CLAIMS, RETURN_WORDS):
        assert not re.search(pattern, bare), pattern
    # No comparison of days, no reason, no verdict, nothing about the user.
    assert not re.search(
        r"\b(?:more|less|better|worse|than|because|only|too long|should|feel|felt|mood|phone"
        r"|usually|always|never|remember)\b",
        bare,
    )
    text = _said(shape, line)
    assert text.endswith("?") and len(text) <= 90 and "{" not in text


@pytest.mark.parametrize(("shape", "line"), LINES, ids=lambda x: str(x)[:40])
def test_an_answer_is_said_as_an_answer_and_an_estimate_as_an_estimate(
    shape: Shape, line: Line
) -> None:
    text = _said(shape, line)
    if shape in OBSERVED_FIELDS:
        assert f'"{LONGEST["said"]}"' in text  # quoted: the button's words, not her view
        assert "about" not in text.replace("How about", "")
        assert line.replies[:2] == (Reply.SAME_AGAIN, Reply.DIFFERENT)
    else:
        assert re.search(r"\babout \d", text)
        # It is her count, and she asks whether it is right.
        assert re.search(r"\b(?:I counted|I make|[Mm]y)\b", text), text
        assert line.replies[:2] == (Reply.SOUNDS_RIGHT, Reply.NOT_QUITE)


@pytest.mark.parametrize(("shape", "line"), LINES, ids=lambda x: str(x)[:40])
def test_every_line_can_be_turned_down_for_now_and_for_good(shape: Shape, line: Line) -> None:
    assert len(line.replies) == 3 and line.replies[2] is Reply.NOT_NOW
    assert not set(line.replies) & SILENCERS
    # "No look-backs" takes that place once one was turned down.
    assert silencers_for(Topic.COMPANION_RECALL)[0] is Reply.NO_RECALL
    assert not line.break_themed and not line.categories


def test_values_are_plain_text_and_stay_out_of_the_repr() -> None:
    line = RECOLLECTIONS[Shape.ANSWER][0]
    odd = Recollection(Shape.ANSWER, {"said": "{when}\n<b>x</b>", "when": "yesterday"})
    text = render_recollection(line, odd)
    assert "{when}" in text and "\n" not in text  # read as text, never as a template
    assert "yesterday" not in repr(odd) and "<b>" not in repr(odd)


@pytest.mark.parametrize(
    ("minutes", "phrase"),
    [
        (25, "about 25 minutes"),
        (32, "about 30 minutes"),
        (54, "about 55 minutes"),
        (55, "about an hour"),
        (74, "about an hour"),
        (75, "about 1 and a half hours"),
        (118, "about 2 hours"),
        (160, "about 2 and a half hours"),
        (431, "about 7 hours"),
    ],
)
def test_an_estimate_is_rounded_to_what_it_can_carry(minutes: int, phrase: str) -> None:
    assert about(minutes) == phrase
