"""Phase 5C.1: proactive check-ins, revalidation and feedback in the policy.

Everything runs on explicit timestamps (a fake clock): the 25 and 60 minute
thresholds, one check-in per episode, suppression (quiet, pause, hide, lock,
don't disturb), frequency scaling, revalidation just before display, and the
rule that only an explicit click is feedback: an ignored bubble is not a "no".
"""

from __future__ import annotations

from typing import Any

import pytest

from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import FeedbackRecord, Reply
from moyena.state.events import BehaviourDecided
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import (
    BehaviourDecision,
    DecisionKind,
    Estimate,
    GreetTrigger,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
    Topic,
)
from tests.conftest import FakeClock, per_kind_rules

OC = InteractionOutcome
MIN = 60.0


class ListSink:
    """A test sink. The app's default (NullFeedbackSink) keeps nothing."""

    def __init__(self) -> None:
        self.records: list[FeedbackRecord] = []

    def record(self, feedback: FeedbackRecord) -> None:
        self.records.append(feedback)


def _est(dim: str, state: str, now: float, since: float) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def human(
    now: float,
    *,
    presence: str = "present",
    psince: float = 0.0,
    activity: str = "active",
    computer: str = "available",
    csince: float = 0.0,
    fatigue: str = "insufficient",
    fsince: float = 0.0,
) -> HumanState:
    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        _est("presence", presence, now, psince),
        _est("activity", activity, now, now),
        _est("fatigue", fatigue, now, fsince),
        sensors,
        now,
        _est("computer", computer, now, csince),
    )


def run(
    pol: BehaviourPolicy, start: float, end: float, step: float = 10.0, **kw: Any
) -> list[BehaviourDecision]:
    """Decide every ``step`` seconds; proactive decisions only."""
    out = []
    t = start
    while t < end:
        d = pol.decide(human(t, **kw))
        if d.proactive:
            out.append(d)
        t += step
    return out


def show(pol: BehaviourPolicy, d: BehaviourDecision, now: float) -> int:
    assert d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.ACCEPTED, now)
    assert pol.acknowledge(d.request_id, OC.DISPLAYED, now)
    return d.request_id


def status(pol: BehaviourPolicy, request_id: int) -> InteractionOutcome:
    req = pol.interactions.get(request_id)
    assert req is not None
    return req.status


# -- events and thresholds -------------------------------------------------------


def test_check_in_at_25_minutes_then_the_break_offer_at_60() -> None:
    pol = BehaviourPolicy()
    found = run(pol, 0.0, 62 * MIN)
    assert [d.kind for d in found] == [DecisionKind.CHECK_IN, DecisionKind.SUGGEST_BREAK]
    check, offer = found
    assert 25 * MIN <= check.timestamp < 25 * MIN + 10
    assert check.topic is Topic.CHECK_IN_ACTIVE
    # Categorical in the reason (it is logged); the minutes only in the detail.
    assert check.reason == "computer in continuous use"
    assert "active for 25 min" in check.detail and "work" not in check.detail
    assert 60 * MIN <= offer.timestamp < 60 * MIN + 10
    assert offer.topic is Topic.BREAK_SESSION


def test_check_in_threshold_is_configurable_and_never_after_the_break_is_due() -> None:
    pol = BehaviourPolicy()
    pol.set_check_in(10)
    found = run(pol, 0.0, 12 * MIN)
    assert [d.kind for d in found] == [DecisionKind.CHECK_IN]
    assert 10 * MIN <= found[0].timestamp < 10 * MIN + 10
    # A check-in threshold at or past the break threshold never fires.
    late = BehaviourPolicy(PolicyConfig(check_in_after=70 * MIN, session_limit=60 * MIN))
    assert [d.kind for d in run(late, 0.0, 80 * MIN)] == [DecisionKind.SUGGEST_BREAK]


def test_one_check_in_per_session_episode_and_a_real_break_starts_a_new_one() -> None:
    pol = BehaviourPolicy(PolicyConfig(session_reminder=False, check_in_cooldown=0.0))
    first = run(pol, 0.0, 26 * MIN)
    assert [d.kind for d in first] == [DecisionKind.CHECK_IN]
    show(pol, first[0], first[0].timestamp)
    assert pol.acknowledge(first[0].request_id or 0, OC.COMPLETED, first[0].timestamp + 30)
    assert run(pol, 26 * MIN, 50 * MIN) == []  # same episode: once only
    # Idle for 6 min (a real break), then active again: a new episode.
    run(pol, 50 * MIN, 56 * MIN, activity="idle")
    second = run(pol, 56 * MIN, 85 * MIN)
    assert [d.kind for d in second] == [DecisionKind.CHECK_IN]
    assert second[0].request_id != first[0].request_id


def test_input_after_extended_inactivity_is_a_check_in_not_a_greeting() -> None:
    pol = BehaviourPolicy()
    run(pol, 0.0, 5 * MIN)
    run(pol, 5 * MIN, 21 * MIN, activity="idle", presence="unknown")  # 16 min, no input
    found = run(pol, 21 * MIN, 22 * MIN)
    assert [(d.kind, d.topic) for d in found] == [(DecisionKind.CHECK_IN, Topic.CHECK_IN_RESUMED)]
    assert "without any" in found[0].reason


def test_a_shorter_quiet_stretch_says_nothing() -> None:
    pol = BehaviourPolicy()
    run(pol, 0.0, 5 * MIN)
    run(pol, 5 * MIN, 14 * MIN, activity="idle", presence="unknown")  # 9 min < 15
    assert run(pol, 14 * MIN, 16 * MIN) == []


def test_a_lock_during_the_quiet_stretch_is_greeted_once_not_twice() -> None:
    pol = BehaviourPolicy()
    run(pol, 0.0, 5 * MIN)
    locked = 6 * MIN
    run(pol, 5 * MIN, locked, activity="idle", presence="unknown")
    run(pol, locked, 26 * MIN, activity="idle", presence="unknown", computer="locked")
    found = run(pol, 26 * MIN, 28 * MIN, csince=26 * MIN)
    assert [(d.kind, d.trigger) for d in found] == [
        (DecisionKind.GREET, GreetTrigger.SESSION_RESUMED)
    ]
    assert found[0].topic is Topic.GREET_RESUMED


# -- suppression -----------------------------------------------------------------


@pytest.mark.parametrize("block", ["quiet", "pause", "hide", "dnd"])
def test_check_ins_are_suppressed_by_quiet_pause_hide_and_dont_disturb(block: str) -> None:
    pol = BehaviourPolicy()
    if block == "quiet":
        pol.set_quiet(True)
    elif block == "pause":
        pol.set_paused(True)
    elif block == "hide":
        pol.set_hidden(True)
    else:
        pol._dnd_until = 10_000.0
    found = run(pol, 0.0, 30 * MIN)
    assert found == []
    d = pol.decide(human(30 * MIN))
    expected = {"dnd": "don't disturb", "pause": "app paused", "hide": "app hidden"}
    assert any(expected.get(block, "quiet mode") in x for x in d.suppressed)


def test_a_locked_screen_says_nothing() -> None:
    pol = BehaviourPolicy()
    run(pol, 0.0, 24 * MIN)
    assert run(pol, 24 * MIN, 30 * MIN, activity="idle", computer="locked") == []


# -- frequency ---------------------------------------------------------------------


def test_fewer_doubles_every_cooldown_and_normal_keeps_them() -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]
    show(pol, d, d.timestamp)
    normal = pol.cooldowns(d.timestamp)["check_in"]
    pol.set_frequency("fewer")
    assert pol.cooldowns(d.timestamp)["check_in"] == 2 * normal
    pol.set_frequency("normal")
    assert pol.cooldowns(d.timestamp)["check_in"] == normal
    with pytest.raises(ValueError, match="frequency"):
        pol.set_frequency("often")


def test_off_stops_check_ins_but_not_break_offers() -> None:
    pol = BehaviourPolicy(PolicyConfig(frequency="off"))
    assert run(pol, 0.0, 26 * MIN) == []
    assert any("check-ins off" in x for x in pol.decide(human(26 * MIN)).suppressed)
    found = run(pol, 26 * MIN, 61 * MIN)
    assert [d.kind for d in found] == [DecisionKind.SUGGEST_BREAK]


def test_turning_check_ins_off_cancels_a_pending_one() -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]  # requested, not yet shown
    pol.set_frequency("off")
    pol.decide(human(d.timestamp + 10))
    assert status(pol, d.request_id or 0) is OC.CANCELLED


# -- ignored is not negative ------------------------------------------------------------


def test_an_ignored_check_in_is_not_feedback_and_not_a_dismissal() -> None:
    sink = ListSink()
    pol = BehaviourPolicy(feedback=sink)
    d = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, d, d.timestamp)
    assert pol.acknowledge(rid, OC.COMPLETED, d.timestamp + 30)  # timed out
    cd = pol.cooldowns(d.timestamp + 31)
    assert "dismissed" not in cd and "do_not_disturb" not in cd
    assert sink.records == []
    assert not pol.feedback(rid, Reply.STILL_WORKING, d.timestamp + 40)  # too late


def test_closing_a_check_in_is_no_break_snooze() -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, d, d.timestamp)
    assert pol.acknowledge(rid, OC.DISMISSED, d.timestamp + 3)
    assert "dismissed" not in pol.cooldowns(d.timestamp + 4)
    # The break offer still comes at 60 minutes.
    assert [x.kind for x in run(pol, 26 * MIN, 61 * MIN)] == [DecisionKind.SUGGEST_BREAK]


# -- feedback effects --------------------------------------------------------------------


@pytest.mark.parametrize("reply", [Reply.STILL_WORKING, Reply.JUST_BROWSING])
def test_still_working_and_just_browsing_are_acknowledged_and_recorded(reply: Reply) -> None:
    sink = ListSink()
    pol = BehaviourPolicy(feedback=sink)
    d = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, d, d.timestamp)
    assert pol.feedback(rid, reply, d.timestamp + 2)
    assert not pol.feedback(rid, reply, d.timestamp + 3)  # once per request
    [rec] = sink.records
    assert (rec.request_id, rec.kind, rec.topic, rec.reply) == (
        rid,
        InteractionKind.CHECK_IN,
        Topic.CHECK_IN_ACTIVE.value,
        reply,
    )
    assert "do_not_disturb" not in pol.cooldowns(d.timestamp + 3)
    assert pol.config == PolicyConfig()  # no setting changed


def test_feedback_needs_a_shown_request_and_a_reply_that_fits_it() -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]
    rid = d.request_id or 0
    assert not pol.feedback(rid, Reply.STILL_WORKING, d.timestamp)  # not shown yet
    show(pol, d, d.timestamp)
    assert not pol.feedback(rid, Reply.TAKE_BREAK, d.timestamp)  # a break reply
    assert not pol.feedback(999, Reply.SKIP, d.timestamp)  # unknown
    assert pol.feedback(rid, Reply.JUST_BROWSING, d.timestamp)


def test_dont_disturb_holds_everything_proactive_for_a_bounded_time() -> None:
    pol = BehaviourPolicy(PolicyConfig(do_not_disturb=60 * MIN))
    d = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, d, d.timestamp)
    assert pol.feedback(rid, Reply.DONT_DISTURB, d.timestamp + 2)
    assert pol.do_not_disturb_left(d.timestamp + 2) == 60 * MIN
    # The 60-minute break offer is held while it lasts, and offered after.
    held = run(pol, 26 * MIN, d.timestamp + 2 + 60 * MIN - 10)
    assert held == []
    after = run(pol, d.timestamp + 2 + 60 * MIN, d.timestamp + 62 + 60 * MIN)
    assert [x.kind for x in after] == [DecisionKind.SUGGEST_BREAK]
    assert pol.config.frequency == "normal" and not pol.quiet  # nothing permanent


def test_remind_me_later_offers_again_after_the_snooze_and_is_bounded() -> None:
    cfg = PolicyConfig(remind_later=10 * MIN, max_reminders=2, frequency="off")
    pol = BehaviourPolicy(cfg)
    offer = run(pol, 0.0, 61 * MIN)[0]
    assert offer.topic is Topic.BREAK_SESSION
    rid = show(pol, offer, offer.timestamp)
    assert pol.reminders_left(rid) == 2
    assert pol.feedback(rid, Reply.REMIND_LATER, offer.timestamp + 2)
    pol.acknowledge(rid, OC.ANSWERED, offer.timestamp + 2)
    t = offer.timestamp + 2
    # Not before the snooze is over; the break cooldown does not apply to it.
    assert run(pol, t, t + 10 * MIN - 10) == []
    again = run(pol, t + 10 * MIN - 10, t + 11 * MIN)
    assert [(x.kind, x.topic) for x in again] == [
        (DecisionKind.SUGGEST_BREAK, Topic.BREAK_REMINDER)
    ]
    rid2 = show(pol, again[0], again[0].timestamp)
    assert rid2 != rid and pol.reminders_left(rid2) == 1
    assert pol.feedback(rid2, Reply.REMIND_LATER, again[0].timestamp + 1)
    t = again[0].timestamp + 1
    third = run(pol, t, t + 11 * MIN)
    rid3 = show(pol, third[0], third[0].timestamp)
    assert pol.reminders_left(rid3) == 0
    assert pol.feedback(rid3, Reply.REMIND_LATER, third[0].timestamp + 1)  # recorded...
    assert run(pol, third[0].timestamp + 1, third[0].timestamp + 60 * MIN) == []  # ...no more


def test_take_a_break_ends_the_offer_without_a_snooze() -> None:
    pol = BehaviourPolicy(PolicyConfig(frequency="off"))
    offer = run(pol, 0.0, 61 * MIN)[0]
    rid = show(pol, offer, offer.timestamp)
    assert pol.feedback(rid, Reply.TAKE_BREAK, offer.timestamp + 1)
    cd = pol.cooldowns(offer.timestamp + 2)
    assert "dismissed" not in cd and "reminder" not in cd and "break" in cd
    # Same episode: never offered again.
    assert run(pol, offer.timestamp + 2, offer.timestamp + 90 * MIN) == []


def test_skip_is_not_now_like_closing_the_offer() -> None:
    pol = BehaviourPolicy(PolicyConfig(frequency="off"))
    offer = run(pol, 0.0, 61 * MIN)[0]
    rid = show(pol, offer, offer.timestamp)
    assert pol.feedback(rid, Reply.SKIP, offer.timestamp + 1)
    cd = pol.cooldowns(offer.timestamp + 1)
    assert cd["dismissed"] == PolicyConfig().dismiss_snooze and "reminder" not in cd
    assert run(pol, offer.timestamp + 2, offer.timestamp + 90 * MIN) == []


# -- revalidation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda p: p.set_quiet(True), "quiet mode"),
        (lambda p: p.set_paused(True), "app paused"),
        (lambda p: p.set_hidden(True), "app hidden"),
        (lambda p: p.set_frequency("off"), "check-ins off"),
    ],
)
def test_revalidation_drops_a_check_in_whose_moment_has_passed(change: object, why: str) -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]
    change(pol)  # type: ignore[operator]
    if why == "quiet mode":
        # Milestone 1: turning quiet mode on cancels a pending request at
        # once, so revalidation finds nothing left to show.
        req = pol.interactions.get(d.request_id or 0)
        assert req is not None and req.detail == why
    else:
        assert pol.revalidate(d.request_id or 0, d.timestamp) == why
    assert status(pol, d.request_id or 0) is OC.CANCELLED
    assert pol.revalidate(d.request_id or 0, d.timestamp) == "not pending"


def test_revalidation_drops_a_check_in_when_the_user_went_away_or_locked() -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        ({"activity": "idle", "presence": "unknown"}, "user no longer active"),
        ({"activity": "idle", "computer": "locked"}, "screen locked"),
    ]
    for kw, why in cases:
        pol = BehaviourPolicy()
        d = run(pol, 0.0, 26 * MIN)[0]
        pol._last_state = human(d.timestamp + 1, **kw)  # what the next tick would see
        assert pol.revalidate(d.request_id or 0, d.timestamp + 1) == why


def test_revalidation_drops_a_check_in_when_the_session_ended() -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]
    pol._session_start = None  # a real break was taken in between
    assert pol.revalidate(d.request_id or 0, d.timestamp + 1) == "session over"


def test_revalidation_expires_a_late_request() -> None:
    pol = BehaviourPolicy()
    d = run(pol, 0.0, 26 * MIN)[0]
    late = d.timestamp + PolicyConfig().check_in_request_ttl + 1
    assert pol.revalidate(d.request_id or 0, late) == "too late"
    assert status(pol, d.request_id or 0) is OC.EXPIRED


# -- end to end with the character -----------------------------------------------------------


class Stack:
    def __init__(self, cfg: PolicyConfig | None = None) -> None:
        self.clock = FakeClock(0.0)
        self.bus = EventBus()
        self.policy = BehaviourPolicy(cfg)
        self.model = CharacterModel(self.bus, clock=self.clock, check_in_duration=30.0)
        self.presented: list[BehaviourDecision] = []
        StateReactions(
            self.bus,
            self.model,
            policy=self.policy,
            clock=self.clock,
            on_presented=self.presented.append,
        ).attach()

    def until(self, end: float, **kw: Any) -> list[BehaviourDecision]:
        out = []
        while self.clock.now < end:
            d = self.policy.decide(human(self.clock.now, **kw))
            if d.proactive:
                out.append(d)
                self.bus.publish(BehaviourDecided(d))
            self.model.update()
            self.clock.advance(1.0)
        return out


def test_ledger_lifecycle_of_an_answered_check_in() -> None:
    st = Stack()
    [d] = st.until(25 * MIN + 5)
    rid = d.request_id or 0
    assert st.model.state is CharacterState.CHECKING_IN
    assert st.presented == [d]  # the bubble was put up before DISPLAYED
    assert st.model.answer()
    assert st.model.state is CharacterState.REACTING  # the acknowledgement
    assert st.policy.feedback(rid, Reply.STILL_WORKING, st.clock.now)
    log = [(e.request_id, e.outcome) for e in st.policy.interactions.log]
    assert log == [(rid, OC.REQUESTED), (rid, OC.ACCEPTED), (rid, OC.DISPLAYED), (rid, OC.ANSWERED)]


def test_ledger_lifecycle_of_an_ignored_check_in() -> None:
    st = Stack()
    [d] = st.until(25 * MIN + 5)
    st.until(25 * MIN + 40)
    assert st.model.state is CharacterState.IDLE
    assert status(st.policy, d.request_id or 0) is OC.COMPLETED
    assert "dismissed" not in st.policy.cooldowns(st.clock.now)


def test_a_drag_holds_a_check_in_and_retries_are_bounded() -> None:
    st = Stack()
    st.until(25 * MIN - 5)
    st.model.begin_drag()
    st.until(27 * MIN)
    req = st.policy.interactions.undelivered(InteractionKind.CHECK_IN)
    assert req == []
    outcomes = [e.outcome for e in st.policy.interactions.log]
    assert outcomes.count(OC.REQUESTED) == PolicyConfig().delivery_attempts
    assert outcomes[-1] in (OC.EXPIRED, OC.CANCELLED)
    assert OC.DISPLAYED not in outcomes
    assert st.presented == []


def test_revalidation_runs_right_before_the_character_is_asked() -> None:
    st = Stack()
    st.until(25 * MIN - 1)
    d = st.policy.decide(human(st.clock.now + 10))
    assert d.kind is DecisionKind.CHECK_IN
    st.policy.set_quiet(True)  # e.g. toggled between the decision and its delivery
    st.bus.publish(BehaviourDecided(d))
    assert st.model.state is CharacterState.IDLE
    assert st.presented == []
    assert status(st.policy, d.request_id or 0) is OC.CANCELLED


def test_a_click_on_a_check_in_is_not_a_break_dismissal() -> None:
    st = Stack()
    [d] = st.until(25 * MIN + 5)
    assert st.model.dismiss_suggestion()
    assert status(st.policy, d.request_id or 0) is OC.DISMISSED
    assert "dismissed" not in st.policy.cooldowns(st.clock.now)


# -- spacing between bubbles of different kinds, break offers first --------------------

GAP = PolicyConfig().bubble_gap


def ledger(pol: BehaviourPolicy, kind: InteractionKind) -> list[Any]:
    """The requests of one kind that were shown, oldest first."""
    shown = [r for r in pol.interactions.snapshot().recent if r.kind is kind and r.delivered]
    return sorted(shown, key=lambda r: r.id)


@pytest.mark.parametrize("hold", ["pause", "quiet", "dnd"])
def test_no_check_in_right_before_the_break_offer_when_a_hold_ends(hold: str) -> None:
    """The reported bug: held 0-59 min, then a check-in at 59:00 and the break
    offer at 60:00. Now the check-in gives way and the break offer is on time."""
    pol = BehaviourPolicy()
    if hold == "pause":
        pol.set_paused(True)
    elif hold == "quiet":
        pol.set_quiet(True)
    else:
        pol._dnd_until = 59 * MIN
    assert run(pol, 0.0, 59 * MIN) == []
    pol.set_paused(False)
    pol.set_quiet(False)
    d = pol.decide(human(59 * MIN))
    assert d.kind is DecisionKind.NONE
    assert "check-in: a break offer comes first" in d.suppressed
    found = run(pol, 59 * MIN + 10, 66 * MIN)
    assert [d.kind for d in found] == [DecisionKind.SUGGEST_BREAK]
    assert found[0].timestamp == 60 * MIN  # not a second late


@pytest.mark.parametrize("check_in_minutes", [25, 45, 50, 52, 53, 54, 55, 57, 59])
def test_a_check_in_is_never_shown_within_the_gap_before_the_break_offer(
    check_in_minutes: int,
) -> None:
    st = Stack()
    st.policy.set_check_in(check_in_minutes)
    st.until(70 * MIN)
    [offer] = ledger(st.policy, InteractionKind.SUGGEST_BREAK)
    assert 60 * MIN <= offer.displayed_at < 60 * MIN + 2  # on time
    for check in ledger(st.policy, InteractionKind.CHECK_IN):
        assert check.ended_at is not None
        assert offer.displayed_at - check.ended_at >= GAP
    if check_in_minutes <= 52:  # early enough to fit before the gap: still said
        assert len(ledger(st.policy, InteractionKind.CHECK_IN)) == 1


@pytest.mark.parametrize("answered", [True, False])
def test_a_break_offer_due_soon_after_a_check_in_waits_for_the_gap(answered: bool) -> None:
    """Fatigue evidence cannot be foreseen. When it turns elevated right after
    a check-in (26:00, so the offer is due at 27:00), the break offer waits
    for the gap after the check-in closed, keeps its episode, and comes as
    soon as the gap is over."""
    pol = BehaviourPolicy()
    check = run(pol, 0.0, 26 * MIN)[0]
    assert check.timestamp == 25 * MIN
    rid = show(pol, check, check.timestamp)
    if answered:
        closed = check.timestamp + 5
        assert pol.feedback(rid, Reply.STILL_WORKING, closed)
        assert pol.acknowledge(rid, OC.ANSWERED, closed)
    else:  # ignored: it timed out on screen
        closed = check.timestamp + 30
        assert pol.acknowledge(rid, OC.COMPLETED, closed)
    since = 26 * MIN
    due = since + PolicyConfig().fatigue_min_duration
    held = pol.decide(human(due, fatigue="elevated", fsince=since))
    assert held.kind is DecisionKind.NONE
    assert any(x.startswith("break: spacing after another bubble") for x in held.suppressed)
    assert "fatigue" not in pol.offered_episodes()  # delayed, not spoken for
    found = run(pol, due + 10, 35 * MIN, fatigue="elevated", fsince=since)
    assert [(d.kind, d.topic) for d in found] == [(DecisionKind.SUGGEST_BREAK, Topic.BREAK_FATIGUE)]
    ends = closed + 10 + GAP  # WORDS_LINGER, then the gap
    assert ends <= found[0].timestamp < ends + 10  # the first tick after it
    assert pol.offered_episodes()["fatigue"] == since


def test_a_break_offer_is_never_shown_within_the_gap_after_a_check_in() -> None:
    """The acceptance case, through the character: the check-in at 25:00,
    fatigue evidence elevated at 26:00. The break offer is shown no sooner
    than the gap after the check-in's bubble closed, and still shown."""
    st = Stack()
    st.until(26 * MIN)
    st.until(40 * MIN, fatigue="elevated", fsince=26 * MIN)
    [check] = ledger(st.policy, InteractionKind.CHECK_IN)
    [offer] = ledger(st.policy, InteractionKind.SUGGEST_BREAK)
    assert check.displayed_at == 25 * MIN
    assert check.ended_at is not None
    assert offer.displayed_at - check.ended_at >= GAP
    assert offer.displayed_at - check.ended_at < GAP + 15  # no later than needed
    assert offer.topic == Topic.BREAK_FATIGUE.value


def test_a_delayed_break_offer_is_revalidated_when_the_gap_ends() -> None:
    """The fatigue episode is over before the gap: nothing is shown for it."""
    pol = BehaviourPolicy()
    check = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, check, check.timestamp)
    assert pol.acknowledge(rid, OC.COMPLETED, check.timestamp + 30)
    run(pol, 26 * MIN, 29 * MIN, fatigue="elevated", fsince=26 * MIN)
    assert run(pol, 29 * MIN, 35 * MIN, fatigue="normal", fsince=29 * MIN) == []


@pytest.mark.parametrize("which", ["session", "reminder"])
def test_a_break_offer_due_while_a_greeting_was_up_waits_for_the_gap(which: str) -> None:
    """A greeting started early enough, but it stayed on screen until just
    before the break offer came due. The session's offer waits for the gap
    after the greeting closed, then is shown; a "remind me later", which the
    user asked for, comes when it was promised."""
    pol = BehaviourPolicy(PolicyConfig(frequency="off", remind_later=20 * MIN))
    if which == "session":
        run(pol, 0.0, 50 * MIN)
        away, back = 50 * MIN, 52 * MIN + 30
        topic, due = Topic.BREAK_SESSION, 60 * MIN
    else:
        offer = run(pol, 0.0, 61 * MIN)[0]
        rid = show(pol, offer, offer.timestamp)
        assert pol.feedback(rid, Reply.REMIND_LATER, offer.timestamp + 2)
        assert pol.acknowledge(rid, OC.ANSWERED, offer.timestamp + 2)
        due = offer.timestamp + 2 + 20 * MIN
        run(pol, offer.timestamp + 10, due - 10 * MIN)
        away, back = due - 10 * MIN, due - 8 * MIN
        topic = Topic.BREAK_REMINDER
    run(pol, away, back, presence="absent", activity="idle", psince=away)
    greet = pol.decide(human(back, psince=back))
    assert greet.kind is DecisionKind.GREET
    show(pol, greet, back)
    closed = due - 2 * MIN  # still up when the offer came due
    run(pol, back + 10, closed, psince=back)
    assert pol.acknowledge(greet.request_id or 0, OC.COMPLETED, closed)
    if which == "session":
        held = pol.decide(human(due + 30, psince=back))
        assert any(x.startswith("break: spacing after another") for x in held.suppressed)
    found = run(pol, closed, closed + 10 * MIN, psince=back)
    assert [(d.kind, d.topic) for d in found] == [(DecisionKind.SUGGEST_BREAK, topic)]
    if which == "session":
        assert found[0].timestamp == closed + 10 + GAP
    else:
        assert 0.0 <= found[0].timestamp - due <= 10.0  # on the first tick at or after it


def test_an_undelivered_check_in_gives_way_to_a_break_offer() -> None:
    pol = BehaviourPolicy()
    check = run(pol, 0.0, 26 * MIN)[0]  # requested, not yet shown
    since = check.timestamp - MIN
    offer = pol.decide(human(check.timestamp + 10, fatigue="elevated", fsince=since))
    assert offer.kind is DecisionKind.SUGGEST_BREAK
    assert status(pol, check.request_id or 0) is OC.CANCELLED


@pytest.mark.parametrize("end", [OC.DISMISSED, OC.ANSWERED, OC.COMPLETED])
def test_the_gap_runs_from_when_the_bubble_closed(end: InteractionOutcome) -> None:
    """A check-in closed (or answered, or ignored) at 25:40; the user steps
    away and is back at 28:00: no greeting that soon. A later return is."""
    pol = BehaviourPolicy(PolicyConfig(min_absence=60.0))
    check = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, check, check.timestamp)
    closed = check.timestamp + 40
    if end is OC.ANSWERED:
        assert pol.feedback(rid, Reply.JUST_BROWSING, closed)
    assert pol.acknowledge(rid, end, closed)
    assert pol.cooldowns(closed + 1)["bubble_gap"] == GAP + 10 - 1
    run(pol, 26 * MIN, 28 * MIN, presence="absent", psince=26 * MIN)
    d = pol.decide(human(28 * MIN, psince=28 * MIN))
    assert d.kind is not DecisionKind.GREET
    assert any(x.startswith("greet: spacing after another bubble") for x in d.suppressed)
    # Away again, back once the gap is over: greeted.
    run(pol, 28 * MIN + 10, 31 * MIN, presence="absent", psince=28 * MIN + 10)
    later = pol.decide(human(31 * MIN, psince=31 * MIN))
    assert later.kind is DecisionKind.GREET
    assert "bubble_gap" not in pol.cooldowns(31 * MIN)


def test_a_bubble_on_screen_holds_the_gap_until_it_closes() -> None:
    pol = BehaviourPolicy()
    greet_at = 20 * MIN
    run(pol, 0.0, 18 * MIN)
    run(pol, 18 * MIN, greet_at, presence="absent", psince=18 * MIN)
    greet = pol.decide(human(greet_at, psince=greet_at))
    assert greet.kind is DecisionKind.GREET
    show(pol, greet, greet_at)  # and never reported closed, yet
    held = run(pol, greet_at + 10, 30 * MIN, psince=greet_at)
    assert held == []
    assert pol.acknowledge(greet.request_id or 0, OC.COMPLETED, 30 * MIN)
    # The check-in (due at 25:00) follows the gap after the close.
    found = run(pol, 30 * MIN, 40 * MIN, psince=greet_at)
    assert [d.kind for d in found] == [DecisionKind.CHECK_IN]
    assert found[0].timestamp >= 30 * MIN + GAP


def test_a_check_in_waits_for_the_gap_after_a_greeting() -> None:
    st = Stack()
    st.until(20 * MIN)
    st.until(22 * MIN, presence="absent", psince=20 * MIN)
    [greet] = st.until(23 * MIN, psince=22 * MIN)
    assert greet.kind is DecisionKind.GREET
    [check] = st.until(40 * MIN, psince=22 * MIN)
    assert check.kind is DecisionKind.CHECK_IN
    [shown] = ledger(st.policy, InteractionKind.GREET)
    assert shown.ended_at is not None
    assert check.timestamp >= shown.ended_at + GAP


def test_the_greeting_gives_way_to_a_break_offer_due_soon() -> None:
    """Back at 58:00 from two minutes away: the session goes on, and its break
    offer is due at 60:00. The greeting, lowest of all, is left out."""
    pol = BehaviourPolicy(PolicyConfig(frequency="off"))
    run(pol, 0.0, 56 * MIN)
    run(pol, 56 * MIN, 58 * MIN, presence="absent", activity="idle", psince=56 * MIN)
    d = pol.decide(human(58 * MIN, psince=58 * MIN))
    assert d.kind is not DecisionKind.GREET
    assert "greet: a break offer comes first" in d.suppressed
    found = run(pol, 58 * MIN + 10, 62 * MIN, psince=58 * MIN)
    assert [x.kind for x in found] == [DecisionKind.SUGGEST_BREAK]
    assert found[0].timestamp == 60 * MIN


def test_the_greeting_gives_way_to_a_reminder_due_soon() -> None:
    cfg = PolicyConfig(frequency="off", remind_later=10 * MIN)
    pol = BehaviourPolicy(cfg)
    offer = run(pol, 0.0, 61 * MIN)[0]
    rid = show(pol, offer, offer.timestamp)
    assert pol.feedback(rid, Reply.REMIND_LATER, offer.timestamp + 2)
    assert pol.acknowledge(rid, OC.ANSWERED, offer.timestamp + 2)
    due = offer.timestamp + 2 + 10 * MIN
    away = due - 4 * MIN
    run(pol, offer.timestamp + 10, away)
    run(pol, away, away + 2 * MIN, presence="absent", activity="idle", psince=away)
    d = pol.decide(human(away + 2 * MIN, psince=away + 2 * MIN))
    assert "greet: a break offer comes first" in d.suppressed
    found = run(pol, away + 2 * MIN + 10, due + MIN, psince=away + 2 * MIN)
    assert [(x.kind, x.topic) for x in found] == [
        (DecisionKind.SUGGEST_BREAK, Topic.BREAK_REMINDER)
    ]
    assert found[0].timestamp - due < 10


def test_a_check_in_withdrawn_by_the_camera_closes_for_the_spacing() -> None:
    """The reported bug: a check-in on screen is withdrawn when the camera sees
    the user leave. Its close counts for the gap, so the greeting on a return
    400 s later is not lost to a bubble the policy thinks is still up."""
    pol = BehaviourPolicy()
    check = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, check, check.timestamp)
    away = check.timestamp + 10
    pol.set_camera_away(away)
    pol.decide(human(away, presence="absent", activity="idle", psince=away))
    assert pol.withdrawals(away) == []  # a look away does not take it down
    left = away + pol.config.camera_withdraw_after
    pol.decide(human(left, presence="absent", activity="idle", psince=away))
    assert pol.withdrawals(left) == [(rid, "user away (camera)")]
    assert status(pol, rid) is OC.CANCELLED
    assert not pol.acknowledge(rid, OC.CANCELLED, left + 1)  # the app's late word
    assert pol.cooldowns(left + 1)["bubble_gap"] == GAP + 10 - 1
    back = left + 400
    run(pol, left + 10, back, presence="absent", activity="idle", psince=away)
    pol.set_camera_away(None)
    assert "bubble_gap" not in pol.cooldowns(back)
    d = pol.decide(human(back, psince=back))
    # Not held by a bubble the policy thinks is still up. The withdrawn
    # check-in was given back, and a due check-in comes before the greeting.
    assert d.kind in (DecisionKind.CHECK_IN, DecisionKind.GREET)


def test_a_fatigue_offer_withdrawn_when_the_camera_ends_closes_for_the_spacing() -> None:
    pol = BehaviourPolicy(PolicyConfig(check_in_after=14 * MIN))
    since = 10 * MIN
    offer = run(pol, 0.0, 12 * MIN, fatigue="elevated", fsince=since)[0]
    assert offer.topic is Topic.BREAK_FATIGUE
    rid = show(pol, offer, offer.timestamp)
    off = offer.timestamp + 20
    pol.forget_camera_data(off, human(off))
    assert pol.withdrawals(off) == [(rid, "camera off")]
    assert pol.cooldowns(off + 1)["bubble_gap"] == GAP + 10 - 1
    # The check-in (due at 14:00) follows the gap after the withdrawal.
    found = run(pol, off + 10, 30 * MIN)
    assert [d.kind for d in found] == [DecisionKind.CHECK_IN]
    assert off + 10 + GAP <= found[0].timestamp < off + 10 + GAP + 10


@pytest.mark.parametrize("how", ["camera away", "camera off"])
def test_a_request_never_shown_starts_no_gap(how: str) -> None:
    pol = BehaviourPolicy()
    if how == "camera away":
        d = run(pol, 0.0, 26 * MIN)[0]  # a check-in, requested only
        pol.set_camera_away(d.timestamp + 10)
        pol.decide(human(d.timestamp + 10, presence="absent", psince=d.timestamp + 10))
    else:
        d = run(pol, 0.0, 12 * MIN, fatigue="elevated", fsince=10 * MIN)[0]
        pol.forget_camera_data(d.timestamp + 10, human(d.timestamp + 10))
    assert status(pol, d.request_id or 0) is OC.CANCELLED
    assert pol.withdrawals(d.timestamp + 10) == []
    assert "bubble_gap" not in pol.cooldowns(d.timestamp + 11)


def test_same_kind_keeps_its_own_cooldown_and_a_zero_gap_turns_spacing_off() -> None:
    pol = BehaviourPolicy(PolicyConfig(bubble_gap=0.0))
    check = run(pol, 0.0, 26 * MIN)[0]
    rid = show(pol, check, check.timestamp)
    assert pol.acknowledge(rid, OC.COMPLETED, check.timestamp + 30)
    assert "bubble_gap" not in pol.cooldowns(check.timestamp + 31)
    with pytest.raises(ValueError, match="bubble_gap"):
        BehaviourPolicy(PolicyConfig(bubble_gap=-1.0))


def test_the_spacing_reasons_are_categorical() -> None:
    """``suppressed`` is for the diagnostics panel; a decision's ``reason``
    (which is logged) never carries the spacing or its seconds."""
    pol = BehaviourPolicy()
    pol.set_paused(True)
    run(pol, 0.0, 59 * MIN)
    pol.set_paused(False)
    for d in [pol.decide(human(59 * MIN + 10 * i)) for i in range(12)]:
        assert not any(ch.isdigit() for ch in d.reason)


# -- Skip and closing a break offer: the same "not now", nothing permanent ---------------


@pytest.mark.parametrize("how", ["skip", "close"])
def test_skip_and_closing_the_offer_hold_break_offers_for_the_same_hour(how: str) -> None:
    cfg = PolicyConfig(frequency="off", session_limit=20 * MIN, break_cooldown=0.0)
    sink = ListSink()
    pol = BehaviourPolicy(cfg, feedback=sink)
    offer = run(pol, 0.0, 21 * MIN)[0]
    rid = show(pol, offer, offer.timestamp)
    said = offer.timestamp + 1
    if how == "skip":
        assert pol.feedback(rid, Reply.SKIP, said)
        assert pol.acknowledge(rid, OC.ANSWERED, said)
    else:
        assert pol.acknowledge(rid, OC.DISMISSED, said)
    assert pol.cooldowns(said)["dismissed"] == cfg.dismiss_snooze == 60 * MIN
    # A real break (6 min idle), then a new 20-minute session: its offer waits
    # for the hour to pass, and comes as soon as it has.
    run(pol, 21 * MIN, 27 * MIN, activity="idle")
    found = run(pol, 27 * MIN, said + 62 * MIN)
    assert [d.kind for d in found] == [DecisionKind.SUGGEST_BREAK]
    assert said + 60 * MIN <= found[0].timestamp < said + 60 * MIN + 10
    # Neither is a preference: no setting changed, nothing kept but the click.
    assert pol.config == cfg and not pol.quiet
    assert pol.do_not_disturb_left(said) == 0
    assert [r.reply for r in sink.records] == ([Reply.SKIP] if how == "skip" else [])


def test_skip_and_close_are_session_only() -> None:
    """Nothing about a "not now" outlives the session: a reset forgets it."""
    pol = BehaviourPolicy(PolicyConfig(frequency="off"))
    offer = run(pol, 0.0, 61 * MIN)[0]
    rid = show(pol, offer, offer.timestamp)
    assert pol.feedback(rid, Reply.SKIP, offer.timestamp + 1)
    pol.reset()
    assert "dismissed" not in pol.cooldowns(offer.timestamp + 2)
    assert pol.config == PolicyConfig(frequency="off")


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
