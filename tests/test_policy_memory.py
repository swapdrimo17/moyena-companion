"""Phase 4 final: the policy's memory of offered break episodes stays bounded.

Phase 4 kept every offered episode key in a set for the life of the app. The
policy now keeps one entry per episode kind. These tests run long sessions
with thousands of episodes and check that the record never grows and that no
episode is ever offered twice, including old episodes seen again. The
spacing between break offers (``break_cooldown`` and Milestone 1's shared
``break_spacing``) is off here: these tests are about the episode record.
"""

from __future__ import annotations

import pytest

from moyena.character.interactions import InteractionOutcome
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import (
    DecisionKind,
    Estimate,
    HumanState,
    Reliability,
    SensorReport,
    SensorStatus,
)
from tests.conftest import per_kind_rules

OC = InteractionOutcome


def _estimate(dim: str, state: str, now: float, since: float) -> Estimate:
    return Estimate(dim, state, (), 1.0, Reliability.HIGH, now, since)


def _human(
    now: float, *, activity: str = "active", fatigue: str = "insufficient", fsince: float = 0.0
) -> HumanState:
    sensors = SensorReport(SensorStatus.DISABLED, SensorStatus.AVAILABLE, SensorStatus.AVAILABLE)
    return HumanState(
        _estimate("presence", "present", now, 0.0),
        _estimate("activity", activity, now, now),
        _estimate("fatigue", fatigue, now, fsince),
        sensors,
        now,
    )


def _deliver(pol: BehaviourPolicy, request_id: int | None, now: float) -> None:
    assert request_id is not None
    assert pol.acknowledge(request_id, OC.DISPLAYED, now)
    assert pol.acknowledge(request_id, OC.COMPLETED, now + 1)


def test_thousands_of_fatigue_episodes_keep_one_entry_and_offer_each_once() -> None:
    # Check-ins (Phase 5C.1) have their own switch; off here, as this is about breaks.
    pol = BehaviourPolicy(
        PolicyConfig(break_cooldown=0.0, break_spacing=0.0, session_reminder=False, frequency="off")
    )
    offered: dict[float, int] = {}
    t = 0.0
    for _ in range(5000):
        start = t
        # 580 s of elevated evidence, polled every 20 s: one episode every ten
        # minutes, which Companion's six an hour (Milestone 1) always allows.
        for step in range(0, 580, 20):
            now = start + step
            d = pol.decide(_human(now, fatigue="elevated", fsince=start))
            if d.kind is DecisionKind.SUGGEST_BREAK:
                offered[start] = offered.get(start, 0) + 1
                _deliver(pol, d.request_id, now)
        t = start + 580
        pol.decide(_human(t, fatigue="normal", fsince=t))  # the episode ends
        t += 20
        assert len(pol.offered_episodes()) <= 2
    assert len(offered) == 5000
    assert set(offered.values()) == {1}
    assert len(pol.offered_episodes()) == 1


def test_an_old_episode_seen_again_is_never_offered_again() -> None:
    # Check-ins (Phase 5C.1) have their own switch; off here, as this is about breaks.
    pol = BehaviourPolicy(
        PolicyConfig(break_cooldown=0.0, break_spacing=0.0, session_reminder=False, frequency="off")
    )
    d = pol.decide(_human(100.0, fatigue="elevated", fsince=0.0))
    assert d.kind is DecisionKind.SUGGEST_BREAK
    _deliver(pol, d.request_id, 100.0)
    d = pol.decide(_human(1000.0, fatigue="elevated", fsince=900.0))
    assert d.kind is DecisionKind.SUGGEST_BREAK
    _deliver(pol, d.request_id, 1000.0)
    # A stale estimate reporting the first episode again, much later.
    for now in (5000.0, 50000.0, 500000.0):
        d = pol.decide(_human(now, fatigue="elevated", fsince=0.0))
        assert d.kind is DecisionKind.NONE
        assert "already suggested" in d.suppressed[0]


def test_a_fatigue_offer_inside_a_long_session_does_not_reopen_the_session() -> None:
    cfg = PolicyConfig(break_cooldown=0.0, break_spacing=0.0, session_limit=600.0)
    pol = BehaviourPolicy(cfg)
    kinds: list[tuple[float, DecisionKind, str]] = []
    for i in range(0, 4000, 10):
        now = float(i)
        fatigued = 1200 <= now < 1800  # fatigue raised in the middle of the session
        s = _human(now, fatigue="elevated", fsince=1200.0) if fatigued else _human(now)
        d = pol.decide(s)
        if d.kind is DecisionKind.SUGGEST_BREAK:
            kinds.append((now, d.kind, d.reason))
            _deliver(pol, d.request_id, now)
    reasons = [r for _, _, r in kinds]
    assert sum("without a break" in r for r in reasons) == 1  # the session, once
    assert sum("fatigue" in r for r in reasons) == 1
    assert len(pol.offered_episodes()) == 2


def test_many_sessions_each_offered_once_with_a_bounded_record() -> None:
    cfg = PolicyConfig(
        break_cooldown=0.0, break_spacing=0.0, session_limit=600.0, break_resets_session=120.0
    )
    pol = BehaviourPolicy(cfg)
    offers = 0
    t = 0.0
    for _ in range(2000):
        for _step in range(0, 900, 30):
            d = pol.decide(_human(t))
            if d.kind is DecisionKind.SUGGEST_BREAK:
                offers += 1
                _deliver(pol, d.request_id, t)
            t += 30
        for _step in range(0, 180, 30):  # a real break
            pol.decide(_human(t, activity="idle"))
            t += 30
        assert len(pol.offered_episodes()) <= 2
    assert offers == 2000


def test_an_undelivered_offer_still_holds_its_episode() -> None:
    """Spoken for means spoken for: an offer that expired unseen is not reissued
    for the same episode (Phase 4 behaviour, kept)."""
    # Check-ins (Phase 5C.1) have their own switch; off here, as this is about breaks.
    pol = BehaviourPolicy(
        PolicyConfig(break_cooldown=0.0, break_spacing=0.0, session_reminder=False, frequency="off")
    )
    d = pol.decide(_human(100.0, fatigue="elevated", fsince=0.0))
    assert d.kind is DecisionKind.SUGGEST_BREAK and d.request_id is not None
    assert pol.acknowledge(d.request_id, OC.REJECTED, 100.0)
    for now in range(1000, 20000, 500):  # long past its time to live
        d = pol.decide(_human(float(now), fatigue="elevated", fsince=0.0))
        assert d.kind is not DecisionKind.SUGGEST_BREAK


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
