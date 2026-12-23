"""The scripted acceptance sessions for proactive engagement (Milestone 1.1).

``scripts/simulate_engagement.py`` plays an hour of a scripted user against
the real wiring (state controller, policy, character, speech and catalogue)
on a fake clock. These tests run each session with several seeds and hold
the result to the design: no rule is ever broken, and each session has the
number of proactive conversations the design promises for it.

The bounds are the acceptance bounds as given. A session that misses one
fails here, with the policy's own counters in the message saying which rule
held her back.

Sessions a, c and e, which carry the silence bound, run 62 minutes, so that
the session break offer at 60:00 (a proactive bubble like any other) is on
the screen to end the last silence; "per hour" counts their first sixty
minutes (``Run.hour``). The extra session "later" does the same.
"""

from __future__ import annotations

import random
import statistics
import sys
from dataclasses import replace
from functools import cache
from itertools import pairwise
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import simulate_engagement as se

from moyena.awareness.model import MODE_LIMITS, InteractionMode, Moment
from moyena.state.engagement import COMPANION
from moyena.state.policy import (
    CURIOSITY_AFTER,
    CURIOSITY_IGNORED_FACTOR,
    CURIOSITY_MAX_FACTOR,
    HOUR,
)
from moyena.state.schema import COMPANION_TOPICS, DecisionKind, Topic

MIN = 60.0
SEEDS = (1, 2, 3, 4, 5)
REQUIRED = ("a", "b", "c", "d", "e", "f", "f2", "g", "h-balanced", "h-quiet", "i")
EXTRA = (
    ("mixed-replies", 1),
    ("mixed-replies", 2),
    ("lock", 1),
    ("lock", 2),
    ("later", 4),
    ("later", 9),
)
EVERY_RUN = [(key, seed) for key in REQUIRED for seed in SEEDS] + list(EXTRA)
CHECK_IN_OR_BREAK = frozenset({"check_in", "break"})


@cache
def run(key: str, seed: int) -> se.Run:
    """One session with one seed, played once for the whole module."""
    return se.simulate(key, seed)


def why_silent(found: se.Run) -> str:
    """What the policy said, decision by decision, during the longest silence."""
    since, until = found.silence
    held = found.held_between(since, until).most_common(4)
    said = "; ".join(f"{reason} ({n})" for reason, n in held) or "nothing was held"
    return (
        f"silent from {since / 60:.1f} to {until / 60:.1f} min, bubbles at "
        f"{[round(t / 60, 1) for t in found.times]} min. Held back: {said}"
    )


# -- no rule is broken, in any session ---------------------------------------------


@pytest.mark.parametrize(("key", "seed"), EVERY_RUN)
def test_no_session_breaks_a_rule(key: str, seed: int) -> None:
    """Nothing in a protected context, nothing under the minimum gap or over
    the hourly cap, one bubble at a time, the wait after a conversation, no
    moment in the middle of typing, no companion topic twice running, no app
    and no spoken line in the counters or the log."""
    assert [str(v) for v in run(key, seed).violations] == []


@pytest.mark.parametrize(("key", "seed"), EVERY_RUN)
def test_the_hard_ceilings_hold_by_the_screen_alone(key: str, seed: int) -> None:
    """Counted again here, from the times the bubbles appeared and nothing
    else: the mode's minimum gap and its cap in any rolling hour."""
    found = run(key, seed)
    limits = MODE_LIMITS[found.session.mode]
    times = found.times
    assert all(gap >= limits.min_gap_seconds for gap in found.gaps)
    for i, at in enumerate(times):
        assert sum(1 for t in times[: i + 1] if at - t < HOUR) <= limits.max_per_hour


@pytest.mark.parametrize(("key", "seed"), EVERY_RUN)
def test_the_counters_say_what_the_screen_saw(key: str, seed: int) -> None:
    found = run(key, seed)
    summary = found.summary
    assert summary.initiated == len(found.own)
    assert summary.detected >= summary.initiated
    # A click is not in the gate, which holds the last hour's.
    assert found.gate_count == len(found.own_between(found.seconds - HOUR + 1.0, found.seconds))


@pytest.mark.parametrize(("key", "seed"), EVERY_RUN)
def test_the_counters_add_up(key: str, seed: int) -> None:
    """Every opportunity detected was started, missed, or is still open
    when the session ends: none twice, none dropped. (Per kind, it is one
    of the rules the audit checks; here in total, from the summary.)"""
    found = run(key, seed)
    summary = found.summary
    still_open = sum(found.still_open.values())
    assert summary.detected == summary.initiated + summary.suppressed + still_open
    assert summary.suppressed == sum(n for _kind, n in summary.missed_kinds)


@pytest.mark.parametrize(("key", "seed"), EVERY_RUN)
def test_no_reason_names_a_moment_or_a_topic(key: str, seed: int) -> None:
    """The reasons reach the counters and the log (a request dropped at the
    last check is logged with its reason): none says which moment was
    noticed or what a bubble was about."""
    found = run(key, seed)
    summary = found.summary
    reasons = set(found.reasons)
    reasons |= {reason for reason, _n in (*summary.held, *summary.missed)}
    reasons.add(found.log_line or "")
    assert len(reasons) >= 3
    named = {m.value for m in Moment} | {t.value for t in Topic}
    for reason in reasons:
        assert not [name for name in named if name in reason], reason


# -- the audit can fail: one made-up screen per rule -------------------------------


def bubble(at: float, topic: Topic = Topic.COMPANION_CHAT, **changed: object) -> se.Shown:
    kind = DecisionKind.CHECK_IN if topic is Topic.CHECK_IN_ACTIVE else DecisionKind.CONTEXT
    shown = se.Shown(
        request_id=int(at),
        kind=kind.value,
        topic=topic.value,
        own=True,
        requested=False,
        at=at,
        replies=("going_well",),
        idle=20.0,
        strict=True,
        protected=(),
        front="code",
        ended=at + 5.0,
        how="answered",
    )
    return replace(shown, **changed)  # type: ignore[arg-type]


def audited(*shown: se.Shown, mode: str = "a") -> set[str]:
    """The rules a made-up screen breaks."""
    sim = se.Simulation(se.SESSIONS[mode], 1)
    sim.shown = list(shown)
    own = [b for b in shown if b.own]
    sim._audit_screen()
    sim._audit_pacing(own)
    sim._audit_moments(own)
    return {v.rule for v in sim.violations}


def test_a_clean_screen_passes_the_audit() -> None:
    assert audited(bubble(600.0), bubble(1200.0, Topic.COMPANION_PLAY)) == set()


def test_the_audit_sees_a_bubble_in_a_protected_context() -> None:
    for context in ("meeting app", "quiet app", "private app", "quiet mode", "locked screen"):
        assert audited(bubble(600.0, protected=(context,))) == {"protected"}


def test_the_audit_sees_a_gap_under_the_minimum_and_a_seventh_in_the_hour() -> None:
    assert audited(bubble(600.0), bubble(899.0, Topic.COMPANION_PLAY)) == {"min gap"}
    topics = (Topic.COMPANION_CHAT, Topic.COMPANION_PLAY)
    seven = [bubble(300.0 + 400.0 * i, topics[i % 2]) for i in range(7)]
    assert audited(*seven) == {"hour cap"}
    assert audited(*seven[:6]) == set()


def test_the_audit_sees_two_bubbles_at_once() -> None:
    assert audited(bubble(600.0, covered=3)) == {"overlap"}
    assert audited(bubble(600.0, in_conversation=True)) == {"overlap"}


def test_the_audit_sees_a_bubble_too_soon_after_a_conversation() -> None:
    talk = bubble(600.0, Topic.FOLLOW_UP, kind=DecisionKind.CONVERSATION.value, own=False)
    assert audited(talk, bubble(660.0)) == {"after conversation"}
    assert audited(talk, bubble(720.0)) == set()


def test_the_audit_sees_a_moment_in_the_middle_of_typing() -> None:
    assert audited(bubble(600.0, idle=0.4, strict=False)) == {"mid keystroke"}
    # At a strict break point, or after the mode's gentle idle, it may come.
    assert audited(bubble(600.0, idle=0.4, strict=True)) == set()
    assert audited(bubble(600.0, idle=2.0, strict=False)) == set()
    # A check-in is not a moment: the break-point rule does not bind it.
    assert audited(bubble(600.0, Topic.CHECK_IN_ACTIVE, idle=0.4, strict=False)) == set()


def test_the_audit_sees_a_companion_topic_twice_in_a_row() -> None:
    assert audited(bubble(600.0), bubble(1200.0)) == {"topic repeated"}


def test_the_audit_sees_a_way_out_that_did_not_close_the_bubble() -> None:
    still_open = bubble(600.0, reply="not_now", said=604.0, ended=None)
    assert audited(still_open) == {"not silenced"}
    lingering = bubble(600.0, reply="quiet_here", said=604.0, ended=604.0, hidden=640.0)
    assert audited(lingering) == {"not silenced"}
    closed = bubble(600.0, reply="not_now", said=604.0, ended=604.0, hidden=606.6)
    assert audited(closed) == set()


def test_the_audit_sees_counters_that_do_not_add_up() -> None:
    def audited_counts() -> list[str]:
        sim.violations.clear()
        sim._audit_counts(stats.summary(), [bubble(0.0)])
        return [v.rule for v in sim.violations if v.rule == "counters"]

    sim = se.Simulation(se.SESSIONS["a"], 1)
    stats = sim.state.engagement
    stats.opportunity("curiosity", 1.0, 0.0)
    stats.started("companion_chat", 0.0)
    assert audited_counts() == []
    stats.missed("curiosity", "moment passed")  # the same one, missed as well
    assert audited_counts() == ["counters"]
    stats.unmiss("curiosity", "moment passed")
    stats.opportunity("check_in", 2.0, 0.0)  # detected, and then nothing: dropped
    assert audited_counts() == ["counters"]


def test_the_audit_sees_an_app_or_a_spoken_line_in_the_counters_or_the_log() -> None:
    sim = se.Simulation(se.SESSIONS["a"], 1)
    summary = sim.state.engagement.summary()
    sim.lines.append("How is it going in there?")
    sim._audit_leaks(summary, None, ["a tick", "engagement: started 1"])
    assert sim.violations == []
    sim._audit_leaks(summary, None, [f"front app: {se.EDITOR.display_name}"])
    sim._audit_leaks(summary, f"moments in {se.BROWSER.bundle_id}: 2", [])
    sim._audit_leaks(summary, None, ["said: how is it going in there?"])
    assert [v.rule for v in sim.violations] == ["privacy"] * 3


# -- the scripted user ----------------------------------------------------------------


def test_the_typist_types_like_a_person_not_like_a_metronome() -> None:
    """Long runs with under two seconds between inputs, short gaps after
    most of them, a longer look away now and then."""
    typist = se.Typist(random.Random(7), se.STEADY, 0.0)
    idle: list[float] = []
    for second in range(1, 3601):
        typist.advance(float(second))
        idle.append(second - typist.last)
    typing = sum(1 for i in idle if i < 2.0)
    assert typing > 0.75 * len(idle)  # most of the hour is in a run
    runs: list[int] = []
    length = 0
    for i in idle:
        if i < 2.0:
            length += 1
        else:
            runs.append(length)
            length = 0
    assert max(runs) >= 60  # a run of a minute or more without a 2 s pause
    assert any(2.0 <= i < 8.0 for i in idle)  # the short gaps
    assert 0 < sum(1 for i in idle if i >= 15.0) < 0.1 * len(idle)  # looking away is rare


def test_a_session_is_the_same_every_time_for_a_seed() -> None:
    again = se.simulate("c", 1)
    first = run("c", 1)
    numbers, same = again.numbers(), first.numbers()
    assert numbers == same
    assert [(b.at, b.topic, b.how, b.reply) for b in again.shown] == [
        (b.at, b.topic, b.how, b.reply) for b in first.shown
    ]
    assert run("c", 2).times != first.times


def test_the_fast_evidence_gives_the_run_the_stock_aggregator_gives() -> None:
    """``CameraOffEvidence`` only skips adding up camera fields that are all
    zero: a session played with the stock aggregator is the same session."""
    stock = se.simulate("c", 2, exact=True)
    fast = run("c", 2)
    assert stock.numbers() == fast.numbers()
    assert [(b.at, b.topic, b.idle, b.how) for b in stock.shown] == [
        (b.at, b.topic, b.idle, b.how) for b in fast.shown
    ]
    assert stock.held == fast.held


def test_the_report_names_no_app_and_no_line() -> None:
    found = [run("c", 1), run("f", 1), run("f2", 1)]
    out: list[str] = []
    se.print_table(found, out.append, times=True)
    text = ("\n".join(out) + repr([r.numbers() for r in found])).casefold()
    for app in se.ALL_APPS:
        assert app.bundle_id.casefold() not in text
        assert app.display_name.casefold() not in text


# -- (a), (c), (e): Companion at ordinary work -------------------------------------

ORDINARY = [(key, seed) for key in ("a", "c", "e") for seed in SEEDS]


@pytest.mark.parametrize(("key", "seed"), ORDINARY)
def test_companion_starts_four_to_six_conversations_an_hour(key: str, seed: int) -> None:
    found = run(key, seed)
    assert found.seconds >= 62 * MIN
    assert 4 <= len(found.hour) <= 6, why_silent(found)


@pytest.mark.parametrize(("key", "seed"), ORDINARY)
def test_companion_is_never_silent_for_over_eighteen_minutes(key: str, seed: int) -> None:
    """Once the startup hold is over, no eighteen minutes pass without her:
    ten of pacing, and the seven or so before the session break offer in
    which context bubbles are held so that the offer is not gated. The offer
    at 60:00 ends a silence like any bubble of hers, which is why these
    sessions run past the hour."""
    found = run(key, seed)
    assert found.seconds >= 62 * MIN
    assert found.longest_silence <= 18 * MIN, why_silent(found)


@pytest.mark.parametrize(("key", "seed"), ORDINARY)
def test_companion_speaks_up_every_ten_minutes_or_so(key: str, seed: int) -> None:
    """The median time between her bubbles is at most twelve minutes. Ten
    is the pace six an hour allows (``CURIOSITY_AFTER``), so it cannot be
    under ten for long; the two on top are for finding a gap in the typing."""
    found = run(key, seed)
    assert statistics.median(found.gaps) <= 12 * MIN, why_silent(found)


@pytest.mark.parametrize(("key", "seed"), ORDINARY)
def test_the_break_offer_comes_on_the_hour(key: str, seed: int) -> None:
    """Sixty minutes of activity without a break: the session break offer
    is due at 60:00, and nothing she said before it (the gentle nag least of
    all) puts it off."""
    found = run(key, seed)
    offers = [b.at for b in found.own if b.topic == Topic.BREAK_SESSION.value]
    assert offers == [pytest.approx(HOUR, abs=1.0)], why_silent(found)


@pytest.mark.parametrize(("key", "seed"), ORDINARY)
def test_companion_has_more_than_one_thing_to_say(key: str, seed: int) -> None:
    found = run(key, seed)
    assert len(set(found.companion_topics)) >= 2  # not all the same kind
    assert any(b.cls not in CHECK_IN_OR_BREAK for b in found.own)


# -- (b): heavy concentration ----------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_heavy_concentration_still_has_two_to_six(seed: int) -> None:
    found = run("b", seed)
    assert 2 <= len(found.own) <= 6, why_silent(found)


@pytest.mark.parametrize("seed", SEEDS)
def test_heavy_concentration_has_fewer_than_steady_work_and_none_mid_run(seed: int) -> None:
    found = run("b", seed)
    assert len(found.own) <= len(run("a", seed).hour)
    moments = [b for b in found.own if b.kind == DecisionKind.CONTEXT.value]
    assert moments
    assert all(b.strict or b.idle >= 2.0 for b in moments)


# -- (d): the user clicks on her --------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_clicks_are_always_answered_and_never_counted(seed: int) -> None:
    found = run("d", seed)
    assert found.clicks >= 9
    assert len(found.conversations) == found.clicks  # every click got its conversation
    assert all(b.how == "answered" for b in found.conversations)
    assert 3 <= len(found.own) <= 6, why_silent(found)
    # Together they are well over the cap, which only her own count against.
    assert len(found.shown) > MODE_LIMITS[InteractionMode.COMPANION].max_per_hour
    assert found.gate_count == len(found.own)
    assert found.summary.initiated == len(found.own)


# -- (f): protected contexts ------------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_nothing_in_a_protected_part_and_something_in_the_normal_one(seed: int) -> None:
    found = run("f", seed)
    parts = {name: found.own_between(a, b) for name, a, b in found.session.parts}
    for name in ("meeting app", "quiet app", "private app", "quiet mode"):
        assert parts[name] == [], name
    assert len(parts["normal"]) >= 1
    assert found.shown == found.own  # and nothing else was on screen either


@pytest.mark.parametrize("seed", SEEDS)
def test_an_explicit_request_silences_her_at_once(seed: int) -> None:
    """Quiet in this app from the menu, "Not now" on a bubble of hers, then
    quiet mode from the menu while a bubble is up."""
    found = run("f2", seed)
    assert set(found.wishes) == {"quiet in this app", "not now", "quiet mode"}
    asked = found.wishes["quiet in this app"]
    # Quiet in this app: nothing of hers for as long as that app is in front.
    assert found.own_between(asked, 24 * MIN) == []
    # Not now: the bubble closes with the click.
    declined = next(b for b in found.shown if b.reply == "not_now")
    assert declined.own
    assert declined.ended == pytest.approx(found.wishes["not now"], abs=0.5)
    # Quiet mode: the bubble that was up is taken back, and nothing follows.
    quiet = found.wishes["quiet mode"]
    up = [b for b in found.own if b.at <= quiet and (b.ended is None or b.ended >= quiet)]
    assert [b.how for b in up] == ["withdrawn"]
    assert up[0].ended == pytest.approx(quiet, abs=0.5)
    assert found.own_between(quiet, found.seconds) == []
    # A click on her is still answered in quiet mode.
    late = [b for b in found.conversations if b.at > quiet]
    assert len(late) == 1
    assert late[0].how == "answered"


@pytest.mark.parametrize("seed", (1, 2))
def test_nothing_while_the_screen_is_locked(seed: int) -> None:
    found = run("lock", seed)
    assert found.own_between(20 * MIN, 28 * MIN) == []
    assert found.own_between(28 * MIN, found.seconds)


# -- (g): every bubble ignored ------------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_an_ignored_companion_says_less_and_spaces_herself_out(seed: int) -> None:
    found = run("g", seed)
    assert len(found.own) < len(run("a", seed).hour)
    assert all(b.how in ("ignored", "read") for b in found.own)
    companions = [b for b in found.own if b.cls == COMPANION]
    after = CURIOSITY_AFTER[InteractionMode.COMPANION]
    assert after is not None
    assert len(companions) >= 2
    gaps = [b.at - a.at for a, b in pairwise(companions)]
    assert gaps == sorted(gaps)
    assert len(set(gaps)) == len(gaps)  # each gap longer than the one before
    # Each one ignored in a row stretches the wait by half again, up to three times.
    ignored = 0
    for before, gap in zip(companions, gaps, strict=False):
        ignored = ignored + 1 if before.how == "ignored" else ignored
        stretch = min(CURIOSITY_IGNORED_FACTOR**ignored, CURIOSITY_MAX_FACTOR)
        assert gap >= after * stretch


@pytest.mark.parametrize("seed", (1, 2))
def test_a_user_who_answers_most_of_them_keeps_her_company(seed: int) -> None:
    found = run("mixed-replies", seed)
    assert len(run("g", seed).own) <= len(found.own) <= 6


# -- "Ask me in a bit", and the rest of the hour ------------------------------------------

# The seeds in which the conversation opened at 33 minutes offers "Ask me in
# a bit" (which line a click gets is the seed's choice). Not all of them: a
# bubble of her own just before the follow-up is due holds it a minute or two
# (seed 2), as the spacing after any bubble does.
LATER = (14, 19, 25, 34, 35)
REMIND = 10 * MIN  # ``PolicyConfig.remind_later``


@pytest.mark.parametrize("seed", LATER)
def test_ask_me_in_a_bit_is_asked_again_ten_minutes_later(seed: int) -> None:
    found = run("later", seed)
    asked = found.wishes["ask me in a bit"]
    again = [b for b in found.shown if b.requested]
    assert len(again) == 1
    assert REMIND <= again[0].at - asked <= REMIND + MIN
    assert again[0] not in found.own  # asked for: not one of her conversations


@pytest.mark.parametrize("seed", LATER)
def test_ask_me_in_a_bit_does_not_quieten_the_rest_of_the_hour(seed: int) -> None:
    """What the real desktop test of Milestone 1.1 showed: with a follow-up
    waiting she said nothing of her own for its ten minutes, and after it
    the pacing started over and ran into the hold before the break offer.
    That was three conversations in the hour and seventeen minutes without
    a bubble. Now one of her own comes while the follow-up waits and one
    after it, and the hour looks like any other."""
    found = run("later", seed)
    asked = found.wishes["ask me in a bit"]
    again = next(b for b in found.shown if b.requested)
    assert found.own_between(asked, again.at), why_silent(found)
    assert found.own_between(again.at, HOUR - MIN), why_silent(found)
    assert 4 <= len(found.hour) <= 6, why_silent(found)
    assert found.longest_quiet <= 13 * MIN, why_silent(found)
    assert found.violations == []


# -- (h): the other modes -----------------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_balanced_has_at_most_three(seed: int) -> None:
    found = run("h-balanced", seed)
    assert 1 <= len(found.own) <= 3


@pytest.mark.parametrize("seed", SEEDS)
def test_quiet_has_no_curiosity_at_all(seed: int) -> None:
    found = run("h-quiet", seed)
    assert found.companion_topics == []
    assert COMPANION not in found.by_class
    assert len(found.own) <= MODE_LIMITS[InteractionMode.QUIET].max_per_hour


def test_the_modes_are_in_order() -> None:
    def typical(key: str) -> float:
        return statistics.median(len(run(key, seed).hour) for seed in SEEDS)

    assert typical("h-quiet") <= typical("h-balanced") < typical("a")


# -- (i): App Awareness off ---------------------------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_with_app_awareness_off_nothing_new_happens(seed: int) -> None:
    found = run("i", seed)
    assert found.sensor_reads == 0  # the front app is never read
    assert found.companion_topics == []
    assert all(b.kind != DecisionKind.CONTEXT.value for b in found.shown)
    assert {b.topic for b in found.shown}.isdisjoint({t.value for t in COMPANION_TOPICS})
    assert set(found.by_class) <= {"check_in", "break", "greet"}
    # No moment was so much as noticed: only what she did before Milestone 1.1.
    assert set(dict(found.summary.opportunities)) <= {"check_in", "break", "greet"}
