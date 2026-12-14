"""App: turning quiet mode on withdraws a break offer on screen.

Withdrawal is not the user saying "not now": the request ends CANCELLED and
the dismissal snooze is not applied. A click on the offer still dismisses it,
and "Skip" is the same "not now": both hold break offers for the same hour,
for this session only, and neither touches a setting or the config file.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from inspect import signature
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from moyena.app import MoyenaApp, create_qt_app
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.character.state import CharacterModel
from moyena.core.events import CharacterState
from moyena.dialogue.feedback import Reply
from moyena.state.events import BehaviourDecided
from moyena.state.policy import ON_SCREEN, WORDS_LINGER, PolicyConfig
from moyena.state.schema import BehaviourDecision, DecisionKind
from moyena.ui import speech


@pytest.fixture
def app(tmp_path: Path) -> Iterator[MoyenaApp]:
    a = MoyenaApp(create_qt_app([]), tmp_path / "config.toml")
    yield a
    a.lifecycle.stop()


def show_offer(app: MoyenaApp) -> int:
    """Issue a break request through the real policy and let the character show it."""
    policy = app.state.engine.policy
    now = time.monotonic()
    req = policy.interactions.issue(
        InteractionKind.SUGGEST_BREAK, "test", ("session", now), now, 600.0
    )
    decision = BehaviourDecision(
        DecisionKind.SUGGEST_BREAK, "test", now, request_id=req.id, attempt=req.attempts
    )
    app.bus.publish(BehaviourDecided(decision))
    assert app.model.state is CharacterState.SUGGESTING_BREAK
    shown = policy.interactions.get(req.id)
    assert shown is not None and shown.status is InteractionOutcome.DISPLAYED
    return req.id


def status(app: MoyenaApp, request_id: int) -> InteractionOutcome:
    req = app.state.engine.policy.interactions.get(request_id)
    assert req is not None
    return req.status


def test_quiet_on_withdraws_the_offer_without_a_dismiss_snooze(app: MoyenaApp) -> None:
    rid = show_offer(app)
    app.toggle_quiet()
    assert app.state.quiet
    assert app.model.state is CharacterState.IDLE
    assert status(app, rid) is InteractionOutcome.CANCELLED
    assert "dismissed" not in app.state.engine.policy.cooldowns(time.monotonic())


def test_click_on_the_offer_is_still_a_dismissal(app: MoyenaApp) -> None:
    rid = show_offer(app)
    app._on_click()
    assert app.model.state is CharacterState.IDLE
    assert status(app, rid) is InteractionOutcome.DISMISSED
    assert "dismissed" in app.state.engine.policy.cooldowns(time.monotonic())


def test_quiet_mode_keeps_direct_interaction_and_drops_the_arrival(app: MoyenaApp) -> None:
    """Phase 4 final: quiet mode is breathing and blinking only, but the user
    can still click and drag the character."""
    app.toggle_quiet()
    assert app.state.quiet
    assert app.model.arrive() == "quiet mode"
    app._on_click()
    assert app.model.state is CharacterState.REACTING
    app.model.begin_drag()
    assert app.model.state is CharacterState.DRAGGING
    app.model.end_drag()
    assert app.model.state is CharacterState.IDLE


@pytest.mark.parametrize("how", ["skip", "click"])
def test_skip_and_a_click_are_the_same_not_now_and_change_no_preference(
    app: MoyenaApp, how: str
) -> None:
    config_file = app.config_path
    before = config_file.read_bytes() if config_file.exists() else None
    settings = app.config
    policy = app.state.engine.policy
    policy_config = policy.config
    rid = show_offer(app)
    if how == "skip":
        app.speech._on_reply(Reply.SKIP)
        assert status(app, rid) is InteractionOutcome.ANSWERED
    else:
        app._on_click()
        assert status(app, rid) is InteractionOutcome.DISMISSED
    left = policy.cooldowns(time.monotonic())["dismissed"]
    assert PolicyConfig().dismiss_snooze - 5 < left <= PolicyConfig().dismiss_snooze
    # Not a preference: nothing saved, no setting or frequency changed.
    assert app.config == settings
    assert policy.config == policy_config
    assert policy.config.frequency == "normal" and not policy.quiet
    assert (config_file.read_bytes() if config_file.exists() else None) == before


def test_the_spacing_allows_for_words_that_stay_up_after_a_bubble_ends() -> None:
    """The policy counts the gap from WORDS_LINGER after a bubble ended, and
    looks ahead ON_SCREEN for an offer: both must cover the bubble's times."""
    assert speech.ACK_SECONDS <= WORDS_LINGER
    assert speech.LINGER_MAX <= WORDS_LINGER
    params = signature(CharacterModel).parameters
    for name in ("suggestion_duration", "check_in_duration"):
        assert params[name].default <= ON_SCREEN
