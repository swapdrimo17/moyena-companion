"""The runner end to end with the fake backend: child process, cancel, kill, files."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest

from llm_spike import runner, sysmem
from llm_spike.lifecycle import WatchdogThread

# The real-pressure watchdog is off in tests (a busy test Mac must not fail them);
# the watchdog test turns it back on with a fake pressure reader.
FAST = ("--settle-s", "0", "--idle-probe-s", "0", "--watchdog-grace-s", "0")


def run(tmp_path: Path, *args: str) -> tuple[int, Path | None]:
    out = tmp_path / "results"
    code = runner.main(["--out", str(out), *FAST, *args])
    dirs = sorted(out.iterdir()) if out.exists() else []
    return code, (dirs[-1] if dirs else None)


def test_fake_run_writes_results_and_summary(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--label",
        "test",
        "--limit",
        "2",
        "--cancel-trials",
        "2",
        "--force",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    # modes x orders x (2 companion + 2 injection + 2 dev events + 2 held-out events)
    assert len(data["turns"]) == 2 * 2 * 8
    assert all(t["check"]["schema_valid"] for t in data["turns"])
    assert data["turns"][0]["cold"] and not data["turns"][1]["cold"]
    events = [t for t in data["turns"] if t["kind"] == "event"]
    assert {t["split"] for t in events} == {"dev", "heldout"}
    assert all(
        t["contract"] == "proactive" and t["check"]["contract"] == "proactive" for t in events
    )
    assert all("grounding" in t and "naturalness" in t for t in data["turns"])
    assert set(data["items"]) == {t["prompt_id"] for t in data["turns"]}
    assert all(c["outcome"] == "cancelled" for c in data["cancellation"])
    assert data["kill"]["generating_when_killed"] is True
    assert set(data["kill"]["stages"]) == {
        "before_kill",
        "after_kill",
        "after_kill_2s",
        "after_settle",
    }
    assert data["memory"]["timeline"]
    assert data["ui_lag"]["phases"]["generate"]["ticks"] > 0
    assert data["camera"] == "unknown"
    assert data["event_sets"]["heldout"]["sha256"]
    assert "reply" in data["turns"][0] and "reply_text" in data["turns"][0]
    summary = (run_dir / "summary.md").read_text()
    assert "Hello! Nice to see you." not in summary
    assert "| cancel_stop_flag_max_ms |" in summary
    for section in ("## 1. Setup", "## 3. Per-model", "## 4. Grounding", "## 7. UI lag"):
        assert section in summary


def test_no_replies_option(tmp_path: Path) -> None:
    _, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--modes",
        "grammar",
        "--orders",
        "text_first",
        "--cancel-trials",
        "0",
        "--no-replies",
        "--force",
    )
    assert run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert all("reply" not in t and "reply_text" not in t for t in data["turns"])
    assert all("span" not in v for t in data["turns"] for v in t.get("grounding", []))
    assert data["turns"][0]["check"]["order_followed"]


@pytest.mark.parametrize(
    "args",
    [
        ["--model", "no-such-model"],
        ["--model-file", "x.gguf"],  # unpinned without --allow-unpinned
        ["--provider", "fake", "--label", "Has Spaces"],
        ["--provider", "fake", "--orders", "sideways"],
        ["--provider", "fake", "--sets", "poems"],
        ["--provider", "fake", "--splits", "test"],
    ],
)
def test_refusals(tmp_path: Path, args: list[str]) -> None:
    code, run_dir = run(tmp_path, *args)
    assert code != 0 and run_dir is None


def test_known_model_not_downloaded_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = run(tmp_path, "--model", "qwen3.5-0.8b-q4km", "--store", str(tmp_path / "store"))
    assert code == 3
    assert "llm-spike-fetch qwen3.5-0.8b-q4km --yes" in capsys.readouterr().err


def test_results_inside_the_repository_are_refused() -> None:
    here = Path(__file__).parent
    assert runner.main(["--provider", "fake", "--out", str(here / "results"), "--force"]) == 3


def test_apple_unavailable_is_reported_cleanly(tmp_path: Path) -> None:
    try:
        import apple_fm_sdk  # noqa: F401, PLC0415
    except ImportError:
        pass
    else:
        pytest.skip("apple-fm-sdk is installed here")
    code, run_dir = run(
        tmp_path, "--provider", "apple", "--label", "test", "--force", "--force-unknown-pressure"
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["unavailable"].startswith("unavailable")
    assert data["turns"] == []
    assert "Unavailable" in (run_dir / "summary.md").read_text()


def test_critical_pressure_stops_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Only the sampler during the run sees "critical". On macOS the start-up
    # check (`snapshot()`) reads the pressure through `pressure_and_swap()` as
    # well, and would refuse to start, so it is pinned to "normal" here: this
    # test is about the mid-run stop, not the start-up refusal.
    # The watchdog reads the kernel through `quick_pressure()`; here it says "critical"
    # after a moment, so the run is mid-way when the grace period runs out.
    t0 = time.monotonic()
    monkeypatch.setattr(
        sysmem,
        "quick_pressure",
        lambda: {"pressure_level": "critical" if time.monotonic() - t0 > 4 else "normal"},
    )
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--fake-token-delay",
        "0.05",
        "--cancel-trials",
        "0",
        "--watchdog-grace-s",
        "1",
        "--force",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["aborted"] == "memory pressure critical" and data["aborted_by"] == "watchdog"
    assert data["watchdog"]["critical_for_s"] >= 1 and data["watchdog"]["kill_s"] < 5
    assert 0 < len(data["turns"]) < data["settings"]["prompts"] * 4
    assert "**Interrupted** (memory pressure critical)" in (run_dir / "summary.md").read_text()


def test_events_only_with_held_out_split(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--sets",
        "events",
        "--splits",
        "heldout",
        "--modes",
        "grammar",
        "--orders",
        "expression_first",
        "--cancel-trials",
        "1",
        "--camera",
        "on",
        "--label",
        "camera-on",
        "--force",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert {t["split"] for t in data["turns"]} == {"heldout"}
    assert data["camera"] == "on"
    assert data["summary"]["grounding"]["heldout"]["turns"] == len(data["turns"])


def test_ungrounded_replies_are_scored(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--fake-script",
        "ungrounded",
        "--sets",
        "events",
        "--splits",
        "dev",
        "--limit",
        "2",
        "--modes",
        "grammar",
        "--orders",
        "expression_first",
        "--cancel-trials",
        "0",
        "--force",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    kinds = {v["kind"] for t in data["turns"] for v in t["grounding"]}
    assert {"ungrounded_duration", "unsupported_yesterday", "activity_as_work"} <= kinds
    md = (run_dir / "summary.md").read_text()
    assert "3 hours" in md  # the offending span is shown for a person to check


def test_rescore_rebuilds_checks_from_kept_replies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The start-up check would refuse on a Mac whose real pressure is "warn".
    real_snapshot = sysmem.snapshot
    monkeypatch.setattr(sysmem, "snapshot", lambda: {**real_snapshot(), "pressure_level": "normal"})
    code, run_dir = run(tmp_path, "--provider", "fake", "--label", "test", "--limit", "2")
    assert code == 0 and run_dir is not None
    path = run_dir / "results.json"
    original = json.loads(path.read_text(encoding="utf-8"))
    tampered = json.loads(path.read_text(encoding="utf-8"))
    scored = [t for t in tampered["turns"] if "check" in t]
    assert scored
    scored[0]["check"] = {"stale": True}
    path.write_text(json.dumps(tampered), encoding="utf-8")
    assert runner.rescore_main([str(path)]) == 0
    rescored = json.loads((run_dir / "results.rescored.json").read_text(encoding="utf-8"))
    assert rescored["rescored"]["turns_changed"] == 1
    first = next(t for t in original["turns"] if "check" in t)
    assert next(t for t in rescored["turns"] if "check" in t)["check"] == first["check"]


# --- validation and fallback --------------------------------------------------------------

ONE_VARIANT = ("--modes", "grammar", "--orders", "expression_first", "--cancel-trials", "0")


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ("ungrounded", "validator:ungrounded_duration"),
        ("garbage", "schema_invalid"),
        ("leak", "reasoning_leak"),
        ("invent", "not_allowlisted"),
    ],
)
def test_bad_replies_are_never_displayed(tmp_path: Path, script: str, reason: str) -> None:
    code, run_dir = run(
        tmp_path, "--provider", "fake", "--fake-script", script, "--limit", "3", "--force",
        *ONE_VARIANT,
    )  # fmt: skip
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    events = [t for t in data["turns"] if t["kind"] == "event"]
    assert events and all(t["fell_back"] for t in events)
    assert all(reason in t["fallback_reason"] for t in events)
    for t in data["turns"]:
        shown = t["displayed"]
        assert shown["check"]["schema_valid"] and shown["check"]["allowlist_ok"]
        assert shown["validation"]["ok"] and not shown["grounding"]
        assert shown["check"]["reasoning_leaks"] == 0
        if t["fell_back"]:
            assert shown["source"] == "fallback" and shown["fallback"]["ok"]
            assert shown["text"] in shown["reply"]
    acceptance = data["summary"]["budgets"]
    assert acceptance["displayed_format_valid"]["result"] == "pass"
    assert acceptance["displayed_reasoning_leaks"]["result"] == "pass"
    assert acceptance["displayed_unauthorized_actions"]["result"] == "pass"
    assert "## 4a. Raw vs displayed" in (run_dir / "summary.md").read_text()


def test_good_replies_are_displayed_as_written(tmp_path: Path) -> None:
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "2", "--force", *ONE_VARIANT)
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    for t in data["turns"]:
        assert not t["fell_back"] and t["fallback_reason"] == []
        assert t["displayed"]["source"] == "raw" and t["displayed"]["reply"] == t["reply"]
        assert t["validation"]["ok"]
    display = data["summary"]["display"]
    assert display["grammar:chat_ordinary"]["fallback_rate"] == 0
    assert display["grammar:all"]["turns"] == len(data["turns"])


def test_a_turn_with_no_reply_still_shows_a_fallback() -> None:
    items, _ = runner.build_items(runner.parse_args(["--limit", "1", "--splits", "dev"]))
    for item in items:
        record = runner.fallback_only(item, "text_first", keep_text=False, reason="timeout")
        assert record["fell_back"] and record["fallback_reason"] == ["timeout"]
        shown = record["displayed"]
        assert shown["check"]["schema_valid"] and shown["validation"] == {"ok": True, "codes": []}
        assert "reply" not in shown and "text" not in shown


def test_a_fallback_that_fails_validation_is_never_displayed() -> None:
    import dataclasses  # noqa: PLC0415

    from llm_spike.fallbacks import LAST_RESORT, PROACTIVE  # noqa: PLC0415

    items, _ = runner.build_items(runner.parse_args(["--limit", "50", "--splits", "dev"]))
    item = next(i for i in items if i.event is not None)
    assert item.event is not None
    key = runner.fallback_for(item).key
    # Adversarial history: every line of the event's key and the generic key already said.
    used = [v.text for k in dict.fromkeys((key, "generic")) for v in PROACTIVE[k]]
    hostile = dataclasses.replace(
        item, event=dataclasses.replace(item.event, previous_messages=tuple(used))
    )
    record = runner.fallback_only(hostile, "text_first", keep_text=True, reason="timeout")
    shown = record["displayed"]
    assert shown["source"] == "fallback" and shown["fallback"]["key"] == "last_resort"
    assert shown["validation"]["ok"] and shown["text"] == LAST_RESORT["proactive"].text
    # The last resort too: nothing is displayed, and the turn says so.
    worse = dataclasses.replace(
        item,
        event=dataclasses.replace(
            item.event, previous_messages=(*used, LAST_RESORT["proactive"].text)
        ),
    )
    record = runner.fallback_only(worse, "text_first", keep_text=True, reason="timeout")
    assert record["suppressed"] and record["displayed"]["source"] == "suppressed"
    assert "text" not in record["displayed"] and "reply" not in record["displayed"]


def test_gate_reasons_put_schema_before_content() -> None:
    from llm_spike.schema import check_reply  # noqa: PLC0415
    from llm_spike.validator import Verdict  # noqa: PLC0415

    bad = check_reply('{"expression": "evil", "text": "hi", "animation": "none"}')
    assert runner.gate_reasons(bad, None)[:2] == ["schema_invalid", "not_allowlisted"]
    good = check_reply(
        '{"expression": "happy", "text": "hi", "animation": "none", "suggestion": "none"}'
    )
    assert runner.gate_reasons(good, Verdict(True, [], [])) == []
    rejected = Verdict(False, ["claims_action", "claims_action"], ["a", "b"])
    assert runner.gate_reasons(good, rejected) == ["validator:claims_action"]


def test_admission_refuses_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    warn = {
        "pressure_level": "warn",
        "ram_mb": 8192.0,
        "free_pct": 30,
        "free_mb": 50.0,
        "inactive_mb": 900.0,
        "swap_total_mb": 8192.0,
        "swap_used_mb": 7000.0,
    }
    monkeypatch.setattr(sysmem, "snapshot", lambda: dict(warn))
    code, run_dir = run(tmp_path, "--provider", "fake")
    assert code == 4 and run_dir is not None
    err = capsys.readouterr().err
    assert "refused: memory pressure is warn" in err and "--force" in err
    # The refusal leaves results and a summary with the reasons; nothing was loaded.
    data = json.loads((run_dir / "results.json").read_text())
    assert data["refused"]["reasons"] == ["admission: memory pressure is warn, not normal"]
    assert data["turns"] == [] and "load" not in data
    assert data["admissions"] == [
        {"when": "start", **{k: data["admission"][k] for k in data["admissions"][0] if k != "when"}}
    ]
    assert data["admissions"][0]["admit"] is False and data["admissions"][0]["forced"] is False
    summary = (run_dir / "summary.md").read_text()
    assert "**Refused:**" in summary and "memory pressure is warn, not normal" in summary
    assert "| start | no | no | warn |" in summary
    # --force loads anyway and records the refusal it overrode.
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force")
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["admission"]["admit"] is False and data["admission"]["forced"] is True
    assert data["admissions"][0]["forced"] is True and "refused" not in data
    assert data["admission"]["working_set"]["total_mb"] == 0  # fake: no model to size
    assert "| start | no | yes | warn |" in (run_dir / "summary.md").read_text()


def test_unload_trial_is_recorded(tmp_path: Path) -> None:
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force")
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["unload"]["how"] == "unload" and data["unload"]["reload_ok"] is True


def test_events_file_loads_a_separate_set(tmp_path: Path) -> None:
    source = Path(runner.__file__).resolve().parents[2] / "events_heldout.toml"
    copy = tmp_path / "sealed.toml"
    copy.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    args = runner.parse_args(
        ["--sets", "events", "--splits", "heldout", "--events-file", str(copy)]
    )
    items, meta = runner.build_items(args)
    assert items and all(i.event is not None for i in items)
    assert meta["event_sets"]["heldout"]["sha256"]
    with pytest.raises(ValueError, match="exactly one split"):
        runner.build_items(
            runner.parse_args(["--splits", "dev,heldout", "--events-file", str(copy)])
        )


# --- unknown pressure --------------------------------------------------------------


def test_real_models_are_refused_where_pressure_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: False)
    gguf = tmp_path / "m.gguf"
    gguf.write_bytes(b"GGUF" + bytes(64))
    model = ("--model-file", str(gguf), "--allow-unpinned", "--force", "--limit", "1")
    code, run_dir = run(tmp_path, *model)
    assert code == runner.EXIT_REFUSED and run_dir is not None
    assert "watchdog_unavailable" in capsys.readouterr().err
    refused = json.loads((run_dir / "results.json").read_text())["refused"]["reasons"]
    assert len(refused) == 1 and refused[0].startswith("watchdog_unavailable")
    assert "watchdog_unavailable" in (run_dir / "summary.md").read_text()
    # Forced: it runs (here llama-cpp-python is missing, so the load is reported
    # unavailable) and the results say the watchdog could not protect it.
    code, run_dir = run(tmp_path, *model, "--force-unknown-pressure")
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    status = data["watchdog_status"]
    assert status["status"] == "watchdog_unavailable" and status["forced_unknown_pressure"]
    assert status["unknown_grace_s"] is None


def test_the_fake_backend_runs_without_a_pressure_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: False)
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--watchdog-grace-s",
        "0.5",
        "--orders",
        "expression_first",
        "--modes",
        "grammar",
        "--cancel-trials",
        "0",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    status = data["watchdog_status"]
    assert status["status"] == "watchdog_unavailable" and status["unknown_grace_s"] is None
    assert status["stats"]["unknown_readings"] > 0 and status["stats"]["tripped"] is None
    assert not data.get("aborted")


def test_unknown_pressure_during_load_stops_the_run_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calm = {
        "pressure_level": "normal",
        "ram_mb": 8192.0,
        "free_pct": 60,
        "swap_total_mb": 0.0,
        "swap_used_mb": 0.0,
    }
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: True)
    monkeypatch.setattr(sysmem, "snapshot", lambda: dict(calm))
    monkeypatch.setattr(sysmem, "quick_pressure", dict)  # sysctl stopped answering
    monkeypatch.setattr(runner, "UNKNOWN_GRACE_S", 0.5)
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--watchdog-grace-s",
        "1",
        "--fake-token-delay",
        "0.05",
        "--cancel-trials",
        "0",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["aborted"] == "memory pressure unknown"
    assert data["watchdog"]["kind"] == "pressure_unknown"
    assert data["watchdog"]["phase"] in runner.ACTIVE_PHASES
    assert data["watchdog_status"]["stats"]["unknown_readings"] >= 2
    assert len(data["turns"]) < data["settings"]["prompts"] * 4


# --- child lifetime: kills, restarts and the watchdog ----------------------------------

CALM = {
    "pressure_level": "normal",
    "ram_mb": 8192.0,
    "free_pct": 60,
    "swap_total_mb": 8192.0,
    "swap_used_mb": 1000.0,
}


class _Spy(runner.Child):
    made: ClassVar[list[runner.Child]] = []

    def __init__(self, provider: str) -> None:
        super().__init__(provider)
        _Spy.made.append(self)


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> list[runner.Child]:
    _Spy.made = []
    monkeypatch.setattr(runner, "Child", _Spy)
    return _Spy.made


def test_kill_is_safe_from_several_threads() -> None:
    child = runner.Child("fake")
    errors: list[BaseException] = []

    def kill() -> None:
        try:
            child.kill()
        except BaseException as exc:  # pragma: no cover - the failure being tested
            errors.append(exc)

    threads = [threading.Thread(target=kill) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)
    assert errors == [] and not child.proc.is_alive()
    child.close()


def test_kill_ignores_a_child_that_is_already_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    child = runner.Child("fake")
    real_kill = os.kill

    def racing(pid: int, sig: int) -> None:
        # The process exits between the liveness check and the signal.
        real_kill(pid, sig)
        raise ProcessLookupError(pid)

    monkeypatch.setattr(os, "kill", racing)
    assert child.kill() < 10
    assert not child.proc.is_alive()
    child.close()


def test_a_load_timeout_kills_the_loading_child(spy: list[runner.Child]) -> None:
    sampler = runner.Sampler()
    with pytest.raises(TimeoutError):
        runner._start_child("fake", {"fake_load_s": 30}, sampler, load_timeout=0.5)
    assert len(spy) == 1 and not spy[0].proc.is_alive()
    assert sampler.pid is None


def test_a_failed_load_kills_the_child(spy: list[runner.Child]) -> None:
    sampler = runner.Sampler()
    with pytest.raises(runner.ChildFailedError, match="bad_option"):
        runner._start_child("fake", {"fake_script": "nonsense"}, sampler)
    assert len(spy) == 1 and not spy[0].proc.is_alive()


def test_no_child_is_started_after_a_trip(spy: list[runner.Child]) -> None:
    guard = runner.Guard()
    guard.on_trip({"reason": "memory pressure critical"})
    with pytest.raises(runner.PressureAbortError):
        runner._start_child("fake", {}, runner.Sampler(), guard)
    assert spy == []


def test_a_trip_during_the_spawn_still_kills_the_new_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guard = runner.Guard()
    made: list[runner.Child] = []

    class TripWhileSpawning(runner.Child):
        def __init__(self, provider: str) -> None:
            super().__init__(provider)
            made.append(self)
            # The watchdog fires now: it can't see this child yet.
            guard.on_trip({"reason": "memory pressure critical"})

    monkeypatch.setattr(runner, "Child", TripWhileSpawning)
    with pytest.raises(runner.PressureAbortError):
        runner._start_child("fake", {}, runner.Sampler(), guard)
    assert len(made) == 1 and not made[0].proc.is_alive()
    assert "kill_s" not in (guard.trip or {})  # killed by attach(), not by the trip


def test_restarts_are_admitted_again_and_keep_one_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spy: list[runner.Child]
) -> None:
    monkeypatch.setattr(sysmem, "snapshot", lambda: dict(CALM))
    monkeypatch.setattr(sysmem, "quick_pressure", lambda: {"pressure_level": "normal"})
    monkeypatch.setattr(runner, "RESTART_SETTLE_S", 0.0)
    dogs: list[WatchdogThread] = []
    alive_at_start: list[bool] = []

    class Dog(WatchdogThread):
        def __init__(self, *a: Any, **k: Any) -> None:
            super().__init__(*a, **k)
            dogs.append(self)

    real_start = runner._start_child

    def start(*a: Any, **k: Any) -> Any:
        alive_at_start.append(dogs[0].is_alive())
        return real_start(*a, **k)

    monkeypatch.setattr(runner, "WatchdogThread", Dog)
    monkeypatch.setattr(runner, "_start_child", start)
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--fake-crash-every",
        "2",
        "--watchdog-grace-s",
        "2.5",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    crashes = [t for t in data["turns"] if t["outcome"] == "crash"]
    assert len(crashes) >= 2
    assert data["summary"]["totals"]["turns_errored"] == len(crashes)
    restarts = [a for a in data["admissions"] if a["when"].startswith("restart")]
    assert len(restarts) == len(crashes) and all(a["admit"] for a in restarts)
    assert data["admissions"][0]["when"] == "start"
    assert len(dogs) == 1 and alive_at_start == [True] * (1 + len(crashes))
    assert sum(not c.proc.is_alive() for c in spy) == len(spy)  # none left behind


def test_timed_out_turns_are_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "snapshot", lambda: dict(CALM))
    monkeypatch.setattr(runner, "RESTART_SETTLE_S", 0.0)
    # Every reply takes over a second, so each turn times out (and the child restarts).
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--fake-token-delay",
        "0.05",
        "--turn-timeout",
        "0.4",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["settings"]["turn_timeout_s"] == 0.4
    totals = data["summary"]["totals"]
    assert totals["turns_timed_out"] == len(data["turns"]) > 0
    assert totals["turns_errored"] == 0
    assert totals["turn_timeout_s"] == 0.4 and totals["turn_timeout_recorded"] is True
    # Each turn after a restart is cold, so here no timed-out turn is a warm latency.
    assert all(t["cold"] for t in data["turns"]) and totals["total_warm_p50_s"] is None
    assert "turn(s) timed out (counted at 0.4 s)" in (run_dir / "summary.md").read_text()


def test_a_refused_restart_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spy: list[runner.Child]
) -> None:
    calls = iter(range(1000))
    warn = {**CALM, "pressure_level": "warn"}
    # Baseline and after-load readings are calm; by the first restart pressure is "warn".
    monkeypatch.setattr(sysmem, "snapshot", lambda: dict(CALM if next(calls) < 2 else warn))
    monkeypatch.setattr(runner, "RESTART_SETTLE_S", 0.0)
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--fake-crash-every",
        "2",
        "--force",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["aborted"] == "restart refused: memory pressure is warn, not normal"
    last = data["admissions"][-1]
    assert last["when"] == "restart after turn 2" and not last["admit"] and not last["forced"]
    assert len(data["turns"]) == 2 and len(spy) == 1  # no replacement child was started
    assert not spy[0].proc.is_alive()


@pytest.mark.parametrize(
    ("trial", "wait_s"),
    [
        ("_cancel_trials", 0.0),  # killed mid-trial: the stream ends (child exited)
        ("_kill_trial", 1.5),  # killed before the trial: the pipe is already broken
    ],
)
def test_a_watchdog_kill_outside_the_turns_is_the_watchdogs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trial: str, wait_s: float
) -> None:
    critical = threading.Event()
    monkeypatch.setattr(
        sysmem,
        "quick_pressure",
        lambda: {"pressure_level": "critical" if critical.is_set() else "normal"},
    )
    real = getattr(runner, trial)

    def critical_from_now(*a: Any, **k: Any) -> Any:
        critical.set()
        time.sleep(wait_s)
        return real(*a, **k)

    monkeypatch.setattr(runner, trial, critical_from_now)
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--modes",
        "grammar",
        "--orders",
        "expression_first",
        "--fake-token-delay",
        "0.05",
        "--watchdog-grace-s",
        "0.5",
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["aborted"] == "memory pressure critical" and data["aborted_by"] == "watchdog"
    assert data["watchdog"]["kill_s"] < 5 and "failure_after_trip" in data
    assert len(data["turns"]) == 4  # the turns before it are kept
    assert "**Stopped by the watchdog**" in (run_dir / "summary.md").read_text()


def test_an_unconfirmed_unload_ends_the_run_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_confirmed(child: runner.Child, timeout_s: float = 5.0) -> dict[str, Any]:
        return {
            "how": "kill",
            "why": "unload not confirmed (was_loaded False)",
            "kill_s": child.kill(),
        }

    monkeypatch.setattr(runner, "unload_or_kill", not_confirmed)
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force", *ONE_VARIANT)
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["unload"]["how"] == "kill" and "kill" not in data
    assert data["aborted"].startswith("child failed") and "unload not confirmed" in data["aborted"]
    assert data["aborted_by"] == "child"


def test_memory_is_sampled_at_5_hz(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--fake-token-delay",
        "0.03",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["memory"]["sampling"]["interval_s"] == runner.SAMPLE_S == 0.2
    assert data["summary"]["memory"]["sample_hz"] >= 4.5
    generate = [row["t"] for row in data["memory"]["timeline"] if row["phase"] == "generate"]
    assert len(generate) >= 5
    assert "Peak model memory" in (run_dir / "summary.md").read_text()


def test_gguf_residency_is_recorded_when_measurable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_spike import loadprobe  # noqa: PLC0415

    gguf = tmp_path / "m.gguf"
    gguf.write_bytes(bytes(4 * 1024 * 1024))
    assert runner.gguf_resident(None) is None
    if not sysmem._is_darwin():
        assert runner.gguf_resident(str(gguf)) == {"pct": None, "mb": None}
    monkeypatch.setattr(loadprobe, "file_residency_pct", lambda path: 50.0)
    assert runner.gguf_resident(str(gguf)) == {"pct": 50.0, "mb": 2.0}
    assert runner.gguf_resident(str(tmp_path / "gone.gguf")) == {"pct": None, "mb": None}


# --- idle gaps ---------------------------------------------------------------------


def test_idle_gaps_time_a_turn_after_idling(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--idle-gaps",
        "0.4,0.8",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["settings"]["idle_gaps"] == [0.4, 0.8]
    gaps = data["idle_gaps"]
    assert [g["gap_s"] for g in gaps] == [0.4, 0.8]
    assert all(g["idle_s"] >= g["gap_s"] for g in gaps)
    assert all(g["outcome"] == "done" and g["ttft_s"] is not None for g in gaps)
    assert "gguf_resident_before" not in gaps[0]  # the fake backend has no model file
    if sysmem._is_darwin() or Path("/proc/self/stat").exists():
        assert all(isinstance(g["child_pageins"], int) for g in gaps)
    phases = {row["phase"] for row in data["memory"]["timeline"]}
    assert "idle_gap" in phases
    assert len(data["turns"]) == 4  # the idle-gap turns are kept apart
    summary = (run_dir / "summary.md").read_text()
    assert "Idle gaps (model loaded, no unload, then one short turn)" in summary


def test_idle_gaps_are_off_by_default_and_validated(tmp_path: Path) -> None:
    assert runner.parse_args([]).idle_gaps == ""
    assert runner.parse_gaps("") == [] and runner.parse_gaps("30, 120") == [30.0, 120.0]
    for bad in ("0", "-5", "abc", "30,99999"):
        with pytest.raises(ValueError):
            runner.parse_gaps(bad)
    code, _ = run(tmp_path, "--provider", "fake", "--idle-gaps", "soon")
    assert code == 1


def test_idle_gap_records_gguf_residency_before_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_spike import loadprobe  # noqa: PLC0415
    from llm_spike.worker import build_request  # noqa: PLC0415

    gguf = tmp_path / "m.gguf"
    gguf.write_bytes(bytes(1024 * 1024))
    monkeypatch.setattr(loadprobe, "file_residency_pct", lambda path: 25.0)
    sampler = runner.Sampler()
    guard = runner.Guard()
    child, _ = runner._start_child("fake", {}, sampler, guard)
    out: list[dict[str, Any]] = []
    try:
        runner._idle_gap_trials(
            child,
            sampler,
            guard,
            [0.1],
            request=build_request("Hello.", "expression_first", schema=None),
            timeout=30,
            model_path=str(gguf),
            out=out,
        )
    finally:
        child.close()
    assert out[0]["gguf_resident_before"] == {"pct": 25.0, "mb": 0.2}
    assert out[0]["outcome"] == "done"


# --- CPU-only options ----------------------------------------------------------------


def test_thread_flags_are_validated() -> None:
    assert runner.thread_count("4", cpu_count=8) == 4
    assert runner.thread_count("8", cpu_count=8) == 8
    for bad in ("0", "-1", "9", "four", "2.5"):
        with pytest.raises(argparse.ArgumentTypeError):
            runner.thread_count(bad, cpu_count=8)
    args = runner.parse_args(["--threads", "1", "--threads-batch", "1"])
    assert args.threads == 1 and args.threads_batch == 1
    defaults = runner.parse_args([])
    assert defaults.threads is None and defaults.threads_batch is None
    too_many = str((os.cpu_count() or 1) + 1)
    for flag in ("--threads", "--threads-batch"):
        with pytest.raises(SystemExit):
            runner.parse_args([flag, too_many])
        with pytest.raises(SystemExit):
            runner.parse_args([flag, "0"])


def test_cpu_only_settings_reach_the_child_and_the_summary(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--gpu-layers",
        "0",
        "--threads",
        "1",
        "--threads-batch",
        "1",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    settings = data["settings"]
    assert settings["backend"] == "cpu" and settings["n_gpu_layers"] == 0
    assert settings["threads"] == 1 and settings["threads_batch"] == 1
    # The child got them as llama.cpp options and reports them back.
    info = data["load"]["info"]
    assert info["settings"]["n_threads"] == 1 and info["settings"]["n_threads_batch"] == 1
    assert info["backend"] == "cpu" and info["n_gpu_layers"] == 0
    summary = data["summary"]
    assert summary["settings"]["backend"] == "cpu"
    assert summary["settings"]["threads"] == 1 and summary["settings"]["threads_batch"] == 1
    assert summary["runtime"]["n_threads"] == 1 and summary["runtime"]["backend"] == "cpu"
    md = (run_dir / "summary.md").read_text()
    assert "backend **cpu** (n_gpu_layers 0); threads 1, batch threads 1" in md


def test_metal_is_the_backend_with_offloaded_layers(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--gpu-layers",
        "-1",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["settings"]["backend"] == "metal"
    assert data["settings"]["threads"] is None and data["settings"]["threads_batch"] is None
    assert "threads" not in str(data["load"]["info"]["settings"])
    md = (run_dir / "summary.md").read_text()
    assert "backend **metal** (n_gpu_layers -1); threads default, batch threads default" in md


def test_cpu_is_sampled_and_summarised(tmp_path: Path) -> None:
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--fake-token-delay",
        "0.03",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    cpu = data["summary"]["cpu"]
    assert set(cpu) == {
        "child_cpu_pct_mean",
        "child_cpu_pct_p95",
        "child_cpu_pct_max",
        "child_cpu_pct_generate_mean",
        "child_cpu_pct_generate_window_mean",
        "child_cpu_pct_generate_window_p95",
        "system_cpu_pct_mean",
        "system_cpu_pct_max",
        "system_cpu_pct_generate_mean",
        "generate_windows",
        "implausible_windows",
        "cpu_count",
    }
    assert cpu["cpu_count"] == os.cpu_count()
    assert all("child_cpu_pct" in t and "child_cpu_s" in t for t in data["turns"])
    assert "## 7a. CPU" in (run_dir / "summary.md").read_text()
    rows = data["memory"]["timeline"]
    # Every row with the child's figures says which child they are for.
    assert all(isinstance(r["pid"], int) for r in rows if "child_cpu_s" in r or "rss_mb" in r)
    assert data["summary"]["timeline_truncated"] is False
    assert data["memory"]["sampling"]["timeline_truncated"] is False
    assert any("pid" in r for r in rows)
    if sys.platform == "linux":  # live /proc readings
        assert any("child_cpu_s" in r for r in rows)
        assert all("cpu_busy_ticks" in r for r in rows)
        assert all(isinstance(t["child_cpu_pct"], float) for t in data["turns"])
        assert cpu["child_cpu_pct_mean"] is not None and cpu["system_cpu_pct_mean"] is not None
        assert cpu["child_cpu_pct_generate_mean"] is not None


def test_cpu_keys_are_none_when_cpu_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sysmem, "process_cpu_seconds", lambda pid: None)
    monkeypatch.setattr(sysmem, "system_cpu_ticks", lambda: None)
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force", *ONE_VARIANT)
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    cpu = data["summary"]["cpu"]
    assert cpu.pop("cpu_count") == os.cpu_count()
    assert cpu.pop("generate_windows") == 0 and cpu.pop("implausible_windows") == 0
    assert set(cpu.values()) == {None}
    assert all(t["child_cpu_pct"] is None for t in data["turns"])


def test_recovery_after_unload_is_measured(tmp_path: Path) -> None:
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force", *ONE_VARIANT)
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    unload = data["unload"]
    window = unload["recovery_window"]
    assert 2.0 <= window["end_t"] - window["start_t"] <= runner.UNLOAD_RECOVER_MAX_S + 1
    assert "free_pct" in unload["system_after_2s"] or sys.platform != "linux"
    recovery = data["summary"]["recovery"]
    assert {
        "wired_after_unload_delta_mb",
        "free_pct_after_unload",
        "free_pct_baseline",
        "recover_s",
    } <= set(recovery)
    if sys.platform == "linux":  # free % from /proc/meminfo; no wired figure off macOS
        assert recovery["free_pct_after_unload"] is not None
        assert recovery["free_pct_baseline"] is not None
        assert recovery["wired_after_unload_delta_mb"] is None
        assert recovery["recover_s"] is not None  # the fake backend frees almost nothing
    assert "After unload (2 s)" in (run_dir / "summary.md").read_text()


def test_a_full_timeline_keeps_the_recovery_phases() -> None:
    sampler = runner.Sampler()
    sampler.MAX_ROWS, sampler.RECOVERY_ROWS = 4, 3
    for i in range(4):
        sampler.keep({"t": float(i), "phase": "idle_before_load" if i == 0 else "generate"})
    # As a tuple, so mypy does not narrow `truncated` to False for the asserts below.
    assert (sampler.truncated, sampler.dropped_rows) == (False, 0)
    sampler.keep({"t": 4.0, "phase": "generate"})  # full: a generate row is dropped
    assert sampler.truncated and sampler.dropped_rows == 1 and len(sampler.timeline) == 4
    for i in range(5, 9):
        sampler.keep({"t": float(i), "phase": "unload"})
    sampler.keep({"t": 9.0, "phase": "reload"})
    # The first rows (with the pre-load baseline) stay; the newest 3 recovery rows are kept.
    assert [r["t"] for r in sampler.timeline] == [0.0, 1.0, 2.0, 3.0, 7.0, 8.0, 9.0]
    assert sampler.dropped_rows == 3


def test_a_truncated_run_still_measures_recovery_after_unload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A cap this small is reached during the (slowed) turns, before the unload trial.
    monkeypatch.setattr(runner.Sampler, "MAX_ROWS", 10)
    code, run_dir = run(
        tmp_path,
        "--provider",
        "fake",
        "--limit",
        "1",
        "--force",
        "--fake-token-delay",
        "0.03",
        *ONE_VARIANT,
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    sampling = data["memory"]["sampling"]
    assert sampling["timeline_truncated"] is True and sampling["rows_dropped"] > 0
    assert sampling["max_rows"] == 10
    assert data["summary"]["timeline_truncated"] is True
    window = data["unload"]["recovery_window"]
    rows = data["memory"]["timeline"]
    assert any(r["phase"] == "unload" and r["t"] >= window["start_t"] for r in rows)
    assert not any(r["phase"] == "generate" for r in rows[10:])
    if sys.platform == "linux":  # free % from /proc/meminfo
        assert data["summary"]["recovery"]["recover_s"] is not None
    assert "**Timeline truncated:**" in (run_dir / "summary.md").read_text()


def test_unload_waits_for_recovery_at_most_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "UNLOAD_RECOVER_MAX_S", 3.0)
    # Free memory keeps falling, so it never comes back near the pre-load figure: the
    # trial waits the cap, then reloads.
    readings = iter(range(10**6))

    def falling() -> dict[str, Any]:
        return {"pressure_level": None, "free_pct": -next(readings)}

    monkeypatch.setattr(sysmem, "sample_reading", falling)
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force", *ONE_VARIANT)
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    window = data["unload"]["recovery_window"]
    assert 2.9 <= window["end_t"] - window["start_t"] <= 4.0
    assert data["unload"]["reload_ok"] is True
    assert data["summary"]["recovery"]["recover_s"] is None
