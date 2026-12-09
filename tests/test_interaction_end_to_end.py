"""Phase 4 final: interaction requests end to end.

The whole stack (human-state engine, behaviour policy, delivery tracking,
state reactions and the character model with ambient behaviour) runs on a
fake clock with a scripted user, camera off. Each test deliberately makes a
break offer rejected, retried, expired or interrupted, and checks the ledger
outcome by outcome, the retry bound and that the episode is never offered a
second time.
"""

from __future__ import annotations

import functools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import simulate_character_day as day

from moyena.state.simulation import Kind, Phase
from tests.test_character_day import CONFIG, QUIET_USER

WORK = [Phase(Kind.WORK, 2400, camera=False)]  # one session episode, offered at ~600 s
SEED, HOURS = 3, 0.7


def _sim() -> day.DaySimulation:
    return day.DaySimulation(SEED, HOURS, policy_config=CONFIG, phases=WORK, rates=QUIET_USER)


@functools.cache
def _due() -> float:
    """When the first break request is made, measured on an undisturbed run."""
    probe = _sim()
    probe.run()
    first = next(e for e in probe.policy.interactions.log if e.outcome.value == "requested")
    return first.at - probe.start


def _run(*actions: tuple[float, str, float]) -> tuple[day.DaySimulation, list[tuple[int, str]]]:
    sim = _sim()
    for offset, action, seconds in actions:
        sim.schedule(offset, action, seconds=seconds)
    rep = sim.run()
    assert rep.failures == []
    log = [(e.request_id, e.outcome.value) for e in sim.policy.interactions.log]
    return sim, log


def _one_request(log: list[tuple[int, str]]) -> list[str]:
    """Duplicate suppression: 40 minutes of one session episode, one request."""
    ids = {r for r, _ in log}
    assert len(ids) == 1, log
    return [o for _, o in log]


def test_rejected_on_every_attempt_expires_at_the_retry_bound() -> None:
    sim, log = _run((_due() - 5, "drag", 50.0))  # held across all three attempts
    assert _one_request(log) == [
        "requested", "rejected",
        "requested", "rejected",
        "requested", "rejected",
        "expired",
    ]  # fmt: skip
    attempts = log.count((log[0][0], "requested"))
    assert attempts == CONFIG.delivery_attempts == 3
    last = sim.policy.interactions.log[-1]
    assert last.detail == "retry budget used up"
    assert "break" not in sim.policy.cooldowns(last.at + 1)  # never shown: no cooldown


def test_rejected_then_retried_is_shown_and_the_cooldown_starts_at_display() -> None:
    sim, log = _run((_due() - 5, "drag", 22.0))  # released before the third attempt
    outcomes = _one_request(log)
    assert outcomes[:6] == [
        "requested", "rejected",
        "requested", "rejected",
        "requested", "accepted",
    ]  # fmt: skip
    assert "displayed" in outcomes
    shown = next(e for e in sim.policy.interactions.log if e.outcome.value == "displayed")
    cooldown = sim.policy.cooldowns(shown.at + 10)["break"]
    assert cooldown == CONFIG.break_cooldown - 10


def test_rejected_and_held_by_pause_expires_by_time_to_live() -> None:
    sim, log = _run((_due() - 5, "drag", 8.0), (_due() + 5, "pause", 700.0))
    assert _one_request(log) == ["requested", "rejected", "expired"]
    expired = sim.policy.interactions.log[-1]
    first = sim.policy.interactions.log[0]
    assert expired.detail == "not shown in time"
    assert expired.at - first.at >= CONFIG.break_request_ttl


def test_rejected_and_held_by_hide_expires_by_time_to_live() -> None:
    _, log = _run((_due() - 5, "drag", 8.0), (_due() + 5, "hide", 700.0))
    assert _one_request(log) == ["requested", "rejected", "expired"]


def test_interrupted_after_display_counts_as_delivered_and_is_not_retried() -> None:
    sim, log = _run((_due() + 5, "drag", 3.0))
    assert _one_request(log) == ["requested", "accepted", "displayed", "interrupted"]
    shown = next(e for e in sim.policy.interactions.log if e.outcome.value == "displayed")
    # Display-time cooldown: running from the moment it was shown.
    assert sim.policy.cooldowns(shown.at + 5)["break"] == CONFIG.break_cooldown - 5
    assert "dismissed" not in sim.policy.cooldowns(shown.at + 5)
