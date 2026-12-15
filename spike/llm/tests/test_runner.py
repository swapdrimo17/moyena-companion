"""The runner end to end with the fake backend: child process, cancel, kill, files."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from llm_spike import runner, sysmem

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
    code, run_dir = run(tmp_path, "--provider", "apple", "--label", "test", "--force")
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
    assert data["aborted"] == "memory pressure critical"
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
    assert code == 4 and run_dir is None
    err = capsys.readouterr().err
    assert "refused: memory pressure is warn" in err and "--force" in err
    # --force loads anyway and records the refusal it overrode.
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force")
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["admission"]["admit"] is False and data["admission"]["forced"] is True
    assert data["admission"]["working_set"]["total_mb"] == 0  # fake: no model to size


def test_unload_trial_is_recorded(tmp_path: Path) -> None:
    code, run_dir = run(tmp_path, "--provider", "fake", "--limit", "1", "--force")
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["unload"]["how"] == "unload" and data["unload"]["reload_ok"] is True
