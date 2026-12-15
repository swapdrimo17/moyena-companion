"""Memory parsers, with sample output from macOS and Linux."""

from __future__ import annotations

import json
import os
import sys

import pytest

from llm_spike import sysmem

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               12345.
Pages active:                            100000.
Pages inactive:                           98000.
Pages speculative:                         1000.
Pages throttled:                              0.
Pages wired down:                         90000.
Pages purgeable:                           2000.
"Translation faults":                 123456789.
Pages copy-on-write:                    1234567.
Pages zero filled:                     98765432.
Pages reactivated:                      1234567.
Pages purged:                            123456.
File-backed pages:                        50000.
Anonymous pages:                         150000.
Pages stored in compressor:              200000.
Pages occupied by compressor:             64000.
Decompressions:                         1234567.
Compressions:                           2345678.
Pageins:                                3456789.
Pageouts:                                 12345.
Swapins:                                 456789.
Swapouts:                                567890.
"""


def test_parse_vm_stat() -> None:
    out = sysmem.parse_vm_stat(VM_STAT)
    assert out["compressor_mb"] == 1000.0  # 64000 pages x 16 KB
    assert out["free_mb"] == round(12345 * 16384 / 2**20, 1)
    assert out["swapins"] == 456789 and out["swapouts"] == 567890
    assert "Translation faults" not in json.dumps(out)


def test_parse_swapusage() -> None:
    text = "total = 7168.00M  used = 6012.25M  free = 1155.75M  (encrypted)"
    assert sysmem.parse_swapusage(text) == {"swap_total_mb": 7168.0, "swap_used_mb": 6012.2}
    assert sysmem.parse_swapusage("total = 2.00G  used = 1.50G")["swap_used_mb"] == 1536.0


def test_parse_memory_pressure_and_level() -> None:
    assert sysmem.parse_memory_pressure("System-wide memory free percentage: 37%") == {
        "free_pct": 37
    }
    assert sysmem.parse_pressure_level("1\n") == "normal"
    assert sysmem.parse_pressure_level("2") == "warn"
    assert sysmem.parse_pressure_level("4") == "critical"
    assert sysmem.parse_pressure_level("") is None


def test_parse_linux_files() -> None:
    meminfo = (
        "MemTotal:  8000000 kB\nMemAvailable: 2000000 kB\n"
        "SwapTotal: 1048576 kB\nSwapFree: 524288 kB\n"
    )
    out = sysmem.parse_meminfo(meminfo)
    assert out["free_pct"] == 25 and out["swap_used_mb"] == 512.0
    assert sysmem.parse_proc_vmstat("pswpin 10\npswpout 20\nother 3\n") == {
        "swapins": 10,
        "swapouts": 20,
    }
    psi = "some avg10=1.50 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.25 avg60=0 avg300=0 total=1"
    assert sysmem.parse_psi(psi) == {"psi_some_avg10": 1.5, "psi_full_avg10": 0.25}
    status = "Name: x\nVmHWM:   204800 kB\nVmRSS:   102400 kB\n"
    assert sysmem.parse_proc_status(status) == {"rss_mb": 100.0, "peak_rss_mb": 200.0}


def test_delta_ignores_text_and_flags() -> None:
    before = {"swap_used_mb": 100.0, "pressure_level": "normal", "flag": True, "only_before": 1}
    after = {"swap_used_mb": 350.5, "pressure_level": "warn", "flag": False}
    assert sysmem.delta(before, after) == {"swap_used_mb": 250.5}


def test_gpu_cores_reads_only_the_core_count() -> None:
    data = {"SPDisplaysDataType": [{"sppci_model": "Apple M3", "sppci_cores": "8"}]}
    assert sysmem.gpu_cores(json.dumps(data)) == 8
    assert sysmem.gpu_cores("not json") is None


def test_live_readings_work_here() -> None:
    snap = sysmem.snapshot()
    assert "platform" in snap
    assert sysmem.process_memory(os.getpid()).get("rss_mb", 0) > 0
    info = sysmem.host_info()
    assert info["cpu_count"]
    assert "node" not in info and "hostname" not in info


def test_parse_footprint_and_vmmap() -> None:
    text = "=====\npython3.11 [4242]: 64-bit    Footprint: 812 MB (16384 bytes per page)\n====="
    assert sysmem.parse_footprint_tool(text) == {"footprint_tool_mb": 812.0}
    assert sysmem.parse_footprint_tool("Footprint: 1.5 GB") == {"footprint_tool_mb": 1536.0}
    assert sysmem.parse_footprint_tool("nothing here") == {}
    vmmap = "Physical footprint:         812.3M\nPhysical footprint (peak):  1.1G\n"
    assert sysmem.parse_vmmap_summary(vmmap) == {
        "vmmap_footprint_mb": 812.3,
        "vmmap_footprint_peak_mb": 1126.4,
    }


def test_darwin_available_estimate() -> None:
    vm = sysmem.parse_vm_stat(VM_STAT)
    expected = vm["free_mb"] + vm["inactive_mb"] + vm["speculative_mb"] + vm["purgeable_mb"]
    assert sysmem.darwin_available_estimate(vm) == round(expected, 1)
    assert sysmem.darwin_available_estimate({"free_mb": 1.0}) is None


def test_load_average_and_footprint_elsewhere() -> None:
    assert sysmem.load_average()["load_1m"] >= 0
    if sys.platform != "darwin":
        assert sysmem.footprint_once(os.getpid()) == {}
    assert "load_1m" in sysmem.snapshot()


SYSCTL = """kern.memorystatus_vm_pressure_level: 2
kern.memorystatus_level: 27
vm.swapusage: total = 7168.00M  used = 6012.25M  free = 1155.75M  (encrypted)
vm.pagesize: 16384
hw.memsize: 8589934592
"""


def test_parse_sysctl() -> None:
    assert sysmem.parse_sysctl(SYSCTL) == {
        "pressure_level": "warn",
        "free_pct": 27,
        "swap_total_mb": 7168.0,
        "swap_used_mb": 6012.2,
        "page_size": 16384,
        "ram_mb": 8192.0,
    }
    # An unknown level code is unknown, not a guess.
    assert sysmem.parse_sysctl("kern.memorystatus_vm_pressure_level: 0")["pressure_level"] is None
    assert sysmem.parse_sysctl("sysctl: unknown oid 'kern.memorystatus_level'") == {}


def test_quick_pressure_is_empty_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: False)
    assert sysmem.quick_pressure() == {}


def test_quick_pressure_falls_back_to_the_sysctl_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: True)
    monkeypatch.setattr(sysmem, "sysctl_int", lambda name: None)  # libc call failed
    monkeypatch.setattr(sysmem, "_sh", lambda cmd, timeout=10: SYSCTL)
    assert sysmem.quick_pressure() == {"pressure_level": "warn", "free_pct": 27}
    monkeypatch.setattr(sysmem, "_sh", lambda cmd, timeout=10: "")
    assert "pressure_level" not in sysmem.quick_pressure()  # unknown, and says so


# vm_stat from an Intel Mac (4 KB pages), trimmed.
VM_STAT_4K = """Mach Virtual Memory Statistics: (page size of 4096 bytes)
Pages free:                                5000.
Pages wired down:                        512000.
Pages occupied by compressor:             25600.
Pageins:                                  77777.
"""


def test_wired_memory_is_pages_wired_down_times_the_page_size() -> None:
    assert sysmem.parse_vm_stat(VM_STAT)["wired_mb"] == round(90000 * 16384 / 2**20, 1)
    out = sysmem.parse_vm_stat(VM_STAT_4K)
    assert out["wired_mb"] == 2000.0  # 512000 x 4 KB
    assert out["compressor_mb"] == 100.0 and out["pageins"] == 77777


def _fake_commands(cmd: list[str], timeout: float = 10) -> str:
    if cmd[0] == "vm_stat":
        return VM_STAT
    if cmd[:2] == ["sysctl", "vm.swapusage"]:
        return "vm.swapusage: total = 2048.00M  used = 512.00M  free = 1536.00M  (encrypted)\n"
    return ""


def test_sample_reading_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: True)
    monkeypatch.setattr(sysmem, "_sh", _fake_commands)
    monkeypatch.setattr(
        sysmem, "quick_pressure", lambda: {"pressure_level": "warn", "free_pct": 29}
    )
    out = sysmem.sample_reading()
    assert out["pressure_level"] == "warn" and out["free_pct"] == 29
    assert out["wired_mb"] == round(90000 * 16384 / 2**20, 1)
    assert out["swap_total_mb"] == 2048.0 and out["swap_used_mb"] == 512.0
    assert set(out) - {"load_1m"} == {
        "pressure_level",
        "free_pct",
        "wired_mb",
        "free_mb",
        "compressor_mb",
        "pageins",
        "swapins",
        "swapouts",
        "swap_total_mb",
        "swap_used_mb",
    }
    # Pressure unreadable: the key is there, and None.
    monkeypatch.setattr(sysmem, "quick_pressure", dict)
    assert sysmem.sample_reading()["pressure_level"] is None


def test_sample_reading_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: False)
    meminfo = "MemTotal: 8000000 kB\nMemAvailable: 2000000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
    monkeypatch.setattr(sysmem, "_read", lambda path: meminfo if path == "/proc/meminfo" else "")
    out = sysmem.sample_reading()
    assert out["pressure_level"] is None and out["free_pct"] == 25
    assert out["swap_total_mb"] == 0.0 and "wired_mb" not in out


def test_parse_proc_stat_reads_major_faults() -> None:
    # pid (comm with spaces) state ppid pgrp session tty tpgid flags minflt cminflt majflt
    text = "4242 (python3 -c x) S 1 4242 4242 0 -1 4194560 31337 0 271 0 12 3 0 0 20 0"
    assert sysmem.parse_proc_stat(text) == {"child_pageins": 271.0}
    assert sysmem.parse_proc_stat("") == {}
    assert sysmem.parse_proc_stat("1 (x) S 1") == {}


def test_child_pageins_are_read_here() -> None:
    if sys.platform == "linux":
        assert "child_pageins" in sysmem.process_memory(os.getpid())


# --- CPU ---------------------------------------------------------------------------


def test_parse_proc_pid_cpu_reads_utime_and_stime() -> None:
    # pid (comm) state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt
    # utime stime ...
    text = "4242 (python3 -c x) S 1 4242 4242 0 -1 4194560 31337 0 271 0 250 50 0 0 20 0"
    assert sysmem.parse_proc_pid_cpu(text, 100) == pytest.approx(3.0)
    assert sysmem.parse_proc_pid_cpu("", 100) is None
    assert sysmem.parse_proc_pid_cpu("1 (x) S 1 2 3", 100) is None
    assert sysmem.parse_proc_pid_cpu(text, 0) is None


def test_parse_proc_stat_cpu() -> None:
    text = "cpu  100 10 50 800 40 5 5 0 7 0\ncpu0 50 5 25 400 20 2 3 0 3 0\nintr 1 2 3\n"
    # total = user..steal = 1010; idle + iowait = 840; guest (7) is already in user
    assert sysmem.parse_proc_stat_cpu(text) == (170, 1010)
    assert sysmem.parse_proc_stat_cpu("intr 1\n") is None
    assert sysmem.parse_proc_stat_cpu("cpu 1 2\n") is None


def test_cpu_load_ticks_and_mach_time() -> None:
    # user, system, idle, nice
    assert sysmem.cpu_load_ticks([300, 100, 600, 0]) == (400, 1000)
    assert sysmem.cpu_load_ticks([1, 2]) is None
    # Apple silicon: 125/3 ns per tick, so 24,000,000 ticks are 1 s.
    assert sysmem.mach_to_seconds(24_000_000, 125, 3) == pytest.approx(1.0)
    assert sysmem.mach_to_seconds(2_000_000_000, 1, 1) == pytest.approx(2.0)  # Intel


def test_cpu_pct_and_busy_pct() -> None:
    assert sysmem.cpu_pct(0.5, 1.0) == 50.0
    assert sysmem.cpu_pct(3.2, 1.0) == 320.0  # more than one core
    assert sysmem.cpu_pct(None, 1.0) is None and sysmem.cpu_pct(1.0, None) is None
    assert sysmem.cpu_pct(1.0, 0.0) is None and sysmem.cpu_pct(-0.1, 1.0) is None
    assert sysmem.busy_pct(25, 100) == 25.0
    assert sysmem.busy_pct(0, 100) == 0.0
    assert sysmem.busy_pct(10, 0) is None and sysmem.busy_pct(-5, 100) is None
    assert sysmem.busy_pct(None, 100) is None and sysmem.busy_pct(150, 100) == 100.0


def test_process_cpu_seconds_on_macos_converts_mach_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: True)
    values = [0] * 35
    values[0], values[1] = 36_000_000, 12_000_000  # ri_user_time, ri_system_time
    monkeypatch.setattr(sysmem, "_darwin_rusage_values", lambda pid: values)
    monkeypatch.setattr(sysmem, "_mach_timebase", lambda: (125, 3))
    assert sysmem.process_cpu_seconds(1) == pytest.approx(2.0)
    # No timebase: no guess.
    monkeypatch.setattr(sysmem, "_mach_timebase", lambda: None)
    assert sysmem.process_cpu_seconds(1) is None
    monkeypatch.setattr(sysmem, "_mach_timebase", lambda: (1, 1))
    monkeypatch.setattr(sysmem, "_darwin_rusage_values", lambda pid: None)  # exited
    assert sysmem.process_cpu_seconds(1) is None


def test_system_cpu_ticks_on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "_is_darwin", lambda: True)
    monkeypatch.setattr(sysmem, "_darwin_host_cpu_ticks", lambda: [300, 100, 600, 0])
    assert sysmem.system_cpu_ticks() == (400, 1000)
    monkeypatch.setattr(sysmem, "_darwin_host_cpu_ticks", lambda: None)
    assert sysmem.system_cpu_ticks() is None


def test_cpu_reading_leaves_out_what_it_cannot_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sysmem, "process_cpu_seconds", lambda pid: 1.23456)
    monkeypatch.setattr(sysmem, "system_cpu_ticks", lambda: (40, 100))
    assert sysmem.cpu_reading(7) == {
        "child_cpu_s": 1.2346,
        "cpu_busy_ticks": 40,
        "cpu_total_ticks": 100,
    }
    assert "child_cpu_s" not in sysmem.cpu_reading(None)
    monkeypatch.setattr(sysmem, "process_cpu_seconds", lambda pid: None)
    monkeypatch.setattr(sysmem, "system_cpu_ticks", lambda: None)
    assert sysmem.cpu_reading(7) == {}


def test_cpu_is_read_here() -> None:
    if sys.platform != "linux":
        pytest.skip("live /proc readings")
    t0 = sysmem.process_cpu_seconds(os.getpid())
    sum(i * i for i in range(200_000))  # burn a little CPU
    t1 = sysmem.process_cpu_seconds(os.getpid())
    assert t0 is not None and t1 is not None and t1 >= t0
    ticks = sysmem.system_cpu_ticks()
    assert ticks is not None and 0 <= ticks[0] <= ticks[1]
