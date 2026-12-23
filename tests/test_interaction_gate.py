"""Milestone 1: the interaction gate, context moments and the conversation.

Every unsolicited bubble (greetings, check-ins, break offers, context moments)
passes one gate: the mode's minimum gap and its rolling-hour cap, counted when
a bubble is DISPLAYED and never given back. A conversation the user starts
with a click is never held or counted by it. The numbered scenarios are the
timing scenarios of the Milestone 1 policy review; each test names its own.

These tests run with the shipped defaults (Balanced, the startup hold)
unless a test sets a mode or turns the hold off to start from a clean slate.
Older test modules opt out of the gate with ``tests.conftest.per_kind_rules``
so they keep testing their own per-kind rules.
"""

from __future__ import annotations

from collections.abc import Iterable

import pytest

from moyena.awareness.model import (
    MODE_LIMITS,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    InteractionMode,
    Moment,
    MomentCandidate,
)
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.dialogue.catalogue import CATALOGUE, LineChooser, render
from moyena.dialogue.catalogue import Durations as LineDurations
from moyena.dialogue.feedback import REPLIES_FOR, Outcome, Reply
from moyena.state.events import BehaviourDecided
from moyena.state.policy import MOMENT_TOPIC, BehaviourPolicy, PolicyConfig
from moyena.state.schema import (
    APP_TOPICS,
    CHAT_TOPICS,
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
    camera: SensorStatus = SensorStatus.DISABLED,
) -> HumanState:
    sensors = SensorReport(camera, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        _est("presence", presence, now),
        _est("activity", activity, now, now),
        _est("fatigue", "insufficient", now),
        sensors,
        now,
        _est("computer", computer, now),
    )


def config(mode: InteractionMode = B, *, hold: bool = False, **kw: object) -> PolicyConfig:
    """Only context moments compete, unless a test asks for more: no check-in
    within the day, no time-on-task break offer."""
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
    which: Moment = Moment.SETTLED_IN,
    app: AppIdentity | None = EDITOR,
    *,
    episode: float | None = None,
    at_breakpoint: bool = True,
    camera_present: bool | None = None,
) -> MomentCandidate:
    return MomentCandidate(
        which,
        t,
        t if episode is None else episode,
        app,
        12.0,
        at_breakpoint,
        camera_present,
    )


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


def drive(
    pol: BehaviourPolicy,
    start: float,
    end: float,
    *,
    step: float = 1.0,
    moments: bool = True,
    front: AppIdentity | None = EDITOR,
    reply: Reply | None = Reply.SURE,
    close_after: float = 1.0,
    **kw: object,
) -> list[float]:
    """Decide every ``step`` seconds with a fresh moment each time; show every
    proactive decision at once and close it ``close_after`` later (answered
    ``reply``, or left to run out when None). Returns when bubbles showed."""
    shown: list[float] = []
    t = start
    open_rid: tuple[int, float] | None = None
    while t < end:
        if open_rid is not None and t >= open_rid[1]:
            rid = open_rid[0]
            if reply is None:
                pol.acknowledge(rid, OC.COMPLETED, t)
            elif pol.accepts(rid, reply):
                answer(pol, rid, reply, t)
            else:
                pol.acknowledge(rid, OC.COMPLETED, t)
            open_rid = None
        pol.set_context(t, (moment(t),) if moments else (), front)
        d = pol.decide(human(t, **kw))  # type: ignore[arg-type]
        if d.proactive:
            rid = show(pol, d, t)
            shown.append(t)
            open_rid = (rid, t + close_after)
        t += step
    return shown


def allowed_at(pol: BehaviourPolicy, t: float) -> bool:
    return pol.gate_wait(t) <= 0


# -- the gate: scenarios 1 to 3, 5, 10, 11 ------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (Q, [0.0, 1500.0, 3600.0]),  # 1
        (B, [0.0, 600.0, 1200.0, 1800.0, 3600.0]),  # 2
        (C, [*(240.0 * i for i in range(8)), 3600.0, 3840.0]),  # 3
    ],
)
def test_scenarios_1_to_3_gap_and_rolling_hour_cap(
    mode: InteractionMode, expected: list[float]
) -> None:
    pol = BehaviourPolicy(config(mode))
    assert drive(pol, 0.0, 4000.0) == expected


def test_scenario_1_quiet_blocked_and_shown_to_the_second() -> None:
    pol = BehaviourPolicy(config(Q))
    assert drive(pol, 0.0, 1500.0) == [0.0]
    assert not allowed_at(pol, 1499.0) and allowed_at(pol, 1500.0)
    assert drive(pol, 1500.0, 1501.0) == [1500.0]
    assert not allowed_at(pol, 3000.0) and not allowed_at(pol, 3599.0)
    assert allowed_at(pol, 3600.0)


def test_scenario_2_balanced_blocked_times() -> None:
    pol = BehaviourPolicy(config(B))
    drive(pol, 0.0, 1801.0)
    assert not allowed_at(pol, 2700.0) and not allowed_at(pol, 3599.0)
    assert allowed_at(pol, 3600.0)


def test_scenario_3_companion_blocked_until_the_oldest_leaves_the_hour() -> None:
    pol = BehaviourPolicy(config(C))
    assert len(drive(pol, 0.0, 1681.0)) == MODE_LIMITS[C].max_per_hour
    assert not allowed_at(pol, 1800.0) and not allowed_at(pol, 3599.0)
    assert allowed_at(pol, 3600.0)


def test_scenario_5_no_opportunity_means_silence() -> None:
    """Two hours in Companion with nothing worth saying: no filler bubbles."""
    pol = BehaviourPolicy(config(C))
    assert drive(pol, 0.0, 2 * HOUR, step=5.0, moments=False) == []


def test_scenario_10_a_mode_change_to_quiet_applies_at_once() -> None:
    pol = BehaviourPolicy(config(C))
    assert drive(pol, 0.0, 481.0) == [0.0, 240.0, 480.0]
    pol.set_mode(Q)
    assert pol.mode is Q
    assert pol.gate_wait(700.0) == pytest.approx(3140.0)  # until 3840
    assert drive(pol, 700.0, 3840.0, step=10.0) == []
    assert drive(pol, 3840.0, 3841.0) == [3840.0]


def test_scenario_11_a_mode_change_to_companion_applies_at_once() -> None:
    pol = BehaviourPolicy(config(Q))
    assert drive(pol, 0.0, 1.0) == [0.0]
    pol.apply_awareness(AwarenessSettings(mode=C))
    assert pol.mode is C
    assert drive(pol, 200.0, 240.0) == []
    assert not allowed_at(pol, 239.0)
    assert drive(pol, 240.0, 241.0) == [240.0]


def test_every_unsolicited_kind_counts_in_the_one_gate() -> None:
    """A check-in and a context moment share the gate: the check-in shown
    first holds the moment for the mode's gap as well as the 310 s spacing."""
    pol = BehaviourPolicy(config(B, check_in_after=60.0))
    shown = drive(pol, 0.0, 70.0, moments=False)
    assert len(shown) == 1
    check_at = shown[0]
    kinds = {e.kind for e in pol.interactions.log if e.outcome is OC.DISPLAYED}
    assert kinds == {InteractionKind.CHECK_IN}
    assert drive(pol, check_at + 1, check_at + 600.0, step=5.0) == []
    assert drive(pol, check_at + 600.0, check_at + 601.0) == [check_at + 600.0]


# -- scenario 4: spacing between kinds --------------------------------------------


def test_scenario_4_spacing_between_different_kinds() -> None:
    """Companion, default bubble_gap: a check-in shown at T and closed at T+30
    holds a context moment until T+340 (30 + 300 gap + 10 words linger)."""
    pol = BehaviourPolicy(config(C, check_in_after=60.0))
    t = 0.0
    check: BehaviourDecision | None = None
    while check is None:
        pol.set_context(t, (), EDITOR)
        d = pol.decide(human(t))
        if d.proactive:
            check = d
        else:
            t += 1.0
    assert check.kind is DecisionKind.CHECK_IN
    rid = show(pol, check, t)
    assert pol.acknowledge(rid, OC.COMPLETED, t + 30.0)
    for at in (t + 300.0, t + 339.0):
        pol.set_context(at, (moment(at),), EDITOR)
        assert not pol.decide(human(at)).proactive, at
    pol.set_context(t + 340.0, (moment(t + 340.0),), EDITOR)
    assert pol.decide(human(t + 340.0)).kind is DecisionKind.CONTEXT


# -- scenario 6: counted at display, after a rejection ------------------------------


def test_scenario_6_a_rejected_request_counts_when_finally_shown() -> None:
    pol = BehaviourPolicy(config(C))
    assert drive(pol, 0.0, 1.0) == [0.0]
    pol.set_context(300.0, (moment(300.0, episode=300.0),), EDITOR)
    d = pol.decide(human(300.0))
    assert d.kind is DecisionKind.CONTEXT and d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.REJECTED, 300.0, "character busy")
    retried: BehaviourDecision | None = None
    t = 301.0
    while retried is None and t < 400.0:
        pol.set_context(t, (moment(300.0, episode=300.0),), EDITOR)
        out = pol.decide(human(t))
        if out.proactive:
            retried = out
        else:
            t += 1.0
    assert retried is not None and t == 315.0 and retried.request_id == d.request_id
    show(pol, retried, 315.0)
    pol.acknowledge(d.request_id, OC.COMPLETED, 330.0)
    assert not allowed_at(pol, 554.0) and allowed_at(pol, 555.0)


# -- scenarios 7, 8, 9, 22: restarts, sleep and lock ---------------------------------


def test_scenario_22_nothing_unsolicited_before_the_gap_after_a_start() -> None:
    pol = BehaviourPolicy(PolicyConfig(check_in_after=10 * HOUR, session_reminder=False))
    assert pol.mode is B and pol.config.startup_hold  # the shipped defaults
    assert drive(pol, 60.0, 660.0, step=5.0) == []
    assert drive(pol, 660.0, 661.0) == [660.0]


def test_scenario_7_no_burst_after_a_long_sleep() -> None:
    """Balanced, asleep from 400 for two hours: the monotonic clock did not
    count the sleep, and the startup hold still runs to 600."""
    pol = BehaviourPolicy(PolicyConfig(check_in_after=10 * HOUR, session_reminder=False))
    assert drive(pol, 0.0, 400.0, step=5.0) == []
    pol.note_sleep(400.0, 2 * HOUR)
    assert drive(pol, 400.0, 600.0) == []
    assert drive(pol, 600.0, 1199.0) == [600.0]  # one, then the gap


def test_scenario_8_nothing_while_locked_and_at_most_one_after() -> None:
    pol = BehaviourPolicy(PolicyConfig(check_in_after=10 * HOUR, session_reminder=False))
    assert drive(pol, 0.0, 600.0, step=5.0) == []
    assert drive(pol, 600.0, 1000.0, computer="locked") == []
    after = drive(pol, 1000.0, 1599.0)
    assert len(after) == 1


def test_scenario_9_a_short_stall_keeps_the_gate_history() -> None:
    pol = BehaviourPolicy(config(C))
    drive(pol, 0.0, 481.0)
    before = pol.gate_wait(600.0)
    assert before > 0
    pol.note_sleep(600.0, 11.0)  # an 11 s tick stall is read as a wake
    assert pol.gate_wait(600.0) == before
    assert drive(pol, 600.0, 720.0) == []


# -- scenarios 12, 13, 15, 17, 18, 20: the click conversation ---------------------------


def offered(pol: BehaviourPolicy, d: BehaviourDecision) -> tuple[Reply, ...]:
    assert d.request_id is not None and d.topic is not None
    replies = CATALOGUE[d.topic][0].replies
    return pol.offerable(d.request_id, replies)


def test_scenario_12_a_click_with_the_cap_reached_is_answered_and_not_counted() -> None:
    pol = BehaviourPolicy(config(C))
    drive(pol, 0.0, 1681.0)
    wait = pol.gate_wait(1950.0)
    assert wait > MODE_LIMITS[C].min_gap_seconds  # the cap, not the gap
    d = pol.start_conversation(1950.0)
    assert d is not None and d.kind is DecisionKind.CONVERSATION
    assert d.topic in CHAT_TOPICS and not d.proactive and d.shows
    rid = show(pol, d, 1950.0)
    assert 2 <= len(offered(pol, d)) <= 4
    assert pol.gate_wait(1950.0) == wait
    answer(pol, rid, Reply.JUST_SAYING_HI, 1955.0)
    assert pol.gate_wait(1950.0) == wait


@pytest.mark.parametrize("silence", ["quiet", "dnd"])
def test_scenario_13_a_click_in_quiet_or_dont_disturb_is_answered_and_silence_stays(
    silence: str,
) -> None:
    pol = BehaviourPolicy(config(C))
    if silence == "quiet":
        pol.set_quiet(True, 10.0)
    else:
        first = pol.start_conversation(10.0)
        assert first is not None
        answer(pol, show(pol, first, 10.0), Reply.DONT_DISTURB, 11.0)
    d = pol.start_conversation(100.0)
    assert d is not None
    rid = show(pol, d, 100.0)
    replies = offered(pol, d)
    assert 2 <= len(replies) <= 4
    assert Reply.DONT_DISTURB not in replies and Reply.REMIND_IN_A_BIT not in replies
    answer(pol, rid, Reply.JUST_SAYING_HI, 105.0)
    assert pol.quiet if silence == "quiet" else pol.do_not_disturb_left(105.0) > 0
    assert drive(pol, 110.0, 400.0) == []


def test_scenario_15_double_clicks_and_bursts_open_one_conversation() -> None:
    pol = BehaviourPolicy(config(C))
    first = pol.start_conversation(10.0)
    assert first is not None
    assert pol.start_conversation(10.2) is None  # a double click, 200 ms apart
    show(pol, first, 10.3)
    assert all(pol.start_conversation(10.0 + 0.3 * i) is None for i in range(10))
    assert pol.in_conversation(13.0)
    issued = [
        e
        for e in pol.interactions.log
        if e.kind is InteractionKind.CONVERSATION and e.outcome is OC.REQUESTED
    ]
    assert len(issued) == 1


def test_scenario_14_a_click_during_a_bubble_interrupts_it_without_a_snooze() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (moment(0.0),), EDITOR)
    d = pol.decide(human(0.0))
    rid = show(pol, d, 0.0)
    talk = pol.start_conversation(5.0)
    assert talk is not None
    assert status(pol, rid) is OC.INTERRUPTED
    assert "dismissed" not in pol.cooldowns(5.0)
    assert pol.topic_held(MOMENT_TOPIC[Moment.SETTLED_IN], 5.0) == 0


def test_scenario_17_a_pending_request_never_shows_over_the_conversation() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (moment(0.0),), EDITOR)
    pending = pol.decide(human(0.0))
    assert pending.kind is DecisionKind.CONTEXT and pending.request_id is not None
    talk = pol.start_conversation(0.1)
    assert talk is not None
    assert status(pol, pending.request_id) is OC.CANCELLED
    assert pol.revalidate(pending.request_id, 0.2) is not None
    show(pol, talk, 0.2)
    pol.set_context(1.0, (moment(1.0),), EDITOR)
    assert not pol.decide(human(1.0)).proactive  # not while it is open


def test_scenario_17_the_moment_held_back_is_given_back() -> None:
    """The cancelled request was never shown: not counted, and its moment may
    still be offered later."""
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (moment(0.0, episode=0.0),), EDITOR)
    pending = pol.decide(human(0.0))
    talk = pol.start_conversation(0.1)
    assert talk is not None and pending.request_id is not None
    rid = show(pol, talk, 0.2)
    answer(pol, rid, Reply.JUST_SAYING_HI, 2.0)
    assert pol.gate_wait(3.0) == 0
    pol.acknowledge(rid, OC.COMPLETED, 3.0)


def test_scenario_18_quiet_between_issue_and_delivery_cancels_it() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (moment(0.0),), EDITOR)
    d = pol.decide(human(0.0))
    assert d.request_id is not None
    pol.set_quiet(True, 0.2)
    assert status(pol, d.request_id) is OC.CANCELLED
    assert pol.revalidate(d.request_id, 0.3) is not None
    assert not pol.acknowledge(d.request_id, OC.ACCEPTED, 0.3) or (
        status(pol, d.request_id) is OC.CANCELLED
    )
    assert pol.gate_wait(0.3) == 0  # never shown, never counted


def test_scenario_20_quiet_time_reply_holds_everything_for_an_hour() -> None:
    pol = BehaviourPolicy(config(C))
    talk = pol.start_conversation(10.0)
    assert talk is not None
    answer(pol, show(pol, talk, 10.0), Reply.DONT_DISTURB, 10.0)
    assert drive(pol, 20.0, 3610.0, step=10.0) == []
    assert drive(pol, 3609.0, 3610.0) == []
    assert drive(pol, 3610.0, 3611.0) == [3610.0]


def test_no_conversation_while_paused_or_hidden() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_paused(True)
    assert pol.start_conversation(10.0) is None
    pol.set_paused(False)
    pol.set_hidden(True)
    assert pol.start_conversation(11.0) is None
    pol.set_hidden(False)
    assert pol.start_conversation(12.0) is not None


def test_a_conversation_is_cancelled_by_a_pause_before_it_shows() -> None:
    pol = BehaviourPolicy(config(C))
    talk = pol.start_conversation(10.0)
    assert talk is not None and talk.request_id is not None
    pol.set_paused(True)
    assert pol.revalidate(talk.request_id, 10.1) is not None


# -- scenario 16: a drag during the conversation ----------------------------------------


def test_scenario_16_a_drag_ends_the_conversation_and_none_opens_on_drop() -> None:
    bus = EventBus()
    model = CharacterModel(bus)
    pol = BehaviourPolicy(config(C))
    reactions = StateReactions(bus, model, policy=pol, clock=lambda: 10.0)
    reactions.attach()
    talk = pol.start_conversation(10.0)
    assert talk is not None and talk.request_id is not None
    bus.publish(BehaviourDecided(talk))
    assert model.state is CharacterState.CONVERSING
    assert status(pol, talk.request_id) is OC.DISPLAYED
    model.begin_drag()
    assert model.state is CharacterState.DRAGGING
    assert status(pol, talk.request_id) is OC.INTERRUPTED
    model.end_drag()
    assert model.state is CharacterState.IDLE
    assert not pol.in_conversation(11.0)


def test_a_click_reaction_or_a_bubble_becomes_the_conversation_in_the_model() -> None:
    bus = EventBus()
    for start in ("click", "check_in", "suggest_break", "greet"):
        model = CharacterModel(bus)
        assert getattr(model, start)()
        assert model.converse()
        assert model.state is CharacterState.CONVERSING
        assert not model.converse()  # never twice
        assert not model.click()
        assert model.state is CharacterState.CONVERSING


# -- context moments: when they may be said -------------------------------------------


def one(
    pol: BehaviourPolicy,
    t: float,
    candidates: Iterable[MomentCandidate],
    front: AppIdentity | None = EDITOR,
    **kw: object,
) -> BehaviourDecision:
    pol.set_context(t, tuple(candidates), front)
    return pol.decide(human(t, **kw))  # type: ignore[arg-type]


def test_only_a_pause_after_a_long_stretch_is_said_while_idle() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0, Moment.LONG_STRETCH)], activity="idle")
    assert not d.proactive
    d = one(pol, 1.0, [moment(1.0, Moment.PAUSE_AFTER_STRETCH, None)], activity="idle")
    assert d.kind is DecisionKind.CONTEXT and d.topic is Topic.MOMENT_PAUSE
    # And never while the user is active.
    pol2 = BehaviourPolicy(config(C))
    assert not one(pol2, 0.0, [moment(0.0, Moment.PAUSE_AFTER_STRETCH, None)]).proactive


def test_nothing_unless_at_a_break_point() -> None:
    pol = BehaviourPolicy(config(C))
    assert not one(pol, 0.0, [moment(0.0, at_breakpoint=False)]).proactive
    assert one(pol, 1.0, [moment(1.0)]).kind is DecisionKind.CONTEXT


@pytest.mark.parametrize(
    ("listed", "silent"),
    [
        ("com.google.Chrome.app.abcdef", True),  # marked when a web app had its own id
        ("com.google.Chrome", True),
        ("com.apple.Safari.WebApp.0F", False),  # another browser's
    ],
)
def test_a_web_app_marked_quiet_before_it_counted_as_its_browser_stays_quiet(
    listed: str, silent: bool
) -> None:
    pol = BehaviourPolicy(config(C))
    pol.apply_awareness(AwarenessSettings(mode=C, quiet_apps=frozenset({listed})))
    browser = AppIdentity.create("com.google.chrome", "Google Chrome", AppCategory.BROWSER)
    d = one(pol, 0.0, [moment(0.0, Moment.LONG_STRETCH, None)], browser)
    assert d.proactive is not silent
    assert any("in front" in x for x in d.suppressed) is silent


@pytest.mark.parametrize("front", ["meeting", "quiet", "private", "session-quiet"])
def test_silent_with_a_meeting_quiet_or_private_app_in_front(front: str) -> None:
    pol = BehaviourPolicy(config(C))
    app = EDITOR
    if front == "meeting":
        app = MEETING
    elif front == "quiet":
        pol.apply_awareness(AwarenessSettings(mode=C, quiet_apps=frozenset({EDITOR.bundle_id})))
    elif front == "private":
        app = PRIVATE_APP
    else:  # "Not while I'm in this app", answered in a conversation: at once
        # (Long enough ago that the spacing after a bubble has run out.)
        pol.set_context(-600.0, (), EDITOR)
        talk = pol.start_conversation(-500.0)
        assert talk is not None and talk.request_id is not None
        rid = show(pol, talk, -500.0)
        assert pol.accepts(rid, Reply.QUIET_HERE)
        answer(pol, rid, Reply.QUIET_HERE, -499.0)
        assert pol.quiet_app_for(rid) is None  # already quiet
    candidates = [moment(0.0, Moment.LONG_STRETCH, None), moment(0.0, Moment.SETTLED_IN, app)]
    d = one(pol, 0.0, candidates, app)
    assert not d.proactive
    assert any("in front" in x for x in d.suppressed), d.suppressed
    # The same moment with another app in front may be said.
    assert one(pol, 1.0, [moment(1.0, Moment.LONG_STRETCH, None)], BROWSER).proactive


def test_a_click_in_a_meeting_app_still_answers() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (), MEETING)
    assert pol.start_conversation(1.0) is not None


def test_simultaneous_moments_are_ordered_by_preference_never_by_shorter_waits() -> None:
    pol = BehaviourPolicy(config(C))
    both = [moment(0.0, Moment.LONG_STRETCH), moment(0.0, Moment.RETURN_TO_APP)]
    d = one(pol, 0.0, both)
    assert d.topic is Topic.MOMENT_LONG_STRETCH  # the built-in order
    pol2 = BehaviourPolicy(config(C))
    pol2.seed_preferences({Topic.MOMENT_RETURN: 3, Topic.CHAT_PLAIN: 9})
    assert pol2.preference_weight(Topic.MOMENT_RETURN) > 1.0
    assert pol2.preference_weight(Topic.CHAT_PLAIN) == 1.0  # chat topics take none
    d2 = one(pol2, 0.0, both)
    assert d2.topic is Topic.MOMENT_RETURN
    show(pol2, d2, 0.0)
    assert pol2.gate_wait(0.0) == MODE_LIMITS[C].min_gap_seconds


def test_scenario_21_two_ignores_hold_a_topic_then_it_recovers_fully() -> None:
    pol = BehaviourPolicy(config(C))
    topic = MOMENT_TOPIC[Moment.SETTLED_IN]
    shown = drive(pol, 0.0, 400.0, reply=None, close_after=30.0)
    assert shown == [0.0, 240.0]
    assert pol.topic_held(topic, 400.0) > 0
    hold = pol.config.topic_hold
    # A longer wait than the mode's gap, for this topic only.
    assert drive(pol, 400.0, 270.0 + hold - 1, step=60.0, reply=None) == []
    other = one(pol, 1000.0, [moment(1000.0, Moment.LONG_STRETCH)])
    assert other.kind is DecisionKind.CONTEXT
    pol.acknowledge(show(pol, other, 1000.0), OC.ANSWERED, 1001.0)
    # Then it recovers fully, without a restart.
    assert pol.topic_held(topic, 270.0 + hold) == 0
    assert drive(pol, 270.0 + hold, 271.0 + hold) == [270.0 + hold]


def test_positive_replies_never_shorten_a_wait() -> None:
    pol = BehaviourPolicy(config(B))
    pol.seed_preferences(dict.fromkeys(MOMENT_TOPIC.values(), 99))
    assert drive(pol, 0.0, 1801.0, reply=Reply.SURE) == [0.0, 600.0, 1200.0, 1800.0]


def test_dismissals_hold_a_topic_but_never_the_gate() -> None:
    pol = BehaviourPolicy(config(C))
    topic = MOMENT_TOPIC[Moment.SETTLED_IN]
    for t in (0.0, 300.0):
        d = one(pol, t, [moment(t)])
        rid = show(pol, d, t)
        pol.acknowledge(rid, OC.DISMISSED, t + 2)
    assert pol.topic_held(topic, 400.0) == pytest.approx(pol.config.topic_hold - 98.0)
    assert pol.gate_wait(600.0) == 0
    assert one(pol, 600.0, [moment(600.0, Moment.LONG_STRETCH)]).proactive


def test_an_accept_between_two_ignores_resets_the_streak() -> None:
    pol = BehaviourPolicy(config(C))
    topic = MOMENT_TOPIC[Moment.SETTLED_IN]
    for t, how in ((0.0, None), (300.0, Reply.SURE), (600.0, None)):
        d = one(pol, t, [moment(t)])
        rid = show(pol, d, t)
        if how is None:
            pol.acknowledge(rid, OC.COMPLETED, t + 30)
        else:
            answer(pol, rid, how, t + 3)
    assert pol.topic_held(topic, 700.0) == 0


def test_the_outcome_sink_hears_dismissals_and_ignores() -> None:
    heard: list[tuple[Topic, Outcome]] = []

    class Sink:
        def record(self, feedback: object) -> None:
            pass

        def record_outcome(self, topic: Topic, outcome: Outcome) -> None:
            heard.append((topic, outcome))

    pol = BehaviourPolicy(config(C), feedback=Sink())
    d = one(pol, 0.0, [moment(0.0)])
    pol.acknowledge(show(pol, d, 0.0), OC.DISMISSED, 2.0)
    d = one(pol, 300.0, [moment(300.0, Moment.LONG_STRETCH)])
    pol.acknowledge(show(pol, d, 300.0), OC.COMPLETED, 330.0)
    assert heard == [
        (Topic.MOMENT_SETTLED, Outcome.DISMISSED),
        (Topic.MOMENT_LONG_STRETCH, Outcome.IGNORED),
    ]


# -- follow-ups the user asked for -------------------------------------------------


def test_remind_me_in_a_bit_is_exempt_from_the_gate_but_not_from_silence() -> None:
    pol = BehaviourPolicy(config(C))
    drive(pol, 0.0, 1681.0)  # the cap is reached
    pol.set_context(1685.0, (), None)  # no app to make quiet
    talk = pol.start_conversation(1690.0)
    assert talk is not None
    rid = show(pol, talk, 1690.0)
    how = next(x for x in CATALOGUE[Topic.CHAT_PRESENT] if Reply.REMIND_IN_A_BIT in x.replies)
    assert pol.offerable(rid, how.replies) == (
        how.replies[0],
        Reply.REMIND_IN_A_BIT,
        Reply.NOT_NOW,  # the one way out, last
    )
    answer(pol, rid, Reply.REMIND_IN_A_BIT, 1691.0)
    due = 1691.0 + pol.config.remind_later
    assert pol.gate_wait(due) > 0
    assert drive(pol, 1700.0, due, step=10.0, moments=False) == []
    follow = one(pol, due, [])
    assert follow.kind is DecisionKind.CONTEXT and follow.topic is Topic.FOLLOW_UP
    wait = pol.gate_wait(due)
    show(pol, follow, due)
    assert pol.gate_wait(due) == wait  # requested: not counted either
    # But silence holds it.
    pol2 = BehaviourPolicy(config(C))
    talk2 = pol2.start_conversation(10.0)
    assert talk2 is not None
    answer(pol2, show(pol2, talk2, 10.0), Reply.REMIND_IN_A_BIT, 11.0)
    pol2.set_quiet(True, 20.0)
    assert drive(pol2, 20.0, 1200.0, step=10.0, moments=False) == []


def test_a_chain_of_follow_ups_ends() -> None:
    pol = BehaviourPolicy(config(C))
    talk = pol.start_conversation(0.0)
    assert talk is not None
    rid = show(pol, talk, 0.0)
    t = 0.0
    for _ in range(pol.config.max_reminders):
        assert pol.offerable(rid, (Reply.REMIND_IN_A_BIT,)) == (Reply.REMIND_IN_A_BIT,)
        answer(pol, rid, Reply.REMIND_IN_A_BIT, t + 1)
        t += 1 + pol.config.remind_later
        d = one(pol, t, [])
        assert d.kind is DecisionKind.CONTEXT
        rid = show(pol, d, t)
    assert pol.offerable(rid, (Reply.REMIND_IN_A_BIT,)) == ()


# -- privacy: forget, mark_offered, names ------------------------------------------


def test_mark_offered_is_called_at_display_not_at_issue() -> None:
    marked: list[MomentCandidate] = []
    pol = BehaviourPolicy(config(C), mark_offered=marked.append)
    c = moment(0.0)
    d = one(pol, 0.0, [c])
    assert d.kind is DecisionKind.CONTEXT and marked == []
    show(pol, d, 0.0)
    assert marked == [c]
    # The same moment is never offered twice.
    pol.acknowledge(d.request_id or 0, OC.COMPLETED, 30.0)
    assert not one(pol, 400.0, [c]).proactive


def test_forget_app_context_drops_pending_and_takes_down_named_bubbles() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0)])
    rid = show(pol, d, 0.0)
    ctx = pol.speech_context(rid)
    assert ctx is not None and ctx.app == EDITOR
    assert pol.forget_app_context(1.0) == [rid]
    assert status(pol, rid) is OC.CANCELLED
    assert pol.speech_context(rid) is None or pol.speech_context(rid).app is None  # type: ignore[union-attr]
    # Pending ones go too, and nothing is said about the old app afterwards.
    pending = one(pol, 400.0, [moment(400.0, Moment.LONG_STRETCH)])
    assert pending.request_id is not None
    assert pol.forget_app_context(400.1) == []
    assert status(pol, pending.request_id) is OC.CANCELLED
    talk = pol.start_conversation(401.0)
    assert talk is not None and talk.request_id is not None
    assert pol.quiet_app_for(talk.request_id) is None


def test_quiet_mode_cancels_pending_context_at_once() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0)])
    assert d.request_id is not None
    pol.set_quiet(True, 0.5)
    assert status(pol, d.request_id) is OC.CANCELLED


def test_no_app_name_in_reasons_details_ledger_or_repr() -> None:
    pol = BehaviourPolicy(config(C))
    seen: list[str] = []
    t = 0.0
    for which in Moment:
        cand = moment(t, which, CANARY)
        d = one(pol, t, [cand], CANARY)
        seen += [d.reason, d.detail, repr(d), *d.suppressed, repr(cand)]
        if d.proactive:
            rid = show(pol, d, t)
            seen += [repr(pol.speech_context(rid)), repr(pol.interactions.get(rid))]
            pol.acknowledge(rid, OC.COMPLETED, t + 30)
        t += 300.0
    talk = pol.start_conversation(t)
    assert talk is not None and talk.request_id is not None
    seen += [talk.reason, talk.detail, repr(talk)]
    rid = show(pol, talk, t)
    answer(pol, rid, Reply.QUIET_HERE, t + 1)
    seen += [repr(e) for e in pol.interactions.log]
    seen += [repr(pol.interactions.snapshot()) if hasattr(pol.interactions, "snapshot") else ""]
    seen += [str(pol.cooldowns(t + 2)), repr(pol)]
    text = "\n".join(seen).lower()
    for secret in ("zzcanary", "com.zzcanary.app"):
        assert secret not in text


# -- scenario 26: one long session ----------------------------------------------------


def test_scenario_26_break_offers_do_not_repeat_in_a_long_session() -> None:
    pol = BehaviourPolicy(PolicyConfig(mode=C, startup_hold=False))
    chooser = LineChooser(seed=7)
    said: list[str] = []
    t = 0.0
    while t < 3 * HOUR:
        d = pol.decide(human(t))
        if d.proactive:
            rid = show(pol, d, t)
            assert d.topic is not None
            if d.kind is DecisionKind.SUGGEST_BREAK:
                said.append(render(chooser.choose(d.topic), LineDurations(session=60)))
                for reply in (Reply.REMIND_LATER, Reply.TAKE_BREAK):
                    if pol.accepts(rid, reply):
                        if reply is Reply.REMIND_LATER:
                            chooser.note_snoozed(d.topic)
                        answer(pol, rid, reply, t + 5)
                        break
            else:
                pol.acknowledge(rid, OC.COMPLETED, t + 30)
        t += 10.0
    assert said, "a three hour session offers a break"
    assert len(said) == len(set(said))


def test_dialogue_kinds_take_their_own_replies() -> None:
    assert Reply.QUIET_HERE in REPLIES_FOR[InteractionKind.CONTEXT]
    assert Reply.WHAT_DO_YOU_KNOW in REPLIES_FOR[InteractionKind.CONVERSATION]
    assert Reply.JUST_SAYING_HI in REPLIES_FOR[InteractionKind.CONVERSATION]
    for topic in CHAT_TOPICS:
        for line in CATALOGUE[topic]:
            assert set(line.replies) <= REPLIES_FOR[InteractionKind.CONVERSATION]


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ("plain", Topic.CHAT_PLAIN),
        ("switched", Topic.CHAT_SWITCHED),
        ("stretch", Topic.CHAT_STRETCH),
        ("pause", Topic.CHAT_PAUSE),
        ("camera", Topic.CHAT_PRESENT),
    ],
)
def test_the_conversation_fits_the_context(setup: str, expected: Topic) -> None:
    pol = BehaviourPolicy(config(C))
    kw: dict[str, object] = {}
    if setup == "switched":
        pol.set_context(0.0, (), BROWSER)
        pol.set_context(100.0, (), EDITOR)
    elif setup == "stretch":
        pol.set_context(100.0, (moment(100.0, Moment.LONG_STRETCH, at_breakpoint=False),), EDITOR)
    elif setup == "pause":
        kw["activity"] = "idle"
    elif setup == "camera":
        pol.set_context(100.0, (moment(100.0, at_breakpoint=False, camera_present=True),), None)
    pol.decide(human(100.0, **kw))  # type: ignore[arg-type]
    d = pol.start_conversation(110.0)
    assert d is not None and d.topic is expected
    rid = show(pol, d, 110.0)
    line = CATALOGUE[expected][0].replies
    replies = pol.offerable(rid, line)
    assert len(replies) == 3 and replies[-1] is Reply.NOT_NOW
    # Turned down before: in an app's conversation, "Not in this app".
    pol._turned_down.add(expected)
    replies = pol.offerable(rid, line)
    assert len(replies) == 3
    about_an_app = expected in APP_TOPICS and pol.quiet_app_for(rid) is not None
    assert about_an_app == (setup in ("switched", "stretch"))
    assert replies[-1] is (Reply.QUIET_HERE if about_an_app else Reply.DONT_DISTURB)
