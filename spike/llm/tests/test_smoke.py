"""Smoke mode: control flow end to end with the fake worker, and the verdict rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from llm_spike import runner
from llm_spike.smoke import SMOKE_CHAT, SMOKE_EVENTS, render_verdict, smoke_verdict


def smoke(tmp_path: Path, *args: str) -> tuple[int, dict[str, Any]]:
    out = tmp_path / "results"
    code = runner.main(
        [
            "--provider",
            "fake",
            "--smoke",
            "--out",
            str(out),
            "--settle-s",
            "0",
            "--idle-probe-s",
            "0",
            "--force",
            *args,
        ]
    )
    run_dir = next(out.iterdir())
    return code, json.loads((run_dir / "results.json").read_text())


def test_smoke_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, data = smoke(tmp_path)
    assert code == 0
    out = capsys.readouterr().out
    assert "SMOKE PASS" in out and "cold_first_token_s" in out and "decode_tok_s" in out
    settings = data["settings"]
    assert settings["smoke"] is True and data["label"] == "smoke"
    assert settings["modes"] == ["grammar"] and settings["orders"] == ["expression_first"]
    assert {t["prompt_id"] for t in data["turns"]} == set(SMOKE_CHAT) | set(SMOKE_EVENTS)
    assert all(t.get("split", "dev") == "dev" for t in data["turns"])  # never held-out
    assert len(data["cancellation"]) == 2 and data["kill"]["kill_to_exit_ms"] is not None
    assert data["elapsed_s"] < 60


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ("leak", "reasoning leaked"),
        ("invent", "feedback button outside the offered set"),
        ("garbage", "schema-valid with grammar"),
    ],
)
def test_smoke_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], script: str, reason: str
) -> None:
    code, _ = smoke(tmp_path, "--fake-script", script)
    assert code == runner.EXIT_SMOKE_FAILED
    out = capsys.readouterr().out
    assert "SMOKE FAIL" in out and reason in out


def test_verdict_for_an_unavailable_model() -> None:
    verdict = smoke_verdict({"unavailable": "unavailable: llama-cpp-python is not installed"})
    assert not verdict["passed"]
    assert "did not load" in render_verdict(verdict)


def summary(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "provider": "llama",
        "host": {"system": "Darwin"},
        "runtime": {"gpu_offload_supported": True},
        "thinking": {"method": "template_kwarg"},
        "totals": {
            "turns": 9,
            "failed_turns": 0,
            "reasoning_leak_turns": 0,
            "schema_valid_rate_grammar": 1.0,
            "feedback_invented_grammar": 0,
        },
        "cancellation": {"trials": 2, "confirmed": 2, "stop_latency_max_ms": 30.0},
        "kill": {"kill_to_exit_ms": 20.0},
        "budgets": {"decode_tok_s": {"value": 9.0, "limit": 15.0, "result": "FAIL"}},
        "grounding": {"dev": {"violation_rate": 0.2}},
    }
    base.update(overrides)
    return base


def test_budget_misses_are_warnings_not_failures() -> None:
    verdict = smoke_verdict(summary())
    assert verdict["passed"]
    assert any("decode_tok_s" in w for w in verdict["warnings"])
    assert any("grounding" in w for w in verdict["warnings"])


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"runtime": {"gpu_offload_supported": False}}, "without Metal"),
        ({"thinking": {"method": "no_template"}}, "no chat template"),
        ({"cancellation": {"trials": 2, "confirmed": 0}}, "stop flag"),
        ({"kill": {}}, "hard-kill"),
        ({"interrupted": True, "aborted": "memory pressure critical"}, "interrupted"),
    ],
)
def test_hard_failures(overrides: dict[str, Any], reason: str) -> None:
    verdict = smoke_verdict(summary(**overrides))
    assert not verdict["passed"]
    assert any(reason in f for f in verdict["failures"])


def test_a_cpu_only_run_needs_no_metal() -> None:
    verdict = smoke_verdict(summary(runtime={"gpu_offload_supported": False, "backend": "cpu"}))
    assert not any("without Metal" in f for f in verdict["failures"])
