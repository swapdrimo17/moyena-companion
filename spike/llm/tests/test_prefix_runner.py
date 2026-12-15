"""--prefix-cache: flags, admission and (later) end to end."""

from __future__ import annotations

from typing import Any

import pytest

from llm_spike import runner
from llm_spike.lifecycle import WorkingSet, expected_working_set

FAST = ("--settle-s", "0", "--idle-probe-s", "0", "--watchdog-grace-s", "0")


# --- flags ----------------------------------------------------------------------------


def test_flags() -> None:
    args = runner.parse_args([])
    assert args.prefix_cache == "off" and args.prefix_cache_verify == 0
    args = runner.parse_args(["--prefix-cache", "state", "--prefix-cache-verify", "3"])
    assert args.prefix_cache == "state" and args.prefix_cache_verify == 3
    options = runner.child_options(args, {}, 0)
    assert options["prefix_cache"] == "state"
    assert runner.child_options(runner.parse_args([]), {}, 0)["prefix_cache"] == "off"
    for bad in (
        ["--prefix-cache", "disk"],
        ["--prefix-cache-verify", "2"],  # needs --prefix-cache state
        ["--prefix-cache", "state", "--prefix-cache-verify", "-1"],
        ["--prefix-cache", "state", "--prefix-cache-verify", "x"],
    ):
        with pytest.raises(SystemExit):
            runner.parse_args(bad)


# --- admission ------------------------------------------------------------------------


def test_the_snapshot_store_counts_in_the_working_set() -> None:
    base = expected_working_set(516_000_000, 2048, 128)
    with_cache = expected_working_set(516_000_000, 2048, 128, prefix_cache_mb=256.0)
    assert with_cache.total_mb == pytest.approx(base.total_mb + 256.0)
    assert with_cache.to_dict()["prefix_cache_mb"] == 256.0
    assert WorkingSet(1.0, 2.0, 3.0, 4.0).total_mb == 10.0  # older callers unchanged


def test_reserve_from_the_largest_measured_snapshot() -> None:
    assert runner.prefix_reserve_mb("off", []) == 0.0
    assert runner.prefix_reserve_mb("state", []) == 256.0  # 4 x 64 MB before a measurement
    turns: list[dict[str, Any]] = [
        {"prefix_cache": {"outcome": "miss_first", "snapshot_bytes": 10 * 1024 * 1024}},
        {"prefix_cache": {"outcome": "hit", "snapshot_bytes": 30 * 1024 * 1024}},
        {"prefix_cache": {"outcome": "mismatch", "snapshot_bytes": None}},
        {"outcome": "crash"},
    ]
    assert runner.prefix_reserve_mb("state", turns) == 120.0
