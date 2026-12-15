"""--prefix-cache end to end with the fake backend, and its admission, summary and compare
figures."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from llm_spike import prefix_cache, runner, sysmem
from llm_spike.compare import compare, load_run, render_markdown, run_label
from llm_spike.lifecycle import (
    MB,
    AdmissionPolicy,
    WorkingSet,
    admit,
    expected_working_set,
    snapshot_bound_mb,
)
from llm_spike.summary import prefix_cache_stats, summarise
from llm_spike.summary import render_markdown as summary_md

FAST = ("--settle-s", "0", "--idle-probe-s", "0", "--watchdog-grace-s", "0")


def run(tmp_path: Path, *args: str) -> dict[str, Any]:
    out = tmp_path / "results"
    code = runner.main(
        [
            "--out",
            str(out),
            *FAST,
            "--provider",
            "fake",
            "--force",
            "--limit",
            "1",
            "--splits",
            "dev",
            "--cancel-trials",
            "1",
            *args,
        ]
    )
    assert code == 0
    folder = sorted(out.iterdir())[-1]
    data: dict[str, Any] = json.loads((folder / "results.json").read_text())
    data["_summary_md"] = (folder / "summary.md").read_text()
    data["_folder"] = str(folder)
    return data


# --- flags ----------------------------------------------------------------------------


def test_flags() -> None:
    args = runner.parse_args([])
    assert args.prefix_cache == "off" and args.prefix_cache_verify == 0
    assert args.prefix_cache_warm is False
    args = runner.parse_args(["--prefix-cache", "state", "--prefix-cache-verify", "3"])
    assert args.prefix_cache == "state" and args.prefix_cache_verify == 3
    assert args.prefix_cache_warm is True  # on by default with state
    options = runner.child_options(args, {}, 0)
    assert options["prefix_cache"] == "state" and options["prefix_cache_warm"] is True
    args = runner.parse_args(["--prefix-cache", "state", "--no-prefix-cache-warm"])
    assert args.prefix_cache_warm is False
    assert runner.child_options(args, {}, 0)["prefix_cache_warm"] is False
    assert runner.child_options(runner.parse_args([]), {}, 0)["prefix_cache"] == "off"
    for bad in (
        ["--prefix-cache", "disk"],
        ["--prefix-cache-verify", "2"],  # needs --prefix-cache state
        ["--prefix-cache-warm"],  # so does this
        ["--prefix-cache", "state", "--prefix-cache-verify", "-1"],
        ["--prefix-cache", "state", "--prefix-cache-verify", "x"],
    ):
        with pytest.raises(SystemExit):
            runner.parse_args(bad)


# --- admission ------------------------------------------------------------------------


ORDERS = ("expression_first", "text_first")
QWEN_08B_BYTES = 527_503_328  # models.toml, qwen3.5-0.8b-q4km
MEASURED_BYTES = 27_400_000  # llama_state_seq_get_size_ext, 582-token 0.8B prefix
ALL_LABELS = frozenset(f"{c}/{o}" for c in ("chat", "proactive") for o in ORDERS)


def calm(free_pct: float) -> dict[str, Any]:
    """An 8 GB Mac at normal pressure with `free_pct` free and no swap in use yet."""
    return {
        "pressure_level": "normal",
        "ram_mb": 8192.0,
        "free_pct": free_pct,
        "swap_total_mb": 0.0,
        "swap_used_mb": 0.0,
    }


def warm_info(sizes: dict[str, int], outcome: str = "snapshot") -> dict[str, Any]:
    entries = [{"label": k, "outcome": outcome, "snapshot_bytes": v} for k, v in sizes.items()]
    return {"prefix_cache": {"warm": {"entries": entries}}}


def test_the_snapshot_store_counts_in_the_working_set() -> None:
    base = expected_working_set(516_000_000, 2048, 128)
    with_cache = expected_working_set(516_000_000, 2048, 128, prefix_cache_mb=176.0)
    assert with_cache.total_mb == pytest.approx(base.total_mb + 176.0)
    assert with_cache.to_dict()["prefix_cache_mb"] == 176.0
    assert WorkingSet(1.0, 2.0, 3.0, 4.0).total_mb == 10.0  # older callers unchanged


def test_the_bound_before_load_comes_from_the_model_figures_and_n_ctx() -> None:
    # 20 MB recurrent state + 12 MB of attention KV per 1k tokens, for at most n_ctx tokens.
    assert snapshot_bound_mb(2048) == 44.0
    assert snapshot_bound_mb(1024) == 32.0
    assert snapshot_bound_mb(2048, "q8_0") < snapshot_bound_mb(2048)
    # One sequence never holds more than the context: the working set's own KV figure.
    assert snapshot_bound_mb(2048) == expected_working_set(QWEN_08B_BYTES, 2048, 128).kv_mb
    assert runner.snapshot_estimate_bytes(2048, "f16") == 44 * MB
    assert snapshot_bound_mb(2048) * MB > MEASURED_BYTES  # an upper bound of the real one


def test_the_reserve_scales_with_the_measured_snapshot() -> None:
    estimate = runner.snapshot_estimate_bytes(2048, "f16")
    off = runner.prefix_snapshot_budget("off", estimate, ALL_LABELS)
    assert off["reserve_mb"] == 0.0 and off["per_snapshot_bytes"] is None
    before = runner.prefix_snapshot_budget("state", estimate, ALL_LABELS)
    assert before["source"] == "estimate" and before["per_snapshot_bytes"] == estimate
    assert before["reserve_mb"] == 176.0  # 4 x 44 MB (was 4 x 64 MB = 256 MB)
    # Measured for every prefix the run sends (the warm-up at load): the real size.
    info = warm_info(dict.fromkeys(ALL_LABELS, MEASURED_BYTES))
    after = runner.prefix_snapshot_budget("state", estimate, ALL_LABELS, info)
    assert after["source"] == "measured" and after["per_snapshot_bytes"] == MEASURED_BYTES
    assert after["reserve_mb"] == pytest.approx(104.5, abs=0.1)
    double = warm_info(dict.fromkeys(ALL_LABELS, 2 * MEASURED_BYTES))
    assert runner.prefix_snapshot_budget("state", estimate, ALL_LABELS, double)[
        "reserve_mb"
    ] == pytest.approx(209.0, abs=0.1)
    # The largest one counts for all four.
    mixed = warm_info({**dict.fromkeys(ALL_LABELS, MEASURED_BYTES), "chat/text_first": 30 * MB})
    assert (
        runner.prefix_snapshot_budget("state", estimate, ALL_LABELS, mixed)["reserve_mb"] == 120.0
    )


def test_the_estimate_stays_until_every_prefix_is_measured() -> None:
    estimate = runner.snapshot_estimate_bytes(2048, "f16")
    one = warm_info({"chat/expression_first": MEASURED_BYTES})
    partial = runner.prefix_snapshot_budget("state", estimate, ALL_LABELS, one)
    assert partial["source"] == "estimate" and partial["reserve_mb"] == 176.0
    refused = warm_info(dict.fromkeys(ALL_LABELS, MEASURED_BYTES), outcome="oversized")
    assert (
        runner.prefix_snapshot_budget("state", estimate, ALL_LABELS, refused)["source"]
        == "estimate"
    )  # a refused snapshot is not a measurement
    # The lazy path: turns measure them too.
    turns: list[dict[str, Any]] = [
        {"prefix_cache": {"outcome": "miss_first", "label": label, "snapshot_bytes": 10 * MB}}
        for label in sorted(ALL_LABELS)
    ]
    turns += [
        {"prefix_cache": {"outcome": "hit", "label": "chat/text_first", "snapshot_bytes": 30 * MB}},
        {"prefix_cache": {"outcome": "mismatch", "label": "x/y", "snapshot_bytes": None}},
        {"outcome": "crash"},
    ]
    lazy = runner.prefix_snapshot_budget("state", estimate, ALL_LABELS, {}, turns)
    assert lazy["source"] == "measured" and lazy["reserve_mb"] == 120.0


def test_the_labels_include_the_trials_prompt() -> None:
    args = runner.parse_args(["--limit", "1", "--splits", "dev"])
    items, _ = runner.build_items(args)
    assert runner.prefix_labels(items, list(ORDERS)) == ALL_LABELS
    events = [i for i in items if i.event is not None]
    assert runner.prefix_labels(events, ["text_first"]) == {
        "proactive/text_first",
        "chat/expression_first",  # the cancellation and kill trials
    }


def test_admission_still_refuses_a_load_that_does_not_fit() -> None:
    policy = AdmissionPolicy()
    # The safeguards themselves are unchanged.
    assert policy.load_cost_factor == 1.7 and policy.min_free_pct_after == 25.0
    assert policy.require_normal is True
    estimate = runner.snapshot_estimate_bytes(2048, "f16")
    budget = runner.prefix_snapshot_budget("state", estimate, ALL_LABELS)
    ws = expected_working_set(QWEN_08B_BYTES, 2048, 128, prefix_cache_mb=budget["reserve_mb"])
    base = expected_working_set(QWEN_08B_BYTES, 2048, 128)
    # The reserve is part of the working set, so it is multiplied by 1.7 too.
    assert admit(calm(90), ws).required_mb == pytest.approx(1.7 * ws.total_mb, abs=0.1)
    needed = 25.0 + 100 * 1.7 * ws.total_mb / 8192
    old_needed = 25.0 + 100 * 1.7 * (base.total_mb + 256.0) / 8192
    assert needed == pytest.approx(45.0, abs=0.1) and old_needed == pytest.approx(46.6, abs=0.1)
    assert admit(calm(round(needed + 0.2, 1)), ws).admit
    short = admit(calm(round(needed - 0.2, 1)), ws)
    assert not short.admit and "free memory would drop" in short.reasons[0]
    assert not admit(calm(30), ws).admit  # genuinely short
    assert not admit({**calm(90), "pressure_level": "warn"}, ws).admit  # pressure first
    assert not admit({**calm(90), "pressure_level": None}, ws).admit
    # Even with every snapshot measured, the floor holds: less reserve, same rule.
    measured = runner.prefix_snapshot_budget(
        "state", estimate, ALL_LABELS, warm_info(dict.fromkeys(ALL_LABELS, MEASURED_BYTES))
    )
    ws_after = replace(ws, prefix_cache_mb=measured["reserve_mb"])
    needed_after = 25.0 + 100 * 1.7 * ws_after.total_mb / 8192
    assert needed_after == pytest.approx(43.5, abs=0.1)
    assert not admit(calm(round(needed_after - 0.2, 1)), ws_after).admit
    assert admit(calm(round(needed_after + 0.2, 1)), ws_after).admit


# --- end to end -----------------------------------------------------------------------


def test_without_warm_up_the_first_turn_of_each_prompt_takes_the_snapshot(
    tmp_path: Path,
) -> None:
    data = run(tmp_path, "--prefix-cache", "state", "--no-prefix-cache-warm")
    assert data["settings"]["prefix_cache_warm"] is False
    status = data["load"]["info"]["prefix_cache"]
    assert status["warm"] is None and status["prefix_setup_s"] is not None
    turns = data["turns"]
    outcomes = [t["prefix_cache"]["outcome"] for t in turns]
    # One snapshot per (contract, order): the first turn of each takes it (lazy path).
    keys = [(t["contract"], t["order"]) for t in turns]
    first = {k: keys.index(k) for k in set(keys)}
    assert all(
        (o == "miss_first") == (i == first[k])
        for i, (o, k) in enumerate(zip(outcomes, keys, strict=True))
    )
    assert outcomes.count("miss_first") == 4
    assert "no warm-up" in data["_summary_md"]


def test_warm_up_covers_only_the_configured_sets_and_orders(tmp_path: Path) -> None:
    data = run(tmp_path, "--prefix-cache", "state", "--sets", "chat", "--orders", "text_first")
    warm = data["load"]["info"]["prefix_cache"]["warm"]
    assert [e["label"] for e in warm["entries"]] == ["chat/text_first"]
    assert {t["prefix_cache"]["outcome"] for t in data["turns"]} == {"hit"}


def test_a_failing_warm_up_leaves_the_lazy_path(tmp_path: Path) -> None:
    data = run(tmp_path, "--prefix-cache", "state", "--fake-prefix-fault", "save_raises")
    warm = data["load"]["info"]["prefix_cache"]["warm"]
    assert warm["snapshots"] == 0 and {e["outcome"] for e in warm["entries"]} == {"failed"}
    assert all(t["outcome"] == "done" for t in data["turns"])
    assert {t["prefix_cache"]["outcome"] for t in data["turns"]} == {"restore_failed"}


def test_prefix_warm_requests() -> None:
    args = runner.parse_args(["--limit", "1", "--splits", "dev"])
    items, _ = runner.build_items(args)
    reqs = runner.prefix_warm_requests(items, list(ORDERS))
    assert [(r["contract"], r["order"]) for r in reqs] == [
        ("chat", "expression_first"),
        ("proactive", "expression_first"),
        ("chat", "text_first"),
        ("proactive", "text_first"),
    ]
    assert all(set(r) == set(runner.WARM_KEYS) for r in reqs)
    chat_only = [i for i in items if i.event is None]
    assert len(runner.prefix_warm_requests(chat_only, ["text_first"])) == 1
    assert runner.prefix_warm_requests([], list(ORDERS)) == []


def test_fake_run_with_the_prefix_cache_and_verify(tmp_path: Path) -> None:
    data = run(tmp_path, "--prefix-cache", "state", "--prefix-cache-verify", "3")
    assert data["settings"]["prefix_cache"] == "state"
    assert data["settings"]["prefix_cache_verify"] == 3
    assert data["settings"]["prefix_cache_warm"] is True  # the default with state
    status = data["load"]["info"]["prefix_cache"]
    assert status["enabled"] is True
    # Warm-up at load: one snapshot per (contract, order) before any turn.
    warm = status["warm"]
    assert warm["requested"] == 4 and warm["snapshots"] == 4
    labels = {e["label"] for e in warm["entries"]}
    assert labels == {f"{c}/{o}" for c in ("chat", "proactive") for o in ORDERS}
    assert all(e["snapshot_bytes"] > 0 for e in warm["entries"])
    setup = data["load"]["prefix_setup_s"]
    assert setup == status["prefix_setup_s"] and setup >= 0
    assert data["load"]["load_s_without_prefix_setup"] == pytest.approx(
        data["load"]["load_s"] - setup, abs=1e-3
    )
    turns = data["turns"]
    outcomes = [t["prefix_cache"]["outcome"] for t in turns]
    assert set(outcomes) == {"hit"}  # no turn pays for a snapshot
    assert all(t["prefix_cache"]["prefix_reused"] for t in turns)
    hit = next(t["prefix_cache"] for t in turns if t["prefix_cache"]["outcome"] == "hit")
    assert hit["prompt_tokens_evaluated"] == hit["prompt_tokens"] - hit["prefix_tokens"]
    assert hit["restore_ms"] is not None and hit["snapshot_bytes"] > 0
    verified = [t for t in turns if "prefix_verify" in t]
    assert len(verified) == 3 and verified == turns[:3]
    assert all(v["prefix_verify"]["ran"] and v["prefix_verify"]["ok"] for v in verified)
    assert data["admission"]["working_set"]["prefix_cache_mb"] == 0.0  # fake: no model
    s = data["summary"]["prefix_cache"]
    assert s["mode"] == "state" and s["enabled"] is True
    assert s["hit_rate"] == 1.0 and s["warm"] is True and s["warm_snapshots"] == 4
    assert s["prefix_setup_s"] == setup and data["summary"]["prefix_setup_s"] == setup
    assert data["summary"]["load_s_without_prefix_setup"] is not None
    assert s["snapshots"] == 4 and s["failures"] == 0
    assert s["prompt_tokens_evaluated_mean"] < s["prompt_tokens_full_mean"]
    assert s["verify"]["turns"] == 3 and s["verify"]["failures"] == 0
    assert s["verify"]["reference"] == "split"
    assert s["verify"]["split_drift_logits_max_abs_diff"] == 0.0
    assert all(v["prefix_verify"]["turn_text_equal"] is True for v in verified)
    row = compare([load_run(Path(data["_folder"]))])["runs"][0]
    assert row["metrics"]["prefix_verify_split_drift_max"] == 0.0
    md = data["_summary_md"]
    assert "## 3a. Prefix cache (experimental)" in md
    assert "; prefix cache **state**" in md
    # The trials after the turns run through the cache too.
    assert all(c["outcome"] == "cancelled" for c in data["cancellation"])


def test_fake_run_without_the_cache_is_unchanged(tmp_path: Path) -> None:
    data = run(tmp_path)
    assert {t["prefix_cache"]["outcome"] for t in data["turns"]} == {"off"}
    assert not any("prefix_verify" in t for t in data["turns"])
    s = data["summary"]["prefix_cache"]
    assert s["mode"] == "off" and s["turns"] == 0 and s["hit_rate"] is None
    assert s["prompt_tokens_evaluated_mean"] == s["prompt_tokens_full_mean"] is not None
    assert "## 3a. Prefix cache" not in data["_summary_md"]
    assert "; prefix cache off" in data["_summary_md"]


def test_a_failing_restore_falls_back_on_every_turn(tmp_path: Path) -> None:
    data = run(tmp_path, "--prefix-cache", "state", "--fake-prefix-fault", "restore_short")
    outcomes = {t["prefix_cache"]["outcome"] for t in data["turns"]}
    assert outcomes == {"restore_failed"}  # the snapshots were taken at load
    assert all(t["outcome"] == "done" and t["check"]["schema_valid"] for t in data["turns"])
    s = data["summary"]["prefix_cache"]
    assert s["restore_failures"] == s["failures"] > 0 and s["hit_rate"] == 0.0


def test_verify_catches_a_leaking_context(tmp_path: Path) -> None:
    data = run(
        tmp_path,
        "--prefix-cache",
        "state",
        "--prefix-cache-verify",
        "2",
        "--fake-prefix-fault",
        "leak",
    )
    verify = [t["prefix_verify"] for t in data["turns"] if "prefix_verify" in t]
    assert len(verify) == 2 and all(v["ran"] and not v["ok"] for v in verify)
    assert all(v["canary_marker_in_output"] for v in verify)
    s = data["summary"]["prefix_cache"]["verify"]
    assert s["failures"] == 2 and s["canary_leaks"] == 2
    assert "verify failed on 2 turn(s)" in data["_summary_md"]
    row = compare([load_run(Path(data["_folder"]))])["runs"][0]
    assert "**prefix cache verify failed on 2 turn(s)**" in row["notes"]
    assert "verify run, timings not comparable" in row["notes"]


def test_compare_notes_verify_runs_and_verify_not_run(tmp_path: Path) -> None:
    folders = []
    for name, verify in (("timed", 0), ("verify", 3)):
        turns = [_turn("hit"), _turn("hit")]
        if verify:
            turns[0]["prefix_verify"] = {"ran": True, "ok": True, "reference": "split"}
            turns[1]["prefix_verify"] = {"ran": False, "error": "timeout"}
        folder = tmp_path / name
        folder.mkdir()
        results = _results(turns, prefix_cache="state", prefix_cache_verify=verify)
        (folder / "results.json").write_text(json.dumps(results))
        folders.append(folder)
    timed, verified = compare([load_run(f) for f in folders])["runs"]
    assert not any("verify" in note for note in timed["notes"])
    assert "verify run, timings not comparable" in verified["notes"]
    assert "**prefix cache verify not run on 1 turn(s)**" in verified["notes"]
    assert verified["metrics"]["prefix_verify_not_run"] == 1
    assert timed["metrics"]["prefix_verify_not_run"] == 0


# --- summary and compare from recorded turns ------------------------------------------


def _turn(outcome: str, **extra: Any) -> dict[str, Any]:
    cache = {
        "outcome": outcome,
        "prefix_tokens": 600,
        "prompt_tokens": 700,
        "prompt_tokens_evaluated": 100 if outcome == "hit" else 700,
        "restore_ms": 8.0 if outcome == "hit" else None,
        "store_bytes": 27_400_000,
        "store_snapshots": 1,
        "evictions": 0,
        **extra,
    }
    return {
        "mode": "grammar",
        "order": "text_first",
        "prompt_tokens_approx": 700,
        "prefix_cache": cache,
    }


def _results(turns: list[dict[str, Any]], **settings: Any) -> dict[str, Any]:
    return {
        "label": "t",
        "provider": "llama",
        "model": {"id": "m"},
        "settings": {"backend": "cpu", "n_gpu_layers": 0, **settings},
        "load": {"info": {"prefix_cache": {"mode": "state", "enabled": True, "reason": ""}}},
        "turns": turns,
    }


def test_prefix_cache_stats() -> None:
    turns = [
        _turn("miss_first"),
        _turn("hit"),
        _turn("hit", restore_ms=20.0),
        _turn("hit", prefix_reused=False, prompt_tokens_evaluated=700),
        _turn("mismatch"),
        _turn("restore_failed"),
        {"mode": "grammar", "order": "text_first", "outcome": "crash"},
    ]
    turns[1]["prefix_verify"] = {
        "ran": True,
        "ok": True,
        "reference": "split",
        "logits_max_abs_diff": 0.0,
        "text_equal": True,
        "reference_reused_prefix": True,
        "split_drift_logits_max_abs_diff": 1.08,
        "split_drift_top1_agree": True,
        "text_equal_one_pass": False,
    }
    turns[2]["prefix_verify"] = {
        "ran": True,
        "ok": False,
        "logits_max_abs_diff": 0.01,
        "logits_ok": False,
        "text_equal": True,
        "turn_text_equal": False,
        "canary_marker_in_output": False,
        "reference": "split",
        "reference_reused_prefix": False,
        "split_drift_logits_max_abs_diff": 0.0,
        "split_drift_top1_agree": True,
        "text_equal_one_pass": True,
    }
    turns[3]["prefix_verify"] = {"ran": False, "error": "timeout"}
    s = prefix_cache_stats(_results(turns, prefix_cache="state", prefix_cache_verify=3))
    assert s["mode"] == "state" and s["turns"] == 6
    assert s["outcomes"] == {"hit": 3, "miss_first": 1, "mismatch": 1, "restore_failed": 1}
    assert s["hit_rate"] == 0.5
    assert s["restore_ms_p50"] == 8.0 and s["restore_ms_max"] == 20.0
    assert s["snapshot_bytes_total"] == 27_400_000 and s["snapshots"] == 1
    assert (s["mismatches"], s["restore_failures"], s["prefix_not_reused"]) == (1, 1, 1)
    assert s["failures"] == 3
    assert s["prompt_tokens_evaluated_mean"] == pytest.approx((100 * 2 + 700 * 4) / 6, abs=0.1)
    assert s["prompt_tokens_full_mean"] == 700.0
    v = s["verify"]
    assert (v["requested"], v["turns"], v["not_run"], v["failures"]) == (3, 2, 1, 1)
    assert v["text_mismatches"] == 1 and v["logits_mismatches"] == 1
    assert v["logits_max_abs_diff"] == 0.01 and v["canary_leaks"] == 0
    assert v["reference"] == "split" and v["reference_not_reused"] == 1
    # One-pass drift is counted for information, and is not a failure.
    assert v["split_drift_turns"] == 1 and v["split_drift_logits_max_abs_diff"] == 1.08
    assert v["split_drift_top1_disagree"] == 0 and v["text_differs_one_pass"] == 1
    md = summary_md([summarise(_results(turns, prefix_cache="state", prefix_cache_verify=3))])
    assert "| One-pass drift turns / max diff / top-1 differs / text differs |" in md
    assert "| 2 / 1 / 1 / 0.01 / 0 | 1 / 1.08 / 0 / 1 |" in md
    assert "split at the same prefix boundary" in md
    assert "reference not reused 1" in md


def test_older_verify_results_without_a_reference() -> None:
    turns = [_turn("hit")]
    turns[0]["prefix_verify"] = {"ran": True, "ok": True, "logits_max_abs_diff": 0.0}
    v = prefix_cache_stats(_results(turns, prefix_cache="state"))["verify"]
    assert v["reference"] == "one_pass" and v["split_drift_logits_max_abs_diff"] is None


def test_only_a_turn_run_with_the_prefix_in_the_context_gives_its_text() -> None:
    event = {"text": "reply"}
    hit: dict[str, Any] = {"prefix_cache": {"outcome": "hit", "prefix_reused": True}}
    first: dict[str, Any] = {"prefix_cache": {"outcome": "miss_first", "prefix_reused": True}}
    assert runner._split_turn_text(hit, event) == "reply"
    assert runner._split_turn_text(first, event) == "reply"
    for cache in (
        {"outcome": "hit", "prefix_reused": False},
        {"outcome": "mismatch"},
        {"outcome": "restore_failed"},
        {"outcome": "off"},
    ):
        assert runner._split_turn_text({"prefix_cache": cache}, event) is None
    assert runner._split_turn_text({}, event) is None


def test_summary_section_and_disabled_reason() -> None:
    results = _results([_turn("off")], prefix_cache="state")
    results["load"]["info"]["prefix_cache"] = {
        "mode": "state",
        "enabled": False,
        "reason": "llama-cpp-python 0.3.39 is not the pinned 0.3.38",
    }
    summary = summarise(results)
    assert summary["prefix_cache"]["enabled"] is False
    md = summary_md([summary])
    assert "prefix cache **state** (disabled: llama-cpp-python 0.3.39" in md
    assert "| state (disabled) |" in md


def test_compare_labels_and_columns(tmp_path: Path) -> None:
    assert (
        run_label({"backend": "cpu", "n_threads": 4, "prefix_cache": "state"}, "off")
        == "CPU 4 threads, prefix cache, camera off"
    )
    assert "prefix" not in run_label({"backend": "cpu", "prefix_cache": "off"}, "off")
    folders = []
    for name, turns, mode in (
        ("off", [_turn("off", prompt_tokens=None, prompt_tokens_evaluated=None)], "off"),
        ("on", [_turn("miss_first"), _turn("hit"), _turn("hit")], "state"),
    ):
        folder = tmp_path / name
        folder.mkdir()
        results = _results(turns, prefix_cache=mode, cpu_repack=False)
        results["load"]["spawn_and_load_s"] = 3.0
        if mode == "state":
            results["load"]["prefix_setup_s"] = 0.5
        (folder / "results.json").write_text(json.dumps(results))
        folders.append(folder)
    out = compare([load_run(f) for f in folders])
    off, on = out["runs"]
    assert off["label"] == "CPU, cpu_repack off, camera unknown"
    assert on["label"] == "CPU, cpu_repack off, prefix cache, camera unknown"
    assert on["settings"]["prefix_cache"] == "state" and off["settings"]["prefix_cache"] == "off"
    m = on["metrics"]
    assert m["prefix_hit_rate"] == pytest.approx(0.6667, abs=1e-4)
    assert m["prefix_restore_p50_ms"] == 8.0 and m["prefix_snapshot_mb"] == 27.4
    assert m["prompt_tokens_evaluated_mean"] == 300.0 and m["prompt_tokens_full_mean"] == 700.0
    assert off["metrics"]["prompt_tokens_evaluated_mean"] == 700.0
    assert off["metrics"]["prefix_hit_rate"] is None
    assert m["load_s"] == 3.0 and m["prefix_setup_s"] == 0.5
    assert m["load_s_without_prefix_setup"] == 2.5
    assert off["metrics"]["prefix_setup_s"] is None
    assert off["metrics"]["load_s_without_prefix_setup"] == 3.0
    md = render_markdown(out)
    assert "| Prefix hit rate | Restore p50 / max ms | Snapshots MB | Prefix failures |" in md
    assert "| Prefix setup s / load s without it | Prefix hit rate |" in md
    assert "| 0.5 / 2.5 | 0.667 | 8 / 8 | 27.4 | 0 | 300 / 700 |" in md


# --- the snapshot size admission counted, end to end -----------------------------------


def test_the_child_gets_the_admitted_snapshot_size(tmp_path: Path) -> None:
    data = run(tmp_path, "--prefix-cache", "state")
    estimate = runner.snapshot_estimate_bytes(2048, "f16")
    at_admission = data["admission"]["prefix_cache_budget"]
    assert at_admission["source"] == "estimate" and at_admission["per_snapshot_bytes"] == estimate
    assert data["load"]["info"]["prefix_cache"]["snapshot_limit_bytes"] == estimate
    after = data["prefix_cache_budget"]["after_load"]
    sizes = [e["snapshot_bytes"] for e in data["load"]["info"]["prefix_cache"]["warm"]["entries"]]
    assert after["source"] == "measured" and after["per_snapshot_bytes"] == max(sizes)
    assert after["reserve_mb"] == prefix_cache.reserve_mb(max(sizes))
    assert data["prefix_cache_oversized"] == []
    assert data["summary"]["prefix_cache"]["oversized"] == 0


def test_an_oversized_snapshot_is_refused_and_the_run_goes_on(tmp_path: Path) -> None:
    data = run(tmp_path, "--prefix-cache", "state", "--fake-prefix-fault", "oversized")
    status = data["load"]["info"]["prefix_cache"]
    assert {e["outcome"] for e in status["warm"]["entries"]} == {"oversized"}
    assert status["warm"]["snapshots"] == 0
    turns = data["turns"]
    assert all(t["outcome"] == "done" for t in turns)  # every turn ran, in full
    assert {t["prefix_cache"]["outcome"] for t in turns} == {"oversized"}
    assert all(t["prefix_cache"]["store_bytes"] == 0 for t in turns)  # nothing kept
    assert all(
        t["prefix_cache"]["prompt_tokens_evaluated"] == t["prefix_cache"]["prompt_tokens"]
        for t in turns
    )
    assert data["prefix_cache_oversized"] == sorted(ALL_LABELS)
    # A refused snapshot is no measurement: the reserve stays at the bound.
    assert data["prefix_cache_budget"]["after_load"]["source"] == "estimate"
    s = data["summary"]["prefix_cache"]
    assert s["oversized"] == len(turns) and s["failures"] == len(turns)
    assert s["outcomes"] == {"oversized": len(turns)}
    assert "admission counted per snapshot (refused, never kept)" in data["_summary_md"]
    assert all(c["outcome"] == "cancelled" for c in data["cancellation"])


def test_a_restarted_child_gets_the_measured_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sysmem, "snapshot", lambda: calm(60))
    monkeypatch.setattr(runner, "RESTART_SETTLE_S", 0.0)
    limits: list[Any] = []
    start = runner._start_child

    def spy(provider: str, options: dict[str, Any], *a: Any, **k: Any) -> Any:
        limits.append(options.get("prefix_snapshot_limit_bytes"))
        return start(provider, options, *a, **k)

    monkeypatch.setattr(runner, "_start_child", spy)
    data = run(tmp_path, "--prefix-cache", "state", "--fake-crash-every", "3")
    restarts = [a for a in data["admissions"] if a["when"].startswith("restart")]
    assert restarts and all(a["admit"] for a in restarts)
    assert all("working_set" in a for a in restarts)
    measured = data["prefix_cache_budget"]["after_load"]["per_snapshot_bytes"]
    assert limits[0] == runner.snapshot_estimate_bytes(2048, "f16")
    assert limits[1:] == [measured] * len(restarts)
    # The run's own prefixes fit the measured size: nothing refused after a restart.
    outcomes = {t["prefix_cache"]["outcome"] for t in data["turns"] if "prefix_cache" in t}
    assert "oversized" not in outcomes and "hit" in outcomes
