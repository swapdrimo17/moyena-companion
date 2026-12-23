"""Milestone 1 review fixes in the engagement policy: privacy, pacing that
survives a restart, one break spacing, follow-ups, short pauses.

Each test names the review item it covers (policy-feedback review 1 to 20,
dialogue review 1 to 5). The 26 timing scenarios stay in
``tests/test_interaction_gate.py``.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from moyena.awareness.model import (
    MODE_LIMITS,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    InteractionMode,
    Moment,
)
from moyena.character.interactions import InteractionOutcome
from moyena.dialogue.catalogue import CATALOGUE, LineChooser
from moyena.dialogue.feedback import SILENCERS, Reply
from moyena.state import pacing as pacing_module
from moyena.state.pacing import MAX_SHOWN, Pacing, PacingStore
from moyena.state.policy import MOMENT_TOPIC, BehaviourPolicy, PolicyConfig
from moyena.state.schema import DecisionKind, Estimate, HumanState, Topic
from tests.test_interaction_gate import (
    EDITOR,
    answer,
    config,
    drive,
    human,
    moment,
    one,
    show,
    status,
)

OC = InteractionOutcome
Q, B, C = InteractionMode.QUIET, InteractionMode.BALANCED, InteractionMode.COMPANION
HOUR = 3600.0
CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.DOCUMENTS)


def _fatigue(now: float, since: float, *, elevated: bool = True) -> HumanState:
    s = human(now)
    f = Estimate(
        "fatigue",
        "elevated" if elevated else "low",
        (),
        1.0,
        s.fatigue.reliability,
        now,
        since,
    )
    return HumanState(s.presence, s.activity, f, s.sensors, now, s.computer)


# -- privacy: apply_awareness (review item 1) --------------------------------------


@pytest.mark.parametrize("how", ["private", "disabled"])
def test_apply_awareness_drops_the_app_its_requests_and_its_open_bubble(how: str) -> None:
    pol = BehaviourPolicy(config(C))
    pol.apply_awareness(AwarenessSettings(enabled=True), 0.0)
    d = one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY)
    rid = show(pol, d, 0.0)
    ctx = pol.speech_context(rid)
    assert ctx is not None and ctx.app == CANARY
    settings = (
        AwarenessSettings(enabled=True, private_apps=frozenset({CANARY.bundle_id}))
        if how == "private"
        else AwarenessSettings(enabled=False)
    )
    withdrawn = pol.apply_awareness(settings, 5.0)
    assert withdrawn == [rid]  # the caller takes it down: nothing is left to forget
    assert status(pol, rid) is OC.CANCELLED
    ctx = pol.speech_context(rid)
    assert ctx is None or ctx.app is None
    # A click right after: the conversation never names it.
    talk = pol.start_conversation(6.0)
    assert talk is not None and talk.request_id is not None
    assert talk.topic is not Topic.CHAT_SWITCHED
    assert pol.speech_context(talk.request_id) is not None
    assert pol.speech_context(talk.request_id).app is None  # type: ignore[union-attr]
    assert pol.quiet_app_for(talk.request_id) is None


def test_apply_awareness_cancels_a_pending_request_about_a_newly_private_app() -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY)
    assert d.request_id is not None
    private = AwarenessSettings(enabled=True, private_apps=frozenset({CANARY.bundle_id}))
    assert pol.apply_awareness(private, 0.5) == []  # nothing on screen yet
    assert status(pol, d.request_id) is OC.CANCELLED
    # The moment about it is gone, and the private app in front keeps her quiet.
    later = one(pol, 400.0, [], None)
    assert not later.proactive
    pol.set_context(401.0, (moment(401.0, app=CANARY),), PRIVATE_APP)
    assert not pol.decide(human(401.0)).proactive


def test_apply_awareness_leaves_other_apps_alone() -> None:
    pol = BehaviourPolicy(config(C))
    rid = show(pol, one(pol, 0.0, [moment(0.0)], EDITOR), 0.0)
    private = AwarenessSettings(enabled=True, private_apps=frozenset({CANARY.bundle_id}))
    assert pol.apply_awareness(private, 1.0) == []
    assert status(pol, rid) is OC.DISPLAYED


def test_quiet_and_private_lists_match_bundle_ids_in_any_case() -> None:
    """The settings keep the spelling the user wrote (config.toml); the policy
    tells apps apart ignoring case, like the sensor, tracker and memory."""
    shouting = CANARY.bundle_id.upper()
    quiet = BehaviourPolicy(config(C))
    quiet.apply_awareness(AwarenessSettings(enabled=True, quiet_apps=frozenset({shouting})), 0.0)
    assert not one(quiet, 0.0, [moment(0.0, app=CANARY)], CANARY).proactive
    pol = BehaviourPolicy(config(C))
    pol.apply_awareness(AwarenessSettings(enabled=True), 0.0)
    rid = show(pol, one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY), 0.0)
    private = AwarenessSettings(enabled=True, private_apps=frozenset({shouting}))
    assert pol.apply_awareness(private, 1.0) == [rid]
    ctx = pol.speech_context(rid)
    assert ctx is None or ctx.app is None


def test_forgetting_scrubs_the_follow_up_kept_for_a_give_back() -> None:
    """Review item 8: the follow-up a shown request fulfilled (kept so a camera
    hold can give it back) loses its app too."""
    pol = BehaviourPolicy(config(C))
    rid = show(pol, one(pol, 0.0, [moment(0.0, app=CANARY)], CANARY), 0.0)
    answer(pol, rid, Reply.REMIND_IN_A_BIT, 1.0)
    due = 1.0 + pol.config.remind_later
    follow = one(pol, due, [], CANARY)
    assert follow.kind is DecisionKind.CONTEXT and follow.request_id is not None
    show(pol, follow, due)
    pol.forget_app_context(due + 1)
    kept = [s.follow_up for s in pol._spent.values() if s.follow_up is not None]
    assert kept and all(f.app is None for f in kept)
    assert "zzcanary" not in repr(pol._spent).lower()


# -- review item 18: no "switch" after unknown ----------------------------------------


def test_the_first_reading_after_unknown_is_not_a_switch() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (), None)
    pol.set_context(1.0, (), EDITOR)  # awareness just turned on, or a read came back
    d = pol.start_conversation(5.0)
    assert d is not None and d.topic is not Topic.CHAT_SWITCHED
    pol.acknowledge(d.request_id or 0, OC.COMPLETED, 6.0)
    browser = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)
    pol.set_context(400.0, (), browser)  # a real switch, from a known app
    d = pol.start_conversation(405.0)
    assert d is not None and d.topic is Topic.CHAT_SWITCHED


# -- review items 11, 12: pacing that survives a restart ------------------------------


def test_dont_disturb_survives_a_restart_for_the_time_it_has_left(tmp_path: Path) -> None:
    store = PacingStore(tmp_path / "pacing.json")
    pol = BehaviourPolicy(config(C))
    saves: list[Pacing] = []
    pol.on_pacing_change = lambda: saves.append(pol.pacing(10.0 + 1, 1_000_000.0 + 1))
    talk = pol.start_conversation(10.0)
    assert talk is not None
    answer(pol, show(pol, talk, 10.0), Reply.DONT_DISTURB, 11.0)
    assert saves  # the policy says when to save
    assert store.save(pol.pacing(11.0, 1_000_000.0 + 1))
    # Restart 600 s later (wall clock), with a fresh monotonic clock.
    again = BehaviourPolicy(config(C))
    again.restore_pacing(store.load(), 5.0, 1_000_000.0 + 601)
    left = again.do_not_disturb_left(5.0)
    assert left == pytest.approx(HOUR - 600, abs=1.0)
    assert drive(again, 5.0, 5.0 + left - 1, step=10.0) == []
    assert drive(again, 5.0 + left + 1, 5.0 + left + 2) != []
    # Never more than the setting, and nothing once it has ended.
    later = BehaviourPolicy(config(C))
    later.restore_pacing(Pacing(quiet_until=1_000_000.0 + 10 * HOUR), 0.0, 1_000_000.0)
    assert later.do_not_disturb_left(0.0) == later.config.do_not_disturb
    over = BehaviourPolicy(config(C))
    over.restore_pacing(Pacing(quiet_until=999_000.0), 0.0, 1_000_000.0)
    assert over.do_not_disturb_left(0.0) == 0


def test_the_hourly_cap_survives_a_restart(tmp_path: Path) -> None:
    """Review item 12: Quiet mode, shown at 0 and 1500, restarted at 1560:
    the next one waits for the first to leave the hour (3600), not 3061."""
    wall0 = 2_000_000.0
    store = PacingStore(tmp_path / "pacing.json")
    pol = BehaviourPolicy(config(Q))
    assert drive(pol, 0.0, 1501.0) == [0.0, 1500.0]
    assert store.save(pol.pacing(1501.0, wall0 + 1501.0))
    restart = 1560.0
    fresh = BehaviourPolicy(config(Q, hold=True))
    mono = 3.0  # the new process's monotonic clock
    fresh.restore_pacing(store.load(), mono, wall0 + restart)
    shown = drive(fresh, mono, mono + (3700.0 - restart), step=1.0)
    assert shown and shown[0] + (restart - mono) == pytest.approx(3600.0, abs=1.0)


def test_restored_times_are_seeded_conservatively() -> None:
    pol = BehaviourPolicy(config(C))
    wall = 5_000_000.0
    # A time ahead of the wall clock (the clock was set back) counts as now.
    pol.restore_pacing(Pacing(shown=(wall + 500.0,)), 100.0, wall)
    assert pol.gate_wait(100.0) == pytest.approx(240.0)
    # Times older than an hour are gone.
    old = BehaviourPolicy(config(C))
    old.restore_pacing(Pacing(shown=(wall - 2 * HOUR,)), 0.0, wall)
    assert old.gate_wait(0.0) == 0
    # The pacing round trip carries times only.
    pol2 = BehaviourPolicy(config(C))
    drive(pol2, 0.0, 241.0)
    p = pol2.pacing(241.0, wall)
    assert p.shown == (wall - 241.0, wall - 1.0) and p.quiet_until is None


def test_the_pacing_file_is_small_private_atomic_and_holds_times_only(tmp_path: Path) -> None:
    path = tmp_path / "data" / pacing_module.FILENAME
    store = PacingStore(path)
    times = tuple(1_700_000_000.0 + 60 * i for i in range(20))
    assert store.save(Pacing(quiet_until=1_700_100_000.0, shown=times))
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"schema_version", "quiet_until", "shown"}
    assert len(data["shown"]) == MAX_SHOWN and data["shown"] == list(times[-MAX_SHOWN:])
    assert sorted(p.name for p in path.parent.iterdir()) == [pacing_module.FILENAME]
    loaded = store.load()
    assert loaded.quiet_until == 1_700_100_000.0 and loaded.shown == times[-MAX_SHOWN:]
    assert store.clear() and not path.exists()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"\xff\xfe\x00garbage",
        b"[]",
        b"null",
        b'{"schema_version": "1"}',
        b'{"schema_version": 1, "quiet_until": "soon", "shown": "often"}',
        b'{"schema_version": 1, "quiet_until": true, "shown": [true, null, "x", -5, 1e400]}',
        b"[" * 100_000 + b"]" * 100_000,
        # An integer too large for a float (OverflowError).
        b'{"schema_version": 1, "quiet_until": 1%s, "shown": [1%s]}' % (b"0" * 400, b"0" * 400),
    ],
)
def test_a_bad_pacing_file_reads_as_nothing_remembered(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "pacing.json"
    path.write_bytes(content)
    store = PacingStore(path)
    assert store.load() == Pacing()
    assert store.save(Pacing(shown=(1_700_000_000.0,)))  # and it recovers
    assert store.load().shown == (1_700_000_000.0,)


def test_a_newer_pacing_file_is_left_untouched(tmp_path: Path) -> None:
    path = tmp_path / "pacing.json"
    newer = b'{"schema_version": 9, "shown": [1]}'
    path.write_bytes(newer)
    store = PacingStore(path)
    assert store.load() == Pacing() and store.read_only
    assert not store.save(Pacing(shown=(1_700_000_000.0,)))
    assert path.read_bytes() == newer


def test_the_pacing_file_lives_in_the_apps_data_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from moyena import config as app_config  # noqa: PLC0415

    monkeypatch.setattr(app_config, "default_data_dir", lambda: tmp_path / "moyena-data")
    assert PacingStore().path == tmp_path / "moyena-data" / "pacing.json"


def test_a_failing_save_never_stops_a_decision() -> None:
    pol = BehaviourPolicy(config(C))

    def broken() -> None:
        raise OSError("disk full")

    pol.on_pacing_change = broken
    assert drive(pol, 0.0, 241.0) == [0.0, 240.0]


# -- review item 13: a follow-up starts the gap ----------------------------------------


def test_a_follow_up_starts_the_gap_for_the_next_unsolicited_bubble() -> None:
    pol = BehaviourPolicy(config(B))
    talk = pol.start_conversation(0.0)
    assert talk is not None
    answer(pol, show(pol, talk, 0.0), Reply.REMIND_IN_A_BIT, 1.0)
    due = 1.0 + pol.config.remind_later
    follow = one(pol, due, [])
    assert follow.kind is DecisionKind.CONTEXT and follow.topic is Topic.FOLLOW_UP
    show(pol, follow, due)
    answer(pol, follow.request_id or 0, Reply.GOING_WELL, due + 2)
    gap = MODE_LIMITS[B].min_gap_seconds
    assert pol.gate_wait(due + 2) == pytest.approx(gap - 2)
    assert drive(pol, due + 3, due + gap - 1) == []
    assert drive(pol, due + gap, due + gap + 400)[0] == pytest.approx(due + gap, abs=1.0)


# -- review item 16: only long-overdue follow-ups are dropped -----------------------------


def test_a_follow_up_outlives_a_lock_and_a_short_sleep_but_not_four_hours() -> None:
    """It was dropped by any lock or sleep, and half an hour after it was due:
    the user asked for it and never heard of it again (tests/test_on_time.py
    has it on time)."""

    def asked() -> tuple[BehaviourPolicy, float]:
        pol = BehaviourPolicy(config(C))
        talk = pol.start_conversation(0.0)
        assert talk is not None
        answer(pol, show(pol, talk, 0.0), Reply.REMIND_IN_A_BIT, 1.0)
        pol.acknowledge(talk.request_id or 0, OC.COMPLETED, 5.0)
        return pol, 1.0 + pol.config.remind_later

    pol, due = asked()
    pol.note_sleep(100.0, 8 * HOUR)  # asleep all night (monotonic may not count it)
    assert one(pol, due + 5, []).topic is not Topic.FOLLOW_UP
    assert "follow_up" not in pol.cooldowns(due + 5)
    pol, due = asked()
    pol.note_sleep(100.0, 60.0)  # a minute the monotonic clock did not see
    assert one(pol, due - 61, []).topic is not Topic.FOLLOW_UP
    assert one(pol, due - 60, []).topic is Topic.FOLLOW_UP
    pol, due = asked()
    pol.decide(human(200.0, computer="locked"))
    assert one(pol, due + 5, []).topic is Topic.FOLLOW_UP
    pol, due = asked()
    late = due + pol.config.follow_up_window + 1
    assert one(pol, late, []).topic is not Topic.FOLLOW_UP


# -- review items 14, 15 and dialogue item 4: one shared break spacing ----------------


def _stretch_bubble(pol: BehaviourPolicy, t: float) -> int:
    """A LONG_STRETCH moment shown at ``t`` with a break-themed line."""
    d = one(pol, t, [moment(t, Moment.LONG_STRETCH)])
    assert d.kind is DecisionKind.CONTEXT and d.request_id is not None
    assert pol.break_mention_allowed(t)
    pol.note_break_mention(d.request_id)
    return show(pol, d, t)


def test_skip_on_a_break_offer_holds_break_themed_lines_for_an_hour() -> None:
    """Review item 14: no "Shall we take a mini break?" 340 s after a Skip."""
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=600.0))
    t = 0.0
    while True:
        d = pol.decide(human(t))
        if d.kind is DecisionKind.SUGGEST_BREAK:
            break
        t += 10.0
    rid = show(pol, d, t)
    answer(pol, rid, Reply.SKIP, t + 5)
    for later in (t + 340, t + 1800, t + 3599):
        assert not pol.break_mention_allowed(later)
    assert pol.break_mention_allowed(t + 5 + pol.config.dismiss_snooze)
    # The chooser then picks a curious line for the same moment.
    chooser = LineChooser(seed=3)
    for _ in range(40):
        line = chooser.choose(Topic.MOMENT_LONG_STRETCH, break_mentions=False)
        assert not line.break_themed


def test_not_now_on_a_break_themed_line_holds_break_offers_too() -> None:
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=900.0))
    rid = _stretch_bubble(pol, 600.0)
    answer(pol, rid, Reply.KEEP_GOING, 605.0)
    shown = drive(pol, 610.0, 600.0 + 3500.0, step=10.0, moments=False)
    assert shown == []  # the session offer at 900 s waits for the hold
    assert "dismissed" in pol.cooldowns(1000.0)


def test_one_break_mention_per_45_minutes_across_offers_and_lines() -> None:
    pol = BehaviourPolicy(config(C, session_reminder=True, session_limit=900.0))
    rid = _stretch_bubble(pol, 0.0)
    answer(pol, rid, Reply.SURE, 2.0)
    assert not pol.break_mention_allowed(10.0)
    assert "break_spacing" in pol.cooldowns(10.0)
    times: list[float] = []
    t = 10.0
    while t < 2800.0:
        d = pol.decide(human(t))
        if d.kind is DecisionKind.SUGGEST_BREAK:
            times.append(t)
            pol.acknowledge(show(pol, d, t), OC.COMPLETED, t + 45)
        t += 10.0
    assert times and times[0] >= pol.config.break_spacing  # not at 900 s


def test_break_offers_ignored_as_fatigue_comes_and_goes_do_not_repeat() -> None:
    """Review item 15: fatigue evidence coming and going for three hours and
    every offer left unanswered: at most two offers, never four."""
    pol = BehaviourPolicy(
        PolicyConfig(mode=C, startup_hold=False, session_reminder=False, frequency="off")
    )
    offers: list[float] = []
    t = 0.0
    while t < 3 * HOUR:
        start = t
        for step in range(0, 600, 10):  # ten minutes of elevated evidence
            now = start + step
            d = pol.decide(_fatigue(now, start))
            if d.kind is DecisionKind.SUGGEST_BREAK:
                offers.append(now)
                rid = show(pol, d, now)
                pol.acknowledge(rid, OC.COMPLETED, now + 45)  # ignored
        t = start + 600
        pol.decide(_fatigue(t, t, elevated=False))
        t += 300
    assert 1 <= len(offers) <= 2, offers


def test_break_mentions_follow_the_break_reminder_switch() -> None:
    pol = BehaviourPolicy(config(C, session_reminder=False))
    assert not pol.break_mention_allowed(0.0)
    pol.set_session_reminder(True)
    assert pol.break_mention_allowed(0.0)


# -- review item 19: pause ignores are weak evidence ---------------------------------


@pytest.mark.parametrize("which", [Moment.PAUSE_AFTER_STRETCH, Moment.SHORT_PAUSE])
def test_unanswered_pause_bubbles_never_hold_the_topic(which: Moment) -> None:
    pol = BehaviourPolicy(config(C))
    topic = MOMENT_TOPIC[which]
    for i in range(4):
        t = i * 400.0
        d = one(pol, t, [moment(t, which)], EDITOR, activity="idle")
        assert d.kind is DecisionKind.CONTEXT and d.topic is topic, (i, d.reason, d.suppressed)
        pol.acknowledge(show(pol, d, t), OC.COMPLETED, t + 30)
    assert pol.topic_held(topic, 1700.0) == 0
    # An explicit "Not now", twice, still does.
    for i in range(2):
        t = 2000.0 + i * 400.0
        d = one(pol, t, [moment(t, which)], EDITOR, activity="idle")
        answer(pol, show(pol, d, t), Reply.NOT_NOW, t + 2)
    assert pol.topic_held(topic, 2900.0) > 0


# -- Moment.SHORT_PAUSE ----------------------------------------------------------------


@pytest.mark.parametrize("activity", ["active", "idle"])
def test_a_short_pause_is_asked_about_whether_or_not_input_has_turned_idle(
    activity: str,
) -> None:
    pol = BehaviourPolicy(config(C))
    d = one(pol, 0.0, [moment(0.0, Moment.SHORT_PAUSE)], EDITOR, activity=activity)
    assert d.kind is DecisionKind.CONTEXT and d.topic is Topic.MOMENT_SHORT_PAUSE
    rid = show(pol, d, 0.0)
    ctx = pol.speech_context(rid)
    assert ctx is not None and ctx.app == EDITOR  # the line may name the app
    line = CATALOGUE[Topic.MOMENT_SHORT_PAUSE][0]
    assert pol.offerable(rid, line.replies) == (
        Reply.JUST_THINKING,
        Reply.ON_A_BREAK,
        Reply.NOT_NOW,
    )


def test_the_long_pause_is_still_only_said_while_idle() -> None:
    pol = BehaviourPolicy(config(C))
    assert not one(pol, 0.0, [moment(0.0, Moment.PAUSE_AFTER_STRETCH)]).proactive
    d = one(pol, 1.0, [moment(1.0, Moment.PAUSE_AFTER_STRETCH)], EDITOR, activity="idle")
    assert d.topic is Topic.MOMENT_PAUSE


def test_a_click_during_a_short_pause_talks_about_the_pause() -> None:
    pol = BehaviourPolicy(config(C))
    pol.set_context(0.0, (moment(0.0, Moment.SHORT_PAUSE, at_breakpoint=False),), EDITOR)
    pol.decide(human(0.0))
    d = pol.start_conversation(1.0)
    assert d is not None and d.topic is Topic.CHAT_PAUSE


# -- dialogue item 2: one way out, answers first ---------------------------------------


def test_a_moment_offers_its_answers_and_one_way_to_silence_her() -> None:
    pol = BehaviourPolicy(config(C))
    rid = show(pol, one(pol, 0.0, [moment(0.0)]), 0.0)
    how = (Reply.GOING_WELL, Reply.SO_SO, Reply.NOT_NOW)
    line = next(x for x in CATALOGUE[Topic.MOMENT_SETTLED] if x.replies == how)
    assert pol.offerable(rid, line.replies) == how
    # Turned down once: the same place now offers the lasting way, only one.
    answer(pol, rid, Reply.NOT_NOW, 1.0)
    rid2 = show(pol, one(pol, 400.0, [moment(400.0)]), 400.0)
    shown = pol.offerable(rid2, line.replies)
    assert shown == (Reply.GOING_WELL, Reply.SO_SO, Reply.QUIET_HERE)
    assert sum(r in SILENCERS for r in shown) == 1
    # No app to make quiet: quiet for a while instead, still only one.
    answer(pol, rid2, Reply.NOT_NOW, 401.0)
    rid3 = show(pol, one(pol, 9000.0, [moment(9000.0, app=None)], None), 9000.0)
    shown = pol.offerable(rid3, line.replies)
    assert shown == (Reply.GOING_WELL, Reply.SO_SO, Reply.DONT_DISTURB)
