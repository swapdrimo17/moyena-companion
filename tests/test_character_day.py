"""Long simulated sessions of the whole character stack, without Qt.

Runs ``scripts/simulate_character_day.py`` (human-state engine, behaviour
policy, character model with ambient behaviour, delivery acknowledgement) on a
fake clock with a seeded synthetic user, camera off. Shorter than the 8-hour
runs in the script's report, but long enough to catch repetition, event
accumulation and deadlocks.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import simulate_character_day as day

from moyena.awareness.model import InteractionMode
from moyena.character.ambient import FLOURISH_GAP
from moyena.state.policy import PolicyConfig
from moyena.state.simulation import Kind, Phase
from tests.conftest import per_kind_rules

# Short limits so an hour holds several break offers and a greeting. Built at
# import, so the per-kind settings are given here (``per_kind_rules``).
CONFIG = PolicyConfig(
    session_limit=600,
    break_cooldown=300,
    min_session_gap=90,
    greet_cooldown=120,
    mode=InteractionMode.COMPANION,
    startup_hold=False,
)
PHASES = [
    Phase(Kind.WORK, 900, camera=False),
    Phase(Kind.LOCKED, 150, camera=False),
    Phase(Kind.WORK, 800, camera=False),
    Phase(Kind.READING, 300, camera=False),
    Phase(Kind.AWAY, 120, camera=False),
    Phase(Kind.WORK, 1330, camera=False),
]
QUIET_USER = day.UserRates(
    click=0, drag=0, pause=0, hide=0, quiet=0, offer_click=0, offer_drag=0, offer_quiet=0,
    greet_click=0,
)  # fmt: skip


def test_an_hour_with_a_random_user_stays_healthy() -> None:
    rep = day.simulate(11, 1.0, policy_config=CONFIG, phases=PHASES)
    assert rep.failures == []  # deadlines, timed states, bus, ledger: see the script
    assert len(rep.per_hour) == 1
    t = rep.totals
    # Varied ambient behaviour, never the same flourish twice in a row,
    # flourishes at least FLOURISH_GAP apart (default personality; quiet mode
    # only adds).
    assert len(t["flourishes"]) >= 3
    assert t["longest_flourish_run"] == 1
    assert t["longest_clip_run"] <= 8
    assert t["gap_min"] >= FLOURISH_GAP[0] - 0.1
    # About 1450 wake-ups per visible hour; never a busy loop.
    assert 0 < t["wakeups"] < 2500
    # Every request is accounted for.
    req = t["requests"]
    assert t["issued"] >= 2 and req["displayed"] >= 1
    assert req["requested"] == t["issued"] + t["retries"]
    ended = sum(req[k] for k in ("completed", "interrupted", "dismissed", "expired", "cancelled"))
    assert ended <= t["issued"]
    assert t["ledger_size"] <= day.LEDGER_CAPACITY


def test_the_same_seed_gives_the_same_day() -> None:
    a = day.simulate(5, 0.25, policy_config=CONFIG)
    b = day.simulate(5, 0.25, policy_config=CONFIG)
    assert a.per_hour == b.per_hour and a.totals == b.totals and a.failures == b.failures
    c = day.simulate(6, 0.25, policy_config=CONFIG)
    assert c.totals != a.totals


def test_a_busy_character_gets_retries_and_quiet_mode_withdraws() -> None:
    """A drag while the first break offer is due: rejected, retried, shown.
    Quiet mode then withdraws it: CANCELLED, no dismiss snooze."""
    work = [Phase(Kind.WORK, 900, camera=False)]
    probe = day.DaySimulation(3, 0.25, policy_config=CONFIG, phases=work, rates=QUIET_USER)
    probe.run()
    first = next(e for e in probe.policy.interactions.log if e.outcome.value == "requested")
    due = first.at - probe.start

    sim = day.DaySimulation(3, 0.25, policy_config=CONFIG, phases=work, rates=QUIET_USER)
    sim.schedule(due - 5, "drag", seconds=22)  # held across the request and one retry
    sim.schedule(due + 40, "quiet")
    rep = sim.run()
    assert rep.failures == []
    log = [(e.request_id, e.outcome.value) for e in sim.policy.interactions.log]
    rid = first.request_id
    assert [o for r, o in log if r == rid] == [
        "requested",
        "rejected",
        "requested",
        "rejected",
        "requested",
        "accepted",
        "displayed",
        "cancelled",
    ]
    assert rep.totals["retries"] >= 2
    assert "dismissed" not in sim.policy.cooldowns(first.at + 60)


@pytest.fixture(autouse=True)
def _per_kind_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests check the per-kind rules; the Milestone 1 gate has its own
    tests (``tests.conftest.per_kind_rules``)."""
    per_kind_rules(monkeypatch)
