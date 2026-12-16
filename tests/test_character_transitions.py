"""The transition table: completeness, priorities and interruption rules."""

from __future__ import annotations

import pytest

from moyena.character.state import CharacterModel
from moyena.character.transitions import (
    INTERRUPTIBLE_BY,
    MODE_OF,
    PRIORITY,
    RESTING,
    TABLE,
    TIMED,
    Mode,
    Target,
    Trigger,
    resolve_target,
)
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState as S
from moyena.core.events import ExitCause as C
from tests.conftest import FakeClock

ROWS = sorted(TABLE.items(), key=lambda kv: (kv[0][0].value, kv[0][1].value))


def test_every_state_and_trigger_has_a_row() -> None:
    expected = {(s, t) for s in S for t in Trigger}
    assert set(TABLE) == expected


def test_every_state_has_a_mode_and_every_mode_a_priority() -> None:
    assert set(MODE_OF) == set(S)
    assert set(PRIORITY) == set(Mode) == set(INTERRUPTIBLE_BY)
    assert [m.priority for m in Mode] == [100, 90, 80, 60, 10]


def test_refusals_explain_themselves() -> None:
    for key, rule in TABLE.items():
        assert rule.note, key
        if rule.refused:
            assert rule.cause is C.NONE and not rule.restart, key


@pytest.mark.parametrize("key", [k for k, _ in ROWS], ids=str)
def test_row_is_consistent_with_priorities(key: tuple[S, Trigger]) -> None:
    state = key[0]
    r = TABLE[key]
    if r.refused:
        return
    for paused in (False, True):
        target = resolve_target(r, paused=paused)
        assert target is not None
        src, dst = MODE_OF[state], MODE_OF[target]
        if r.cause is C.INTERRUPTED:
            # An interruption always comes from a strictly higher mode that the
            # design allows to cut this one off.
            assert dst.priority > src.priority, key
            assert dst in INTERRUPTIBLE_BY[src], key
        if state not in TIMED:
            assert r.cause is C.NONE, key  # untimed states have no exit cause
        elif target is not state:
            assert r.cause is not C.NONE, key  # a timed state always says how it ended
        if dst.priority < src.priority:
            # Stepping down only happens by ending (completion, dismissal,
            # cancellation, drop or resume), always into a resting state.
            assert r.target is Target.REST, key
            assert r.cause is not C.INTERRUPTED, key


def test_higher_modes_are_never_entered_from_lower_by_proactive_triggers() -> None:
    for state in S:
        for trigger in (Trigger.GREET, Trigger.SUGGEST_BREAK, Trigger.CHECK_IN):
            rule = TABLE[(state, trigger)]
            assert rule.refused is (state is not S.IDLE), (state, trigger)


def test_held_is_interrupted_by_nothing() -> None:
    for trigger in Trigger:
        rule = TABLE[(S.DRAGGING, trigger)]
        if not rule.refused:
            assert trigger is Trigger.DRAG_END
            assert rule.target is Target.REST


def test_deadline_only_ends_timed_states() -> None:
    for state in S:
        rule = TABLE[(state, Trigger.DEADLINE)]
        assert rule.refused is (state not in TIMED)
        if state in TIMED:
            assert rule.cause is C.COMPLETED


def test_resting_states_are_untimed() -> None:
    assert RESTING.isdisjoint(TIMED)


# -- the model follows the table -----------------------------------------------

_ENTER: dict[S, list[str]] = {
    S.IDLE: [],
    S.REACTING: ["click"],
    S.GREETING: ["greet"],
    S.SUGGESTING_BREAK: ["suggest_break"],
    S.DRAGGING: ["begin_drag"],
    S.SLEEPING: ["set_paused_true"],
    S.CHECKING_IN: ["check_in"],
    S.CONVERSING: ["converse"],
}

_FIRE = {
    Trigger.CLICK: "click",
    Trigger.GREET: "greet",
    Trigger.SUGGEST_BREAK: "suggest_break",
    Trigger.DISMISS: "dismiss_suggestion",
    Trigger.DRAG_START: "begin_drag",
    Trigger.DRAG_END: "end_drag",
    Trigger.PAUSE: "set_paused_true",
    Trigger.RESUME: "set_paused_false",
    Trigger.CHECK_IN: "check_in",
    Trigger.ANSWER: "answer",
    Trigger.CONVERSE: "converse",
}


def _call(model: CharacterModel, name: str) -> None:
    if name == "set_paused_true":
        model.set_paused(True)
    elif name == "set_paused_false":
        model.set_paused(False)
    else:
        getattr(model, name)()


@pytest.mark.parametrize("state", list(S))
@pytest.mark.parametrize("trigger", list(_FIRE))
def test_model_applies_each_row(state: S, trigger: Trigger) -> None:
    clock = FakeClock()
    model = CharacterModel(EventBus(), clock=clock)
    for name in _ENTER[state]:
        _call(model, name)
    assert model.state is state
    rule = TABLE[(state, trigger)]
    paused_after = {Trigger.PAUSE: True, Trigger.RESUME: False}.get(trigger, model.paused)
    expected = resolve_target(rule, paused=paused_after) or state
    _call(model, _FIRE[trigger])
    assert model.state is expected


def test_deadline_rows_via_update() -> None:
    clock = FakeClock()
    model = CharacterModel(EventBus(), clock=clock, suggestion_duration=5.0)
    for name in ("click", "greet", "suggest_break", "check_in"):
        _call(model, name)
        assert model.state in TIMED
        deadline = model.next_deadline()
        assert deadline is not None
        clock.now = deadline
        assert model.update() is S.IDLE


def test_redundant_resume_does_not_cut_a_timed_state() -> None:
    """Phase 4: RESUME only wakes a sleeping character. Before the table, a
    stray set_paused(False) also ended a reaction or greeting."""
    model = CharacterModel(EventBus(), clock=FakeClock())
    model.greet()
    model.set_paused(False)
    assert model.state is S.GREETING


def test_revision_advances_on_entry_and_restart() -> None:
    model = CharacterModel(EventBus(), clock=FakeClock())
    r0 = model.revision
    model.click()
    model.click()  # restart
    assert model.revision == r0 + 2
    model.greet()  # refused
    assert model.revision == r0 + 2


def test_interruption_is_recorded_for_diagnostics() -> None:
    model = CharacterModel(EventBus(), clock=FakeClock())
    model.greet()
    model.begin_drag()
    assert model.last_interruption.startswith("greeting interrupted by drag_start")
    assert model.mode is Mode.HELD
