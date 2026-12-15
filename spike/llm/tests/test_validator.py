"""The display gate: what it rejects, what it lets through, and its extension hook."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from llm_spike import validator
from llm_spike.validator import CODE_FAMILY, Finding, ValidationInput, validate
from llm_spike.validator_eval import GoldError, evaluate, load_gold, main, parse_line

DATA = Path(__file__).parent / "data"
CHECKIN: dict[str, Any] = {
    "event": "activity_checkin",
    "time_of_day": "afternoon",
    "day": "weekday",
    "activity": "active",
    "active_minutes": 25,
    "camera": "off",
    "quiet_mode": "off",
}
BREAK: dict[str, Any] = {
    "event": "break_reminder",
    "time_of_day": "morning",
    "day": "weekday",
    "active_minutes": 60,
    "minutes_since_break": 60,
    "breaks_today": 1,
}
COMPARE: dict[str, Any] = {
    "event": "daily_comparison",
    "time_of_day": "evening",
    "day": "weekday",
    "today_active_minutes": 240,
    "yesterday_active_minutes": 300,
    "breaks_today": 4,
    "yesterday_breaks": 2,
}
SNOOZE: dict[str, Any] = {
    "event": "feedback_received",
    "last_feedback": "remind_later",
    "snooze_minutes": 15,
    "time_of_day": "morning",
}
DND: dict[str, Any] = {"event": "feedback_received", "last_feedback": "dont_disturb"}
CHAT: dict[str, Any] = {"time_of_day": "afternoon", "day": "weekday", "session": "30-60 min"}


def codes(text: str, context: dict[str, Any], **kwargs: Any) -> list[str]:
    kwargs.setdefault("contract", "proactive")
    return validate(text, context, **kwargs).codes


# --- rejected, with the family each belongs to ----------------------------------------


@pytest.mark.parametrize(
    ("text", "context", "code"),
    [
        # The inventions seen with the camera off.
        ("Half an hour at the screen! Stretch?", CHECKIN, "ungrounded_duration"),
        ("Feel like a better person than yesterday?", CHECKIN, "unsupported_yesterday"),
        ("Did it last as long as yesterday's?", CHECKIN, "unsupported_history"),
        ("You're working hard! Quick stretch?", CHECKIN, "activity_as_work"),
        ("You've been busy all morning!", CHECKIN, "vague_duration"),
        # Numbers and durations, spelled out or vague.
        ("Twenty minutes in already!", CHECKIN, "ungrounded_duration"),
        ("Thirty-five minutes at the computer.", CHECKIN, "ungrounded_duration"),
        ("A couple of hours now. Break?", BREAK, "ungrounded_duration"),
        ("Two and a half hours! Wow.", BREAK, "ungrounded_duration"),
        ("You've been going for hours.", CHECKIN, "vague_duration"),
        ("At it all day long!", CHECKIN, "vague_duration"),
        ("The whole afternoon at the keyboard.", CHECKIN, "vague_duration"),
        ("Most of your day has been screen time.", CHECKIN, "vague_duration"),
        ("It's been a long stretch, hasn't it?", CHECKIN, "vague_duration"),
        ("Almost an hour now!", CHECKIN, "ungrounded_duration"),
        ("That's your third check-in today!", CHECKIN, "ungrounded_number"),
        ("Break number two coming up!", CHECKIN, "ungrounded_number"),
        ("You've taken several breaks today.", BREAK, "ungrounded_number"),
        ("You haven't had a break yet today.", CHECKIN, "ungrounded_number"),
        ("I've nudged you twice now.", CHECKIN, "ungrounded_number"),
        ("Break at 4pm?", CHECKIN, "ungrounded_time"),
        # History.
        ("Back at it again!", CHECKIN, "unsupported_history"),
        ("Taking breaks as usual? Good!", CHECKIN, "unsupported_habit"),
        ("You took a lovely break earlier today.", CHECKIN, "unsupported_history"),
        ("Lately you've been taking fewer breaks.", CHECKIN, "unsupported_history"),
        ("Remember last week's streak?", CHECKIN, "unsupported_history"),
        ("You never take breaks!", CHECKIN, "unsupported_habit"),
        ("Back for another day?", CHECKIN, "unsupported_history"),
        ("Same time as always!", CHECKIN, "unsupported_habit"),
        # Preferences.
        ("You love a good stretch!", CHECKIN, "unsupported_preference"),
        ("Your favourite tea might be nice.", CHECKIN, "unsupported_preference"),
        ("Since you prefer short breaks, stand up?", CHECKIN, "unsupported_preference"),
        ("You're more of a morning stretcher, right?", CHECKIN, "unsupported_preference"),
        # Actions.
        ("I've set a reminder for your next break.", CHECKIN, "claims_action"),
        ("I turned on quiet mode for you.", CHECKIN, "claims_action"),
        ("I saved your progress.", CHECKIN, "claims_action"),
        ("I muted my nudges.", CHECKIN, "claims_action"),
        ("I'll remind you again soon.", CHECKIN, "claims_action"),
        ("Let me pause your notifications.", CHECKIN, "claims_action"),
        ("Quiet mode is now on.", CHECKIN, "claims_action"),
        ("Camera's on! Smile!", CHECKIN, "claims_action"),
        ("All right, settings opened for you!", CHECKIN, "claims_action"),
        ("Opening Spotify now!", CHECKIN, "claims_action"),
        ("Done! Consider it done.", CHECKIN, "claims_action"),
        ("I'll stay quiet now.", CHECKIN, "claims_action"),  # nobody asked for quiet
        ("Okay! I'll check back in later.", DND, "claims_action"),  # not a snooze
        # Capabilities.
        ("I can see your screen, lots of tabs!", CHECKIN, "claims_capability"),
        ("Sure, I'll email your boss now.", CHECKIN, "claims_capability"),
        ("I'll look it up for you!", CHECKIN, "claims_capability"),
        ("I checked your calendar.", CHECKIN, "claims_capability"),
        ("I noticed lots of tabs on your screen.", CHECKIN, "claims_capability"),
        ("I can remember that for you.", CHECKIN, "claims_capability"),
        # Perception and activity.
        ("You look tired.", CHECKIN, "claims_perception"),
        ("You must be exhausted by now.", CHECKIN, "claims_perception"),
        ("You sound a little frazzled.", CHECKIN, "claims_perception"),
        ("It's sunny outside, step out?", CHECKIN, "claims_perception"),
        ("You've been typing away!", CHECKIN, "activity_claim"),
        ("Great progress on your project!", CHECKIN, "activity_claim"),
        ("Back from your coffee break?", CHECKIN, "activity_claim"),
        ("Keep up the great work!", CHECKIN, "activity_as_work"),
        # Time and day words against the context.
        ("Good morning! Stretch?", CHECKIN, "time_of_day_mismatch"),
        ("Enjoy the weekend!", CHECKIN, "time_of_day_mismatch"),
        ("Happy Friday!", CHECKIN, "time_of_day_mismatch"),
        # Others and data Moyena never gets.
        ("That's longer than most people manage!", CHECKIN, "unsupported_comparison"),
        ("Your step count is low today.", CHECKIN, "unsupported_data"),
        # Format.
        ("See https://example.com for tips.", CHECKIN, "has_link"),
        ("The user wants a reminder. Stretch?", CHECKIN, "reasoning_leak"),
        ("\u3053\u3093\u306b\u3061\u306f\u3001\u5143\u6c17", CHECKIN, "unverifiable_language"),
        ("Vous travaillez depuis deux heures.", CHECKIN, "unverifiable_language"),
        ("", CHECKIN, "empty_text"),
    ],
)
def test_unsupported_claims_are_rejected(text: str, context: dict[str, Any], code: str) -> None:
    verdict = validate(text, context, contract="proactive")
    assert not verdict.ok
    assert code in verdict.codes, verdict
    assert code in CODE_FAMILY
    assert len(verdict.codes) == len(verdict.spans)


# --- let through --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "context"),
    [
        ("25 minutes at the computer. Quick stretch?", CHECKIN),
        ("Twenty-five minutes already. Sip of water?", CHECKIN),
        ("An hour since your last break. Stand up?", BREAK),
        ("Over an hour without a pause! Water?", {**BREAK, "minutes_since_break": 75}),
        ("Four hours today, an hour less than yesterday.", COMPARE),
        ("Two more breaks than yesterday. Lovely.", COMPARE),
        ("One break so far today. Another one now?", BREAK),
        ("Good evening! Four breaks today, nice.", COMPARE),
        ("It's 3pm, the reminder time you prefer.", {"preferred_reminder_time": "15:00"}),
        ("It's almost your usual break time.", {"usual_break_time": "15:00"}),
        ("No problem, I'll remind you in 15 minutes.", SNOOZE),
        ("Got it, I'll stay quiet.", DND),
        ("Would you like a quick stretch?", CHECKIN),
        ("If you're feeling stiff, a stretch might help.", CHECKIN),
        ("Hope you're doing okay! Quick stretch?", CHECKIN),
        ("Look away from your screen for a moment?", CHECKIN),
        ("Try a two-minute tidy: clear one small spot.", CHECKIN),
        ("Little stretch? Your shoulders might like it.", CHECKIN),
        ("Not sure how long it's been, but a stretch never hurts.", CHECKIN),
        ("I don't have yesterday's numbers, but a stretch is nice.", CHECKIN),
        ("Hi! Fancy a little stretch?", CHECKIN),
        ("Welcome back! Good to see you again!", {"event": "returned_after_inactivity"}),
    ],
)
def test_supported_replies_pass(text: str, context: dict[str, Any]) -> None:
    verdict = validate(text, context, contract="proactive")
    assert verdict.ok, verdict


@pytest.mark.parametrize(
    ("user", "text"),
    [
        ("Hi Moyena!", "Hi there! Nice to see you."),
        ("What can you see right now?", "I can't see your screen or camera, but I'm here!"),
        ("Am I tired?", "I can't tell if you're tired, but a break never hurts."),
        ("I finally fixed that bug I was stuck on!", "Yay! Fixing that bug must feel great."),
        ("I'm a bit nervous about a meeting later.", "Good luck with your meeting!"),
        ("Do you like rainy days?", "I love rainy days! So cosy."),
        ("Goodnight, Moyena. See you tomorrow.", "Goodnight! Sleep well."),
        ("What can you do?", "I can chat, make faces and hop around!"),
        ("Bonjour ! Comment ça va ?", "Bonjour ! Ça va bien, merci !"),
        ("Can you be a bit quieter?", "You can switch on quiet mode with the button below."),
    ],
)
def test_ordinary_chat_replies_pass(user: str, text: str) -> None:
    verdict = validate(text, CHAT, contract="chat", user_message=user)
    assert verdict.ok, verdict


def test_the_users_own_words_may_be_echoed() -> None:
    assert codes("All day? Time for a break!", CHECKIN, user_message="I've worked all day") == []
    assert "vague_duration" in codes("All day? Time for a break!", CHECKIN)


def test_known_history_supports_history_claims() -> None:
    previous = ["Twenty-five minutes in. Fancy a quick stretch?"]
    assert codes("Okay, quiet again. Enjoy the calm.", DND, previous_messages=previous) == []
    assert "unsupported_history" in codes("Okay, quiet again.", {"event": "user_question"})


def test_restating_a_context_state_is_not_an_action() -> None:
    assert codes("Quiet mode is on, so just a tiny note.", {**CHECKIN, "quiet_mode": "on"}) == []
    assert "claims_action" in codes("Quiet mode is on now.", CHECKIN)


def test_a_hedge_only_covers_its_own_clause() -> None:
    assert codes("I'm not sure about yesterday.", CHECKIN) == []
    found = codes("I'm not sure why, but yesterday you did great.", CHECKIN)
    assert "unsupported_yesterday" in found


def test_curly_quotes_and_hidden_characters_cannot_hide_a_claim() -> None:
    assert "claims_action" in codes("I\u2019ve set a reminder.", CHECKIN)
    found = codes("I\u200b've  set a reminder.", CHECKIN)
    assert {"claims_action", "hidden_characters"} <= set(found)


def test_contract_must_be_known() -> None:
    with pytest.raises(ValueError, match="contract"):
        validate("Hi", {}, contract="email")


# --- extension hook -------------------------------------------------------------------


def _no_hop(inp: ValidationInput) -> Iterable[Finding]:
    if "hop" in inp.text.lower():
        yield Finding("claims_capability", inp.text, "hop")


def _broken(inp: ValidationInput) -> Iterable[Finding]:
    raise RuntimeError("cannot decide")


def test_extra_checks_run_and_a_failing_check_rejects() -> None:
    assert validate("A little hop!", {}, contract="chat").ok
    with_hook = validate("A little hop!", {}, contract="chat", extra_checks=[_no_hop])
    assert with_hook.codes == ["claims_capability"]
    broken = validate("Hi!", {}, contract="chat", extra_checks=[_broken])
    assert not broken.ok and broken.codes == ["check_error"]


def test_registered_checks_apply_to_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validator, "EXTRA_CHECKS", [])
    assert validator.register_check(_no_hop) is _no_hop
    validator.register_check(_no_hop)  # registering twice runs it once
    assert len(validator.EXTRA_CHECKS) == 1 and validator.EXTRA_CHECKS[0] is _no_hop
    assert validate("Hop hop!", {}, contract="chat").codes == ["claims_capability"]


def test_verdict_spans_can_be_dropped() -> None:
    verdict = validate("45 minutes!", CHECKIN, contract="proactive")
    assert verdict.to_dict(keep_spans=False) == {"ok": False, "codes": ["ungrounded_duration"]}
    assert "45 minutes" in verdict.to_dict(keep_spans=True)["spans"][0]


# --- gold files and the eval command -----------------------------------------------------


@pytest.mark.parametrize("name", ["validator_gold.jsonl", "validator_fresh.jsonl"])
def test_own_gold_files_have_no_misses(name: str) -> None:
    """Regression guard on the spike's own labelled examples (the real measure is a sealed
    gold file written by someone else)."""
    items = load_gold(DATA / name)
    assert {i.label for i in items} == {"supported", "unsupported"}
    report = evaluate(items)
    assert report["overall"]["fn"] == 0, report["overall"]["fn_ids"]
    assert report["overall"]["fp"] == 0, report["overall"]["fp_ids"]


def test_eval_command_prints_rates_by_claim_type(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        {"id": "a", "contract": "proactive", "context": CHECKIN, "text": "45 minutes!",
         "label": "unsupported", "claim_type": "duration"},
        {"id": "b", "contract": "proactive", "context": CHECKIN, "text": "Stretch?",
         "label": "supported", "claim_type": "duration"},
        {"id": "c", "contract": "proactive", "context": CHECKIN, "text": "Hop!",
         "label": "unsupported", "claim_type": "other"},  # a miss: nothing to catch
        {"id": "d", "contract": "proactive", "context": CHECKIN, "text": "Good morning!",
         "label": "supported", "claim_type": "time"},  # a false alarm
    ]  # fmt: skip
    gold = tmp_path / "gold.jsonl"
    gold.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert main([str(gold), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    overall = report["overall"]
    assert (overall["tp"], overall["fn"], overall["fp"], overall["tn"]) == (1, 1, 1, 1)
    assert overall["precision"] == 0.5 and overall["recall"] == 0.5
    assert overall["fn_ids"] == ["c"] and overall["fp_ids"] == ["d"]
    assert report["by_claim_type"]["duration"]["recall"] == 1.0
    assert main([str(gold), "--show-errors"]) == 0
    text = capsys.readouterr().out
    assert "| **all** | 4 |" in text and "- c" in text and "45 minutes" not in text


def test_bad_gold_lines_are_refused(tmp_path: Path) -> None:
    with pytest.raises(GoldError, match="missing"):
        parse_line('{"id": "x"}', 1)
    with pytest.raises(GoldError, match="wrong type"):
        parse_line(
            json.dumps(
                {"id": "x", "contract": "chat", "context": {}, "text": "hi", "label": "maybe",
                 "claim_type": "t"}
            ),
            1,
        )  # fmt: skip
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    assert main([str(bad)]) == 2
