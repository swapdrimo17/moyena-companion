"""Phase 4 final comparison (A7): Phase 3 against Phase 4 on one Linux machine.

Runs against either checkout: run it with the interpreter of the checkout to
measure, the script itself can live in either one, e.g.

    cd <checkout> && QT_QPA_PLATFORM=offscreen uv run python \\
        <this repo>/scripts/benchmark_phase4_final.py run --label p3 --out DIR

Subcommands (each saves one JSON file in --out):

  run        idle, animation, app-switch arrival latency (Phase 4 only),
             paused and hidden phases; then pause/resume and hide/show cycles
             and shutdown, with threads, Python-visible QTimers, file
             descriptors and RSS after each step. Reuses ``Instruments`` and
             ``phase`` from benchmark_character.py.
  long       N minutes of animation (ambient + a click every few seconds),
             RSS every 10 s and its slope (boundedness).
  modules    RSS, sys.modules and mapped shared libraries after importing the
             app module by module (new Phase 4 modules included), then after
             starting the app.
  tracemalloc  Python allocations by file after import, after start and after
             60 s of animation.
  importtime   ``python -X importtime -c "import moyena.app"``, parsed.
  summarize    tables (mean [min-max]) from the ``run`` files in a directory.

The camera is never opened (a refusing camera factory is installed), the
config lives in a temporary directory, and only machine metrics are stored.
"""

from __future__ import annotations

import argparse
import gc
import json
import logging
import os
import platform
import re
import resource
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SCRIPTS = Path(__file__).resolve().parent


# -- machine and process metrics (Linux /proc) -------------------------------


def meminfo() -> dict[str, int]:
    """System memory totals in MB (MemTotal, MemAvailable, Swap...)."""
    keys = ("MemTotal", "MemFree", "MemAvailable", "Cached", "SwapTotal", "SwapFree", "Dirty")
    out: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            name, value = line.split(":", 1)
            if name in keys:
                out[name + "_mb"] = int(value.split()[0]) // 1024
    except OSError:
        return {}
    if "SwapTotal_mb" in out and "SwapFree_mb" in out:
        out["SwapUsed_mb"] = out["SwapTotal_mb"] - out["SwapFree_mb"]
    return out


def pressure() -> dict[str, str]:
    """Pressure stall information (memory/cpu), if the kernel exposes it."""
    out: dict[str, str] = {}
    for kind in ("memory", "cpu"):
        try:
            out[kind] = Path(f"/proc/pressure/{kind}").read_text().strip().replace("\n", " | ")
        except OSError:
            out[kind] = "unavailable"
    return out


def conditions() -> dict[str, Any]:
    cpu = ""
    try:
        m = re.search(r"model name\s*:\s*(.*)", Path("/proc/cpuinfo").read_text())
        cpu = m.group(1) if m else ""
    except OSError:
        pass
    return {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "loadavg": os.getloadavg(),
        "cpu_model": cpu,
        "cores": os.cpu_count(),
        "meminfo": meminfo(),
        "pressure": pressure(),
    }


def rss_now_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024.0
    return 0.0


def peak_mb() -> float:
    """Peak RSS: ru_maxrss, or the current RSS if the kernel's high-water
    mark has not caught up yet (it is updated lazily)."""
    return max(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, rss_now_mb())


def smaps_rollup() -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        for line in Path("/proc/self/smaps_rollup").read_text().splitlines()[1:]:
            name, value = line.split(":", 1)
            if name in ("Rss", "Pss", "Anonymous", "Shared_Clean", "Private_Clean", "Swap"):
                out[name + "_mb"] = round(int(value.split()[0]) / 1024.0, 2)
    except OSError:
        pass
    return out


def mapped_files_rss() -> dict[str, float]:
    """RSS (MB) per mapped file plus '[anon]' for anonymous memory."""
    out: dict[str, float] = {}
    current = "[anon]"
    for line in Path("/proc/self/smaps").read_text().splitlines():
        head = line.split(maxsplit=5)
        if len(head) >= 5 and "-" in head[0] and ":" in head[3]:
            path = head[5].strip() if len(head) == 6 else ""
            current = path if path.startswith("/") else (path or "[anon]")
        elif line.startswith("Rss:"):
            out[current] = out.get(current, 0.0) + int(line.split()[1]) / 1024.0
    return {k: round(v, 3) for k, v in sorted(out.items(), key=lambda kv: -kv[1])}


def qtimers() -> tuple[int, int]:
    """(Python-visible QTimer objects, of them active)."""
    from PySide6.QtCore import QTimer  # noqa: PLC0415

    seen: dict[int, QTimer] = {}
    for obj in gc.get_objects():
        try:
            if isinstance(obj, QTimer):
                seen[id(obj)] = obj
        except ReferenceError:
            continue
    active = 0
    for t in seen.values():
        try:
            active += bool(t.isActive())
        except RuntimeError:  # C++ object already deleted
            continue
    return len(seen), active


def resources(label: str) -> dict[str, Any]:
    n_timers, n_active = qtimers()
    return {
        "at": label,
        "rss_mb": round(rss_now_mb(), 2),
        "peak_rss_mb": round(peak_mb(), 2),
        "smaps": smaps_rollup(),
        "os_threads": len(os.listdir("/proc/self/task")),
        "py_threads": sorted(t.name for t in threading.enumerate()),
        "fds": len(os.listdir("/proc/self/fd")),
        "qtimers": n_timers,
        "qtimers_active": n_active,
        "gc_objects": len(gc.get_objects()),
        "sys_modules": len(sys.modules),
    }


def save(out: Path, name: str, report: dict[str, Any]) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2, default=repr))
    print(f"saved {path}", flush=True)
    return path


# -- the app --------------------------------------------------------------------


def refuse_camera() -> Any:
    raise RuntimeError("benchmark_phase4_final never uses the camera")


def wait(seconds: float) -> None:
    """Run the real Qt event loop (no busy polling) for ``seconds``."""
    from PySide6.QtCore import QEventLoop, QTimer  # noqa: PLC0415

    loop = QEventLoop()
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    loop.exec()


def wait_until(cond: Callable[[], bool], timeout: float, step_ms: int = 1) -> bool:
    from PySide6.QtCore import QEventLoop, QTimer  # noqa: PLC0415

    if cond():
        return True
    loop = QEventLoop()
    poll = QTimer()
    poll.setInterval(step_ms)
    poll.timeout.connect(lambda: loop.quit() if cond() else None)
    QTimer.singleShot(round(timeout * 1000), loop.quit)
    poll.start()
    loop.exec()
    poll.stop()
    return cond()


def make_app(cfg_dir: str) -> Any:
    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415

    qt = create_qt_app([])
    return MoyenaApp(
        qt, Path(cfg_dir) / "config.toml", diagnostics=False, camera_factory=refuse_camera
    )


def ambient_behaviour(app: Any) -> str | None:
    snap = getattr(app.model, "snapshot", None)
    amb = getattr(snap(), "ambient", None) if callable(snap) else None
    return getattr(amb, "behaviour", None)


def ambient_latency(app: Any) -> dict[str, float] | None:
    snap = getattr(app.model, "snapshot", None)
    amb = getattr(snap(), "ambient", None) if callable(snap) else None
    lat = getattr(amb, "latency", None)
    if lat is None:
        return None
    return {
        "count": lat.count,
        "mean_us": round(lat.mean_us, 1),
        "max_us": round(lat.max_us, 1),
        "total_us": round(lat.total_us, 1),
    }


class LogCatcher(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if "rrival" in msg:
            self.lines.append(msg)


def switch_latency(app: Any, inst: Any, n: int, gap: float) -> dict[str, Any]:
    """Time from ``_on_switched()`` to the ambient clip being 'arrive', and to
    the first frame-timer callback after that (the jump visibly starting)."""
    from moyena.core.events import CharacterState  # noqa: PLC0415

    on_switched = getattr(app, "_on_switched", None)
    if on_switched is None:
        return {"available": False, "why": "no MoyenaApp._on_switched (no arrival in this build)"}
    catcher = LogCatcher()
    logging.getLogger("moyena").addHandler(catcher)
    logging.getLogger("moyena").setLevel(logging.INFO)
    to_clip_us: list[float] = []
    to_frame_ms: list[float] = []
    sync_return_us: list[float] = []
    failures: list[str] = []
    for _ in range(n):
        wait_until(
            lambda: app.model.state is CharacterState.IDLE and ambient_behaviour(app) != "arrive",
            5.0,
            step_ms=20,
        )
        wait(gap)
        f0 = len(inst.frame_times)
        logs0 = len(catcher.lines)
        t0 = time.perf_counter()
        on_switched()
        t1 = time.perf_counter()
        ok = ambient_behaviour(app) == "arrive"
        t_clip = time.perf_counter() if ok else None
        if not ok:
            ok = wait_until(lambda: ambient_behaviour(app) == "arrive", 1.6)
            t_clip = time.perf_counter() if ok else None
        sync_return_us.append((t1 - t0) * 1e6)
        if not ok or t_clip is None:
            failures.append("; ".join(catcher.lines[logs0:]) or "no log line")
            continue
        to_clip_us.append((t_clip - t0) * 1e6)

        def new_frame(n: int = f0) -> bool:
            return len(inst.frame_times) > n

        wait_until(new_frame, 0.5)
        later = [t for t in inst.frame_times[f0:] if t >= t0]
        if later:
            to_frame_ms.append((later[0] - t0) * 1000.0)
    logging.getLogger("moyena").removeHandler(catcher)

    def st(v: list[float], unit: str) -> dict[str, Any]:
        if not v:
            return {"n": 0}
        s = sorted(v)
        return {
            "n": len(v),
            f"mean_{unit}": round(sum(v) / len(v), 2),
            f"p50_{unit}": round(s[len(s) // 2], 2),
            f"max_{unit}": round(s[-1], 2),
            f"min_{unit}": round(s[0], 2),
        }

    return {
        "available": True,
        "attempts": n,
        "gap_s": gap,
        "switch_to_arrive_clip": st(to_clip_us, "us"),
        "on_switched_call": st(sync_return_us, "us"),
        "switch_to_first_frame": st(to_frame_ms, "ms"),
        "failures": failures,
        "log_lines": catcher.lines,
    }


def cmd_run(args: argparse.Namespace) -> int:  # noqa: PLR0915 (one linear script)
    sys.path.insert(0, str(SCRIPTS))
    from benchmark_character import Instruments, phase  # noqa: PLC0415

    from moyena.core.events import CharacterState  # noqa: PLC0415

    report: dict[str, Any] = {
        "label": args.label,
        "checkout": str(Path(sys.modules["moyena.core.events"].__file__ or "").parents[2]),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "conditions_start": conditions(),
        "settings": vars(args) | {"out": str(args.out)},
    }
    secs = args.seconds
    with tempfile.TemporaryDirectory(prefix="moyena-a7-") as cfg_dir:
        report["resources_before_app"] = resources("before app")
        app = make_app(cfg_dir)
        inst = Instruments(app)
        cfg = app.config
        idle_ms, active_ms = 1000.0 / cfg.idle_fps, 1000.0 / cfg.active_fps
        report["config"] = {"idle_fps": cfg.idle_fps, "active_fps": cfg.active_fps}
        app.start()
        wait(args.warmup)
        report["resources_after_start"] = resources("after start")
        print(f"[{args.label}] idle {secs:g}s", flush=True)
        report["idle"] = phase(app, inst, secs, expected_frame_ms=idle_ms, lag_probe=False)
        print(f"[{args.label}] animation {secs:g}s", flush=True)
        last = [-10.0]
        n_trig = [0]

        def animate(elapsed: float) -> None:
            m = app.model
            if m.state is CharacterState.IDLE and elapsed - last[0] >= 0.3:
                if (n_trig[0] % 4 == 3 and m.greet()) or m.click():
                    n_trig[0] += 1
                app.overlay.sync()
                last[0] = elapsed

        report["animation"] = phase(
            app, inst, secs, expected_frame_ms=active_ms, action=animate, lag_probe=False
        )
        report["animation"]["triggered"] = n_trig[0]
        wait(2.0)
        report["resources_after_animation"] = resources("after animation")
        print(f"[{args.label}] switch latency x{args.switches}", flush=True)
        report["switch"] = switch_latency(app, inst, args.switches, args.switch_gap)
        wait(1.0)
        print(f"[{args.label}] paused/hidden {args.quiet_seconds:g}s each", flush=True)
        app.toggle_paused()
        report["paused"] = phase(
            app, inst, args.quiet_seconds, expected_frame_ms=idle_ms, lag_probe=False
        )
        report["resources_while_paused"] = resources("paused")
        app.toggle_paused()
        wait(1.0)
        app.lifecycle.set_visible(False)
        report["hidden"] = phase(
            app, inst, args.quiet_seconds, expected_frame_ms=idle_ms, lag_probe=False
        )
        report["resources_while_hidden"] = resources("hidden")
        app.lifecycle.set_visible(True)
        wait(1.0)

        print(f"[{args.label}] cycles x{args.cycles}", flush=True)
        cycles: list[dict[str, Any]] = [resources("cycles start")]
        for i in range(args.cycles):
            app.toggle_paused()
            wait(0.7)
            app.toggle_paused()
            wait(0.7)
            cycles.append(resources(f"after pause/resume {i + 1}"))
        for i in range(args.cycles):
            app.lifecycle.set_visible(False)
            wait(0.7)
            app.lifecycle.set_visible(True)
            wait(0.7)
            cycles.append(resources(f"after hide/show {i + 1}"))
        report["cycles"] = cycles
        gc.collect()
        wait(args.settle)
        report["resources_settled"] = resources("settled")
        report["ambient_latency_total"] = ambient_latency(app)
        report["frame_timer_active_after_cycles"] = app.overlay.frame_timer_active
        app.lifecycle.stop()
        wait(1.0)
        gc.collect()
        report["resources_after_shutdown"] = resources("after shutdown")
    report["peak_rss_mb"] = round(peak_mb(), 2)
    report["conditions_end"] = conditions()
    save(args.out, f"run-{args.label}", report)
    return 0


def cmd_long(args: argparse.Namespace) -> int:
    import numpy as np  # noqa: PLC0415

    from moyena.core.events import CharacterState  # noqa: PLC0415

    report: dict[str, Any] = {"label": args.label, "conditions_start": conditions()}
    samples: list[tuple[float, float]] = []
    with tempfile.TemporaryDirectory(prefix="moyena-a7-long-") as cfg_dir:
        from PySide6.QtCore import QTimer  # noqa: PLC0415

        app = make_app(cfg_dir)
        app.start()
        wait(5.0)
        report["resources_start"] = resources("start")
        t0 = time.monotonic()
        clicks = [0]

        def click() -> None:
            if app.model.state is CharacterState.IDLE and app.model.click():
                clicks[0] += 1
                app.overlay.sync()

        def sample() -> None:
            samples.append((round(time.monotonic() - t0, 1), round(rss_now_mb(), 2)))

        clicker = QTimer()
        clicker.setInterval(round(args.click_every * 1000))
        clicker.timeout.connect(click)
        sampler = QTimer()
        sampler.setInterval(10_000)
        sampler.timeout.connect(sample)
        sample()
        clicker.start()
        sampler.start()
        c0 = time.process_time()
        wait(args.minutes * 60.0)
        report["cpu_pct"] = round((time.process_time() - c0) / (time.monotonic() - t0) * 100, 2)
        clicker.stop()
        sampler.stop()
        report["clicks"] = clicks[0]
        report["ambient_latency"] = ambient_latency(app)
        report["resources_end"] = resources("end")
        app.lifecycle.stop()
    t = np.array([s[0] for s in samples])
    r = np.array([s[1] for s in samples])

    def slope(mask: Any) -> float:
        return float(np.polyfit(t[mask] / 3600.0, r[mask], 1)[0]) if mask.sum() > 2 else 0.0

    report["rss_samples"] = samples
    report["rss_slope_mb_per_hour_all"] = round(slope(t >= 0), 3)
    report["rss_slope_mb_per_hour_after_60s"] = round(slope(t >= 60), 3)
    report["rss_first_last_max_mb"] = [float(r[0]), float(r[-1]), float(r.max())]
    report["peak_rss_mb"] = round(peak_mb(), 2)
    report["conditions_end"] = conditions()
    save(args.out, f"long-{args.label}", report)
    return 0


IMPORT_STEPS = (
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "numpy",
    "moyena.core.events",
    "moyena.config",
    "moyena.character.pose",
    "moyena.character.personality",
    "moyena.character.behaviours",
    "moyena.character.utility",
    "moyena.character.transitions",
    "moyena.character.ambient",
    "moyena.character.interactions",
    "moyena.character.state",
    "moyena.state",
    "moyena.perception",
    "moyena.ui.macos",
    "moyena.ui.renderer",
    "moyena.ui.overlay",
    "moyena.ui.diagnostics",
    "moyena.ui.tray",
    "moyena.core.single_instance",
    "moyena.app",
)


def so_files() -> set[str]:
    out: set[str] = set()
    for line in Path("/proc/self/maps").read_text().splitlines():
        parts = line.split(maxsplit=5)
        if len(parts) == 6 and ".so" in parts[5]:
            out.add(parts[5].strip())
    return out


def cmd_modules(args: argparse.Namespace) -> int:
    import importlib  # noqa: PLC0415

    steps: list[dict[str, Any]] = []
    gc.collect()
    prev_mods, prev_so, prev_rss = set(sys.modules), so_files(), rss_now_mb()
    steps.append({"step": "interpreter", "rss_mb": round(prev_rss, 2), "modules": len(prev_mods)})
    for name in IMPORT_STEPS:
        try:
            importlib.import_module(name)
        except ImportError:
            steps.append({"step": name, "absent": True})
            continue
        gc.collect()
        mods, so, rss = set(sys.modules), so_files(), rss_now_mb()
        steps.append(
            {
                "step": name,
                "rss_mb": round(rss, 2),
                "delta_mb": round(rss - prev_rss, 2),
                "modules": len(mods),
                "new_modules": sorted(mods - prev_mods),
                "new_shared_objects": sorted(Path(p).name for p in so - prev_so),
            }
        )
        prev_mods, prev_so, prev_rss = mods, so, rss
    report: dict[str, Any] = {
        "label": args.label,
        "conditions": conditions(),
        "steps": steps,
        "modules_after_imports": sorted(sys.modules),
    }
    with tempfile.TemporaryDirectory(prefix="moyena-a7-mod-") as cfg_dir:
        app = make_app(cfg_dir)
        report["after_construct"] = resources("constructed")
        app.start()
        wait(3.0)
        report["after_start"] = resources("started")
        report["modules_after_start"] = sorted(sys.modules)
        report["so_after_start"] = sorted(so_files())
        report["mapped_rss_after_start"] = mapped_files_rss()
        app.lifecycle.stop()
    save(args.out, f"modules-{args.label}", report)
    return 0


def _norm(filename: str) -> str:
    for marker in ("/site-packages/", "/src/moyena/", "/lib/python3.11/"):
        if marker in filename:
            prefix = {"/src/moyena/": "moyena/", "/lib/python3.11/": "stdlib/"}.get(marker, "")
            return prefix + filename.split(marker, 1)[1]
    return filename


def _top(snap: Any, limit: int) -> list[tuple[str, float, int]]:
    by: dict[str, list[float]] = {}
    for stat in snap.statistics("filename"):
        key = _norm(stat.traceback[0].filename)
        cur = by.setdefault(key, [0.0, 0])
        cur[0] += stat.size / 1024.0
        cur[1] += stat.count
    rows = sorted(by.items(), key=lambda kv: -kv[1][0])
    return [(k, round(v[0], 1), int(v[1])) for k, v in rows[:limit]]


def cmd_tracemalloc(args: argparse.Namespace) -> int:
    import tracemalloc  # noqa: PLC0415

    tracemalloc.start(1)
    import moyena.app  # noqa: F401, PLC0415
    from moyena.core.events import CharacterState  # noqa: PLC0415

    snaps: dict[str, Any] = {"after_import": tracemalloc.take_snapshot()}
    report: dict[str, Any] = {"label": args.label, "conditions": conditions(), "points": {}}
    rss: dict[str, float] = {"after_import": round(rss_now_mb(), 2)}
    with tempfile.TemporaryDirectory(prefix="moyena-a7-tm-") as cfg_dir:
        from PySide6.QtCore import QTimer  # noqa: PLC0415

        app = make_app(cfg_dir)
        app.start()
        wait(3.0)
        gc.collect()
        snaps["after_start"] = tracemalloc.take_snapshot()
        rss["after_start"] = round(rss_now_mb(), 2)

        def click() -> None:
            if app.model.state is CharacterState.IDLE and app.model.click():
                app.overlay.sync()

        clicker = QTimer()
        clicker.setInterval(1500)
        clicker.timeout.connect(click)
        clicker.start()
        wait(args.seconds)
        clicker.stop()
        gc.collect()
        snaps["after_animation"] = tracemalloc.take_snapshot()
        rss["after_animation"] = round(rss_now_mb(), 2)
        app.lifecycle.stop()
    for name, snap in snaps.items():
        total = sum(s.size for s in snap.statistics("filename"))
        report["points"][name] = {
            "traced_kb": round(total / 1024.0, 1),
            "rss_mb_with_tracemalloc": rss[name],
            "top_files_kb_count": _top(snap, args.top),
        }
    growth = snaps["after_animation"].compare_to(snaps["after_start"], "filename")
    report["growth_after_start_to_after_animation"] = [
        (_norm(s.traceback[0].filename), round(s.size_diff / 1024.0, 1), s.count_diff)
        for s in growth[: args.top]
    ]
    report["tracemalloc_peak_kb"] = round(tracemalloc.get_traced_memory()[1] / 1024.0, 1)
    save(args.out, f"tracemalloc-{args.label}", report)
    return 0


def cmd_importtime(args: argparse.Namespace) -> int:
    proc = subprocess.run(
        [sys.executable, "-X", "importtime", "-c", "import moyena.app"],
        capture_output=True,
        text=True,
        check=False,
    )
    rows = []
    for line in proc.stderr.splitlines():
        m = re.match(r"import time:\s+(\d+)\s+\|\s+(\d+)\s+\|(\s*)(\S+)", line)
        if m:
            depth = len(m.group(3)) // 2
            rows.append((m.group(4), int(m.group(1)), int(m.group(2)), depth))
    report = {
        "label": args.label,
        "conditions": conditions(),
        "modules": len(rows),
        "total_self_us": sum(r[1] for r in rows),
        "moyena_app_cumulative_us": next((r[2] for r in rows if r[0] == "moyena.app"), None),
        "rows_name_self_cum_depth": rows,
        "raw_stderr": proc.stderr,
    }
    save(args.out, f"importtime-{args.label}", report)
    return 0


# -- summary ----------------------------------------------------------------------


def _get(d: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


SUMMARY_METRICS = (
    ("idle CPU %", "idle.cpu_pct"),
    ("animation CPU %", "animation.cpu_pct"),
    ("paused CPU %", "paused.cpu_pct"),
    ("hidden CPU %", "hidden.cpu_pct"),
    ("RSS after start MB", "resources_after_start.rss_mb"),
    ("RSS after animation MB", "resources_after_animation.rss_mb"),
    ("settled RSS MB", "resources_settled.rss_mb"),
    ("peak RSS MB (ru_maxrss)", "peak_rss_mb"),
    ("anon memory after start MB", "resources_after_start.smaps.Anonymous_mb"),
    ("sys.modules after start", "resources_after_start.sys_modules"),
    ("idle fps", "idle.fps"),
    ("idle frame interval std ms", "idle.frame_interval.std_ms"),
    ("idle frame lateness p95 ms", "idle.frame_lateness.p95_ms"),
    ("idle frames > 1.5x interval", "idle.frame_interval.late_over_1_5x"),
    ("animation fps", "animation.fps"),
    ("animation frame interval std ms", "animation.frame_interval.std_ms"),
    ("animation frame lateness p95 ms", "animation.frame_lateness.p95_ms"),
    ("animation frame lateness max ms", "animation.frame_lateness.max_ms"),
    ("animation frames > 1.5x interval", "animation.frame_interval.late_over_1_5x"),
    ("idle paint mean ms", "idle.paint.mean_ms"),
    ("animation paint mean ms", "animation.paint.mean_ms"),
    ("idle frame wake-ups/h", "idle.timer_wakeups_per_hour.frame"),
    ("idle deadline wake-ups/h", "idle.timer_wakeups_per_hour.deadline"),
    ("idle settle wake-ups/h", "idle.timer_wakeups_per_hour.settle"),
    ("animation frame wake-ups/h", "animation.timer_wakeups_per_hour.frame"),
    ("paused frame wake-ups/h", "paused.timer_wakeups_per_hour.frame"),
    ("hidden frame wake-ups/h", "hidden.timer_wakeups_per_hour.frame"),
    ("idle ambient clips/h", "idle.ambient.clips_per_hour"),
    ("selection mean us (idle)", "idle.ambient.selection_mean_us"),
    ("selection mean us (animation)", "animation.ambient.selection_mean_us"),
    ("selection count (whole run)", "ambient_latency_total.count"),
    ("selection mean us (whole run)", "ambient_latency_total.mean_us"),
    ("selection max us (whole run)", "ambient_latency_total.max_us"),
    ("switch -> arrive clip mean us", "switch.switch_to_arrive_clip.mean_us"),
    ("switch -> arrive clip max us", "switch.switch_to_arrive_clip.max_us"),
    ("switch -> first frame mean ms", "switch.switch_to_first_frame.mean_ms"),
    ("switch -> first frame max ms", "switch.switch_to_first_frame.max_ms"),
    ("arrivals started / tried", "switch.switch_to_arrive_clip.n"),
    ("OS threads after start", "resources_after_start.os_threads"),
    ("OS threads after cycles", "resources_settled.os_threads"),
    ("OS threads after shutdown", "resources_after_shutdown.os_threads"),
    ("fds after start", "resources_after_start.fds"),
    ("fds after cycles", "resources_settled.fds"),
    ("fds after shutdown", "resources_after_shutdown.fds"),
    ("active QTimers after start", "resources_after_start.qtimers_active"),
    ("active QTimers paused", "resources_while_paused.qtimers_active"),
    ("active QTimers hidden", "resources_while_hidden.qtimers_active"),
    ("active QTimers after cycles", "resources_settled.qtimers_active"),
    ("active QTimers after shutdown", "resources_after_shutdown.qtimers_active"),
    ("RSS after shutdown MB", "resources_after_shutdown.rss_mb"),
)


def _fmt(values: list[float]) -> str:
    if not values:
        return "n/a"
    mean = sum(values) / len(values)
    lo, hi = min(values), max(values)
    digits = 0 if abs(mean) >= 1000 else 2
    if lo == hi:
        return f"{mean:.{digits}f}"
    return f"{mean:.{digits}f} [{lo:.{digits}f}-{hi:.{digits}f}]"


def cmd_summarize(args: argparse.Namespace) -> int:
    runs: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(args.dir.glob("run-*.json")):
        data = json.loads(path.read_text())
        runs.setdefault(data["label"], []).append(data)
    labels = sorted(runs)
    print("| Metric | " + " | ".join(f"{lab} (n={len(runs[lab])})" for lab in labels) + " |")
    print("|---|" + "---|" * len(labels))
    for title, path in SUMMARY_METRICS:
        cells = []
        for lab in labels:
            vals = [v for r in runs[lab] if isinstance(v := _get(r, path), int | float)]
            cells.append(_fmt([float(v) for v in vals]))
        print(f"| {title} | " + " | ".join(cells) + " |")
    for lab in labels:
        for r in runs[lab]:
            cyc = r.get("cycles", [])
            if cyc:
                first, last = cyc[0], cyc[-1]
                print(
                    f"{lab} cycles: rss {first['rss_mb']}->{last['rss_mb']} MB, "
                    f"threads {first['os_threads']}->{last['os_threads']}, "
                    f"fds {first['fds']}->{last['fds']}, "
                    f"qtimers {first['qtimers']}/{first['qtimers_active']}->"
                    f"{last['qtimers']}/{last['qtimers_active']}, "
                    f"load {r['conditions_start']['loadavg']}, "
                    f"swap used {r['conditions_start']['meminfo'].get('SwapUsed_mb')} MB, "
                    f"avail {r['conditions_start']['meminfo'].get('MemAvailable_mb')} MB, "
                    f"py threads after shutdown {r['resources_after_shutdown']['py_threads']}"
                )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--label", default="run")
    common.add_argument("--out", type=Path, default=Path("measurements/a7"))
    p = sub.add_parser("run", parents=[common])
    p.add_argument("--seconds", type=float, default=30.0, help="idle and animation phases")
    p.add_argument("--quiet-seconds", type=float, default=20.0, help="paused and hidden")
    p.add_argument("--warmup", type=float, default=3.0)
    p.add_argument("--switches", type=int, default=8)
    p.add_argument("--switch-gap", type=float, default=2.0)
    p.add_argument("--cycles", type=int, default=5)
    p.add_argument("--settle", type=float, default=10.0)
    p = sub.add_parser("long", parents=[common])
    p.add_argument("--minutes", type=float, default=10.0)
    p.add_argument("--click-every", type=float, default=3.0)
    sub.add_parser("modules", parents=[common])
    p = sub.add_parser("tracemalloc", parents=[common])
    p.add_argument("--seconds", type=float, default=60.0)
    p.add_argument("--top", type=int, default=40)
    sub.add_parser("importtime", parents=[common])
    p = sub.add_parser("summarize")
    p.add_argument("dir", type=Path)
    args = ap.parse_args()
    commands: dict[str, Callable[[argparse.Namespace], int]] = {
        "run": cmd_run,
        "long": cmd_long,
        "modules": cmd_modules,
        "tracemalloc": cmd_tracemalloc,
        "importtime": cmd_importtime,
        "summarize": cmd_summarize,
    }
    return commands[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
