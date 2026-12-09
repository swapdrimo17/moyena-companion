"""System memory snapshot for benchmark reports (macOS; empty elsewhere).

Phase 3.1 found an 8 GB Mac with ~10 GB of swap in use, and a 7.9 s freeze
of the whole app during a camera benchmark. Benchmarks now record memory
state at start and end so a slow run can be told apart from a slow app.
Only system totals are recorded; no process or app names.
"""

from __future__ import annotations

import platform
import re
import subprocess
from typing import Any


def _sh(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def snapshot() -> dict[str, Any]:
    if platform.system() != "Darwin":
        return {}
    out: dict[str, Any] = {}
    mem = _sh(["sysctl", "-n", "hw.memsize"]).strip()
    if mem.isdigit():
        out["ram_gb"] = round(int(mem) / 2**30, 1)
    swap = re.search(r"used = ([\d.]+)M", _sh(["sysctl", "-n", "vm.swapusage"]))
    if swap:
        out["swap_used_mb"] = float(swap.group(1))
    free = re.search(r"free percentage: (\d+)%", _sh(["memory_pressure"]))
    if free:
        out["free_pct"] = int(free.group(1))
    vm = _sh(["vm_stat"])
    for key in ("Swapins", "Swapouts", "Pageins"):
        m = re.search(rf"{key}:\s+(\d+)", vm)
        if m:
            out[key.lower()] = int(m.group(1))
    return out
