"""Every moment the working memory can propose has a policy topic, a
priority, lines and a transparency label, so a new moment cannot crash the
tick or be silently dropped."""

from __future__ import annotations

from moyena.awareness import context
from moyena.awareness.model import Moment
from moyena.dialogue.catalogue import CATALOGUE
from moyena.state.policy import MOMENT_ORDER, MOMENT_TOPIC


def test_every_moment_has_a_topic_with_lines() -> None:
    for moment in Moment:
        assert moment in MOMENT_TOPIC, moment
        assert moment in MOMENT_ORDER, moment
        assert CATALOGUE.get(MOMENT_TOPIC[moment]), moment


# The "Maybe ..." label each moment adds to the transparency panel.
POSSIBILITY = {
    Moment.PAUSE_AFTER_STRETCH: "maybe_pause_after_stretch",
    Moment.BACK_FROM_PAUSE: "maybe_back",
    Moment.LONG_STRETCH: "maybe_long_stretch",
    Moment.FREQUENT_SWITCHING: "maybe_switching",
    Moment.FIRST_ACTIVITY_OF_DAY: "maybe_new_day",
    Moment.RETURN_TO_APP: "maybe_return",
    Moment.SETTLED_IN: "maybe_settled",
    Moment.LONG_DAY: "maybe_long_day",
    Moment.SHORT_PAUSE: "maybe_short_pause",
    Moment.CURIOSITY: "maybe_curiosity",
}


def test_every_moment_has_a_possibility_label() -> None:
    assert set(POSSIBILITY) == set(Moment)
    for key in POSSIBILITY.values():
        assert context.LABELS[key].startswith("Maybe"), key
