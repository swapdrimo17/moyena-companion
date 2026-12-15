"""System and child-process memory and CPU readings. System totals only; no process or
app names.

macOS: sysctl (pressure level, swap), vm_stat (compressor, swap-ins and -outs),
memory_pressure (free percentage), and proc_pid_rusage for the child's
physical footprint (ri_phys_footprint, the same number as task_info's
phys_footprint and Activity Monitor's Memory column, including Metal buffers
the process owns), cross-checked a few times per run with `footprint -p` or
`vmmap --summary`. Linux: /proc.
CPU: the child's user plus system CPU time (proc_pid_rusage on macOS, converted from
Mach absolute time units; /proc/PID/stat on Linux) and the system's busy and total CPU
ticks (host_statistics HOST_CPU_LOAD_INFO on macOS; /proc/stat on Linux).
The parsers are pure functions so they can be tested anywhere.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

MB = 1024 * 1024
PRESSURE_LEVELS = {1: "normal", 2: "warn", 4: "critical"}
PRESSURE_RANK = {"normal": 0, "warn": 1, "critical": 2}

_VM_STAT_PAGES = {
    "Pages free": "free_mb",
    "Pages active": "active_mb",
    "Pages inactive": "inactive_mb",
    "Pages speculative": "speculative_mb",
    "Pages wired down": "wired_mb",
    "Pages occupied by compressor": "compressor_mb",
    "Pages stored in compressor": "compressed_data_mb",
    "Pages purgeable": "purgeable_mb",
    "File-backed pages": "file_backed_mb",
    "Anonymous pages": "anonymous_mb",
}
_VM_STAT_COUNTS = {
    "Swapins": "swapins",
    "Swapouts": "swapouts",
    "Pageins": "pageins",
    "Pageouts": "pageouts",
}


def _is_darwin() -> bool:
    """A call, not a literal comparison, so mypy checks both branches on every platform."""
    return sys.platform == "darwin"


def _sh(cmd: list[str], timeout: float = 10) -> str:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# --- pure parsers ------------------------------------------------------------


def parse_vm_stat(text: str) -> dict[str, float]:
    page = re.search(r"page size of (\d+) bytes", text)
    page_size = int(page.group(1)) if page else 16384
    out: dict[str, float] = {}
    for line in text.splitlines():
        name, _, value = line.partition(":")
        value = value.strip().rstrip(".")
        if not value.isdigit():
            continue
        name = name.strip().strip('"')
        if name in _VM_STAT_PAGES:
            out[_VM_STAT_PAGES[name]] = round(int(value) * page_size / MB, 1)
        elif name in _VM_STAT_COUNTS:
            out[_VM_STAT_COUNTS[name]] = int(value)
    return out


def parse_swapusage(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for key in ("total", "used"):
        m = re.search(rf"{key} = ([\d.]+)([MG])", text)
        if m:
            value = float(m.group(1)) * (1024 if m.group(2) == "G" else 1)
            out[f"swap_{key}_mb"] = round(value, 1)
    return out


def parse_memory_pressure(text: str) -> dict[str, float]:
    m = re.search(r"free percentage: (\d+)%", text)
    return {"free_pct": int(m.group(1))} if m else {}


def parse_pressure_level(text: str) -> str | None:
    text = text.strip()
    return PRESSURE_LEVELS.get(int(text)) if text.isdigit() else None


def parse_meminfo(text: str) -> dict[str, float]:
    raw: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"(\w+):\s+(\d+) kB", line)
        if m:
            raw[m.group(1)] = int(m.group(2))
    out: dict[str, float] = {}
    if "MemTotal" in raw:
        out["ram_mb"] = round(raw["MemTotal"] / 1024, 1)
    if "MemAvailable" in raw:
        out["available_mb"] = round(raw["MemAvailable"] / 1024, 1)
        if raw.get("MemTotal"):
            out["free_pct"] = round(100 * raw["MemAvailable"] / raw["MemTotal"])
    if "SwapTotal" in raw and "SwapFree" in raw:
        out["swap_total_mb"] = round(raw["SwapTotal"] / 1024, 1)
        out["swap_used_mb"] = round((raw["SwapTotal"] - raw["SwapFree"]) / 1024, 1)
    return out


def parse_proc_vmstat(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key in ("pswpin", "pswpout") and value.strip().isdigit():
            out["swapins" if key == "pswpin" else "swapouts"] = int(value)
    return out


def parse_psi(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for line in text.splitlines():
        m = re.match(r"(some|full) avg10=([\d.]+)", line)
        if m:
            out[f"psi_{m.group(1)}_avg10"] = float(m.group(2))
    return out


def parse_proc_status(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, name in (("VmRSS", "rss_mb"), ("VmHWM", "peak_rss_mb")):
        m = re.search(rf"{key}:\s+(\d+) kB", text)
        if m:
            out[name] = round(int(m.group(1)) / 1024, 1)
    return out


def parse_proc_stat(text: str) -> dict[str, float]:
    """/proc/PID/stat (Linux): major faults (pages read in from disk) as child_pageins,
    the nearest thing to macOS's ri_pageins. The name may hold spaces, so split after
    its closing parenthesis; majflt is field 12, the 10th after it."""
    _, sep, rest = text.rpartition(")")
    fields = rest.split()
    if not sep or len(fields) < 10 or not fields[9].isdigit():
        return {}
    return {"child_pageins": float(fields[9])}


def parse_proc_pid_cpu(text: str, clk_tck: int) -> float | None:
    """/proc/PID/stat (Linux): utime + stime (fields 14 and 15, in clock ticks) in seconds.
    Fields are counted after the name's closing parenthesis, as in parse_proc_stat."""
    _, sep, rest = text.rpartition(")")
    fields = rest.split()
    if not sep or len(fields) < 13 or clk_tck <= 0:
        return None
    utime, stime = fields[11], fields[12]
    if not (utime.isdigit() and stime.isdigit()):
        return None
    return (int(utime) + int(stime)) / clk_tck


def parse_proc_stat_cpu(text: str) -> tuple[int, int] | None:
    """/proc/stat (Linux): (busy, total) ticks over all CPUs from the first "cpu" line.
    Total is user..steal (guest time is already inside user); idle and iowait are not busy."""
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] != "cpu":
            continue
        values = [int(v) for v in parts[1:9] if v.isdigit()]
        if len(values) < 4:
            return None
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return total - idle, total
    return None


# host_cpu_load_info's cpu_ticks order (<mach/machine.h>): user, system, idle, nice.
CPU_STATE_USER, CPU_STATE_SYSTEM, CPU_STATE_IDLE, CPU_STATE_NICE = 0, 1, 2, 3


def cpu_load_ticks(ticks: list[int]) -> tuple[int, int] | None:
    """macOS HOST_CPU_LOAD_INFO cpu_ticks (summed over all CPUs) as (busy, total)."""
    if len(ticks) < 4:
        return None
    busy = ticks[CPU_STATE_USER] + ticks[CPU_STATE_SYSTEM] + ticks[CPU_STATE_NICE]
    return busy, busy + ticks[CPU_STATE_IDLE]


def mach_to_seconds(ticks: int, numer: int, denom: int) -> float:
    """Mach absolute time units to seconds (mach_timebase_info: ns = ticks x numer / denom;
    1/1 on Intel, 125/3 on Apple silicon)."""
    return ticks * numer / denom / 1e9


def cpu_pct(cpu_s: float | None, wall_s: float | None) -> float | None:
    """CPU time over wall time as a percentage of one core (400 = four cores busy).
    None when either is missing, the wall time is not positive, or the CPU time went
    backwards (a different process)."""
    if cpu_s is None or wall_s is None or wall_s <= 0 or cpu_s < 0:
        return None
    return round(100 * cpu_s / wall_s, 1)


def busy_pct(busy_ticks: float | None, total_ticks: float | None) -> float | None:
    """System CPU busy share between two readings, 0-100 (all CPUs together). None when
    either is missing, no ticks passed, or the counters went backwards (wrapped)."""
    if busy_ticks is None or total_ticks is None or total_ticks <= 0 or busy_ticks < 0:
        return None
    return round(min(100.0, 100 * busy_ticks / total_ticks), 1)


def parse_footprint_tool(text: str) -> dict[str, float]:
    """`footprint -p PID` (macOS): '... Footprint: 812 MB (16384 bytes per page)'."""
    m = re.search(r"Footprint:\s*([\d.]+)\s*(KB|MB|GB)", text)
    if not m:
        return {}
    scale = {"KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}[m.group(2)]
    return {"footprint_tool_mb": round(float(m.group(1)) * scale, 1)}


def parse_vmmap_summary(text: str) -> dict[str, float]:
    """`vmmap --summary PID` (macOS): 'Physical footprint:  812.3M' and its peak."""
    out: dict[str, float] = {}
    scale = {"K": 1 / 1024, "M": 1.0, "G": 1024.0}
    for label, key in (
        ("Physical footprint", "vmmap_footprint_mb"),
        ("Physical footprint (peak)", "vmmap_footprint_peak_mb"),
    ):
        m = re.search(rf"^{re.escape(label)}:\s*([\d.]+)([KMG])", text, re.M)
        if m:
            out[key] = round(float(m.group(1)) * scale[m.group(2)], 1)
    return out


def sysctl_int(name: str) -> int | None:
    """An integer sysctl through libc (no subprocess; cheap enough for a 4-10 Hz watchdog)."""
    if not _is_darwin():
        return None
    global _libc  # noqa: PLW0603 - load the library once
    if _libc is None:
        try:
            _libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
        except OSError:
            _libc = False
    if not _libc:
        return None
    value = ctypes.c_int64(0)
    size = ctypes.c_size_t(ctypes.sizeof(value))
    if _libc.sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
        return None
    if size.value == 4:
        return ctypes.c_int32(value.value & 0xFFFFFFFF).value
    return value.value


_libc: Any = None


_PRESSURE_SYSCTLS = ("kern.memorystatus_vm_pressure_level", "kern.memorystatus_level")


def parse_sysctl(text: str) -> dict[str, Any]:
    """`sysctl NAME ...` output ("name: value" lines, macOS) into the snapshot keys:
    pressure level, the kernel's free percentage, swap, page size and RAM."""
    raw: dict[str, str] = {}
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        if sep:
            raw[name.strip()] = value.strip()
    out: dict[str, Any] = {}
    level = raw.get("kern.memorystatus_vm_pressure_level", "")
    if level.isdigit():
        out["pressure_level"] = PRESSURE_LEVELS.get(int(level))
    free = raw.get("kern.memorystatus_level", "")
    if free.isdigit():
        out["free_pct"] = int(free)
    if "vm.swapusage" in raw:
        out.update(parse_swapusage(raw["vm.swapusage"]))
    for key in ("vm.pagesize", "hw.pagesize"):
        if raw.get(key, "").isdigit():
            out["page_size"] = int(raw[key])
            break
    if raw.get("hw.memsize", "").isdigit():
        out["ram_mb"] = round(int(raw["hw.memsize"]) / MB, 1)
    return out


def quick_pressure() -> dict[str, Any]:
    """Pressure level and the kernel's free percentage (`memory_pressure`'s "free
    percentage", kern.memorystatus_level), through libc; if that fails, through one
    `sysctl` call. Empty off macOS, and the level is missing (unknown) if neither works:
    the watchdog counts that and trips on a long stretch of it."""
    out: dict[str, Any] = {}
    if not _is_darwin():
        return out
    level = sysctl_int("kern.memorystatus_vm_pressure_level")
    if level is not None and level in PRESSURE_LEVELS:
        out["pressure_level"] = PRESSURE_LEVELS[level]
    free = sysctl_int("kern.memorystatus_level")
    if free is not None:
        out["free_pct"] = free
    if "pressure_level" not in out:
        fallback = parse_sysctl(_sh(["sysctl", *_PRESSURE_SYSCTLS], timeout=2))
        for key in ("pressure_level", "free_pct"):
            if key not in out and fallback.get(key) is not None:
                out[key] = fallback[key]
    return out


def darwin_available_estimate(vm: dict[str, float]) -> float | None:
    """free + inactive + speculative + purgeable pages, in MB. An estimate of what the
    kernel could hand out without swapping (macOS has no MemAvailable)."""
    parts = [vm.get(k) for k in ("free_mb", "inactive_mb", "speculative_mb", "purgeable_mb")]
    if any(p is None for p in parts):
        return None
    return round(sum(p for p in parts if p is not None), 1)


def delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, float]:
    return {
        k: round(after[k] - before[k], 1)
        for k in before
        if k in after
        and isinstance(before[k], int | float)
        and isinstance(after[k], int | float)
        and not isinstance(before[k], bool)
    }


# --- live readings -------------------------------------------------------------


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def pressure_and_swap() -> dict[str, Any]:
    """Cheap reading for the sampler: pressure level and swap in use."""
    out: dict[str, Any]
    if _is_darwin():
        out = {
            "pressure_level": parse_pressure_level(
                _sh(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"])
            )
        }
        out.update(parse_swapusage(_sh(["sysctl", "-n", "vm.swapusage"])))
        out.update(load_average())
        return out
    out = {"pressure_level": None}
    out.update({k: v for k, v in parse_meminfo(_read("/proc/meminfo")).items() if "swap" in k})
    out.update(load_average())
    out.update(parse_psi(_read("/proc/pressure/memory")))
    return out


# The vm_stat figures the 5 Hz sampler keeps. Wired: "Pages wired down" x page size,
# which is where Metal's resident buffers show up (the child's footprint misses them).
SAMPLE_VM_KEYS = ("wired_mb", "free_mb", "compressor_mb", "pageins", "swapins", "swapouts")


def sample_reading() -> dict[str, Any]:
    """The sampler's reading, cheap enough for 5 Hz: pressure level, the kernel's free
    percentage, wired memory, swap and load. macOS: sysctl through libc, plus one
    `vm_stat` and one `sysctl vm.swapusage`. The level is None when it can't be read."""
    out: dict[str, Any]
    if _is_darwin():
        out = {"pressure_level": None, **quick_pressure()}
        vm = parse_vm_stat(_sh(["vm_stat"], timeout=2))
        out.update({k: vm[k] for k in SAMPLE_VM_KEYS if k in vm})
        out.update(parse_sysctl(_sh(["sysctl", "vm.swapusage"], timeout=2)))
        out.update(load_average())
        return out
    out = {"pressure_level": None}
    meminfo = parse_meminfo(_read("/proc/meminfo"))
    out.update({k: v for k, v in meminfo.items() if "swap" in k or k == "free_pct"})
    out.update(load_average())
    out.update(parse_psi(_read("/proc/pressure/memory")))
    return out


def snapshot() -> dict[str, Any]:
    """Full system memory reading for before/after comparisons."""
    out: dict[str, Any] = {"platform": sys.platform}
    if _is_darwin():
        mem = _sh(["sysctl", "-n", "hw.memsize"]).strip()
        if mem.isdigit():
            out["ram_mb"] = round(int(mem) / MB, 1)
        out.update(pressure_and_swap())
        vm = parse_vm_stat(_sh(["vm_stat"]))
        out.update(vm)
        available = darwin_available_estimate(vm)
        if available is not None:
            out["available_mb"] = available
        out.update(parse_memory_pressure(_sh(["memory_pressure"], timeout=20)))
        out.update(load_average())
        return out
    out.update(parse_meminfo(_read("/proc/meminfo")))
    out.update(parse_proc_vmstat(_read("/proc/vmstat")))
    out.update(parse_psi(_read("/proc/pressure/memory")))
    out["pressure_level"] = None
    out.update(load_average())
    return out


def load_average() -> dict[str, float]:
    """System run-queue load (1 min). Totals only."""
    try:
        one, _, _ = os.getloadavg()
    except OSError:
        return {}
    return {"load_1m": round(one, 2)}


def footprint_once(pid: int) -> dict[str, float]:
    """One cross-check of the child's physical footprint with Apple's own tools (slow,
    about a second; called a few times per run, not by the sampler)."""
    out: dict[str, float] = {}
    if sys.platform == "darwin":
        out = parse_footprint_tool(_sh(["footprint", "-p", str(pid)], timeout=20))
        if not out:
            out = parse_vmmap_summary(_sh(["vmmap", "--summary", str(pid)], timeout=30))
    return out


class _RusageInfoV4(ctypes.Structure):
    # <sys/resource.h>: 16-byte uuid, then 35 uint64 fields up to rusage_info_v4.
    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("values", ctypes.c_uint64 * 35)]


_V0_PAGEINS, _V0_RESIDENT, _V0_FOOTPRINT, _V4_LIFETIME_MAX_FOOTPRINT = 4, 6, 7, 28
_libproc: Any = None


def _darwin_rusage_values(pid: int) -> Any:
    """proc_pid_rusage(pid, RUSAGE_INFO_V4): the 35 values after the uuid, or None."""
    global _libproc  # noqa: PLW0603 - load the library once
    if _libproc is None:
        try:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        except OSError:
            _libproc = False
    if not _libproc:
        return None
    info = _RusageInfoV4()
    if _libproc.proc_pid_rusage(pid, 4, ctypes.byref(info)) != 0:
        return None
    return info.values


def _darwin_rusage(pid: int) -> dict[str, float]:
    values = _darwin_rusage_values(pid)
    if values is None:
        return {}
    out = {
        "rss_mb": round(values[_V0_RESIDENT] / MB, 1),
        "footprint_mb": round(values[_V0_FOOTPRINT] / MB, 1),
        "child_pageins": float(values[_V0_PAGEINS]),
    }
    lifetime = values[_V4_LIFETIME_MAX_FOOTPRINT]
    # Sanity check on the v4 layout: the peak can't be below the current value.
    if values[_V0_FOOTPRINT] <= lifetime < 256 * 1024 * MB:
        out["lifetime_max_footprint_mb"] = round(lifetime / MB, 1)
    return out


def process_memory(pid: int) -> dict[str, float]:
    """Memory of one process (the child). Empty if it has exited."""
    if _is_darwin():
        out = _darwin_rusage(pid)
        if not out:
            rss = _sh(["ps", "-o", "rss=", "-p", str(pid)]).strip()
            if rss.isdigit():
                out = {"rss_mb": round(int(rss) / 1024, 1)}
        return out
    out = parse_proc_status(_read(f"/proc/{pid}/status"))
    if out:
        out.update(parse_proc_stat(_read(f"/proc/{pid}/stat")))
    return out


# rusage_info_v0: ri_user_time and ri_system_time come first after the uuid.
_V0_USER_TIME, _V0_SYSTEM_TIME = 0, 1
HOST_CPU_LOAD_INFO = 3  # <mach/host_info.h>, a host_statistics flavor
HOST_CPU_LOAD_INFO_COUNT = 4  # natural_t cpu_ticks[CPU_STATE_MAX]
_libsystem: Any = None
_timebase: tuple[int, int] | None = None
_host_port: int | None = None


class _TimebaseInfo(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def _darwin_libsystem() -> Any:
    global _libsystem  # noqa: PLW0603 - load the library once
    if _libsystem is None:
        try:
            _libsystem = ctypes.CDLL("/usr/lib/libSystem.dylib")
        except OSError:
            _libsystem = False
    return _libsystem or None


def _mach_timebase() -> tuple[int, int] | None:
    """mach_timebase_info (numer, denom), read once; None if it can't be read."""
    global _timebase  # noqa: PLW0603 - read once
    if _timebase is None:
        lib = _darwin_libsystem()
        if lib is None:
            return None
        info = _TimebaseInfo()
        if lib.mach_timebase_info(ctypes.byref(info)) != 0 or not info.numer or not info.denom:
            return None
        _timebase = (int(info.numer), int(info.denom))
    return _timebase


def _darwin_host_cpu_ticks() -> list[int] | None:
    """host_statistics(HOST_CPU_LOAD_INFO): cpu_ticks summed over all CPUs. The host port
    is taken once and kept (each mach_host_self() call adds a reference)."""
    global _host_port  # noqa: PLW0603 - one host port for the process
    lib = _darwin_libsystem()
    if lib is None:
        return None
    if _host_port is None:
        lib.mach_host_self.restype = ctypes.c_uint32
        lib.mach_host_self.argtypes = []
        _host_port = int(lib.mach_host_self())
    ticks = (ctypes.c_uint32 * HOST_CPU_LOAD_INFO_COUNT)()
    count = ctypes.c_uint32(HOST_CPU_LOAD_INFO_COUNT)
    status = lib.host_statistics(
        ctypes.c_uint32(_host_port),
        ctypes.c_int(HOST_CPU_LOAD_INFO),
        ctypes.byref(ticks),
        ctypes.byref(count),
    )
    if status != 0 or count.value < HOST_CPU_LOAD_INFO_COUNT:
        return None
    return [int(t) for t in ticks]


def process_cpu_seconds(pid: int) -> float | None:
    """User plus system CPU time of one process (the child), in seconds. None if it has
    exited or can't be read."""
    if _is_darwin():
        values = _darwin_rusage_values(pid)
        timebase = _mach_timebase()
        if values is None or timebase is None:
            return None
        ticks = int(values[_V0_USER_TIME]) + int(values[_V0_SYSTEM_TIME])
        return mach_to_seconds(ticks, *timebase)
    try:
        clk_tck = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        return None
    return parse_proc_pid_cpu(_read(f"/proc/{pid}/stat"), clk_tck)


def system_cpu_ticks() -> tuple[int, int] | None:
    """(busy, total) CPU ticks of the whole system since boot, all CPUs together."""
    if _is_darwin():
        ticks = _darwin_host_cpu_ticks()
        return cpu_load_ticks(ticks) if ticks is not None else None
    return parse_proc_stat_cpu(_read("/proc/stat"))


def cpu_reading(pid: int | None) -> dict[str, float]:
    """The sampler's CPU reading: the child's CPU seconds (`child_cpu_s`) and the system's
    cumulative busy and total ticks. Keys are left out when they can't be read."""
    out: dict[str, float] = {}
    if pid is not None:
        child = process_cpu_seconds(pid)
        if child is not None:
            out["child_cpu_s"] = round(child, 4)
    system = system_cpu_ticks()
    if system is not None:
        out["cpu_busy_ticks"], out["cpu_total_ticks"] = system
    return out


def host_info() -> dict[str, Any]:
    """Machine facts for the report. No host name, user name or serial number."""
    info: dict[str, Any] = {
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }
    if sys.platform == "darwin":
        info["macos_version"] = _sh(["sw_vers", "-productVersion"]).strip()
        info["macos_build"] = _sh(["sw_vers", "-buildVersion"]).strip()
        info["chip"] = _sh(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
        info["model"] = _sh(["sysctl", "-n", "hw.model"]).strip()
        mem = _sh(["sysctl", "-n", "hw.memsize"]).strip()
        if mem.isdigit():
            info["ram_gb"] = round(int(mem) / 2**30, 1)
        info["gpu_cores"] = gpu_cores(_sh(["system_profiler", "-json", "SPDisplaysDataType"], 30))
    else:
        info["kernel"] = platform.release()
        cpu = re.search(r"model name\s*:\s*(.+)", _read("/proc/cpuinfo"))
        info["chip"] = cpu.group(1).strip() if cpu else ""
        info["ram_gb"] = round(parse_meminfo(_read("/proc/meminfo")).get("ram_mb", 0) / 1024, 1)
    info["cpu_count"] = os.cpu_count()
    return info


def gpu_cores(system_profiler_json: str) -> int | None:
    """GPU core count from `system_profiler -json SPDisplaysDataType` (only this field is kept)."""
    try:
        data = json.loads(system_profiler_json)
    except json.JSONDecodeError:
        return None
    for gpu in data.get("SPDisplaysDataType", []):
        cores = gpu.get("sppci_cores")
        if isinstance(cores, str) and cores.isdigit():
            return int(cores)
        if isinstance(cores, int):
            return cores
    return None
