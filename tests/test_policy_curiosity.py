"""Milestone 1.1: the curiosity moment in the behaviour policy.

When the curiosity moment may be said (its pacing per mode and what recent
replies make of it), the softer break points, the shorter wait after a
conversation the user opened, which companion topic it becomes, the gentle
nag's rules and the engagement counters. Above all, that none of it gets
past the mode's gap and cap or a silence rule.

No Qt and no real time: every test moves a number forward as its clock. The
working memory is played by ``Desk``, which offers the curiosity moment on
every tick, in a new episode each time a moment was shown.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable
from itertools import pairwise

import pytest

from moyena.awareness.model import (
    MODE_LIMITS,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    InteractionMode,
    ModeLimits,
    Moment,
    MomentCandidate,
)
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.dialogue.feedback import Outcome, Reply
from moyena.state import policy as policy_module
from moyena.state.pacing import Pacing
from moyena.state.policy import (
    BREAKPOINT_TIERS,
    COMPANION_ORDER,
    CURIOSITY_AFTER,
    CURIOSITY_ENGAGED_FACTOR,
    CURIOSITY_IGNORED_FACTOR,
    CURIOSITY_MAX_FACTOR,
    MOMENT_TOPIC,
    NUDGE_AFTER_SESSION,
    NUDGE_BEFORE_BREAK,
    WORDS_LINGER,
    BehaviourPolicy,
    PolicyConfig,
)
from moyena.state.schema import (
    COMPANION_TOPICS,
    BehaviourDecision,
    DecisionKind,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
    Topic,
)

OC = InteractionOutcome
Q, B, C = InteractionMode.QUIET, InteractionMode.BALANCED, InteractionMode.COMPANION
HOUR = 3600.0
RECALL, APP, CHAT, PLAY, CHEER, NUDGE = COMPANION_ORDER  # RECALL: only with memory

EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
BROWSER = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)
MEETING = AppIdentity("com.example.calls", "Calls", AppCategory.MEETING)
CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.DOCUMENTS)


def _est(dim: str, state: str, now: float, since: float = 0.0) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def human(
    now: float,
    *,
    presence: str = "present",
    activity: str = "active",
    computer: str = "available",
) -> HumanState:
    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        _est("presence", presence, now),
        _est("activity", activity, now, now),
        _est("fatigue", "insufficient", now),
        sensors,
        now,
        _est("computer", computer, now),
    )


def config(mode: InteractionMode = C, *, hold: bool = False, **kw: object) -> PolicyConfig:
    """Only context moments compete unless a test asks for more: no check-in
    within the day, no time-on-task break offer, no startup hold."""
    base: dict[str, object] = {
        "mode": mode,
        "startup_hold": hold,
        "check_in_after": 10 * HOUR,
        "session_reminder": False,
    }
    base.update(kw)
    return PolicyConfig(**base)  # type: ignore[arg-type]


def moment(
    t: float,
    which: Moment = Moment.CURIOSITY,
    app: AppIdentity | None = EDITOR,
    *,
    episode: float = 0.0,
    at_breakpoint: bool = True,
    idle: float | None = None,
) -> MomentCandidate:
    return MomentCandidate(which, t, episode, app, 12.0, at_breakpoint, None, (), idle)


def typing(t: float, which: Moment, idle: float | None) -> MomentCandidate:
    """A moment proposed in the middle of continuous input: no strict break
    point, ``idle`` seconds since the last key or mouse input."""
    return moment(t, which, at_breakpoint=False, idle=idle)


def show(pol: BehaviourPolicy, d: BehaviourDecision, now: float) -> int:
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.ACCEPTED, now)
    assert pol.acknowledge(d.request_id, OC.DISPLAYED, now)
    return d.request_id


def answer(pol: BehaviourPolicy, rid: int, reply: Reply, now: float) -> None:
    assert pol.accepts(rid, reply)
    assert pol.acknowledge(rid, OC.ANSWERED, now)
    assert pol.feedback(rid, reply, now)


def status(pol: BehaviourPolicy, rid: int) -> InteractionOutcome:
    req = pol.interactions.get(rid)
    assert req is not None
    return req.status


def one(
    pol: BehaviourPolicy,
    t: float,
    candidates: Iterable[MomentCandidate],
    front: AppIdentity | None = EDITOR,
    **kw: object,
) -> BehaviourDecision:
    pol.set_context(t, tuple(candidates), front)
    return pol.decide(human(t, **kw))  # type: ignore[arg-type]


def settled(pol: BehaviourPolicy, t: float) -> None:
    """Another kind of moment shown at ``t`` and answered: a bubble she
    started that leaves the curiosity pacing's factor at 1."""
    d = one(pol, t, [moment(t, Moment.SETTLED_IN, episode=t)])
    assert d.topic is Topic.MOMENT_SETTLED
    answer(pol, show(pol, d, t), Reply.SURE, t + 3.0)
    assert pol.curiosity_factor() == 1.0


def chat(pol: BehaviourPolicy, t: float, reply: Reply = Reply.JUST_SAYING_HI) -> float:
    """The user clicks at ``t`` and answers five seconds later. Returns when
    the conversation closed."""
    talk = pol.start_conversation(t)
    assert talk is not None and talk.kind is DecisionKind.CONVERSATION
    answer(pol, show(pol, talk, t), reply, t + 5.0)
    return t + 5.0


class Desk:
    """A minute hand and the least of a working memory. On every tick the
    curiosity moment is on offer (at a strict break point unless told
    otherwise), in a new episode each time a moment was shown, as
    ``WorkingMemory.mark_offered`` does. Every proactive decision is shown at
    once and ended ``close_after`` later: answered ``reply``, closed with a
    click on its words ("close"), or left to run out (None). A bubble that
    asks nothing has no answers, so it always runs out."""

    def __init__(
        self,
        pol: BehaviourPolicy,
        *,
        app: AppIdentity | None = EDITOR,
        front: AppIdentity | None = EDITOR,
        reply: Reply | str | None = Reply.GOING_WELL,
        close_after: float = 5.0,
    ) -> None:
        self.pol = pol
        self.app = app
        self.front = front
        self.reply = reply
        self.close_after = close_after
        self.extra: tuple[MomentCandidate, ...] = ()
        self.episode = 0.0
        self.shown: list[tuple[float, Topic]] = []
        self.open: tuple[int, Topic, float] | None = None
        pol.mark_offered = self._offered

    def _offered(self, candidate: MomentCandidate) -> None:
        self.episode += 1.0

    def finish(self, t: float) -> None:
        """End the bubble on screen now, the way this desk's user does."""
        if self.open is None:
            return
        rid, topic, _due = self.open
        self.open = None
        if status(self.pol, rid) is not OC.DISPLAYED:
            return  # a click took it down
        how = self.reply
        if how == "close":
            assert self.pol.acknowledge(rid, OC.DISMISSED, t)
        elif isinstance(how, Reply) and topic is not CHEER and self.pol.accepts(rid, how):
            answer(self.pol, rid, how, t)
        else:
            assert self.pol.acknowledge(rid, OC.COMPLETED, t)

    def tick(self, t: float, **kw: object) -> BehaviourDecision:
        if self.open is not None and t >= self.open[2]:
            self.finish(t)
        curious = moment(t, app=self.app, episode=self.episode)
        self.pol.set_context(t, (curious, *self.extra), self.front)
        d = self.pol.decide(human(t, **kw))  # type: ignore[arg-type]
        if d.proactive:
            assert d.topic is not None
            self.shown.append((t, d.topic))
            self.open = (show(self.pol, d, t), d.topic, t + self.close_after)
        return d

    def run(self, start: float, end: float, *, step: float = 1.0, **kw: object) -> list[float]:
        """Tick from ``start`` to ``end``; when bubbles showed in that time."""
        t = start
        while t < end:
            self.tick(t, **kw)
            t += step
        return [at for at, _topic in self.shown if at >= start]

    def say(self, t: float, how: Reply | str | None = Reply.GOING_WELL) -> Topic:
        """One curiosity bubble at ``t``, ended ``how`` five seconds later."""
        self.reply = how
        d = self.tick(t)
        assert d.kind is DecisionKind.CONTEXT, d.suppressed
        assert d.topic is not None
        self.finish(t + self.close_after)
        return d.topic


# -- pacing ----------------------------------------------------------------------------


def test_with_nothing_shown_and_no_startup_hold_it_may_be_said_at_once() -> None:
    """The control for every "nothing is said" test below."""
    pol = BehaviourPolicy(config(C))
    d = Desk(pol).tick(0.0)
    assert d.kind is DecisionKind.CONTEXT and d.topic in COMPANION_TOPICS
    assert d.reason == "a natural moment to talk"


@pytest.mark.parametrize("mode", [C, B])
def test_the_curiosity_moment_waits_its_time_after_her_last_bubble(
    mode: InteractionMode,
) -> None:
    after = CURIOSITY_AFTER[mode]
    assert after is not None and after > MODE_LIMITS[mode].min_gap_seconds
    pol = BehaviourPolicy(config(mode))
    settled(pol, 0.0)
    assert pol.curiosity_wait(100.0) == after - 100.0
    desk = Desk(pol)
    d = desk.tick(MODE_LIMITS[mode].min_gap_seconds + 1.0)  # the gate is open by now
    assert not d.proactive
    assert any(x.startswith("context: companion paced") for x in d.suppressed), d.suppressed
    assert desk.run(4.0, after + 2.0) == [after]


def test_the_shipped_times_are_six_and_twelve_minutes_and_never_in_quiet() -> None:
    assert CURIOSITY_AFTER == {Q: None, B: 720.0, C: 360.0}


@pytest.mark.parametrize("mode", [B, C])
def test_the_shipped_time_leaves_only_the_end_of_an_hour_to_the_cap(mode: InteractionMode) -> None:
    """The owner asked for more conversation, so the times are a little
    faster than the hourly cap can keep up. It is reached at minute 48 at
    the earliest, never in the middle of the hour."""
    after, lim = CURIOSITY_AFTER[mode], MODE_LIMITS[mode]
    assert after is not None and after * lim.max_per_hour >= 48 * 60.0


def test_quiet_mode_has_no_curiosity_moment() -> None:
    pol = BehaviourPolicy(config(Q))
    desk = Desk(pol)
    assert desk.run(0.0, 2 * HOUR, step=5.0) == []
    assert pol.curiosity_wait(2 * HOUR) is None
    d = desk.tick(2 * HOUR)
    assert "context: no companion talk in this mode" in d.suppressed
    # Any other moment is still said in Quiet, at a strict break point.
    other = one(pol, 2 * HOUR + 1, [moment(2 * HOUR + 1, Moment.LONG_STRETCH)])
    assert other.topic is Topic.MOMENT_LONG_STRETCH


def test_a_change_to_quiet_takes_a_pending_curiosity_moment_back() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0)])
    assert d.request_id is not None and d.topic in COMPANION_TOPICS
    pol.set_mode(Q)
    assert pol.revalidate(d.request_id, 0.1) == "no longer due"
    assert status(pol, d.request_id) is OC.CANCELLED


def test_nothing_curious_before_its_time_after_a_start() -> None:
    pol = BehaviourPolicy(config(C, hold=True))
    desk = Desk(pol)
    assert desk.run(100.0, 462.0) == [460.0]  # first decision at 100, then 360 s


def test_a_check_in_restarts_the_wait_like_any_bubble_she_starts() -> None:
    pol = BehaviourPolicy(config(C, check_in_after=60.0))
    pol.decide(human(0.0))
    d = pol.decide(human(60.0))
    assert d.kind is DecisionKind.CHECK_IN
    rid = show(pol, d, 60.0)
    assert pol.acknowledge(rid, OC.COMPLETED, 90.0)
    assert pol.curiosity_wait(61.0) == 359.0
    # Due at 420, after the spacing between kinds: 90 + 300 and the linger.
    assert Desk(pol).run(91.0, 422.0) == [420.0]


def _followed_up(pol: BehaviourPolicy, t: float) -> float:
    """The user clicks at ``t`` and answers "Ask me in a bit"; when that
    follow-up is due."""
    return chat(pol, t, Reply.REMIND_IN_A_BIT) + pol.config.remind_later


def test_after_a_follow_up_the_user_asked_for_only_the_modes_gap_runs() -> None:
    """She came back because she was asked to. That is not her own turn
    used up: her pacing is not started again, and only the mode's gap keeps
    the next bubble of hers away from it."""
    pol = BehaviourPolicy(config(C))
    due = _followed_up(pol, 0.0)
    follow = one(pol, due, [])
    assert follow.topic is Topic.FOLLOW_UP
    assert pol.acknowledge(show(pol, follow, due), OC.COMPLETED, due + 5.0)
    assert pol.curiosity_wait(due + 6.0) == 0.0
    gap = MODE_LIMITS[C].min_gap_seconds
    assert Desk(pol).run(due + 6.0, due + gap + 60.0) == [due + gap]


def test_a_follow_up_still_a_while_off_does_not_keep_her_quiet() -> None:
    """She used to say nothing of her own for the whole ten minutes a
    follow-up waited. Now a moment of hers may be said until two minutes
    before it is due."""
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    due = _followed_up(pol, 200.0)  # asked for at 205: due at 805
    desk = Desk(pol)
    assert desk.run(250.0, due - 121.0) == [360.0]  # her pacing, as without a follow-up


def test_her_own_moments_stop_two_minutes_before_a_follow_up_is_due() -> None:
    pol = BehaviourPolicy(config(C))
    due = _followed_up(pol, 0.0)
    settled(pol, 200.0)  # her pacing ends at 560, 45 s before the follow-up
    assert due == 605.0
    desk = Desk(pol)
    said = desk.run(210.0, due + 1.0)
    assert [topic for _at, topic in desk.shown] == [Topic.FOLLOW_UP]
    assert said == [due]  # nothing of her own at 560: the follow-up was next


def test_a_follow_up_does_not_wait_out_the_spacing_after_a_moment_of_hers() -> None:
    """Her own moment at 360, the follow-up due at 625, well within
    ``bubble_gap`` of it: the user asked for this one, so it is on time."""
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    due = _followed_up(pol, 20.0)
    assert due == 625.0
    desk = Desk(pol)
    desk.run(30.0, 1200.0)
    assert [topic for _at, topic in desk.shown][:2] == [APP, Topic.FOLLOW_UP]
    hers, follow = desk.shown[0][0], desk.shown[1][0]
    assert hers == 360.0
    closed = hers + desk.close_after
    assert follow == due < closed + WORDS_LINGER + pol.config.bubble_gap


def test_a_click_does_not_move_the_curiosity_pacing() -> None:
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    before = pol.curiosity_wait(200.0)
    closed = chat(pol, 200.0)
    assert pol.curiosity_wait(200.0) == before == 160.0
    assert closed + pol.config.after_conversation_gap + WORDS_LINGER < 360.0
    assert Desk(pol).run(closed + 1.0, 362.0) == [360.0]


def test_fewer_doubles_the_wait_like_every_cooldown() -> None:
    pol = BehaviourPolicy(config(C, frequency="fewer"))
    settled(pol, 0.0)
    assert Desk(pol).run(4.0, 722.0) == [720.0]


def test_the_cooldowns_name_the_pacing_only_while_the_moment_is_on_offer() -> None:
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    pol.set_context(10.0, (), EDITOR)
    assert "curiosity" not in pol.cooldowns(10.0)  # as with App Awareness off
    pol.set_context(10.0, (moment(10.0),), EDITOR)
    assert pol.cooldowns(10.0)["curiosity"] == 350.0
    assert "curiosity" not in pol.cooldowns(360.0)


# -- what recent replies make of the pacing --------------------------------------------


@pytest.mark.parametrize("mode", [C, B])
def test_an_engaged_reply_brings_the_next_one_sooner_where_the_cap_can_keep_up(
    mode: InteractionMode,
) -> None:
    """With "fewer" the time is doubled, so four fifths of it is still a
    pace the hourly cap can keep up: there the engaged reply shows."""
    after, lim = CURIOSITY_AFTER[mode], MODE_LIMITS[mode]
    assert after is not None
    pol = BehaviourPolicy(config(mode, frequency="fewer"))
    desk = Desk(pol)
    desk.say(0.0, Reply.GOING_WELL)
    assert pol.curiosity_factor() == CURIOSITY_ENGAGED_FACTOR == 0.8
    sooner = 2 * after * 0.8
    assert max(lim.min_gap_seconds, HOUR / lim.max_per_hour) <= sooner < 2 * after
    assert desk.run(6.0, sooner + 2.0) == [pytest.approx(sooner)]


@pytest.mark.parametrize("mode", [C, B])
def test_no_reply_brings_it_faster_than_the_modes_own_time(
    mode: InteractionMode,
) -> None:
    """Four fifths of the shipped time would use the hour's bubbles up early
    and leave the rest of it silent: the hourly cap cannot keep up with
    that, so the wait stays the mode's own."""
    after, lim = CURIOSITY_AFTER[mode], MODE_LIMITS[mode]
    assert after is not None
    assert after * CURIOSITY_ENGAGED_FACTOR < HOUR / lim.max_per_hour
    pol = BehaviourPolicy(config(mode))
    desk = Desk(pol)
    desk.say(0.0, Reply.GOING_WELL)
    assert pol.curiosity_factor() == 0.8
    assert pol.curiosity_wait(6.0) == after - 6.0
    assert desk.run(6.0, after + 2.0) == [after]


def test_snoozing_is_an_engaged_reply_as_well() -> None:
    pol = BehaviourPolicy(config(C))
    Desk(pol).say(0.0, Reply.REMIND_IN_A_BIT)
    assert pol.curiosity_factor() == 0.8


def test_no_reply_ever_brings_it_under_the_modes_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(policy_module.CURIOSITY_AFTER, C, 320.0)  # x0.8 would be 256 s
    # A cap so high that its pace (a minute) is not what holds here.
    monkeypatch.setitem(MODE_LIMITS, C, ModeLimits(300.0, 60))
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    desk.say(0.0, Reply.GOING_WELL)
    gap = MODE_LIMITS[C].min_gap_seconds
    assert pol.curiosity_wait(6.0) == gap - 6.0
    assert desk.run(6.0, gap + 2.0) == [gap]


def test_each_ignored_one_in_a_row_stretches_the_wait_up_to_three_times() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    assert CURIOSITY_IGNORED_FACTOR == 1.5 and CURIOSITY_MAX_FACTOR == 3.0
    t = 0.0
    said = []
    # The fourth is the cheer: it asks nothing, so running out changes nothing.
    for factor in (1.5, 2.25, 3.0, 3.0, 3.0, 3.0, 3.0):
        said.append(desk.say(t, None))
        assert pol.curiosity_factor() == factor
        wait = 360.0 * factor
        assert pol.curiosity_wait(t + wait - 1.0) == pytest.approx(1.0)
        assert pol.curiosity_wait(t + wait) == 0.0
        t += wait
    assert said == [APP, CHAT, PLAY, CHEER, APP, CHAT, PLAY]


def test_ignored_bubbles_space_her_out_on_the_clock() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, reply=None)
    assert desk.run(0.0, 3520.0) == [0.0, 540.0, 1350.0, 2430.0, 3510.0]


@pytest.mark.parametrize("how", ["close", Reply.NOT_NOW, Reply.KEEP_GOING])
def test_closing_or_declining_counts_like_ignoring(how: Reply | str) -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    desk.say(0.0, how)
    assert pol.curiosity_factor() == 1.5
    assert desk.run(6.0, 542.0) == [540.0]


def test_a_click_ends_the_row_of_ignored_ones() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    desk.say(0.0, None)
    desk.say(900.0, None)
    assert pol.curiosity_factor() == 2.25
    chat(pol, 1000.0)
    assert pol.curiosity_factor() == 1.0
    assert pol.curiosity_wait(1000.0) == 900.0 + 360.0 - 1000.0  # still from her last bubble


def test_an_engaged_reply_to_any_bubble_ends_the_row_too() -> None:
    pol = BehaviourPolicy(config(C))
    Desk(pol).say(0.0, None)
    assert pol.curiosity_factor() == 1.5
    settled(pol, 400.0)  # asserts the factor is back at 1, not 0.8


def test_an_ignored_one_after_an_engaged_one_is_no_longer_sooner() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    desk.say(0.0, Reply.GOING_WELL)
    desk.say(600.0, None)
    assert pol.curiosity_factor() == 1.5
    chat(pol, 700.0)
    assert pol.curiosity_factor() == 1.0  # the latest one got no engaged reply


def test_the_cheer_asks_nothing_so_running_out_is_reading_not_ignoring() -> None:
    heard: list[tuple[Topic, Outcome]] = []

    class Sink:
        def record(self, feedback: object) -> None:
            pass

        def record_outcome(self, topic: Topic, outcome: Outcome) -> None:
            heard.append((topic, outcome))

    pol = BehaviourPolicy(config(C), feedback=Sink())
    desk = Desk(pol)
    said = [desk.say(t, Reply.GOING_WELL) for t in (0.0, 600.0, 1200.0)]
    assert said == [APP, CHAT, PLAY] and pol.curiosity_factor() == 0.8
    assert desk.say(1800.0, None) is CHEER
    assert pol.curiosity_factor() == 1.0  # not an ignore; and it got no reply
    assert heard == []
    # Closing it with a click is the user's act, and counts.
    desk.say(4800.0, None)
    assert heard == [(APP, Outcome.IGNORED)]
    for t in (6000.0, 7300.0):
        desk.say(t, Reply.GOING_WELL)
    assert desk.say(8600.0, "close") is CHEER
    assert heard[-1] == (CHEER, Outcome.DISMISSED)
    assert pol.curiosity_factor() == 1.5


# -- break points in tiers -------------------------------------------------------------

TIERED = [Moment.CURIOSITY, Moment.LONG_STRETCH, Moment.FREQUENT_SWITCHING, Moment.SETTLED_IN]


def test_the_shipped_tiers() -> None:
    assert BREAKPOINT_TIERS[Q] is None
    c, b = BREAKPOINT_TIERS[C], BREAKPOINT_TIERS[B]
    assert c is not None and b is not None
    assert (c.soft_after, c.soft_idle, c.gentle_after, c.gentle_idle) == (90.0, 5.0, 240.0, 2.0)
    assert (b.soft_after, b.soft_idle, b.gentle_after, b.gentle_idle) == (180.0, 5.0, 480.0, 3.0)


@pytest.mark.parametrize("which", [*TIERED, Moment.SHORT_PAUSE])
@pytest.mark.parametrize("mode", [Q, B, C])
def test_a_strict_break_point_is_used_at_once(mode: InteractionMode, which: Moment) -> None:
    if mode is Q and which is Moment.CURIOSITY:
        return  # Quiet has no curiosity moment
    pol = BehaviourPolicy(config(mode))
    assert one(pol, 0.0, [moment(0.0, which)]).kind is DecisionKind.CONTEXT


@pytest.mark.parametrize("which", TIERED)
@pytest.mark.parametrize("mode", [B, C])
def test_a_soft_break_point_after_the_soft_wait(mode: InteractionMode, which: Moment) -> None:
    tiers = BREAKPOINT_TIERS[mode]
    assert tiers is not None
    pol = BehaviourPolicy(config(mode))
    first = one(pol, 0.0, [typing(0.0, which, tiers.soft_idle)])
    assert not first.proactive  # the wait starts here
    assert "context: no moment at a break point" in first.suppressed
    before = tiers.soft_after - 1.0
    assert not one(pol, before, [typing(before, which, 60.0)]).proactive
    at = tiers.soft_after
    assert not one(pol, at, [typing(at, which, tiers.soft_idle - 0.1)]).proactive
    assert one(pol, at + 1.0, [typing(at + 1.0, which, tiers.soft_idle)]).proactive


@pytest.mark.parametrize("which", TIERED)
@pytest.mark.parametrize("mode", [B, C])
def test_a_gentle_break_point_after_the_gentle_wait(mode: InteractionMode, which: Moment) -> None:
    tiers = BREAKPOINT_TIERS[mode]
    assert tiers is not None and tiers.gentle_idle < tiers.soft_idle
    pol = BehaviourPolicy(config(mode))
    idle = tiers.gentle_idle
    for t in (0.0, tiers.soft_after, tiers.gentle_after - 1.0):
        assert not one(pol, t, [typing(t, which, idle)]).proactive, t
    at = tiers.gentle_after
    assert one(pol, at, [typing(at, which, idle)]).proactive


@pytest.mark.parametrize("which", TIERED)
@pytest.mark.parametrize("mode", [B, C])
def test_never_mid_keystroke_however_long_it_waited(mode: InteractionMode, which: Moment) -> None:
    tiers = BREAKPOINT_TIERS[mode]
    assert tiers is not None
    pol = BehaviourPolicy(config(mode))
    for t in (0.0, tiers.soft_after, tiers.gentle_after, 10 * tiers.gentle_after):
        for idle in (0.0, 0.5, tiers.gentle_idle - 0.01):
            assert not one(pol, t, [typing(t, which, idle)]).proactive, (t, idle)


@pytest.mark.parametrize("idle", [None, float("nan"), float("inf")])
@pytest.mark.parametrize("mode", [B, C])
def test_an_unknown_idle_time_needs_a_strict_break_point(
    mode: InteractionMode, idle: float | None
) -> None:
    tiers = BREAKPOINT_TIERS[mode]
    assert tiers is not None
    pol = BehaviourPolicy(config(mode))
    which = Moment.LONG_STRETCH
    for t in (0.0, tiers.gentle_after, 10 * tiers.gentle_after):
        assert not one(pol, t, [typing(t, which, idle)]).proactive, t
    t = 10 * tiers.gentle_after + 1.0
    assert one(pol, t, [moment(t, which, idle=None)]).proactive  # a strict one


def test_an_idle_time_not_read_on_this_tick_is_unknown() -> None:
    pol = BehaviourPolicy(config(C))
    which = Moment.LONG_STRETCH
    assert not one(pol, 0.0, [typing(0.0, which, 6.0)]).proactive
    assert not one(pol, 100.0, [typing(90.0, which, 6.0)]).proactive  # read 10 s ago
    assert not one(pol, 101.0, [typing(102.5, which, 6.0)]).proactive  # a clock gone wrong
    assert one(pol, 102.0, [typing(102.0, which, 6.0)]).proactive


def test_quiet_keeps_to_strict_break_points() -> None:
    pol = BehaviourPolicy(config(Q))
    which = Moment.LONG_STRETCH
    for t in (0.0, 600.0, 6000.0):
        assert not one(pol, t, [typing(t, which, 10.0)]).proactive
    assert one(pol, 6001.0, [moment(6001.0, which)]).proactive


@pytest.mark.parametrize("which", [Moment.SHORT_PAUSE, Moment.PAUSE_AFTER_STRETCH])
def test_a_pause_moment_has_no_softer_break_points(which: Moment) -> None:
    pol = BehaviourPolicy(config(C))
    for activity in ("active", "idle"):
        for t in (0.0, 300.0, 3000.0):
            d = one(pol, t, [typing(t, which, 100.0)], activity=activity)
            assert not d.proactive, (activity, t)
            pol.decide(human(t + 1.0))  # active again, so the session goes on


def test_the_pause_after_a_long_stretch_is_kept_for_a_pause() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0, Moment.PAUSE_AFTER_STRETCH, None)])
    assert not d.proactive and d.suppressed == ("context: kept for a pause",)
    assert pol.engagement.summary().held == (("context: kept for a pause", 1),)
    said = one(pol, 1.0, [moment(1.0, Moment.PAUSE_AFTER_STRETCH, None)], activity="idle")
    assert said.topic is Topic.MOMENT_PAUSE


def test_a_pending_pause_moment_is_not_kept_by_a_softer_break_point() -> None:
    """Even with a request that lives long enough to have waited."""
    pol = BehaviourPolicy(config(C, context_request_ttl=900.0))
    which = Moment.SHORT_PAUSE
    d = one(pol, 0.0, [moment(0.0, which)])
    assert d.topic is Topic.MOMENT_SHORT_PAUSE and d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.REJECTED, 0.0, "character busy")
    assert not one(pol, 300.0, [typing(300.0, which, 6.0)]).proactive
    assert status(pol, d.request_id) is OC.CANCELLED


def test_the_wait_counts_only_time_she_could_have_spoken() -> None:
    """Under the gate nothing is waiting for a break point: the 90 s start
    when the gate opens, not when the moment was first proposed."""
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    said: list[float] = []
    t = 4.0
    while t < 400.0 and not said:
        if one(pol, t, [typing(t, Moment.LONG_STRETCH, 6.0)]).proactive:
            said.append(t)
        t += 1.0
    assert said == [MODE_LIMITS[C].min_gap_seconds + 90.0]


def test_time_in_quiet_mode_is_not_waiting_either() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_quiet(True, 0.0)
    said: list[float] = []
    for i in range(700):
        t = float(i)
        if t == 500.0:
            pol.set_quiet(False)
        if one(pol, t, [typing(t, Moment.LONG_STRETCH, 6.0)]).proactive:
            said.append(t)
            break
    assert said == [590.0]


@pytest.mark.parametrize("silence", ["quiet mode", "don't disturb", "paused", "hidden"])
def test_a_silence_that_begins_during_the_wait_starts_it_again(silence: str) -> None:
    """The moment has waited ten seconds for a break point when the silence
    begins. When it ends at 500 the wait starts again: 590, not 500."""
    pol = BehaviourPolicy(config(C))
    said: list[float] = []
    for i in range(700):
        t = float(i)
        if t == 10.0:
            if silence == "quiet mode":
                pol.set_quiet(True, t)
            elif silence == "don't disturb":
                chat(pol, t, Reply.DONT_DISTURB)
            elif silence == "paused":
                pol.set_paused(True)
            else:
                pol.set_hidden(True)
        if t == 500.0:
            pol.set_quiet(False)
            pol.end_do_not_disturb()
            pol.set_paused(False)
            pol.set_hidden(False)
        if one(pol, t, [typing(t, Moment.LONG_STRETCH, 6.0)]).proactive:
            said.append(t)
            break
    assert said == [590.0]


def test_the_wait_does_not_outlive_another_bubble() -> None:
    """A long stretch has waited 200 s for a break point when a check-in
    shows. Once her gap after that bubble is over the old wait does not
    count: the gentle one (240 s) starts again."""
    pol = BehaviourPolicy(config(C, check_in_after=200.0))
    said: list[tuple[float, Topic | None]] = []
    t = 0.0
    while t < 1100.0 and len(said) < 2:
        d = one(pol, t, [typing(t, Moment.LONG_STRETCH, 2.5)])
        if d.proactive:
            said.append((t, d.topic))
            assert pol.acknowledge(show(pol, d, t), OC.COMPLETED, t + 30.0)
        t += 1.0
    free = 230.0 + 310.0  # the check-in ran out at 230; her next waits 300 s and the linger
    assert said == [(200.0, Topic.CHECK_IN_ACTIVE), (free + 240.0, Topic.MOMENT_LONG_STRETCH)]


def _curious_typing(pol: BehaviourPolicy, start: float, end: float, idle: float) -> float | None:
    """Steady typing with ``idle`` seconds between keys from ``start``; when
    the curiosity moment was said, if it was before ``end``."""
    t = start
    while t < end:
        if one(pol, t, [typing(t, Moment.CURIOSITY, idle)]).proactive:
            return t
        t += 1.0
    return None


def test_the_wait_for_a_pause_runs_with_the_last_of_the_pacing() -> None:
    """Steady typing with two-second gaps and never a real pause. She has
    been looking for a pause since her four-minute gap ended, so
    she takes the small gap at 240 + 240, not two minutes later (360 + 240)."""
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    tiers = BREAKPOINT_TIERS[C]
    assert tiers is not None
    said = _curious_typing(pol, 4.0, 900.0, tiers.gentle_idle)
    assert said == MODE_LIMITS[C].min_gap_seconds + tiers.gentle_after == 480.0


def test_a_longer_gap_is_taken_as_soon_as_the_pacing_ends_too() -> None:
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    assert _curious_typing(pol, 4.0, 900.0, 6.0) == CURIOSITY_AFTER[C]


def test_the_early_wait_never_brings_her_before_the_pacing_ends() -> None:
    """Looking out for a pause early changes when the wait starts, not when
    she may speak: a strict break point one second early is not used."""
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    for t in range(4, 360):
        d = one(pol, float(t), [moment(float(t))])
        assert not d.proactive, t
    assert one(pol, 360.0, [moment(360.0)]).proactive


def test_never_mid_keystroke_at_the_end_of_the_pacing_either() -> None:
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    tiers = BREAKPOINT_TIERS[C]
    assert tiers is not None
    assert _curious_typing(pol, 4.0, 1500.0, tiers.gentle_idle - 0.1) is None


def test_a_silence_in_the_last_of_the_pacing_starts_the_early_wait_again() -> None:
    """Quiet mode from 400 to 450, while she is looking out for a pause.
    The wait starts again when it ends: 450 + 240, not 480."""
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    said: float | None = None
    t = 4.0
    while t < 900.0 and said is None:
        if t == 400.0:
            pol.set_quiet(True, t)
        if t == 450.0:
            pol.set_quiet(False)
        if one(pol, t, [typing(t, Moment.CURIOSITY, 2.5)]).proactive:
            said = t
        t += 1.0
    assert said == 450.0 + 240.0


def test_balanced_looks_out_only_once_its_gap_is_over() -> None:
    """Balanced's gentle wait is eight minutes and its gap ten: under
    the gap she could not speak, so that time is not waiting. The wait runs
    from 600, and she speaks at 1080, six minutes after her twelve."""
    pol = BehaviourPolicy(config(B))
    settled(pol, 0.0)
    tiers = BREAKPOINT_TIERS[B]
    assert tiers is not None
    said = _curious_typing(pol, 4.0, 2000.0, tiers.gentle_idle)
    after = CURIOSITY_AFTER[B]
    assert said == MODE_LIMITS[B].min_gap_seconds + tiers.gentle_after
    assert after is not None and said > after


def test_input_before_it_shows_takes_a_soft_one_back_and_it_is_said_later() -> None:
    pol = BehaviourPolicy(config(C))
    which = Moment.LONG_STRETCH
    assert not one(pol, 0.0, [typing(0.0, which, 6.0)]).proactive
    d = one(pol, 90.0, [typing(90.0, which, 6.0)])
    assert d.kind is DecisionKind.CONTEXT and d.request_id is not None
    # A key is pressed before the character shows it.
    pol.set_context(90.2, (typing(90.2, which, 0.1),), EDITOR)
    assert pol.revalidate(d.request_id, 90.3) == "not at a break point"
    assert status(pol, d.request_id) is OC.CANCELLED
    assert pol.gate_wait(91.0) == 0  # never shown, never counted
    again = one(pol, 97.0, [typing(97.0, which, 5.5)])
    assert again.kind is DecisionKind.CONTEXT and again.request_id != d.request_id


def test_a_pending_soft_one_is_cancelled_when_typing_resumes() -> None:
    pol = BehaviourPolicy(config(C))
    which = Moment.CURIOSITY
    assert not one(pol, 0.0, [typing(0.0, which, 6.0)]).proactive
    d = one(pol, 90.0, [typing(90.0, which, 6.0)])
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.REJECTED, 90.0, "character busy")
    assert not one(pol, 91.0, [typing(91.0, which, 0.4)]).proactive
    assert status(pol, d.request_id) is OC.CANCELLED


# -- the gate, the cap and the silence rules still hold --------------------------------


def _within_limits(mode: InteractionMode, shown: list[float]) -> None:
    lim = MODE_LIMITS[mode]
    assert all(b - a >= lim.min_gap_seconds for a, b in pairwise(shown))
    for t in shown:
        in_hour = [x for x in shown if t - HOUR < x <= t]
        assert len(in_hour) <= lim.max_per_hour, (t, in_hour)


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("mode", [B, C])
def test_the_gap_and_the_rolling_hour_cap_hold_with_curiosity(
    mode: InteractionMode, busy: bool
) -> None:
    """Three hours with the curiosity moment always on offer at a break point
    and every bubble answered (the shortest pacing there is); ``busy`` adds
    another moment in a new episode every tick, which only the gate holds."""
    pol = BehaviourPolicy(config(mode))
    desk = Desk(pol, reply=Reply.GOING_WELL)
    t = 0.0
    while t < 3 * HOUR:
        if busy:
            desk.extra = (moment(t, Moment.LONG_STRETCH, episode=t),)
        desk.tick(t)
        t += 1.0
    shown = [at for at, _topic in desk.shown]
    _within_limits(mode, shown)
    lim = MODE_LIMITS[mode]
    first_hour = [x for x in shown if x < HOUR]
    assert len(first_hour) == lim.max_per_hour  # she does reach the ceiling
    assert len(shown) == 3 * lim.max_per_hour
    if not busy:
        assert all(topic in COMPANION_TOPICS for _at, topic in desk.shown)
        # At the mode's own time, and quiet only from minute 48 on.
        after = CURIOSITY_AFTER[mode]
        assert after is not None
        assert first_hour == [i * after for i in range(lim.max_per_hour)]


def test_an_ordinary_companion_hour_has_five_to_eight_and_never_more() -> None:
    """Some answered, some left to run out, some closed: every hour of four
    stays within the cap, and none is quiet."""
    pol = BehaviourPolicy(config(C, hold=True))
    desk = Desk(pol)
    ways: list[Reply | str | None] = [Reply.GOING_WELL, None, Reply.SO_SO, "close"]
    t = 0.0
    while t < 4 * HOUR:
        desk.reply = ways[len(desk.shown) % len(ways)]
        desk.tick(t)
        t += 1.0
    shown = [at for at, _topic in desk.shown]
    _within_limits(C, shown)
    assert shown[0] == 360.0
    for hour in range(4):
        said = [x for x in shown if hour * HOUR <= x < (hour + 1) * HOUR]
        assert 5 <= len(said) <= MODE_LIMITS[C].max_per_hour, (hour, said)


SILENCES = [
    "quiet mode",
    "don't disturb",
    "paused",
    "hidden",
    "locked",
    "meeting app",
    "private app",
    "quiet app",
    "not in this app",
    "camera sees nobody",
    "idle",
    "away",
    "presence unknown",
    "check-ins off",
]


@pytest.mark.parametrize("tiered", [False, True])
@pytest.mark.parametrize("silence", SILENCES)
def test_nothing_curious_in_a_protected_context(  # noqa: PLR0912 (one branch per silence)
    silence: str, tiered: bool
) -> None:
    """Half an hour with the curiosity moment on offer on every tick, at a
    strict break point or (``tiered``) with five quiet seconds after any
    wait: not one request."""
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    kw: dict[str, object] = {}
    if silence == "quiet mode":
        pol.set_quiet(True, 0.0)
    elif silence == "don't disturb":
        chat(pol, -200.0, Reply.DONT_DISTURB)
        assert pol.do_not_disturb_left(1800.0) > 0
    elif silence == "paused":
        pol.set_paused(True)
    elif silence == "hidden":
        pol.set_hidden(True)
    elif silence == "locked":
        kw["computer"] = "locked"
    elif silence == "meeting app":
        desk.front, desk.app = MEETING, None
    elif silence == "private app":
        desk.front, desk.app = PRIVATE_APP, None
    elif silence == "quiet app":
        pol.apply_awareness(
            AwarenessSettings(enabled=True, mode=C, quiet_apps=frozenset({EDITOR.bundle_id}))
        )
    elif silence == "not in this app":
        pol.set_context(-300.0, (), EDITOR)
        chat(pol, -200.0, Reply.QUIET_HERE)
    elif silence == "camera sees nobody":
        pol.set_camera_away(0.0)
    elif silence == "idle":
        kw["activity"] = "idle"
    elif silence == "away":
        kw["presence"] = "absent"
    elif silence == "presence unknown":
        kw["presence"] = "unknown"
    else:
        pol.set_frequency("off")
    for i in range(1800):
        t = float(i)
        if tiered:
            pol.set_context(t, (typing(t, Moment.CURIOSITY, 6.0),), desk.front)
            d = pol.decide(human(t, **kw))  # type: ignore[arg-type]
        else:
            d = desk.tick(t, **kw)
        assert not d.proactive, (t, d.reason)
    kinds = {e.kind for e in pol.interactions.log}
    assert InteractionKind.CONTEXT not in kinds
    assert pol.engagement.summary().started == ()


@pytest.mark.parametrize("which", ["meeting app", "quiet app", "private app"])
def test_leaving_a_protected_app_is_not_an_invitation(which: str) -> None:
    """Fifteen minutes in a meeting, quiet or private app, with the curiosity
    moment long due. The switch away is a strict break point, and the call
    may well be going on: the whole curiosity wait runs from the last moment
    that app was in front. (It used to come a second after the switch.)"""
    pol = BehaviourPolicy(config(C))
    pol.apply_awareness(
        AwarenessSettings(enabled=True, mode=C, quiet_apps=frozenset({BROWSER.bundle_id}))
    )
    desk = Desk(pol)
    front = {"meeting app": MEETING, "quiet app": BROWSER, "private app": PRIVATE_APP}[which]
    desk.front, desk.app = front, None if front.is_private else front
    assert desk.run(0.0, 900.0) == []
    desk.front = desk.app = EDITOR
    assert pol.curiosity_wait(900.0) == 359.0
    assert desk.run(900.0, 1261.0) == [899.0 + 360.0]


def test_lifting_the_silence_does_not_let_out_a_burst() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    pol.set_quiet(True, 0.0)
    assert desk.run(0.0, 1800.0) == []
    pol.set_quiet(False)
    shown = desk.run(1800.0, 1800.0 + HOUR)
    assert shown[0] == 1800.0
    _within_limits(C, shown)


def test_nothing_curious_while_a_conversation_is_open() -> None:
    pol = BehaviourPolicy(config(C))
    talk = pol.start_conversation(0.0)
    assert talk is not None
    show(pol, talk, 0.0)
    desk = Desk(pol)
    assert desk.run(0.0, 500.0) == []
    assert "context: conversation open" in desk.tick(500.0).suppressed


def test_with_app_awareness_off_there_is_nothing_new() -> None:
    """No moments reach the policy then: two hours in Companion stay silent,
    and no counter moves."""
    pol = BehaviourPolicy(config(C))
    for i in range(0, 2 * 3600, 5):
        pol.set_context(float(i), (), None)
        assert not pol.decide(human(float(i))).proactive
    summary = pol.engagement.summary()
    assert summary.opportunities == () and summary.started == () and summary.held == ()


# -- after a conversation the user opened ----------------------------------------------


def test_her_next_bubble_waits_the_short_gap_after_a_conversation() -> None:
    pol = BehaviourPolicy(config(C))
    closed = chat(pol, 0.0)
    wait = pol.config.after_conversation_gap + WORDS_LINGER
    assert wait == 100.0 < pol.config.bubble_gap
    assert pol.cooldowns(closed + 1.0)["bubble_gap"] == wait - 1.0
    desk = Desk(pol)
    d = desk.tick(closed + 1.0)
    assert any("spacing after another bubble" in x for x in d.suppressed), d.suppressed
    assert desk.run(closed + 2.0, closed + wait + 2.0) == [closed + wait]


def test_a_check_in_waits_the_same_short_gap_after_a_conversation() -> None:
    pol = BehaviourPolicy(config(C, check_in_after=60.0))
    pol.decide(human(0.0))
    closed = chat(pol, 50.0)
    t = closed
    first: BehaviourDecision | None = None
    while first is None and t < 400.0:
        d = pol.decide(human(t))
        if d.proactive:
            first = d
        else:
            t += 1.0
    assert first is not None and first.kind is DecisionKind.CHECK_IN
    assert t == closed + 100.0


def test_after_her_own_bubble_the_spacing_between_kinds_is_unchanged() -> None:
    pol = BehaviourPolicy(config(C, check_in_after=60.0))
    pol.decide(human(0.0))
    d = pol.decide(human(60.0))
    assert d.kind is DecisionKind.CHECK_IN
    assert pol.acknowledge(show(pol, d, 60.0), OC.COMPLETED, 90.0)
    assert pol.cooldowns(91.0)["bubble_gap"] == pol.config.bubble_gap + WORDS_LINGER - 1.0


def test_the_gap_after_a_conversation_is_a_setting() -> None:
    pol = BehaviourPolicy(config(C, after_conversation_gap=0.0))
    closed = chat(pol, 0.0)
    assert Desk(pol).run(closed, closed + 2.0) == [closed]
    with pytest.raises(ValueError, match="after_conversation_gap"):
        BehaviourPolicy(PolicyConfig(after_conversation_gap=-1.0))


def test_clicks_every_two_minutes_for_an_hour_do_not_stop_her_own_conversations() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, reply=Reply.GOING_WELL)
    conversations: list[tuple[float, float]] = []  # opened, closed
    talking: tuple[int, float] | None = None
    for i in range(3600):
        t = float(i)
        if talking is not None and t >= talking[1]:
            answer(pol, talking[0], Reply.JUST_SAYING_HI, t)
            conversations.append((talking[1] - 8.0, t))
            talking = None
        if i % 120 == 60:
            talk = pol.start_conversation(t)
            assert talk is not None, t  # a click is never limited
            talking = (show(pol, talk, t), t + 8.0)
        before = len(desk.shown)
        desk.tick(t)
        if len(desk.shown) > before:
            assert talking is None and not pol.in_conversation(t)
    assert len(conversations) == 30
    shown = [at for at, _topic in desk.shown]
    assert 4 <= len(shown) <= MODE_LIMITS[C].max_per_hour
    _within_limits(C, shown)
    for at in shown:
        closed_before = [end for _start, end in conversations if end <= at]
        if closed_before:
            assert at - closed_before[-1] >= 100.0  # never right after one
        assert not any(start <= at < end for start, end in conversations)
    # The clicks were not counted in the gate: only her own bubbles were.
    assert len(pol.pacing(3599.0, 3599.0).shown) == len(shown)


# -- which companion topic -------------------------------------------------------------


def topics(desk: Desk, n: int, how: Reply | str | None = Reply.GOING_WELL) -> list[Topic]:
    """``n`` curiosity bubbles in a row, far enough apart for any pacing."""
    start = desk.shown[-1][0] + 1900.0 if desk.shown else 0.0
    return [desk.say(start + 1900.0 * i, how) for i in range(n)]


def test_with_a_named_app_the_topics_take_turns_least_recent_first() -> None:
    pol = BehaviourPolicy(config(C))
    assert topics(Desk(pol), 9) == [APP, CHAT, PLAY, CHEER, APP, CHAT, PLAY, CHEER, APP]


@pytest.mark.parametrize("front", [None, BROWSER])
def test_without_a_named_app_in_front_the_app_topic_is_left_out(
    front: AppIdentity | None,
) -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, app=None if front is None else EDITOR, front=front)
    if front is not None:
        # The moment names another app than the one in front: it would be
        # cancelled as "app changed", so the app topic is not chosen at all.
        d = desk.tick(0.0)
        assert d.topic is CHAT
        return
    assert topics(desk, 7) == [CHAT, PLAY, CHEER, CHAT, PLAY, CHEER, CHAT]


def test_never_the_same_topic_twice_in_a_row_whatever_the_replies() -> None:
    pol = BehaviourPolicy(config(C, check_in_after=1000 * HOUR))
    desk = Desk(pol)
    ways: list[Reply | str | None] = [None, "close", Reply.NOT_NOW, Reply.GOING_WELL, None]
    said = []
    t = 0.0
    for i in range(40):
        desk.app = EDITOR if i % 3 else None
        desk.front = desk.app
        d = None
        while d is None or not d.proactive:
            desk.reply = ways[i % len(ways)]
            d = desk.tick(t)
            t += 60.0
        said.append(d.topic)
        desk.finish(t)
    assert all(a is not b for a, b in pairwise(said))
    assert set(said) <= COMPANION_TOPICS and len(set(said)) >= 3


def test_the_choice_is_the_same_every_time() -> None:
    runs = []
    for _ in range(2):
        desk = Desk(BehaviourPolicy(config(C)))
        runs.append(topics(desk, 6, Reply.SO_SO))
    assert runs[0] == runs[1]


def test_a_request_that_was_never_shown_does_not_use_its_topic_up() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0)])
    assert d.topic is APP and d.request_id is not None
    pol.set_quiet(True, 0.5)
    assert status(pol, d.request_id) is OC.CANCELLED
    pol.set_quiet(False)
    assert one(pol, 1.0, [moment(1.0)]).topic is APP


def test_two_explicit_nos_in_a_row_hold_a_topic_and_it_is_skipped() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, app=None, front=None)
    assert topics(desk, 3, Reply.NOT_NOW) == [CHAT, PLAY, CHEER]
    assert pol.topic_held(CHAT, desk.shown[-1][0]) == 0  # one no is not a hold
    assert topics(desk, 2, Reply.NOT_NOW) == [CHAT, PLAY]
    now = desk.shown[-1][0] + 10.0
    assert pol.topic_held(CHAT, now) > 0 and pol.topic_held(PLAY, now) > 0
    assert "held:companion_chat" in pol.cooldowns(now)
    assert topics(desk, 1) == [CHEER]
    # Only the cheer is free, and it was the last one: nothing is forced.
    t = desk.shown[-1][0] + 1900.0
    d = desk.tick(t)
    assert not d.proactive
    assert "context: no companion topic free" in d.suppressed
    # The hold runs out and the topic is back, in full.
    back = desk.shown[-3][0] + 5.0 + pol.config.topic_hold  # the second no to it
    assert pol.topic_held(CHAT, back - 1.0) == 1.0
    assert pol.topic_held(CHAT, back) == 0
    assert desk.say(back + 1.0) is CHAT


def test_ignoring_or_closing_never_holds_a_companion_topic() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, app=None, front=None)
    assert topics(desk, 4, None) == [CHAT, PLAY, CHEER, CHAT]
    assert topics(desk, 4, "close") == [PLAY, CHEER, CHAT, PLAY]
    now = desk.shown[-1][0] + 10.0
    assert all(pol.topic_held(topic, now) == 0 for topic in COMPANION_TOPICS)


def test_an_answer_between_two_nos_starts_the_count_again() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, app=None, front=None)
    for how in (Reply.NOT_NOW, Reply.GOING_WELL, Reply.NOT_NOW):
        assert topics(desk, 1, how) == [CHAT]
        topics(desk, 2)  # the other two, answered
    assert pol.topic_held(CHAT, desk.shown[-1][0]) == 0


def test_the_other_moments_keep_their_own_two_hour_hold() -> None:
    pol = BehaviourPolicy(config(C))
    for t in (0.0, 300.0):
        d = one(pol, t, [moment(t, Moment.SETTLED_IN, episode=t)])
        assert pol.acknowledge(show(pol, d, t), OC.COMPLETED, t + 30.0)
    assert pol.topic_held(Topic.MOMENT_SETTLED, 400.0) > 0
    assert pol.curiosity_factor() == 1.0  # and they do not move the pacing


def test_any_moment_about_something_that_happened_comes_first() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0), moment(0.0, Moment.LONG_DAY, None)])
    assert d.topic is Topic.MOMENT_LONG_DAY


# -- the gentle nag --------------------------------------------------------------------


def nudging() -> tuple[BehaviourPolicy, Desk]:
    """Break reminders on, but no break offer within the day; no app in
    front, and the three topics that need none shown once each in the first
    twenty minutes, so the nudge is the least recently shown as soon as it
    fits."""
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=10 * HOUR))
    desk = Desk(pol, app=None, front=None)
    assert [desk.say(t) for t in (0.0, 600.0, 1200.0)] == [CHAT, PLAY, CHEER]
    return pol, desk


def nudges(desk: Desk, since: float) -> list[float]:
    return [at for at, topic in desk.shown if topic is NUDGE and at >= since]


def test_the_nudge_comes_only_twenty_five_minutes_into_a_session() -> None:
    assert NUDGE_AFTER_SESSION == 1500.0
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=10 * HOUR))
    desk = Desk(pol, app=None, front=None)
    assert [desk.say(t) for t in (0.0, 600.0)] == [CHAT, PLAY]
    assert pol.break_mention_allowed(1499.0)
    assert desk.say(1499.0) is CHEER  # a second short of twenty-five minutes
    assert pol.session_seconds(2100.0) >= NUDGE_AFTER_SESSION
    assert desk.say(2100.0) is NUDGE


def test_while_other_topics_have_not_been_shown_the_nudge_waits_its_turn() -> None:
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=10 * HOUR))
    desk = Desk(pol)
    assert [desk.say(t) for t in (0.0, 2500.0, 3800.0, 5100.0, 6400.0)] == [
        APP,
        CHAT,
        PLAY,
        CHEER,
        NUDGE,
    ]


def test_a_pause_of_five_minutes_starts_the_session_time_again() -> None:
    pol, desk = nudging()
    pol.decide(human(1500.0, activity="idle"))
    pol.decide(human(1900.0))  # back after a real break: a new session
    assert desk.say(2500.0) is not NUDGE
    assert desk.say(1900.0 + NUDGE_AFTER_SESSION) is NUDGE


def test_the_nudge_leaves_the_break_offers_spacing_alone() -> None:
    """It is break-themed, but it is not a break offer: showing it starts
    nothing for them."""
    pol, desk = nudging()
    assert pol.break_mention_allowed(2500.0)
    d = desk.tick(2500.0)
    assert d.topic is NUDGE and d.reason == "a natural moment to talk"
    assert d.request_id is not None
    pol.note_break_mention(d.request_id)  # as the speech does: its every line is break-themed
    assert pol.break_mention_allowed(2501.0)
    assert "break_spacing" not in pol.cooldowns(2501.0)
    desk.finish(2505.0)
    assert pol.break_mention_allowed(2506.0)
    assert not {"break_spacing", "dismissed"} & set(pol.cooldowns(2506.0))


def test_the_nudge_keeps_a_spacing_of_its_own() -> None:
    """No second nudge within ``break_spacing`` of one, though it is the
    least recently shown again before that."""
    pol, desk = nudging()
    assert desk.say(2500.0) is NUDGE
    assert [desk.say(t) for t in (3100.0, 3700.0, 4300.0)] == [CHAT, PLAY, CHEER]
    spaced = 2500.0 + pol.config.break_spacing
    assert desk.say(spaced - 300.0) is CHAT  # the nudge's turn, but too soon
    assert desk.say(spaced + 300.0) is NUDGE


@pytest.mark.parametrize("how", [Reply.NOT_NOW, "close"])
def test_no_to_the_nudge_is_no_to_the_nudge_only_and_an_ignore_for_the_pacing(
    how: Reply | str,
) -> None:
    pol, desk = nudging()
    assert desk.say(2500.0, how) is NUDGE
    assert "dismissed" not in pol.cooldowns(2506.0)  # break offers are not turned down
    assert pol.break_mention_allowed(2506.0)
    assert pol.curiosity_factor() == 1.5
    # No nudge for ``dismiss_snooze``, whatever else she says meanwhile.
    desk.reply = Reply.GOING_WELL
    until = 2505.0 + pol.config.dismiss_snooze
    desk.run(2506.0, until + 1200.0)
    again = nudges(desk, 2506.0)
    assert again and until <= again[0] < until + 601.0
    assert len(desk.shown) >= 8  # she did go on talking in that hour


def test_a_nudge_left_unanswered_waits_twice_as_long_and_break_offers_do_not() -> None:
    pol, desk = nudging()
    assert desk.say(2500.0, None) is NUDGE
    assert "break_spacing" not in pol.cooldowns(2506.0)
    assert pol.break_mention_allowed(2506.0)
    desk.reply = Reply.GOING_WELL
    until = 2500.0 + 2 * pol.config.break_spacing
    desk.run(2506.0, until + 1200.0)
    again = nudges(desk, 2506.0)
    assert again and until <= again[0] < until + 601.0


@pytest.mark.parametrize("how", [Reply.GOOD_IDEA, Reply.NOT_NOW, "close", None])
def test_the_break_offer_comes_when_it_would_without_the_nudge(how: Reply | str | None) -> None:
    """Seventy minutes in one sitting with the session break offer due at
    seventy. The nudge appears at thirty; answered, turned down, closed or
    left to run out, the offer still comes at seventy to the second. (The
    nudge used to start the break spacing, double it when it timed out and
    snooze break offers for an hour when it was closed or declined: the
    offer came 32 to 77 minutes late.)"""
    limit = 70 * 60.0
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=limit))
    desk = Desk(pol)
    t = 0.0
    while t < limit + 60.0:
        nudge_up = desk.open is not None and desk.open[1] is NUDGE
        desk.reply = how if nudge_up else Reply.GOING_WELL
        desk.tick(t)
        t += 1.0
    assert nudges(desk, 0.0) == [1800.0]
    offers = [at for at, topic in desk.shown if topic is Topic.BREAK_SESSION]
    assert offers == [limit]
    assert [x for x in pol.interactions.log if x.kind is InteractionKind.SUGGEST_BREAK]


def test_no_nudge_when_a_break_offer_is_coming() -> None:
    """A sip of water asked ten minutes before "time for a break?" would be
    nagging twice: no nudge within ``NUDGE_BEFORE_BREAK`` of a break offer
    that is due, so with the offer at forty-five minutes the last moment
    for it is twenty-five. She says something else instead."""
    assert NUDGE_BEFORE_BREAK == 1200.0
    limit = 45 * 60.0
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=limit))
    desk = Desk(pol)
    desk.run(0.0, limit + 60.0)
    assert nudges(desk, 0.0) == []
    said = [topic for _at, topic in desk.shown]
    assert said[-1] is Topic.BREAK_SESSION and desk.shown[-1][0] == limit
    assert len(said) >= 5  # she did talk all along


def test_her_talk_leaves_room_in_the_hour_for_a_break_offer_that_is_coming() -> None:
    """Eight in the first 42 minutes would leave the offer at sixty waiting
    for the cap until sixty-six. She keeps the last place for it, and uses
    the one before halfway there rather than saying nothing from then on."""
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=HOUR))
    desk = Desk(pol)
    shown = desk.run(1.0, HOUR + 60.0)
    assert shown[:6] == [1.0 + 360.0 * i for i in range(6)]
    halfway = (shown[5] + shown[7]) / 2
    assert shown[6] == pytest.approx(halfway, abs=1.0)
    assert len(shown) == 8 and shown[7] == HOUR + 1.0
    assert desk.shown[-1][1] is Topic.BREAK_SESSION


def test_without_a_break_offer_ahead_she_uses_the_whole_hour() -> None:
    pol = BehaviourPolicy(config(C))
    assert len(Desk(pol).run(0.0, 2600.0)) == MODE_LIMITS[C].max_per_hour


def test_the_nudge_is_said_while_the_break_offer_is_still_far() -> None:
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=HOUR))
    desk = Desk(pol, app=None, front=None)
    assert [desk.say(t) for t in (0.0, 600.0, 1200.0)] == [CHAT, PLAY, CHEER]
    assert desk.say(2399.0) is NUDGE  # more than twenty minutes before the offer at sixty


def test_a_break_offer_just_shown_still_keeps_the_nudge_away() -> None:
    """The other way round nothing changed: no nudge within the break
    spacing of a real break offer."""
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=2400.0))
    desk = Desk(pol, app=None, front=None)
    desk.run(0.0, 2400.0 + pol.config.break_spacing)
    offered = [at for at, topic in desk.shown if topic is Topic.BREAK_SESSION]
    assert offered == [2400.0]
    assert nudges(desk, 0.0) == []
    assert len(desk.shown) >= 6


@pytest.mark.parametrize("why", ["reminders off", "a break turned down", "a break mentioned"])
def test_no_nudge_when_a_break_may_not_be_mentioned(why: str) -> None:
    pol, desk = nudging()
    if why == "reminders off":
        pol.set_session_reminder(False)
    elif why == "a break turned down":
        pol.dismiss(2000.0)
    else:
        d = one(pol, 1600.0, [moment(1600.0, Moment.LONG_STRETCH, None, episode=1600.0)], None)
        rid = show(pol, d, 1600.0)
        pol.note_break_mention(rid)  # its words suggested a break
        answer(pol, rid, Reply.SURE, 1605.0)
    assert not pol.break_mention_allowed(2600.0)
    assert pol.session_seconds(2600.0) >= NUDGE_AFTER_SESSION
    assert desk.say(2600.0) is CHAT


def test_a_pending_nudge_is_taken_back_when_a_break_is_turned_down_meanwhile() -> None:
    pol, desk = nudging()
    d = one(pol, 2500.0, [moment(2500.0, app=None, episode=desk.episode)], None)
    assert d.topic is NUDGE and d.request_id is not None
    pol.dismiss(2500.1)
    assert pol.revalidate(d.request_id, 2500.2) == "a break was mentioned since"


def test_a_nudge_asked_for_again_leaves_the_break_spacing_alone_too() -> None:
    pol, desk = nudging()
    assert desk.say(2500.0, Reply.REMIND_IN_A_BIT) is NUDGE
    due = 2505.0 + pol.config.remind_later
    follow = one(pol, due, [], None)
    assert follow.topic is NUDGE
    show(pol, follow, due)
    assert "break_spacing" not in pol.cooldowns(due)
    assert pol.break_mention_allowed(due + 1.0)


# -- what follows from a request's topic -----------------------------------------------


def test_a_curiosity_request_works_like_any_context_request() -> None:
    marked: list[MomentCandidate] = []
    pol = BehaviourPolicy(config(C), mark_offered=marked.append)
    candidate = moment(0.0)
    d = one(pol, 0.0, [candidate])
    assert d.kind is DecisionKind.CONTEXT and d.proactive and d.topic is APP
    assert d.reason == "a natural moment to talk" and d.detail.startswith("moment curiosity")
    assert d.request_id is not None and marked == []
    assert pol.revalidate(d.request_id, 0.1) is None
    rid = show(pol, d, 0.1)
    assert marked == [candidate]  # the working memory is told at display
    context = pol.speech_context(rid)
    assert context is not None and context.app == EDITOR
    assert pol.quiet_app_for(rid) == EDITOR
    line = (Reply.GOING_WELL, Reply.SO_SO, Reply.REMIND_IN_A_BIT, Reply.QUIET_HERE)
    assert pol.offerable(rid, line) == line
    answer(pol, rid, Reply.GOING_WELL, 3.0)
    # Used: the same episode is never offered twice.
    assert not one(pol, 2000.0, [moment(2000.0)]).proactive


def test_remind_me_in_a_bit_brings_the_same_companion_topic_back_uncounted() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, app=None, front=None)
    assert desk.say(0.0, Reply.REMIND_IN_A_BIT) is CHAT
    due = 5.0 + pol.config.remind_later
    follow = one(pol, due, [], None)
    assert follow.topic is CHAT and follow.reason == "a follow-up the user asked for"
    counted = len(pol.pacing(due, due).shown)
    show(pol, follow, due)
    assert len(pol.pacing(due, due).shown) == counted  # requested: not in the cap
    assert pol.engagement.summary().started == ((CHAT.value, 1),)  # nor a start of hers


def test_not_in_this_app_on_a_curiosity_bubble_silences_her_there_at_once() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    desk.say(0.0, Reply.QUIET_HERE)
    assert pol.curiosity_factor() == 1.0  # a preference, not an ignore
    assert desk.run(6.0, 1800.0) == []
    # In another app she may talk again, but not on the switch: the whole
    # wait runs from the last moment the quiet app was in front.
    desk.front = desk.app = BROWSER
    assert desk.run(1800.0, 2161.0) == [1799.0 + 360.0]


def test_forgetting_the_app_context_takes_a_curiosity_bubble_down() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0)])
    rid = show(pol, d, 0.0)
    assert pol.forget_app_context(1.0) == [rid]
    assert status(pol, rid) is OC.CANCELLED
    assert pol.curiosity_factor() == 1.0  # not the user's answer


# -- the engagement counters -----------------------------------------------------------


def test_a_moment_is_one_opportunity_and_its_bubble_one_start() -> None:
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    desk = Desk(pol)
    desk.run(4.0, 370.0)
    s = pol.engagement.summary()
    assert dict(s.opportunities) == {"settled_in": 1, "curiosity": 2}  # the second: a new episode
    assert dict(s.started) == {"moment_settled": 1, "curiosity_app": 1}
    assert (s.gaps, s.last_gap) == (1, 360.0)
    # Held back by its pacing on each of the 356 ticks before it showed, and
    # the next episode on the nine ticks after.
    assert s.held == (("context: companion paced, N s left", 365),)
    assert s.missed == ()
    assert pol.open_opportunities() == {"curiosity": 1}


def test_a_moment_that_goes_unsaid_is_missed_for_the_latest_reason() -> None:
    pol = BehaviourPolicy(config(C))
    for i in range(30):
        t = float(i)
        assert not one(pol, t, [typing(t, Moment.LONG_STRETCH, 0.5)]).proactive
    assert pol.engagement.summary().missed == ()  # still on offer
    one(pol, 30.0, [])
    s = pol.engagement.summary()
    assert s.opportunities == (("long_stretch", 1),)
    assert s.missed == (("no moment at a break point", 1),)
    assert s.held == (("context: no moment at a break point", 30),)
    # Back for a tick and gone again: the same episode is one loss, not two.
    one(pol, 31.0, [typing(31.0, Moment.LONG_STRETCH, 0.5)])
    one(pol, 32.0, [])
    assert pol.engagement.summary().missed == (("no moment at a break point", 1),)


def test_a_moment_that_goes_and_comes_back_is_missed_or_started_never_both() -> None:
    pol = BehaviourPolicy(config(C))
    for i in range(30):
        t = float(i)
        assert not one(pol, t, [typing(t, Moment.LONG_STRETCH, 0.5)]).proactive
    one(pol, 30.0, [])
    assert pol.engagement.summary().missed == (("no moment at a break point", 1),)
    assert pol.open_opportunities() == {}
    # The same episode is back: open again, so the miss is taken back.
    one(pol, 31.0, [typing(31.0, Moment.LONG_STRETCH, 0.5)])
    assert pol.engagement.summary().missed == ()
    assert pol.open_opportunities() == {"long_stretch": 1}
    d = one(pol, 32.0, [moment(32.0, Moment.LONG_STRETCH)])
    show(pol, d, 32.0)
    s = pol.engagement.summary()
    assert s.opportunities == (("long_stretch", 1),)
    assert s.started == (("moment_long_stretch", 1),)
    assert s.missed == () and s.missed_kinds == ()
    assert pol.open_opportunities() == {}
    one(pol, 40.0, [])
    assert pol.engagement.summary().missed == ()  # said: gone is not missed


def test_a_moment_said_while_it_counts_as_missed_is_not_a_miss() -> None:
    """Gone for a tick while its request is on the way to the screen."""
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0, Moment.LONG_STRETCH)])
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.ACCEPTED, 0.1)
    pol.set_context(0.5, (), EDITOR)
    pol._track_moments(0.5)  # the tick's bookkeeping, before the display is reported
    assert pol.engagement.summary().suppressed == 1
    assert pol.acknowledge(d.request_id, OC.DISPLAYED, 0.6)
    s = pol.engagement.summary()
    assert (s.detected, s.initiated, s.suppressed) == (1, 1, 0)
    assert pol.open_opportunities() == {}


@pytest.mark.parametrize("how", ["cleared", "disabled"])
def test_a_moment_dropped_with_the_app_context_is_missed(how: str) -> None:
    """Hidden, paused, App Awareness cleared or turned off: what was on
    offer goes with the context, for one fixed reason."""
    pol = BehaviourPolicy(config(C))
    one(pol, 0.0, [typing(0.0, Moment.LONG_STRETCH, 0.5), typing(0.0, Moment.CURIOSITY, 0.5)])
    assert pol.open_opportunities() == {"long_stretch": 1, "curiosity": 1}
    if how == "cleared":
        pol.forget_app_context(1.0)
    else:
        pol.apply_awareness(AwarenessSettings(enabled=False, mode=C), 1.0)
    s = pol.engagement.summary()
    assert s.missed == (("context cleared", 2),)
    assert dict(s.missed_kinds) == {"long_stretch": 1, "curiosity": 1}
    assert pol.open_opportunities() == {}
    pol.decide(human(2.0))
    assert pol.engagement.summary().missed == (("context cleared", 2),)  # once


def test_a_check_in_and_a_break_offer_whose_session_ends_unsaid_are_missed() -> None:
    """Quiet mode over a whole session: the check-in due at one minute and
    the break offer due at ten are never said. When the session is over
    they are missed, for the reason that held them back."""
    pol = BehaviourPolicy(
        PolicyConfig(mode=C, startup_hold=False, check_in_after=60.0, session_limit=600.0)
    )
    pol.set_quiet(True, 0.0)
    for i in range(700):
        assert not pol.decide(human(float(i))).proactive
    assert pol.open_opportunities() == {"break": 1}
    s = pol.engagement.summary()
    # The check-in's time ended when the break offer came due.
    assert dict(s.opportunities) == {"check_in": 1, "break": 1}
    assert dict(s.missed_kinds) == {"check_in": 1}
    for i in range(700, 1100):  # a break of over five minutes: the session is over
        pol.decide(human(float(i), activity="idle"))
    pol.decide(human(1100.0))
    s = pol.engagement.summary()
    assert dict(s.opportunities) == {"check_in": 1, "break": 1}
    assert s.started == ()
    assert dict(s.missed_kinds) == {"check_in": 1, "break": 1}
    assert s.missed == (("quiet mode", 2),)
    assert pol.open_opportunities() == {}


def test_a_break_offer_held_back_and_then_said_is_started_not_missed() -> None:
    """Held back while the user looks away for a moment (not reported, so
    missed for now), then said: one opportunity, one start, no miss."""
    pol = BehaviourPolicy(
        PolicyConfig(mode=C, startup_hold=False, check_in_after=10 * HOUR, session_limit=600.0)
    )
    pol.set_quiet(True, 0.0)
    for i in range(620):
        pol.decide(human(float(i)))
    for i in range(620, 680):
        pol.decide(human(float(i), activity="idle"))
    assert pol.engagement.summary().missed == (("quiet mode", 1),)
    assert pol.open_opportunities() == {}
    pol.set_quiet(False)
    d = pol.decide(human(680.0))
    assert d.kind is DecisionKind.SUGGEST_BREAK
    assert pol.engagement.summary().missed == () and pol.open_opportunities() == {"break": 1}
    show(pol, d, 680.0)
    s = pol.engagement.summary()
    assert dict(s.opportunities) == {"break": 1} and dict(s.started) == {"break_session": 1}
    assert s.missed == () and pol.open_opportunities() == {}


def test_a_moment_lost_to_silence_says_so() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_quiet(True, 0.0)
    one(pol, 0.0, [moment(0.0)])
    one(pol, 1.0, [])
    s = pol.engagement.summary()
    assert s.missed == (("quiet mode", 1),)
    assert s.held == (("context: quiet mode", 1),)


def test_a_moment_that_was_said_is_not_missed_when_it_goes() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0)])
    answer(pol, show(pol, d, 0.0), Reply.GOING_WELL, 3.0)
    one(pol, 4.0, [])
    assert pol.engagement.summary().missed == ()


def test_a_cancelled_request_keeps_its_reason_for_the_moment() -> None:
    pol = BehaviourPolicy(config(C))
    rid = 0
    for attempt in range(pol.config.delivery_attempts):
        t = 15.0 * attempt
        d = one(pol, t, [moment(t, Moment.LONG_STRETCH)])
        assert d.request_id is not None, d.suppressed
        rid = d.request_id
        assert pol.acknowledge(rid, OC.REJECTED, t, "character busy")
    assert status(pol, rid) is OC.EXPIRED
    one(pol, 60.0, [])
    assert pol.engagement.summary().missed == (("retry budget used up", 1),)


def test_check_ins_and_break_offers_are_opportunities_too() -> None:
    """Balanced: a check-in at one minute, and the break offer due at ten
    waits for the mode's gap until eleven."""
    pol = BehaviourPolicy(
        PolicyConfig(mode=B, startup_hold=False, check_in_after=60.0, session_limit=600.0)
    )
    noted: set[str] = set()
    t = 0.0
    while t < 1000.0:
        d = pol.decide(human(t))
        noted.update(d.suppressed)
        if d.proactive:
            rid = show(pol, d, t)
            assert pol.acknowledge(rid, OC.COMPLETED, t + 20.0)
        t += 1.0
    s = pol.engagement.summary()
    assert dict(s.opportunities) == {"check_in": 1, "break": 1}
    assert dict(s.started) == {"check_in_active": 1, "break_session": 1}
    assert (s.gaps, s.last_gap) == (1, 600.0)
    assert s.held == (("break: interaction limit (balanced), N s left", 60),)
    # What was used, not held back, is shown in the diagnostics but is no hold.
    assert "check-in: already checked in for this episode" in noted
    assert "break: already suggested for this episode" in noted
    assert s.missed == ()


def test_a_greeting_skipped_on_its_return_is_missed() -> None:
    pol = BehaviourPolicy(config(C, hold=True))  # the startup hold is still running
    pol.decide(human(0.0))
    pol.note_sleep(10.0, 600.0)  # asleep for ten minutes
    d = pol.decide(human(11.0))
    assert not d.proactive
    assert any(x.startswith("greet: ") for x in d.suppressed), d.suppressed
    s = pol.engagement.summary()
    assert s.opportunities == (("greet", 1),)
    assert s.missed == (("interaction limit (companion), N s left", 1),)


def test_a_request_given_back_is_not_missed() -> None:
    pol = BehaviourPolicy(config(C, check_in_after=60.0))
    pol.decide(human(0.0))
    d = pol.decide(human(60.0))
    assert d.kind is DecisionKind.CHECK_IN and d.request_id is not None
    chat(pol, 60.5)  # a click before it shows: cancelled and given back
    assert status(pol, d.request_id) is OC.CANCELLED
    assert pol.engagement.summary().missed == ()
    # Quiet mode is not given back: that one is lost.
    again = pol.decide(human(200.0))
    assert again.kind is DecisionKind.CHECK_IN
    pol.set_quiet(True, 200.5)
    assert pol.engagement.summary().missed == (("quiet mode", 1),)


def test_a_conversation_is_neither_an_opportunity_nor_a_start() -> None:
    pol = BehaviourPolicy(config(C))
    chat(pol, 0.0)
    s = pol.engagement.summary()
    assert s.opportunities == () and s.started == () and s.gaps == 0


def test_time_asleep_or_before_a_restart_is_not_a_gap() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol)
    desk.run(0.0, 400.0)
    assert pol.engagement.summary().gaps == 1
    pol.note_sleep(700.0, 2 * HOUR)
    desk.run(700.0, 1000.0)
    assert len(desk.shown) == 3
    assert pol.engagement.summary().gaps == 1  # the one across the sleep is not measured
    pol.restore_pacing(Pacing(), 1000.0, 1000.0)
    desk.run(1000.0, 1300.0)
    assert len(desk.shown) == 4 and pol.engagement.summary().gaps == 1
    desk.run(1300.0, 1600.0)
    assert len(desk.shown) == 5 and pol.engagement.summary().gaps == 2


def test_no_app_identity_reaches_a_counter_a_reason_or_a_repr() -> None:
    pol = BehaviourPolicy(config(C))
    desk = Desk(pol, app=CANARY, front=CANARY)
    seen: list[str] = []
    ways: list[Reply | str | None] = [Reply.GOING_WELL, None, "close", Reply.NOT_NOW]
    t = 0.0
    while t < 3 * HOUR:  # long enough for six of them, mostly left unanswered
        desk.reply = ways[len(desk.shown) % len(ways)]
        desk.extra = (typing(t, Moment.LONG_STRETCH, 0.5),) if int(t) % 900 < 300 else ()
        d = desk.tick(t)
        seen += [d.reason, d.detail, *d.suppressed, str(d.cooldowns)]
        t += 7.0
    assert len(desk.shown) >= 6
    pol.apply_awareness(
        AwarenessSettings(enabled=True, mode=C, private_apps=frozenset({CANARY.bundle_id})), t
    )
    desk.tick(t + 1.0)
    stats = pol.engagement
    seen += [repr(stats.summary()), repr(vars(stats)), repr(pol.cooldowns(t)), repr(pol)]
    seen += [repr(e) for e in pol.interactions.log]
    text = "\n".join(seen).lower()
    assert "zzcanary" not in text
    keys = [k for group in (stats.summary().held, stats.summary().missed) for k, _n in group]
    assert keys and all(not any(ch.isdigit() for ch in k) for k in keys)


def test_no_reason_names_the_moment_or_a_topic() -> None:
    """Reasons reach the counters and the quit log, and a request dropped at
    the last check is logged with its reason: none of them may say which
    moment was noticed or what a bubble was about. (They used to say
    "curiosity paced", "no curiosity in this mode" and "curiosity not due".)"""
    seen: list[str] = []
    pol = BehaviourPolicy(config(C))
    settled(pol, 0.0)
    desk = Desk(pol)
    ways: list[Reply | str | None] = [Reply.GOING_WELL, None, "close", Reply.NOT_NOW]
    t = 4.0
    while t < 2 * HOUR:
        desk.reply = ways[len(desk.shown) % len(ways)]
        desk.extra = (typing(t, Moment.LONG_STRETCH, 0.5),) if int(t) % 900 < 300 else ()
        d = desk.tick(t)
        seen += [d.reason, *d.suppressed]
        t += 7.0
    assert any(x.startswith("context: companion paced, ") for x in seen)
    # The mode changes to Quiet with a request on its way: dropped at the last check.
    desk.finish(t)
    d = one(pol, t + HOUR, [moment(t + HOUR, episode=desk.episode)])
    assert d.request_id is not None and d.topic in COMPANION_TOPICS
    pol.set_mode(Q)
    seen.append(str(pol.revalidate(d.request_id, t + HOUR + 0.1)))
    seen += one(pol, t + HOUR + 1.0, [moment(t + HOUR + 1.0, episode=desk.episode)]).suppressed
    assert "context: no companion talk in this mode" in seen and "no longer due" in seen
    one(pol, t + HOUR + 2.0, [])
    s = pol.engagement.summary()
    seen += [reason for reason, _n in (*s.held, *s.missed)]
    seen += [e.detail for e in pol.interactions.log]
    seen.append(pol.engagement.log_line() or "")
    named = {m.value for m in Moment} | {topic.value for topic in Topic}
    for reason in seen:
        assert not [name for name in named if name in reason], reason


def test_a_moment_about_an_app_made_private_is_dropped_uncounted() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_quiet(True, 0.0)  # held, so it stays on offer
    one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY)
    assert pol.engagement.summary().opportunities == (("curiosity", 1),)
    pol.apply_awareness(
        AwarenessSettings(enabled=True, mode=C, private_apps=frozenset({CANARY.bundle_id})), 1.0
    )
    one(pol, 2.0, [], PRIVATE_APP)
    assert pol.engagement.summary().missed == ()
    # Nor is it an opportunity any more: a private app is not counted at all.
    assert pol.engagement.summary().opportunities == ()
    assert pol.open_opportunities() == {}


# -- the counters add up ---------------------------------------------------------------

KIND_OF: dict[str, str] = {
    **{topic.value: Moment.CURIOSITY.value for topic in COMPANION_TOPICS},
    **{
        topic.value: which.value
        for which, topic in MOMENT_TOPIC.items()
        if which is not Moment.CURIOSITY
    },
    Topic.GREET_RETURN.value: "greet",
    Topic.GREET_RESUMED.value: "greet",
    Topic.CHECK_IN_ACTIVE.value: "check_in",
    Topic.CHECK_IN_RESUMED.value: "check_in",
    Topic.BREAK_SESSION.value: "break",
    Topic.BREAK_FATIGUE.value: "break",
}


def adds_up(pol: BehaviourPolicy, where: object = "") -> None:
    """Per kind: opportunities = started + missed + still open."""
    s = pol.engagement.summary()
    detected, missed = dict(s.opportunities), dict(s.missed_kinds)
    started: Counter[str] = Counter()
    for topic, n in s.started:
        started[KIND_OF[topic]] += n
    still_open = pol.open_opportunities()
    for kind in {*detected, *missed, *started, *still_open}:
        total = started[kind] + missed.get(kind, 0) + still_open.get(kind, 0)
        assert detected.get(kind, 0) == total, (where, kind, s, still_open)
    assert s.suppressed == sum(missed.values())  # by reason and by kind agree


OTHER_MOMENTS = [
    Moment.LONG_STRETCH,
    Moment.SETTLED_IN,
    Moment.RETURN_TO_APP,
    Moment.FREQUENT_SWITCHING,
    Moment.SHORT_PAUSE,
    Moment.BACK_FROM_PAUSE,
]


@pytest.mark.parametrize("seed", range(40))
def test_the_counters_add_up_whatever_happens(seed: int) -> None:  # noqa: PLR0912, PLR0915 (one branch per event)
    """Three random hours: moments that come, go and come back, silences,
    pauses, locks, sleep, the camera seeing nobody, clicks, the app context
    cleared, an app made private, requests rejected, taken back, answered,
    closed and left to run out. After every decision each opportunity is
    started, missed or still open: none twice, none dropped."""
    rng = random.Random(seed)
    pol = BehaviourPolicy(
        PolicyConfig(
            mode=rng.choice([C, C, B]),
            startup_hold=rng.random() < 0.5,
            check_in_after=rng.choice([300.0, 900.0]),
            session_limit=rng.choice([1200.0, 2400.0]),
            break_cooldown=600.0,
            check_in_cooldown=600.0,
            greet_cooldown=120.0,
        )
    )
    episode = 0.0

    def offered(_candidate: MomentCandidate) -> None:
        nonlocal episode
        episode += 1.0

    pol.mark_offered = offered
    extra: dict[Moment, tuple[float, float]] = {}  # moment -> (episode, on offer until)
    curious = True
    idle_until = locked_until = away_until = quiet_until = paused_until = hidden_until = 0.0
    front: AppIdentity | None = EDITOR
    up: tuple[int, float] | None = None
    private = False
    t = 0.0
    while t < 3 * HOUR:
        t += rng.choice([1.0, 1.0, 1.0, 5.0])
        roll = rng.random()
        if roll < 0.001:
            quiet_until = t + rng.choice([20.0, 300.0])
            pol.set_quiet(True, t)
        elif roll < 0.002:
            paused_until = t + rng.choice([20.0, 300.0])
        elif roll < 0.003:
            hidden_until = t + rng.choice([20.0, 300.0])
        elif roll < 0.005:
            pol.forget_app_context(t)
        elif roll < 0.007:
            idle_until = t + rng.choice([40.0, 200.0, 400.0, 1000.0])
        elif roll < 0.008:
            locked_until = t + rng.choice([30.0, 400.0])
        elif roll < 0.0085:
            pol.note_sleep(t, rng.choice([60.0, 900.0]))
        elif roll < 0.010:
            away_until = t + rng.choice([10.0, 90.0])
        elif roll < 0.013:
            talk = pol.start_conversation(t)
            if talk is not None:
                reply = rng.choice(
                    [Reply.JUST_SAYING_HI, Reply.JUST_SAYING_HI, Reply.REMIND_IN_A_BIT]
                )
                rid = show(pol, talk, t)
                if pol.accepts(rid, reply):
                    answer(pol, rid, reply, t + 0.5)
                else:
                    assert pol.acknowledge(rid, OC.COMPLETED, t + 0.5)
        elif roll < 0.016:
            front = rng.choice([EDITOR, EDITOR, BROWSER, MEETING, None])
        elif roll < 0.0165 and not private:
            private = True
            pol.apply_awareness(
                AwarenessSettings(
                    enabled=True, mode=pol.mode, private_apps=frozenset({BROWSER.bundle_id})
                ),
                t,
            )
        elif roll < 0.03:
            which = rng.choice(OTHER_MOMENTS)
            extra[which] = (t if rng.random() < 0.7 else extra.get(which, (t, 0.0))[0], t + 120.0)
        elif roll < 0.04:
            curious = not curious  # the curiosity moment goes, or comes back
        if pol.quiet and t >= quiet_until:
            pol.set_quiet(False)
        pol.set_paused(t < paused_until)
        pol.set_hidden(t < hidden_until)
        adds_up(pol, (seed, t, "event"))
        if up is not None and t >= up[1]:
            rid, up = up[0], None
            if status(pol, rid) is OC.DISPLAYED:
                end = rng.choice(["answer", "close", "run out"])
                replies = (Reply.GOING_WELL, Reply.SURE, Reply.NOT_NOW, Reply.SKIP)
                good = [r for r in replies if pol.accepts(rid, r)]
                if end == "answer" and good:
                    answer(pol, rid, rng.choice(good), t)
                else:
                    assert pol.acknowledge(rid, OC.DISMISSED if end == "close" else OC.COMPLETED, t)
        pol.set_camera_away(t - 30.0 if t < away_until else None)
        for rid, _why in pol.withdrawals(t):
            if up is not None and up[0] == rid:
                up = None
        shown_app = PRIVATE_APP if private and front is BROWSER else front
        idle = rng.choice([0.4, 0.4, 2.5, 6.0, 20.0])
        strict = idle >= 15.0
        about = None if shown_app is None or shown_app.is_private else shown_app
        candidates = [
            MomentCandidate(which, t, started, about, 12.0, strict, None, (), idle)
            for which, (started, until) in extra.items()
            if t < until
        ]
        if curious and about is not None:
            candidates.append(
                MomentCandidate(Moment.CURIOSITY, t, episode, about, 12.0, strict, None, (), idle)
            )
        pol.set_context(t, tuple(candidates), shown_app)
        kw: dict[str, str] = {}
        if t < locked_until:
            kw["computer"] = "locked"
        if t < idle_until:
            kw["activity"] = "idle"
        if t < away_until and rng.random() < 0.5:
            kw["presence"] = "unknown"
        d = pol.decide(human(t, **kw))
        adds_up(pol, (seed, t, "decided"))
        if d.proactive and d.request_id is not None:
            fate = rng.random()
            if fate < 0.1:
                assert pol.acknowledge(d.request_id, OC.REJECTED, t, "character busy")
            elif pol.revalidate(d.request_id, t + 0.1) is None:
                up = (show(pol, d, t + 0.1), t + rng.choice([3.0, 30.0]))
            adds_up(pol, (seed, t, "shown or not"))
    s = pol.engagement.summary()
    assert s.detected >= 3 and s.initiated >= 1 and s.suppressed >= 1  # it was not an idle run
