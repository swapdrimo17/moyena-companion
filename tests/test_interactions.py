"""Phase 4: interaction delivery acknowledgement.

A proactive decision is a request; it counts as delivered only once the
character reports it DISPLAYED. Everything here runs on explicit timestamps
or a fake clock, so it is deterministic.
"""

from __future__ import annotations

import itertools
import random
from collections import defaultdict

import pytest

from moyena.character.interactions import (
    CHARACTER_OUTCOMES,
    TERMINAL,
    TRANSITIONS,
    InteractionKind,
    InteractionLedger,
    InteractionOutcome,
)
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState, CharacterStateChanged, ExitCause
from moyena.state.events import BehaviourDecided
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import (
    BehaviourDecision,
    DecisionKind,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
)
from tests.conftest import FakeClock, per_kind_rules

OC = InteractionOutcome
T0 = 1000.0
GREET_CD = PolicyConfig().greet_cooldown


def estimate(dim: str, state: str, now: float, since: float) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def human(  # noqa: PLR0917 (test helper with defaults)
    now: float,
    presence: str = "present",
    psince: float = 0.0,
    activity: str = "active",
    fatigue: str = "insufficient",
    fsince: float = 0.0,
    computer: str | None = None,
    csince: float = 0.0,
) -> HumanState:
    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        estimate("presence", presence, now, psince),
        estimate("activity", activity, now, now),
        estimate("fatigue", fatigue, now, fsince),
        sensors,
        now,
        None if computer is None else estimate("computer", computer, now, csince),
    )


def greet_request(pol: BehaviourPolicy, at: float = T0 + 200) -> BehaviourDecision:
    """Absent at T0, back at ``at``: returns the GREET decision."""
    pol.decide(human(T0, "absent", T0, "idle"))
    d = pol.decide(human(at, "present", at))
    assert d.kind is DecisionKind.GREET and d.request_id is not None and d.attempt == 1
    return d


def fatigue(now: float, since: float = T0, **kw: str) -> HumanState:
    return human(now, fatigue="elevated", fsince=since, **kw)  # type: ignore[arg-type]


def break_request(pol: BehaviourPolicy, at: float = T0 + 100) -> BehaviourDecision:
    d = pol.decide(fatigue(at))
    assert d.kind is DecisionKind.SUGGEST_BREAK and d.request_id is not None
    return d


def rid(d: BehaviourDecision) -> int:
    assert d.request_id is not None
    return d.request_id


def status(pol: BehaviourPolicy, request_id: int) -> InteractionOutcome:
    req = pol.interactions.get(request_id)
    assert req is not None
    return req.status


# -- the ledger ------------------------------------------------------------------


def test_lifecycle_table_is_complete_and_terminal_states_accept_nothing() -> None:
    assert set(TRANSITIONS) == set(InteractionOutcome)
    assert {
        OC.COMPLETED,
        OC.DISMISSED,
        OC.INTERRUPTED,
        OC.EXPIRED,
        OC.CANCELLED,
        OC.ANSWERED,  # Phase 5C.1: an option clicked on the bubble
    } == TERMINAL
    for outcome in TERMINAL:
        assert not TRANSITIONS[outcome]
    # Only the character reports these; REQUESTED and EXPIRED belong to the policy.
    assert OC.REQUESTED not in CHARACTER_OUTCOMES and OC.EXPIRED not in CHARACTER_OUTCOMES
    # Every non-terminal state can still end.
    for outcome, nxt in TRANSITIONS.items():
        if outcome not in TERMINAL:
            assert nxt & TERMINAL


def test_ledger_ids_are_unique_and_increasing() -> None:
    ledger = InteractionLedger(capacity=4)
    ids = []
    for i in range(50):
        req = ledger.issue(InteractionKind.GREET, "r", ("greet", float(i)), float(i), 60.0)
        ledger.record(req.id, OC.CANCELLED, float(i))
        ids.append(req.id)
    assert ids == sorted(set(ids)) and ids[0] == 1
    assert len(ledger) == 4  # bounded; finished requests roll off
    assert ledger.get(ids[0]) is None


def test_ledger_never_evicts_an_undelivered_request() -> None:
    ledger = InteractionLedger(capacity=4, history=8)
    pending = ledger.issue(InteractionKind.SUGGEST_BREAK, "r", ("fatigue", 0.0), 0.0, 600.0)
    for i in range(1, 40):
        req = ledger.issue(InteractionKind.GREET, "r", ("greet", float(i)), float(i), 60.0)
        ledger.record(req.id, OC.DISPLAYED, float(i))
        ledger.record(req.id, OC.COMPLETED, float(i))
    assert ledger.get(pending.id) is not None
    assert len(ledger) == 4 and len(ledger.log) == 8


def test_ledger_ignores_duplicates_and_out_of_order_outcomes() -> None:
    ledger = InteractionLedger()
    req = ledger.issue(InteractionKind.GREET, "r", ("greet", 0.0), 0.0, 60.0)
    assert ledger.record(req.id, OC.DISPLAYED, 1.0) is not None
    assert ledger.record(req.id, OC.DISPLAYED, 2.0) is None  # duplicate
    assert ledger.record(req.id, OC.REJECTED, 2.0) is None  # too late to be busy
    assert ledger.record(req.id, OC.REQUESTED, 2.0) is None  # not a character outcome
    done = ledger.record(req.id, OC.INTERRUPTED, 3.0, "dragging")
    assert done is not None and done.delivered and done.displayed_at == 1.0
    assert ledger.record(req.id, OC.COMPLETED, 4.0) is None  # already finished
    assert ledger.record(12345, OC.DISPLAYED, 4.0) is None  # unknown id
    assert ledger.ignored == 5
    snap = ledger.snapshot()
    assert not snap.open
    assert snap.recent[0].status is OC.INTERRUPTED
    assert snap.last_interruption is not None and "dragging" in snap.last_interruption
    assert snap.totals == {"requested": 1, "displayed": 1, "interrupted": 1}
    assert "delivered" in snap.delivery


def test_ledger_retry_only_from_rejected() -> None:
    ledger = InteractionLedger()
    req = ledger.issue(InteractionKind.GREET, "r", ("greet", 0.0), 0.0, 60.0)
    assert ledger.retry(req.id, 1.0) is None  # still awaiting an answer
    ledger.record(req.id, OC.REJECTED, 1.0, "character dragging")
    again = ledger.retry(req.id, 20.0)
    assert again is not None and again.attempts == 2 and again.status is OC.REQUESTED
    assert again.last_attempt_at == 20.0
    snap = ledger.snapshot()
    assert snap.open == (again,) and "attempt 2" in snap.delivery


# -- the policy: delivered means displayed ----------------------------------------


def test_greeting_is_delivered_only_after_display() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    assert "greet" not in pol.cooldowns(T0 + 200)  # decided, not yet shown
    req = pol.interactions.get(rid(d))
    assert req is not None and not req.delivered
    assert pol.acknowledge(rid(d), OC.ACCEPTED, T0 + 200)
    assert "greet" not in pol.cooldowns(T0 + 200)  # accepted is not displayed
    assert pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 200)
    assert pol.cooldowns(T0 + 200)["greet"] == GREET_CD
    req = pol.interactions.get(rid(d))
    assert req is not None and req.delivered


def test_break_cooldown_starts_at_display_not_at_decision() -> None:
    cfg = PolicyConfig(fatigue_min_duration=60, retry_interval=15)
    pol = BehaviourPolicy(cfg)
    d = break_request(pol, T0 + 100)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "character reacting")
    assert "break" not in pol.cooldowns(T0 + 100)
    d2 = pol.decide(fatigue(T0 + 120))
    assert d2.kind is DecisionKind.SUGGEST_BREAK and d2.request_id == d.request_id
    assert d2.attempt == 2 and "attempt 2 of 3" in d2.reason
    pol.acknowledge(rid(d2), OC.DISPLAYED, T0 + 120)
    assert pol.cooldowns(T0 + 120)["break"] == cfg.break_cooldown
    assert pol.cooldowns(T0 + 130)["break"] == cfg.break_cooldown - 10


def test_busy_character_is_retried_within_budget_then_expires() -> None:
    pol = BehaviourPolicy(PolicyConfig(retry_interval=15, delivery_attempts=3))
    d = break_request(pol, T0 + 100)
    attempts = [d.attempt]
    assert pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "character dragging")
    issued = [T0 + 100]
    for t in range(101, 400):
        out = pol.decide(fatigue(T0 + t))
        if out.kind is DecisionKind.SUGGEST_BREAK:
            assert out.request_id == d.request_id
            attempts.append(out.attempt)
            issued.append(T0 + t)
            pol.acknowledge(rid(out), OC.REJECTED, T0 + t, "character dragging")
        elif len(attempts) < 3 and T0 + t < issued[-1] + 15:
            assert any("retry in" in x for x in out.suppressed)
    assert attempts == [1, 2, 3]
    assert [b - a for a, b in itertools.pairwise(issued)] == [15, 15]
    req = pol.interactions.get(rid(d))
    assert req is not None and req.status is OC.EXPIRED and "budget" in req.detail
    assert not req.delivered
    assert "break" not in pol.cooldowns(T0 + 400)  # never shown: no cooldown
    out = pol.decide(fatigue(T0 + 400))
    assert out.kind is DecisionKind.NONE and "already suggested" in out.suppressed[0]


def test_unacknowledged_request_waits_and_then_expires() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    out = pol.decide(human(T0 + 230, "present", T0 + 200))
    assert out.kind is DecisionKind.NONE
    assert any("awaiting delivery" in x for x in out.suppressed)
    pol.decide(human(T0 + 261, "present", T0 + 200))
    assert status(pol, rid(d)) is OC.EXPIRED
    assert not pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 262)  # stale
    assert "greet" not in pol.cooldowns(T0 + 262)


def test_retry_is_blocked_by_expiry() -> None:
    pol = BehaviourPolicy(PolicyConfig(greet_request_ttl=60, retry_interval=40))
    d = greet_request(pol, T0 + 200)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 200, "busy")
    kinds = []
    for t in range(201, 300):
        out = pol.decide(human(T0 + t, "present", T0 + 200))
        kinds.append(out.kind)
        if out.kind is DecisionKind.GREET:
            pol.acknowledge(rid(out), OC.REJECTED, T0 + t, "busy")
    assert kinds.count(DecisionKind.GREET) == 1  # at +40 s; the next would be after +60 s
    req = pol.interactions.get(rid(d))
    assert req is not None and req.status is OC.EXPIRED and req.attempts == 2


def test_quiet_mode_cancels_a_pending_retry() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "busy")
    pol.set_quiet(True)
    pol.decide(fatigue(T0 + 101))
    assert status(pol, rid(d)) is OC.CANCELLED
    pol.set_quiet(False)
    kinds = {pol.decide(fatigue(T0 + t)).kind for t in range(102, 700)}
    assert kinds == {DecisionKind.NONE}


@pytest.mark.parametrize("block", ["paused", "hidden"])
def test_retry_is_held_while_paused_or_hidden(block: str) -> None:
    pol = BehaviourPolicy()
    setter = pol.set_paused if block == "paused" else pol.set_hidden
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "busy")
    setter(True)
    for t in range(101, 200):
        out = pol.decide(fatigue(T0 + t))
        assert out.kind is DecisionKind.NONE
    assert f"retry held, app {block}" in out.suppressed[0]
    setter(False)  # back within the request's lifetime: one more try
    out = pol.decide(fatigue(T0 + 200))
    assert out.kind is DecisionKind.SUGGEST_BREAK and out.attempt == 2
    # Held past expiry: never retried.
    pol.acknowledge(rid(out), OC.REJECTED, T0 + 200, "busy")
    setter(True)
    for t in range(201, 800):
        assert pol.decide(fatigue(T0 + t)).kind is DecisionKind.NONE
    setter(False)
    assert pol.decide(fatigue(T0 + 800)).kind is DecisionKind.NONE
    assert status(pol, rid(d)) is OC.EXPIRED


def test_hidden_app_makes_no_new_requests() -> None:
    pol = BehaviourPolicy()
    pol.set_hidden(True)
    pol.decide(human(T0, "absent", T0, "idle"))
    d = pol.decide(human(T0 + 200, "present", T0 + 200))
    assert d.kind is DecisionKind.NONE and "app hidden" in d.suppressed[0]


def test_break_retry_needs_the_same_context() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "busy")
    out = pol.decide(fatigue(T0 + 105, activity="idle"))  # user stopped working
    assert out.kind is DecisionKind.STAY_QUIET
    req = pol.interactions.get(rid(d))
    assert req is not None and req.status is OC.CANCELLED and "no longer active" in req.detail
    # Back at work in the same episode: it was already asked for, so nothing.
    kinds = {pol.decide(fatigue(T0 + t)).kind for t in range(106, 700)}
    assert kinds == {DecisionKind.NONE}


def test_break_retry_dropped_when_the_episode_ends() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "busy")
    pol.decide(human(T0 + 110, fatigue="low", fsince=T0 + 105))
    req = pol.interactions.get(rid(d))
    assert req is not None and req.status is OC.CANCELLED and "episode over" in req.detail


def test_greeting_retry_needs_the_user_still_back() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 200, "busy")
    pol.decide(human(T0 + 205, "unknown", T0 + 205, "idle"))
    assert status(pol, rid(d)) is OC.CANCELLED
    for t in range(206, 300):
        assert pol.decide(human(T0 + t, "present", T0 + 206)).kind is DecisionKind.NONE


def test_greeting_retry_dropped_when_the_computer_locks() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 200, "busy")
    pol.decide(human(T0 + 205, "present", T0 + 200, computer="locked", csince=T0 + 204))
    assert status(pol, rid(d)) is OC.CANCELLED


def test_greeting_is_retried_and_cooldown_runs_from_display() -> None:
    pol = BehaviourPolicy(PolicyConfig(retry_interval=15))
    d = greet_request(pol, T0 + 200)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 200, "character reacting")
    out = pol.decide(human(T0 + 210, "present", T0 + 200))
    assert out.kind is DecisionKind.NONE and "retry in 5 s" in out.suppressed[0]
    out = pol.decide(human(T0 + 215, "present", T0 + 200))
    assert out.kind is DecisionKind.GREET and out.request_id == d.request_id
    assert out.trigger is d.trigger and out.attempt == 2
    pol.acknowledge(rid(out), OC.DISPLAYED, T0 + 215)
    assert pol.cooldowns(T0 + 215)["greet"] == GREET_CD


def test_user_dismissal_snoozes_and_prevents_retries() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 100)
    assert pol.acknowledge(rid(d), OC.DISMISSED, T0 + 110, "clicked")
    assert "dismissed" in pol.cooldowns(T0 + 110)
    assert status(pol, rid(d)) is OC.DISMISSED
    # A new fatigue episode after the break cooldown: still snoozed by the dismissal.
    pol.config = PolicyConfig(break_cooldown=10)
    out = pol.decide(fatigue(T0 + 500, since=T0 + 300))
    assert out.kind is DecisionKind.NONE and "dismissed" in out.suppressed[0]


def test_dismiss_cancels_a_pending_break_request() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.REJECTED, T0 + 100, "busy")
    pol.dismiss(T0 + 101)
    assert pol.decide(fatigue(T0 + 130)).kind is DecisionKind.NONE
    assert status(pol, rid(d)) is OC.CANCELLED


def test_interruption_after_display_is_delivered_and_never_retried() -> None:
    pol = BehaviourPolicy()
    d = break_request(pol)
    pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 100)
    pol.acknowledge(rid(d), OC.INTERRUPTED, T0 + 101, "dragging")
    req = pol.interactions.get(rid(d))
    assert req is not None and req.delivered and req.status is OC.INTERRUPTED
    assert "break" in pol.cooldowns(T0 + 101)
    kinds = {pol.decide(fatigue(T0 + t)).kind for t in range(102, 3000, 7)}
    assert DecisionKind.SUGGEST_BREAK not in kinds


def test_duplicate_acknowledgements_are_ignored() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    assert pol.acknowledge(rid(d), OC.REJECTED, T0 + 200, "busy")
    assert not pol.acknowledge(rid(d), OC.REJECTED, T0 + 201, "busy")  # same attempt
    req = pol.interactions.get(rid(d))
    assert req is not None and req.attempts == 1 and req.status is OC.REJECTED
    out = pol.decide(human(T0 + 215, "present", T0 + 200))
    assert out.attempt == 2
    assert pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 215)
    assert not pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 300)  # cooldown not restarted
    assert pol.cooldowns(T0 + 300)["greet"] == GREET_CD - 85
    assert pol.acknowledge(rid(d), OC.COMPLETED, T0 + 217)
    assert not pol.acknowledge(rid(d), OC.COMPLETED, T0 + 217)
    assert not pol.acknowledge(rid(d), OC.INTERRUPTED, T0 + 218)


def test_unknown_ids_and_policy_outcomes_are_ignored() -> None:
    pol = BehaviourPolicy()
    assert not pol.acknowledge(999, OC.DISPLAYED, T0)
    assert pol.cooldowns(T0) == {}
    d = greet_request(pol)
    assert not pol.acknowledge(rid(d), OC.EXPIRED, T0 + 200)  # only the policy expires
    assert not pol.acknowledge(rid(d), OC.REQUESTED, T0 + 200)
    assert status(pol, rid(d)) is OC.REQUESTED


def test_reset_cancels_pending_requests_and_keeps_ids_unique() -> None:
    pol = BehaviourPolicy()
    d = greet_request(pol)
    pol.reset()
    assert status(pol, rid(d)) is OC.CANCELLED
    d2 = greet_request(pol, T0 + 300)
    assert rid(d2) > rid(d)
    assert not pol.acknowledge(rid(d), OC.DISPLAYED, T0 + 300)


# -- the character side: StateReactions -------------------------------------------


class FakeModel:
    """A character that can be made busy and that leaves a state with any cause."""

    def __init__(self, bus: EventBus, clock: FakeClock, duration: float = 2.0) -> None:
        self._bus = bus
        self._clock = clock
        self.duration = duration
        self.busy = False
        self._state = CharacterState.IDLE
        self._deadline: float | None = None

    @property
    def state(self) -> CharacterState:
        return self._state

    def _enter(self, state: CharacterState) -> bool:
        if self.busy or self._state is not CharacterState.IDLE:
            return False
        self._state = state
        self._deadline = self._clock() + self.duration
        self._bus.publish(CharacterStateChanged(CharacterState.IDLE, state))
        return True

    def greet(self) -> bool:
        return self._enter(CharacterState.GREETING)

    def suggest_break(self) -> bool:
        return self._enter(CharacterState.SUGGESTING_BREAK)

    def check_in(self) -> bool:
        return self._enter(CharacterState.CHECKING_IN)

    def converse(self) -> bool:
        return self._enter(CharacterState.CONVERSING)

    def next_deadline(self) -> float | None:
        return self._deadline if self._state is not CharacterState.IDLE else None

    def leave(self, cause: ExitCause, to: CharacterState = CharacterState.IDLE) -> None:
        old, self._state, self._deadline = self._state, to, None
        self._bus.publish(CharacterStateChanged(old, to, cause))


class Rig:
    def __init__(self, cfg: PolicyConfig | None = None) -> None:
        self.bus = EventBus()
        self.clock = FakeClock(T0)
        self.policy = BehaviourPolicy(cfg)
        self.model = FakeModel(self.bus, self.clock)
        self.changes = 0
        self.reactions = StateReactions(
            self.bus, self.model, policy=self.policy, clock=self.clock, on_change=self._changed
        )
        self.reactions.attach()

    def _changed(self) -> None:
        self.changes += 1

    def tick(self, s: HumanState) -> BehaviourDecision:
        self.clock.now = s.timestamp
        d = self.policy.decide(s)
        if d.proactive:
            self.bus.publish(BehaviourDecided(d))
        return d


def test_reactions_acknowledge_display_and_completion() -> None:
    rig = Rig()
    rig.tick(human(T0, "absent", T0, "idle"))
    d = rig.tick(human(T0 + 200, "present", T0 + 200))
    assert rig.model.state is CharacterState.GREETING and rig.changes == 1
    assert status(rig.policy, rid(d)) is OC.DISPLAYED
    assert rig.policy.cooldowns(T0 + 200)["greet"] == GREET_CD
    entries = [e.outcome for e in rig.policy.interactions.log]
    assert entries == [OC.REQUESTED, OC.ACCEPTED, OC.DISPLAYED]
    rig.clock.advance(2.0)
    rig.model.leave(ExitCause.COMPLETED)
    assert status(rig.policy, rid(d)) is OC.COMPLETED


@pytest.mark.parametrize(
    ("cause", "outcome"),
    [
        (ExitCause.COMPLETED, OC.COMPLETED),
        (ExitCause.INTERRUPTED, OC.INTERRUPTED),
        (ExitCause.DISMISSED, OC.DISMISSED),
        (ExitCause.CANCELLED, OC.CANCELLED),
    ],
)
def test_reactions_map_exit_causes(cause: ExitCause, outcome: InteractionOutcome) -> None:
    rig = Rig()
    d = rig.tick(fatigue(T0 + 100))
    rig.clock.advance(0.5)
    rig.model.leave(cause)
    assert status(rig.policy, rid(d)) is outcome
    assert ("dismissed" in rig.policy.cooldowns(rig.clock.now)) is (outcome is OC.DISMISSED)


@pytest.mark.parametrize(("elapsed", "outcome"), [(0.5, OC.INTERRUPTED), (2.0, OC.COMPLETED)])
def test_reactions_judge_a_missing_cause_by_the_deadline(
    elapsed: float, outcome: InteractionOutcome
) -> None:
    rig = Rig()
    d = rig.tick(fatigue(T0 + 100))
    rig.clock.advance(elapsed)
    rig.model.leave(ExitCause.NONE)
    assert status(rig.policy, rid(d)) is outcome


def test_reactions_report_busy_and_the_policy_retries() -> None:
    rig = Rig(PolicyConfig(retry_interval=15))
    rig.model.busy = True
    d = rig.tick(fatigue(T0 + 100))
    req = rig.policy.interactions.get(rid(d))
    assert req is not None and req.status is OC.REJECTED and "idle" in req.detail
    assert rig.tick(fatigue(T0 + 110)).kind is DecisionKind.NONE
    rig.model.busy = False
    d2 = rig.tick(fatigue(T0 + 115))
    assert d2.request_id == d.request_id and d2.attempt == 2
    assert rig.model.state is CharacterState.SUGGESTING_BREAK
    assert status(rig.policy, rid(d)) is OC.DISPLAYED


def test_reactions_ignore_a_repeated_decision_and_unrelated_changes() -> None:
    rig = Rig()
    d = rig.tick(fatigue(T0 + 100))
    rig.bus.publish(BehaviourDecided(d))  # the same request, again
    assert rig.changes == 1
    rig.bus.publish(CharacterStateChanged(CharacterState.REACTING, CharacterState.IDLE))
    assert status(rig.policy, rid(d)) is OC.DISPLAYED


def test_reactions_without_request_ids_or_policy_still_drive_the_model() -> None:
    bus, clock = EventBus(), FakeClock(T0)
    model = FakeModel(bus, clock)
    reactions = StateReactions(bus, model, clock=clock)
    reactions.attach()
    bus.publish(BehaviourDecided(BehaviourDecision(DecisionKind.GREET, "legacy", T0)))
    assert model.state is CharacterState.GREETING
    assert reactions.last_acted is DecisionKind.GREET
    model.leave(ExitCause.COMPLETED)  # nothing to acknowledge; must not fail


def test_detach_unsubscribes_both_handlers() -> None:
    rig = Rig()
    assert rig.reactions.attached
    assert rig.bus.handler_count(BehaviourDecided) == 1
    assert rig.bus.handler_count(CharacterStateChanged) == 1
    rig.reactions.attach()  # idempotent
    assert rig.bus.handler_count(BehaviourDecided) == 1
    rig.reactions.detach()
    assert not rig.reactions.attached
    assert rig.bus.handler_count(BehaviourDecided) == 0
    assert rig.bus.handler_count(CharacterStateChanged) == 0
    rig.tick(fatigue(T0 + 100))
    assert rig.model.state is CharacterState.IDLE


def test_with_the_real_character_model() -> None:
    """End to end with ``CharacterModel``: busy, retried, shown, interrupted."""
    bus, clock = EventBus(), FakeClock(T0)
    model = CharacterModel(bus, clock=clock, suggestion_duration=45.0)
    pol = BehaviourPolicy(PolicyConfig(retry_interval=15))
    StateReactions(bus, model, policy=pol, clock=clock).attach()

    def tick(s: HumanState) -> BehaviourDecision:
        clock.now = s.timestamp
        model.update()
        d = pol.decide(s)
        if d.proactive:
            bus.publish(BehaviourDecided(d))
        return d

    model.begin_drag()
    d = tick(fatigue(T0 + 100))
    assert d.kind is DecisionKind.SUGGEST_BREAK
    assert status(pol, rid(d)) is OC.REJECTED
    assert "break" not in pol.cooldowns(T0 + 100)
    model.end_drag()
    for t in range(101, 116):
        tick(fatigue(T0 + t))
    assert model.state is CharacterState.SUGGESTING_BREAK
    assert status(pol, rid(d)) is OC.DISPLAYED
    assert pol.cooldowns(T0 + 115)["break"] == PolicyConfig().break_cooldown
    clock.advance(1.0)
    model.begin_drag()  # cut off after display: delivered, not retried
    assert status(pol, rid(d)) is OC.INTERRUPTED
    model.end_drag()
    kinds = {tick(fatigue(T0 + t)).kind for t in range(117, 1000)}
    assert DecisionKind.SUGGEST_BREAK not in kinds


@pytest.mark.parametrize(
    ("withdraw", "outcome", "snoozed"),
    [(True, OC.CANCELLED, False), (False, OC.DISMISSED, True)],
)
def test_withdrawing_an_offer_is_not_a_dismissal(
    withdraw: bool, outcome: InteractionOutcome, snoozed: bool
) -> None:
    """Quiet mode withdraws the offer (CANCELLED, no snooze); a click on it is
    the user's "not now" (DISMISSED, snooze)."""
    bus, clock = EventBus(), FakeClock(T0)
    model = CharacterModel(bus, clock=clock)
    pol = BehaviourPolicy()
    StateReactions(bus, model, policy=pol, clock=clock).attach()
    d = break_request(pol)
    clock.now = T0 + 100
    bus.publish(BehaviourDecided(d))
    assert model.state is CharacterState.SUGGESTING_BREAK
    clock.advance(2.0)
    ended = model.withdraw_suggestion() if withdraw else model.dismiss_suggestion()
    assert ended and model.state is CharacterState.IDLE
    assert status(pol, rid(d)) is outcome
    assert ("dismissed" in pol.cooldowns(clock.now)) is snoozed
    assert not model.withdraw_suggestion()  # nothing left to withdraw


def test_withdraw_follows_the_dismiss_guard() -> None:
    bus, clock = EventBus(), FakeClock(T0)
    model = CharacterModel(bus, clock=clock)
    assert not model.withdraw_suggestion()  # idle: nothing showing
    model.begin_drag()
    assert not model.withdraw_suggestion()
    assert model.state is CharacterState.DRAGGING


# -- long randomized session ------------------------------------------------------


def test_long_random_session_is_bounded_and_never_loops() -> None:  # noqa: PLR0912, PLR0915
    rng = random.Random(4)
    cfg = PolicyConfig(
        min_absence=20,
        min_session_gap=30,
        greet_cooldown=120,
        fatigue_min_duration=20,
        session_limit=300,
        break_resets_session=60,
        break_cooldown=240,
        dismiss_snooze=300,
    )
    rig = Rig(cfg)
    decisions: dict[int, list[tuple[float, int]]] = defaultdict(list)
    displayed: dict[InteractionKind, list[float]] = defaultdict(list)
    finished: dict[int, InteractionOutcome] = {}
    presence, activity, fatigue_state = "present", "active", "low"
    psince = fsince = T0
    computer, csince = "available", T0
    shown_since: float | None = None
    ticks = 20_000
    for i in range(ticks):
        now = T0 + i
        # The person.
        if rng.random() < 0.02:
            new = rng.choice(["present", "present", "absent", "unknown"])
            if new != presence:
                presence, psince = new, now
        if rng.random() < 0.03:
            activity = rng.choice(["active", "active", "idle"])
        if presence == "absent":
            activity = "idle"
        if rng.random() < 0.01:
            new = rng.choice(["low", "elevated"])
            if new != fatigue_state:
                fatigue_state, fsince = new, now
        if rng.random() < 0.004:
            new = "locked" if computer == "available" else "available"
            computer, csince = new, now
        # The app and the character.
        if rng.random() < 0.01:
            rig.policy.set_quiet(rng.random() < 0.2)
        if rng.random() < 0.01:
            rig.policy.set_paused(rng.random() < 0.15)
        if rng.random() < 0.01:
            rig.policy.set_hidden(rng.random() < 0.1)
        if rng.random() < 0.05:
            rig.model.busy = rng.random() < 0.6
        if rig.model.state is not CharacterState.IDLE:
            assert shown_since is not None
            if rng.random() < 0.15 or now - shown_since > 30:
                rig.model.leave(rng.choice(list(ExitCause)))
                shown_since = None
        s = human(now, presence, psince, activity, fatigue_state, fsince, computer, csince)
        before = rig.model.state
        d = rig.tick(s)
        if d.proactive:
            req = rig.policy.interactions.get(rid(d))
            assert req is not None
            assert rid(d) not in finished, "a finished request was issued again"
            assert d.attempt <= cfg.delivery_attempts
            assert now < req.expires_at
            decisions[rid(d)].append((now, d.attempt))
            if before is CharacterState.IDLE and rig.model.state is not CharacterState.IDLE:
                shown_since = now
                displayed[req.kind].append(now)
        for r in rig.policy.interactions.snapshot(limit=32).recent:
            prev = finished.setdefault(r.id, r.status)
            assert prev is r.status, "a finished request changed its outcome"
        assert len(rig.policy.interactions) <= 32
        assert len(rig.policy.interactions.undelivered()) <= 2
    # Retries: bounded, spaced, numbered in order.
    assert decisions, "the simulation never asked for anything"
    retried = 0
    for issued in decisions.values():
        times = [t for t, _ in issued]
        assert [a for _, a in issued] == list(range(1, len(issued) + 1))
        assert len(issued) <= cfg.delivery_attempts
        assert all(b - a >= cfg.retry_interval for a, b in itertools.pairwise(times))
        retried += len(issued) > 1
    assert retried > 0, "the simulation never exercised a retry"
    # Cooldowns run from display, so displays of a kind are spaced by its cooldown.
    for kind, gap in (
        (InteractionKind.GREET, cfg.greet_cooldown),
        (InteractionKind.SUGGEST_BREAK, cfg.break_cooldown),
    ):
        times = displayed[kind]
        assert all(b - a >= gap for a, b in itertools.pairwise(times))
    snap = rig.policy.interactions.snapshot()
    total_requests = snap.totals["requested"]
    assert total_requests == sum(len(v) for v in decisions.values())
    assert total_requests < ticks / 20  # nothing close to a loop
    assert len(snap.log) <= 16
    assert snap.totals.get("displayed", 0) == sum(len(v) for v in displayed.values())
    for outcome in ("expired", "cancelled", "rejected", "displayed"):
        assert snap.totals.get(outcome, 0) > 0, outcome


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
