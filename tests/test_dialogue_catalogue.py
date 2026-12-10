"""Phase 5C.1: the predefined dialogue catalogue is valid, accurate and plain."""

from __future__ import annotations

import itertools
import re

import pytest

from moyena.appearance.expressions import FACES, Expression
from moyena.character.interactions import InteractionKind
from moyena.dialogue.catalogue import (
    ACKNOWLEDGEMENTS,
    CATALOGUE,
    MAX_LABEL,
    MAX_LINE,
    REPLY_LABELS,
    Durations,
    Line,
    LineChooser,
    duration_phrase,
    plain_text,
    render,
)
from moyena.dialogue.feedback import REPLIES_FOR, FeedbackRecord, NullFeedbackSink, Reply
from moyena.state.schema import Topic

KIND_OF = {
    Topic.GREET_RETURN: InteractionKind.GREET,
    Topic.GREET_RESUMED: InteractionKind.GREET,
    Topic.CHECK_IN_ACTIVE: InteractionKind.CHECK_IN,
    Topic.CHECK_IN_RESUMED: InteractionKind.CHECK_IN,
    Topic.BREAK_SESSION: InteractionKind.SUGGEST_BREAK,
    Topic.BREAK_FATIGUE: InteractionKind.SUGGEST_BREAK,
    Topic.BREAK_REMINDER: InteractionKind.SUGGEST_BREAK,
}
SETTINGS = [Durations(), Durations(5, 15, 5, 10), Durations(120, 240, 60, 480)]

ALL_LINES = [(t, line) for t, lines in CATALOGUE.items() for line in lines]
ALL_ACKS = [(r, line) for r, lines in ACKNOWLEDGEMENTS.items() for line in lines]

# Things Moyena cannot know. Computer activity is not proof of work, and
# nothing here senses how the user feels.
CLAIMS = [
    r"\byou(?:'ve| have|'re| are)(?: been)? working\b",
    r"\bhard work",
    r"\bworking hard\b",
    r"\b(?:tired|exhausted|stressed|sleepy|bored|focused|productive)\b",
    r"\byou look\b",
    r"\bi (?:see|saw|watch)",
    r"\byou (?:left|were away|went away)\b",
]


def test_every_topic_and_reply_has_varied_lines() -> None:
    assert set(CATALOGUE) == set(Topic)
    assert set(ACKNOWLEDGEMENTS) == set(Reply) == set(REPLY_LABELS)
    for topic, lines in CATALOGUE.items():
        assert len(lines) >= 2, topic
        assert len({x.text for x in lines}) == len(lines), topic


@pytest.mark.parametrize(("topic", "line"), ALL_LINES, ids=lambda x: getattr(x, "text", x))
def test_lines_use_an_allowed_expression_and_replies_that_fit(topic: Topic, line: Line) -> None:
    assert line.expression in Expression and line.expression in FACES
    assert set(line.replies) <= REPLIES_FOR[KIND_OF[topic]]
    assert len(set(line.replies)) == len(line.replies)
    if KIND_OF[topic] is InteractionKind.GREET or topic is Topic.CHECK_IN_RESUMED:
        assert line.replies == ()  # a hello asks nothing
    else:
        assert len(line.replies) >= 2  # an offer can always be answered


def test_check_in_and_break_offers_have_the_approved_options() -> None:
    for line in CATALOGUE[Topic.CHECK_IN_ACTIVE]:
        assert line.replies == (Reply.STILL_WORKING, Reply.JUST_BROWSING, Reply.DONT_DISTURB)
    for topic in (Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.BREAK_REMINDER):
        for line in CATALOGUE[topic]:
            assert line.replies == (Reply.TAKE_BREAK, Reply.REMIND_LATER, Reply.SKIP)


@pytest.mark.parametrize("durations", SETTINGS)
def test_every_line_renders_short_plain_and_complete(durations: Durations) -> None:
    for line in [x for _t, x in ALL_LINES] + [x for _r, x in ALL_ACKS]:
        text = render(line, durations)
        assert 0 < len(text) <= MAX_LINE, text
        assert "{" not in text and "}" not in text
        assert text == plain_text(text)
        assert text[0].isupper() or text[0].isdigit()
        assert not re.search(r"[<>&]|https?:|www\.", text)
    for label in REPLY_LABELS.values():
        assert 0 < len(label) <= MAX_LABEL and label == plain_text(label)


@pytest.mark.parametrize(("key", "line"), [*ALL_LINES, *ALL_ACKS], ids=lambda x: str(x)[:40])
def test_wording_claims_nothing_moyena_cannot_know(key: object, line: Line) -> None:
    text = render(line, Durations()).lower()
    for pattern in CLAIMS:
        assert not re.search(pattern, text), (pattern, text)
    # "working" only ever as the question the user answers, never a statement.
    for sentence in re.split(r"(?<=[.!])\s+", text):
        if "working" in sentence:
            assert sentence.rstrip().endswith("?"), sentence
    # Only a camera-confirmed return may say the user came back.
    if key is not Topic.GREET_RETURN:
        assert "welcome back" not in text and "you're back" not in text


def test_activity_check_ins_say_active_and_name_the_setting() -> None:
    for line in CATALOGUE[Topic.CHECK_IN_ACTIVE]:
        assert "25 minutes" in render(line, Durations(check_in=25))
        assert "40 minutes" in render(line, Durations(check_in=40))
    assert any("active" in line.text for line in CATALOGUE[Topic.CHECK_IN_ACTIVE])
    assert render(CATALOGUE[Topic.BREAK_SESSION][0], Durations()) == (
        "An hour already! Want to take a little break?"
    )


def test_duration_phrases() -> None:
    assert duration_phrase(60) == "an hour"
    assert duration_phrase(120) == "2 hours"
    assert duration_phrase(25) == "25 minutes"
    assert duration_phrase(1) == "1 minute"
    assert duration_phrase(90) == "90 minutes"


def test_no_line_is_said_twice_in_a_row() -> None:
    chooser = LineChooser(seed=7)
    for topic in Topic:
        last = None
        for _ in range(200):
            line = chooser.choose(topic)
            assert line is not last
            last = line
    for reply in Reply:
        picks = [chooser.acknowledgement(reply) for _ in range(50)]
        assert all(a is not b for a, b in itertools.pairwise(picks))
    # Across topics too: the very last line is never repeated next.
    mixed = LineChooser(seed=1)
    previous = None
    for i in range(300):
        line = mixed.choose(list(Topic)[i % 2])
        assert line is not previous
        previous = line


def test_the_chooser_is_seeded_and_varied() -> None:
    one, two = LineChooser(seed=3), LineChooser(seed=3)
    a = [one.choose(Topic.CHECK_IN_ACTIVE).text for _ in range(10)]
    b = [two.choose(Topic.CHECK_IN_ACTIVE).text for _ in range(10)]
    assert a == b
    chooser = LineChooser(seed=5)
    seen = {chooser.choose(Topic.CHECK_IN_ACTIVE).text for _ in range(60)}
    assert len(seen) == len(CATALOGUE[Topic.CHECK_IN_ACTIVE])


def test_plain_text_removes_controls_and_bidi_and_keeps_markup_literal() -> None:
    assert plain_text("a\u202eb\u2066c\x00d\ne") == "abc d e"
    assert plain_text("<b>hi</b> & <a href='x'>link</a>") == "<b>hi</b> & <a href='x'>link</a>"
    assert plain_text("x" * 500, limit=20) == "x" * 19 + "\u2026"


def test_the_default_feedback_sink_keeps_nothing() -> None:
    sink = NullFeedbackSink()
    for i in range(100):
        rec = FeedbackRecord(float(i), i, InteractionKind.CHECK_IN, "check_in_active", Reply.SKIP)
        sink.record(rec)
    assert vars(sink) == {}
    # A record carries ids only, never text the user saw or typed.
    assert set(FeedbackRecord.__slots__) == {"at", "request_id", "kind", "topic", "reply"}
