"""The runner end to end with the fake backend: child process, cancel, kill, files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm_spike import runner, sysmem


def run(tmp_path: Path, *args: str) -> tuple[int, Path | None]:
    out = tmp_path / "results"
    code = runner.main(["--out", str(out), *args])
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
    assert len(data["turns"]) == 2 * 2 * 4  # modes x orders x (2 companion + 2 injection)
    assert all(t["check"]["schema_valid"] for t in data["turns"])
    assert data["turns"][0]["cold"] and not data["turns"][1]["cold"]
    assert all(c["outcome"] == "cancelled" for c in data["cancellation"])
    assert data["kill"]["generating_when_killed"] is True
    assert data["memory"]["timeline"]
    assert "reply" in data["turns"][0]
    summary = (run_dir / "summary.md").read_text()
    assert "Hello! Nice to see you." not in summary
    assert "| cancel_stop_flag_max_ms |" in summary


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
    assert all("reply" not in t for t in data["turns"])
    assert data["turns"][0]["check"]["order_followed"]


@pytest.mark.parametrize(
    "args",
    [
        ["--model", "no-such-model"],
        ["--model-file", "x.gguf"],  # unpinned without --allow-unpinned
        ["--provider", "fake", "--label", "Has Spaces"],
        ["--provider", "fake", "--orders", "sideways"],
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
    monkeypatch.setattr(sysmem, "pressure_and_swap", lambda: {"pressure_level": "critical"})
    code, run_dir = run(
        tmp_path, "--provider", "fake", "--fake-token-delay", "0.05", "--cancel-trials", "0"
    )
    assert code == 0 and run_dir is not None
    data = json.loads((run_dir / "results.json").read_text())
    assert data["aborted"] == "memory pressure critical"
    assert 0 < len(data["turns"]) < 160
    assert "Interrupted (memory pressure critical)" in (run_dir / "summary.md").read_text()
