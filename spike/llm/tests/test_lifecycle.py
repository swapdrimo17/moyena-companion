"""Admission math, watchdog decisions and unload, without a model."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from typing import Any

import pytest

from llm_spike import lifecycle
from llm_spike.lifecycle import (
    AdmissionPolicy,
    CriticalWatchdog,
    WatchdogThread,
    admit,
    expected_working_set,
)
from llm_spike.runner import Child

# A calm 8 GB Mac: normal pressure, 48 % free, room in swap.
CALM = {
    "pressure_level": "normal",
    "ram_mb": 8192.0,
    "free_pct": 48,
    "free_mb": 300.0,
    "inactive_mb": 1600.0,
    "speculative_mb": 150.0,
    "purgeable_mb": 200.0,
    "swap_total_mb": 8192.0,
    "swap_used_mb": 6000.0,
}
# Qwen3.5-0.8B with n_ubatch 128 (the recommended default) and 512 (the old one).
SMALL = expected_working_set(516_000_000, n_ctx=2048, n_ubatch=128)
LARGE = expected_working_set(516_000_000, n_ctx=2048, n_ubatch=512)


def test_working_set_matches_the_llama_log() -> None:
    # weights 492.1 + KV 24 + recurrent 20 + Metal compute 499 + CPU compute 14 + child 100
    assert LARGE.weights_mb == pytest.approx(492.1, abs=0.1)
    assert LARGE.kv_mb == pytest.approx(44.0)
    assert LARGE.compute_mb == pytest.approx(513.0)
    assert LARGE.total_mb == pytest.approx(1149.1, abs=0.2)
    assert SMALL.compute_mb == pytest.approx(124.75 + 14, abs=0.1)
    assert expected_working_set(1, 2048, kv_type="q8_0").kv_mb < SMALL.kv_mb
    assert expected_working_set(1, 1024).kv_mb == pytest.approx(32.0)


def test_calm_machine_is_admitted_for_the_small_micro_batch() -> None:
    decision = admit(CALM, SMALL)
    assert decision.admit, decision.reasons
    assert decision.source == "kernel_free_pct"
    assert decision.required_mb == pytest.approx(1.7 * SMALL.total_mb, abs=0.1)
    assert decision.available_mb == pytest.approx(0.48 * 8192, abs=0.1)
    assert decision.predicted_free_pct_after == pytest.approx(
        48 - 100 * decision.required_mb / 8192, abs=0.1
    )
    assert decision.explain().startswith("admitted")
    assert decision.to_dict()["reasons"] == []


def test_the_old_default_needs_a_calmer_machine() -> None:
    # 1.7 x 1149 MB is about 24 points of an 8 GB Mac: measured min free 22-23 % from 46 %.
    assert not admit(CALM, LARGE).admit
    assert admit({**CALM, "free_pct": 50}, LARGE).admit


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"pressure_level": "warn"}, "memory pressure is warn"),
        ({"pressure_level": "critical"}, "memory pressure is critical"),
        ({"pressure_level": None}, "pressure level unknown"),
        ({"free_pct": 35}, "free memory would drop from 35%"),
        ({"swap_used_mb": 8000.0}, "swap nearly full"),
    ],
)
def test_refusals_say_why(change: dict[str, Any], reason: str) -> None:
    decision = admit({**CALM, **change}, SMALL)
    assert not decision.admit
    assert any(reason in r for r in decision.reasons), decision.reasons
    assert decision.explain().startswith("refused: ")


def test_vm_stat_fallback_without_the_kernel_percentage() -> None:
    snap = {k: v for k, v in CALM.items() if k != "free_pct"}
    decision = admit(snap, SMALL)
    # free 300 + speculative 150 + purgeable 200 + half of inactive 800 = 1450 MB, short
    # of 1.7 x 781 MB plus the 25 % reserve.
    assert decision.source == "vm_stat" and decision.available_mb == pytest.approx(1450.0)
    assert not decision.admit and "available memory" in decision.reasons[0]
    roomy = {**snap, "inactive_mb": 6000.0, "free_mb": 1500.0}
    assert admit(roomy, SMALL).admit


def test_missing_statistics_refuse() -> None:
    decision = admit({"pressure_level": "normal"}, 100.0)
    assert not decision.admit
    assert "memory statistics unavailable" in decision.reasons


def test_policy_can_relax_pressure_requirement() -> None:
    policy = AdmissionPolicy(require_normal=False)
    assert admit({**CALM, "pressure_level": "warn"}, SMALL, policy).admit


def test_no_swap_files_yet_is_not_a_full_swap() -> None:
    # A Mac that has not needed swap since boot reports total = 0, used = 0.
    decision = admit({**CALM, "swap_total_mb": 0.0, "swap_used_mb": 0.0}, SMALL)
    assert decision.admit, decision.reasons
    assert decision.swap_free_mb is None


@pytest.mark.parametrize("missing", ["swap_total_mb", "swap_used_mb"])
def test_missing_swap_figures_fail_closed(missing: str) -> None:
    snap = {k: v for k, v in CALM.items() if k != missing}
    decision = admit(snap, SMALL)
    assert not decision.admit
    assert decision.reasons == ("swap figures unavailable (cannot check swap headroom)",)


def test_no_swap_requirement_skips_the_swap_check() -> None:
    snap = {k: v for k, v in CALM.items() if not k.startswith("swap")}
    assert admit(snap, SMALL, AdmissionPolicy(min_swap_free_mb=0)).admit


def test_every_reason_is_reported_together() -> None:
    bad = {**CALM, "pressure_level": "warn", "free_pct": 20, "swap_used_mb": 8100.0}
    assert len(admit(bad, SMALL).reasons) == 3


# --- watchdog ------------------------------------------------------------------


def test_watchdog_needs_sustained_critical() -> None:
    dog = CriticalWatchdog(grace_s=2.5)
    readings = [(0.0, "normal"), (0.25, "critical"), (1.0, "critical"), (2.0, "critical")]
    assert not any(dog.observe(t, level) for t, level in readings)
    assert dog.observe(2.75, "critical")  # 2.5 s after the first critical reading
    assert dog.tripped and dog.longest_critical_s == pytest.approx(2.5)
    assert dog.observe(3.0, "normal")  # stays tripped


def test_watchdog_resets_on_a_non_critical_reading() -> None:
    dog = CriticalWatchdog(grace_s=2.5)
    for t in (0.0, 1.0, 2.0):
        assert not dog.observe(t, "critical")
    assert not dog.observe(2.25, "warn")
    for t in (2.5, 3.5, 4.5):
        assert not dog.observe(t, "critical")
    assert dog.observe(5.0, "critical")


def test_watchdog_ignores_unknown_readings() -> None:
    dog = CriticalWatchdog(grace_s=1.0)
    assert not dog.observe(0.0, "critical")
    assert not dog.observe(0.5, None)  # unknown: the clock keeps running
    assert dog.observe(1.0, "critical")


def test_watchdog_trips_on_a_long_unknown_stretch_while_active() -> None:
    dog = CriticalWatchdog(grace_s=2.5, unknown_grace_s=5.0)
    for t in (0.0, 1.0, 2.0, 3.0, 4.0):
        assert not dog.observe(t, None)
    assert dog.observe(5.0, None)
    assert dog.trip_kind == lifecycle.TRIP_UNKNOWN
    assert dog.stats()["unknown_readings"] == 6 and dog.stats()["tripped"] == "pressure_unknown"


def test_unknown_clock_resets_on_a_reading_or_when_idle() -> None:
    dog = CriticalWatchdog(unknown_grace_s=1.0)
    assert not dog.observe(0.0, None)
    assert not dog.observe(0.75, "normal")  # a known reading resets
    assert not dog.observe(1.0, None)
    assert not dog.observe(1.5, None, active=False)  # no model working: resets
    assert not dog.observe(2.0, None)
    assert not dog.observe(2.75, None)
    assert dog.observe(3.0, None)
    assert dog.longest_unknown_s == pytest.approx(1.0)


def test_unknown_readings_are_counted_even_when_they_cannot_trip() -> None:
    dog = CriticalWatchdog(unknown_grace_s=None)
    assert not any(dog.observe(float(t), None) for t in range(100))
    assert dog.unknown_readings == 100 and not dog.tripped


def test_watchdog_thread_trips_on_unknown_pressure() -> None:
    clock = iter(i * 0.5 for i in range(1000))
    trips: list[dict[str, Any]] = []
    phases = iter(["idle"] * 20 + ["load"] * 1000)
    thread = WatchdogThread(
        read=dict,  # nothing readable, as when sysctl fails
        on_trip=trips.append,
        unknown_grace_s=2.0,
        interval=0.001,
        phase=lambda: "load",
        active=lambda: next(phases) == "load",
        clock=lambda: next(clock),
    )
    thread.armed.set()
    thread.start()
    thread.join(2)
    assert len(trips) == 1
    assert trips[0]["kind"] == "pressure_unknown" and trips[0]["unknown_for_s"] == 2.0
    assert trips[0]["reason"] == "memory pressure unknown"
    # The 20 idle readings were counted but did not start the clock.
    assert thread.unknown_readings == 25


def test_a_failing_reader_is_an_unknown_reading() -> None:
    def broken() -> dict[str, Any]:
        raise OSError("sysctl failed")

    trips: list[dict[str, Any]] = []
    clock = iter(i * 1.0 for i in range(1000))
    thread = WatchdogThread(
        read=broken,
        on_trip=trips.append,
        unknown_grace_s=3.0,
        interval=0.001,
        clock=lambda: next(clock),
    )
    thread.armed.set()
    thread.start()
    thread.join(2)
    assert trips and trips[0]["kind"] == "pressure_unknown"


def test_transient_spike_like_the_measured_load_does_not_trip() -> None:
    # A 1.5 s critical blip at 4 Hz, as seen right after a default load.
    dog = CriticalWatchdog(grace_s=2.5)
    levels = ["normal"] * 4 + ["critical"] * 6 + ["warn"] * 8 + ["normal"] * 8
    assert not any(dog.observe(i * 0.25, lv) for i, lv in enumerate(levels))


def test_watchdog_thread_calls_back_once() -> None:
    readings = iter(["normal", "critical", "critical", "critical", "critical"] + ["critical"] * 50)
    clock = iter(i * 0.25 for i in range(1000))
    trips: list[dict[str, Any]] = []
    thread = WatchdogThread(
        read=lambda: {"pressure_level": next(readings)},
        on_trip=trips.append,
        grace_s=0.75,
        interval=0.001,
        phase=lambda: "generate",
        clock=lambda: next(clock),
    )
    thread.armed.set()
    thread.start()
    thread.join(2)
    assert len(trips) == 1
    assert trips[0]["phase"] == "generate" and trips[0]["critical_for_s"] == pytest.approx(0.75)
    assert trips[0]["reason"] == "memory pressure critical" and trips[0]["kind"] == "critical"


def test_disarmed_watchdog_reads_nothing() -> None:
    calls: list[int] = []

    def read() -> dict[str, Any]:
        calls.append(1)
        return {"pressure_level": "critical"}

    thread = WatchdogThread(
        read=read,
        on_trip=lambda _: None,
        interval=0.001,
    )
    thread.start()
    time.sleep(0.05)
    thread.halt()
    assert calls == []


# --- unload, idle unload and kill (fake backend in a real child) ---------------------


def _loaded_child(**options: Any) -> Child:
    child = Child("fake")
    event = child.call({"op": "load", "options": {"fake_ballast_mb": 64, **options}}, 30)
    assert event["ev"] == "loaded"
    return child


def test_unload_frees_memory_and_reports_it() -> None:
    child = _loaded_child()
    try:
        result = lifecycle.unload_or_kill(child, timeout_s=10)
        assert result["how"] == "unload" and result["was_loaded"] is True
        if "footprint_mb" in result["returned_mb"]:
            assert result["returned_mb"]["footprint_mb"] > 40  # the 64 MB ballast
        assert result["unload_s"] < 5
        # The process is still usable: it can load again.
        assert child.call({"op": "load", "options": {}}, 30)["ev"] == "loaded"
        assert child.call({"op": "unload"}, 10)["ev"] == "unloaded"
    finally:
        child.close()


def test_unload_falls_back_to_kill_when_the_child_is_busy() -> None:
    child = _loaded_child(fake_token_delay=0.05)
    try:
        from llm_spike.worker import build_request  # noqa: PLC0415

        request = {**build_request("Hello.", "expression_first", schema=None), "max_tokens": 400}
        child.send({"op": "generate", "request": request})
        time.sleep(0.2)
        result = lifecycle.unload_or_kill(child, timeout_s=0.3)
        assert result["how"] == "kill"
        assert not child.proc.is_alive()
    finally:
        child.close()


def test_idle_unloader_unloads_after_idle_time() -> None:
    child = _loaded_child()
    done: list[dict[str, Any]] = []
    idle = lifecycle.IdleUnloader(child, idle_s=0.3, on_unload=done.append, tick_s=0.02)
    try:
        idle.busy.set()
        idle.start()
        time.sleep(0.5)
        assert done == []  # busy: the idle clock does not run
        idle.busy.clear()
        idle.touch()
        idle.join(5)
        assert done and done[0]["reason"] == "idle" and done[0]["how"] == "unload"
        assert done[0]["idle_s"] >= 0.3
    finally:
        idle.halt()
        child.close()


def test_kill_during_load_is_fast() -> None:
    child = Child("fake")
    try:
        child.send({"op": "load", "options": {"fake_load_s": 30}})
        time.sleep(0.3)
        assert child.kill() < 2.0
        assert not child.proc.is_alive()
    finally:
        child.close()


def test_llama_kwargs_pass_only_given_settings() -> None:
    from llm_spike.worker import BackendError, llama_kwargs  # noqa: PLC0415

    types = {"f16": 1, "q8_0": 8, "q4_0": 2}
    base = {"model_path": "m.gguf", "n_ctx": "2048", "n_gpu_layers": -1}
    assert llama_kwargs(base, types) == {"model_path": "m.gguf", "n_ctx": 2048, "n_gpu_layers": -1}
    out = llama_kwargs(
        {**base, "n_ubatch": 128, "flash_attn": 0, "type_k": "q8_0", "metal_residency": False},
        types,
    )
    assert out["n_ubatch"] == 128 and out["flash_attn"] is False and out["type_k"] == 8
    assert "metal_residency" not in out  # an environment switch, not a Llama argument
    with pytest.raises(BackendError):
        llama_kwargs({**base, "type_v": "q5_9"}, types)


def test_llama_kwargs_pass_thread_counts_through() -> None:
    from llm_spike.worker import BackendError, llama_kwargs  # noqa: PLC0415

    types = {"f16": 1, "q8_0": 8, "q4_0": 2}
    base = {"model_path": "m.gguf", "n_ctx": 2048, "n_gpu_layers": 0}
    out = llama_kwargs({**base, "n_threads": "4", "n_threads_batch": 8}, types)
    assert out["n_threads"] == 4 and out["n_threads_batch"] == 8 and out["n_gpu_layers"] == 0
    # CPU-only keeps the KV cache and batched ops off the GPU as well.
    assert out["offload_kqv"] is False and out["op_offload"] is False
    metal = llama_kwargs({**base, "n_gpu_layers": -1}, types)
    assert "offload_kqv" not in metal and "op_offload" not in metal
    # Not given (None): llama.cpp picks its own.
    out = llama_kwargs({**base, "n_threads": None, "n_threads_batch": None}, types)
    assert "n_threads" not in out and "n_threads_batch" not in out
    for key in ("n_threads", "n_threads_batch"):
        with pytest.raises(BackendError):
            llama_kwargs({**base, key: 0}, types)


def test_backend_label() -> None:
    from llm_spike.worker import backend_label  # noqa: PLC0415

    assert backend_label(0) == "cpu"
    assert backend_label(-1) == "metal" and backend_label(99) == "metal"


class _Replies:
    """A ChildLike that answers `unload` with a fixed event."""

    def __init__(self, event: dict[str, Any]) -> None:
        self.event = event
        self.killed = False

    @property
    def pid(self) -> int:
        return 0

    def send(self, msg: dict[str, Any]) -> None:
        pass

    def events(self, timeout: float) -> Iterator[tuple[float, dict[str, Any]]]:
        yield 0.0, self.event

    def kill(self) -> float:
        self.killed = True
        return 0.001


@pytest.mark.parametrize(
    "event",
    [
        {"ev": "unloaded", "was_loaded": False},
        {"ev": "unloaded"},  # an old or confused worker
        {"ev": "unloaded", "was_loaded": "yes"},
    ],
)
def test_unload_is_confirmed_only_when_a_model_was_loaded(event: dict[str, Any]) -> None:
    child = _Replies(event)
    result = lifecycle.unload_or_kill(child)
    assert result["how"] == "kill" and child.killed
    assert result["why"].startswith("unload not confirmed")
    confirmed = _Replies({"ev": "unloaded", "was_loaded": True, "unload_s": 0.01})
    assert lifecycle.unload_or_kill(confirmed)["how"] == "unload" and not confirmed.killed


def test_unloading_a_child_that_never_loaded_kills_it() -> None:
    child = Child("fake")
    try:
        result = lifecycle.unload_or_kill(child, timeout_s=10)
        assert result["how"] == "kill" and "was_loaded False" in result["why"]
        assert not child.proc.is_alive()
    finally:
        child.close()


def test_a_loaded_fake_without_ballast_unloads() -> None:
    child = _loaded_child(fake_ballast_mb=0)
    try:
        result = lifecycle.unload_or_kill(child, timeout_s=10)
        assert result["how"] == "unload" and result["was_loaded"] is True
        # A second unload has nothing to free: not confirmed, so killed.
        assert lifecycle.unload_or_kill(child, timeout_s=10)["how"] == "kill"
    finally:
        child.close()


def test_a_cpu_only_child_creates_no_metal_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """The env switch is set before llama_cpp is imported (the import here fails on
    purpose, so no runtime is loaded)."""
    import builtins  # noqa: PLC0415

    from llm_spike.worker import BackendError, LlamaBackend  # noqa: PLC0415

    # Set first, so monkeypatch records the variable's real state and puts it back:
    # load() writes to os.environ itself, and a leak would turn Metal off in later tests.
    monkeypatch.setenv("GGML_METAL_DEVICES", "unset-below")
    monkeypatch.delenv("GGML_METAL_DEVICES")
    real_import = builtins.__import__
    seen: dict[str, str | None] = {}

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "llama_cpp":
            seen["env"] = os.environ.get("GGML_METAL_DEVICES")
            raise ImportError("not in this test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(BackendError):
        LlamaBackend().load({"model_path": "m.gguf", "n_ctx": 2048, "n_gpu_layers": 0})
    assert seen["env"] == "0"
    monkeypatch.delenv("GGML_METAL_DEVICES", raising=False)
    seen.clear()
    with pytest.raises(BackendError):
        LlamaBackend().load({"model_path": "m.gguf", "n_ctx": 2048, "n_gpu_layers": -1})
    assert seen["env"] is None


def test_weight_repacking_is_switched_off_only_for_the_load() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from llm_spike.worker import weight_repacking  # noqa: PLC0415

    def defaults() -> Any:
        return SimpleNamespace(use_extra_bufts=True)

    low_level = SimpleNamespace(llama_model_default_params=defaults)
    with weight_repacking(low_level, True):
        assert low_level.llama_model_default_params().use_extra_bufts is True
    with pytest.raises(RuntimeError), weight_repacking(low_level, False):
        assert low_level.llama_model_default_params().use_extra_bufts is False
        raise RuntimeError("a failed load must restore the default too")
    assert low_level.llama_model_default_params is defaults


def test_cpu_repack_stays_on_by_default() -> None:
    from llm_spike.runner import parse_args  # noqa: PLC0415

    assert parse_args([]).no_cpu_repack is False
    assert parse_args(["--no-cpu-repack"]).no_cpu_repack is True


def test_no_cpu_repack_reaches_the_child_options() -> None:
    from llm_spike.runner import child_options, parse_args  # noqa: PLC0415

    base = {"model_path": "m.gguf", "sampling": {"temperature": 0.7}}
    off = child_options(parse_args(["--no-cpu-repack", "--gpu-layers", "0"]), base, 0)
    assert off["cpu_repack"] is False
    assert off["model_path"] == "m.gguf" and off["n_gpu_layers"] == 0
    assert child_options(parse_args([]), base, 0)["cpu_repack"] is True
