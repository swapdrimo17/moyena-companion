"""Diagnostics panel on Qt's offscreen platform: tab refresh rules and the
Character tab. No camera is opened; the perception controller stays disabled."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import create_qt_app
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.config import PerceptionSettings
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.core.lifecycle import Lifecycle
from moyena.interpretation.presence import Presence
from moyena.state.activity import NullActivitySource
from moyena.state.events import BehaviourDecided
from moyena.state.schema import DecisionKind
from moyena.ui.diagnostics import DiagnosticsPanel
from moyena.ui.perception_controller import PerceptionController
from moyena.ui.state_controller import StateController
from tests.conftest import FakeClock
from tests.synthetic import FakeCamera, FakeExtractor
from tests.test_interactions import T0, fatigue


class Rig:
    def __init__(self, tmp_path: Path, *, seed: int = 7) -> None:
        create_qt_app([])
        self.bus = EventBus()
        self.clock = FakeClock(T0)
        self.lifecycle = Lifecycle(self.bus)
        self.lifecycle.start()
        self.controller = PerceptionController(
            self.bus,
            self.lifecycle,
            PerceptionSettings(),
            tmp_path / "unused.task",
            camera_factory=FakeCamera,
            extractor_factory=FakeExtractor,
        )
        self.model = CharacterModel(self.bus, ambient=True, seed=seed, clock=self.clock)
        self.state = StateController(
            self.bus, activity_source=NullActivitySource(), clock=self.clock
        )
        self.panel = DiagnosticsPanel(
            self.bus,
            self.controller,
            self.model,
            lambda: Presence.UNKNOWN,
            self.state,
            clock=self.clock,
        )

    def show(self, tab: str) -> None:
        self.panel.tabs.setCurrentWidget(self.panel.pages[tab])
        self.panel.show()

    def text(self, key: str) -> str:
        return self.panel.labels[key].text()

    def close(self) -> None:
        self.panel.close()
        self.state.stop()
        self.controller.shutdown()
        self.lifecycle.stop()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(tmp_path)
    try:
        yield r
    finally:
        r.close()


def counting(monkeypatch: pytest.MonkeyPatch, obj: object, name: str) -> list[int]:
    """Replace ``obj.name`` with a wrapper that counts calls."""
    calls: list[int] = []
    original: Callable[..., object] = getattr(obj, name)

    def wrapper(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(obj, name, wrapper)
    return calls


# -- refresh rules --------------------------------------------------------------


def test_timer_runs_only_while_the_panel_is_shown(rig: Rig) -> None:
    assert not rig.panel.refreshing
    rig.show("Perception")
    assert rig.panel.refreshing
    rig.panel.hide()
    assert not rig.panel.refreshing
    rig.panel.show()
    assert rig.panel.refreshing
    rig.panel.close()
    assert not rig.panel.refreshing
    assert not rig.panel.subscribed


def test_only_the_showing_tab_is_refreshed(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    stats = counting(monkeypatch, rig.controller, "stats")
    rig.show("Human state")
    rig.panel.refresh()
    assert stats == []  # the Perception tab is not showing
    rig.panel.tabs.setCurrentWidget(rig.panel.pages["Perception"])  # switching refreshes it
    assert len(stats) == 1
    rig.panel.refresh()
    assert len(stats) == 2
    rig.panel.hide()
    rig.panel.refresh()
    assert len(stats) == 2


# -- the Character tab ------------------------------------------------------------


def play_until_flourish(rig: Rig) -> None:
    """Run the seeded model clip by clip until a flourish plays, then stop
    part-way through it."""
    for _ in range(500):
        deadline = rig.model.next_deadline()
        assert deadline is not None
        rig.clock.now = deadline
        rig.model.update()
        snap = rig.model.snapshot().ambient
        assert snap is not None
        if snap.behaviour not in {"breathe", "blink"}:
            end = rig.model.next_deadline()
            assert end is not None
            rig.clock.now += 0.4 * (end - rig.clock.now)
            return
    raise AssertionError("no flourish within 500 clips")


def test_character_tab_shows_the_seeded_model(rig: Rig) -> None:
    play_until_flourish(rig)
    snap = rig.model.snapshot()
    a = snap.ambient
    assert a is not None and a.selection is not None and a.behaviour is not None
    rig.show("Character")
    assert rig.text("ch_mode") == "ambient (10)"
    assert rig.text("ch_state").startswith("idle; awareness off; revision ")
    assert rig.text("ch_behaviour") == f"{a.behaviour} 40% (source: utility)"
    assert rig.text("ch_history").startswith(f"{a.behaviour}, ")
    assert rig.text("ch_flourishes") == a.behaviour
    assert rig.text("ch_selection").startswith(f"{a.behaviour} via utility; flourish due; draw #")
    assert rig.text("ch_seed").startswith("7 ")
    assert rig.text("ch_personality") == (
        "energy 0.30, curiosity 0.50, sleepiness 0.30, restraint 0.80; gap scale 1.00"
    )
    assert rig.text("ch_context") == "activity unknown, computer unknown, quiet off, calm off"
    assert f"{a.behaviour} " in rig.text("ch_cooldowns")
    assert rig.text("ch_timing") == f"{a.next_flourish_in:.1f} s / {a.settled_for:.0f} s"
    assert "selections)" in rig.text("ch_latency")
    assert rig.text("ch_interrupt") == "none"


def test_character_tab_lists_candidates_and_exclusions(rig: Rig) -> None:
    play_until_flourish(rig)
    a = rig.model.snapshot().ambient
    assert a is not None and a.selection is not None
    eligible = [c for c in a.selection.candidates if c.excluded is None]
    excluded = [c for c in a.selection.candidates if c.excluded is not None]
    assert eligible and excluded
    rig.show("Character")
    shown = rig.text("ch_eligible").splitlines()
    assert len(shown) == len(eligible)
    best = max(eligible, key=lambda c: c.score)
    assert shown[0].startswith(f"{best.id} {best.score:.2f} (")  # highest score first
    for c in eligible:
        assert any(line.startswith(f"{c.id} {c.score:.2f} (") for line in shown)
    lines = rig.text("ch_excluded").splitlines()
    assert sorted(lines) == sorted(f"{c.id}: {c.excluded}" for c in excluded)
    assert "breathe: a flourish is due" in lines  # base clips step aside for the flourish


def test_character_tab_shows_a_refused_break_offer(rig: Rig) -> None:
    policy = rig.state.engine.policy
    reactions = StateReactions(rig.bus, rig.model, policy=policy, clock=rig.clock)
    reactions.attach()
    rig.show("Character")
    assert rig.text("ch_pending") == "none"
    assert rig.text("ch_delivery") == "no requests yet"
    rig.model.click()
    assert rig.model.state is CharacterState.REACTING
    decision = policy.decide(fatigue(T0 + 100))
    assert decision.kind is DecisionKind.SUGGEST_BREAK and decision.request_id is not None
    rig.bus.publish(BehaviourDecided(decision))
    rig.panel.refresh()
    rid = decision.request_id
    pending = rig.text("ch_pending")
    assert pending.startswith(f"#{rid} suggest_break rejected: ")
    assert "(attempt 1, expires in " in pending
    assert rig.text("ch_delivery") == f"#{rid} suggest_break: rejected (attempt 1)"
    assert rig.text("ch_delivery_interrupt").startswith(f"#{rid} suggest_break not shown: ")
    assert rig.text("ch_outcomes").splitlines()[0].startswith(f"#{rid} rejected: ")
    assert rig.text("ch_totals") == "rejected 1, requested 1 / 0"
    assert rig.text("ch_mode") == "interacting (80)"


def test_character_tab_without_policy_or_ambient(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    try:
        model = CharacterModel(rig.bus, clock=rig.clock)  # ambient behaviour off
        panel = DiagnosticsPanel(rig.bus, rig.controller, model, lambda: Presence.UNKNOWN)
        assert "Human state" not in panel.pages
        panel.tabs.setCurrentWidget(panel.pages["Character"])
        panel.show()
        assert panel.labels["ch_mode"].text() == "ambient (10)"
        assert panel.labels["ch_behaviour"].text() == "ambient behaviour off"
        assert panel.labels["ch_seed"].text() == "ambient behaviour off"
        assert panel.labels["ch_pending"].text() == "not available (no behaviour policy)"
        panel.close()
    finally:
        rig.close()


def test_character_snapshots_only_while_the_tab_is_showing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    snaps = counting(monkeypatch, rig.model, "snapshot")
    ledger = counting(monkeypatch, rig.state.engine.policy.interactions, "snapshot")
    rig.panel.refresh()  # never shown
    rig.show("Perception")
    for _ in range(3):
        rig.panel.refresh()
    rig.panel.tabs.setCurrentWidget(rig.panel.pages["Human state"])
    rig.panel.refresh()
    assert snaps == [] and ledger == []
    rig.panel.hide()
    rig.panel.tabs.setCurrentWidget(rig.panel.pages["Character"])  # hidden: no refresh
    rig.panel.refresh()
    assert snaps == [] and ledger == []
    rig.panel.show()  # showing the Character tab refreshes it once
    assert len(snaps) == 1 and len(ledger) == 1
    rig.panel.refresh()
    assert len(snaps) == 2 and len(ledger) == 2
    rig.panel.close()
    assert not rig.panel.refreshing
    rig.panel.refresh()
    assert len(snaps) == 2 and len(ledger) == 2
