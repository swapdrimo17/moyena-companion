"""Watch a real Moyena session from outside and report what it did on the network.

Usage:  uv run python scripts/watch_isolation.py [--minutes 45] [--min-minutes 10]

Start it, start Moyena, turn the camera on, and later turn it off or quit. The
script never touches the camera or Moyena: it reads process tables, open
connections (lsof), traffic counters (nettop) and macOS's own record of what the
sandbox refused. Nothing about the person or the picture is available to it.

It proves at the start and again at the end that it can see an ordinary process's
connection; without that positive control, "no connections" would mean nothing.

Exit status: 0 only if neither the helper nor the app used the network and one
camera session was watched well enough to say so (--min-minutes, enough samples,
few failed ones). 1 otherwise, 2 if the control failed at the start. The JSON
holds the same verdict in words.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

HELPER = "MoyenaPerception"
NETTOP_HEADER = ",bytes_in,bytes_out,"
# A session counts only with this many good samples per required minute (about 50
# are taken), and never with fewer than MIN_SAMPLES.
SAMPLES_PER_MINUTE = 30
MIN_SAMPLES = 10


class ToolError(Exception):
    """A system tool did not give an answer, which is not the same as "nothing"."""


def run(*cmd: str, ok: tuple[int, ...] = (0,), timeout: float = 10.0) -> str:
    env = {**os.environ, "LC_ALL": "C"}
    try:
        done = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolError(f"{cmd[0]}: {exc}") from exc
    if done.returncode not in ok or done.stderr.strip():
        why = done.stderr.strip().splitlines() or ["no message"]
        raise ToolError(f"{cmd[0]}: exit status {done.returncode}, {why[0]}")
    return done.stdout


def processes() -> dict[int, dict[str, Any]]:
    found = {}
    for line in run("ps", "-axo", "pid=,ppid=,rss=,time=,comm=").splitlines():
        try:
            pid, ppid, rss, used, comm = line.split(None, 4)
            minutes, seconds = used.rsplit(":", 1)
            hours, _, mins = minutes.rpartition(":")
            cpu = int(hours or 0) * 3600 + int(mins) * 60 + float(seconds)
            found[int(pid)] = {"ppid": int(ppid), "rss": int(rss) / 1024, "cpu": cpu, "comm": comm}
        except ValueError as exc:
            raise ToolError(f"ps: unexpected line {line!r}") from exc
    if os.getpid() not in found:
        raise ToolError("ps: the list is incomplete")
    return found


def connections(pid: int) -> set[str]:
    # lsof exits 1 both for "nothing to list" and for a real failure. Only a real
    # failure writes to stderr, and run() refuses any stderr output.
    out = run("lsof", "-nP", "-a", "-i", "-p", str(pid), "-F", "pPn", ok=(0, 1))
    found, proto = set(), ""
    for line in out.splitlines():
        if line[:1] == "P":
            proto = line[1:]
        elif line[:1] == "n":
            found.add(f"{pid} {proto} {line[1:]}")
    return found


def traffic(pid: int) -> int:
    """Bytes in plus out, as counted by macOS for this process. nettop always
    prints its header; the header alone means no traffic."""
    out = run("nettop", "-P", "-x", "-L", "1", "-J", "bytes_in,bytes_out", "-p", str(pid))
    lines = out.splitlines()
    if not lines or lines[0].strip() != NETTOP_HEADER:
        raise ToolError("nettop: unexpected output")
    try:
        return sum(int(v) for line in lines[1:] for v in line.split(",")[-3:-1])
    except ValueError as exc:
        raise ToolError("nettop: unexpected output") from exc


def network_use(pid: int) -> tuple[set[str], int, list[str]]:
    """Connections, bytes and tool failures. One tool failing does not hide what
    the other one saw."""
    links: set[str] = set()
    size, problems = 0, []
    try:
        links = connections(pid)
    except ToolError as exc:
        problems.append(str(exc))
    try:
        size = traffic(pid)
    except ToolError as exc:
        problems.append(str(exc))
    return links, size, problems


def probe_listener(link: str) -> bool:
    """A port the app listens on for this Mac only, with nobody connected. While it
    starts the helper, the app opens two to prove that the helper cannot reach them.
    They are listed in the report; traffic on them would still count as a failure."""
    address = link.split(" ", 2)[2]
    return "->" not in address and address.startswith(("127.0.0.1:", "[::1]:"))


def positive_control() -> dict[str, Any]:
    """Can lsof and nettop see a connection that is certainly there?"""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(10)
        port = server.getsockname()[1]
        code = (
            "import socket,time;"
            f"s=socket.create_connection(('127.0.0.1',{port}));s.sendall(b'x'*5000);time.sleep(30)"
        )
        child = subprocess.Popen([sys.executable, "-c", code])
        try:
            peer, _ = server.accept()
            with peer:
                time.sleep(1)
                seen = {"connections": len(connections(child.pid)), "bytes": traffic(child.pid)}
        except (OSError, ToolError) as exc:
            return {"passed": False, "error": str(exc)}
        finally:
            child.kill()
            child.wait()
    return {**seen, "passed": seen["connections"] > 0 and seen["bytes"] >= 5000}


def summary(values: list[float]) -> dict[str, float]:
    if not values:
        return {}
    a = np.array(values)
    return {
        "median": round(float(np.median(a)), 1),
        "p95": round(float(np.percentile(a, 95)), 1),
        "max": round(float(a.max()), 1),
        "first": round(float(a[:5].mean()), 1),
        "last": round(float(a[-5:].mean()), 1),
    }


def helpers(table: dict[int, dict[str, Any]]) -> list[int]:
    return [pid for pid, p in table.items() if Path(p["comm"]).name == HELPER]


def find_helper(table: dict[int, dict[str, Any]]) -> int | None:
    return next(iter(helpers(table)), None)


def watch(  # noqa: PLR0915 (one linear loop and its report)
    helper: int, table: dict[int, dict[str, Any]], until: float
) -> dict[str, Any]:
    pids = {"app": table[helper]["ppid"], "helper": helper}
    names = {who: table.get(pid, {}).get("comm") for who, pid in pids.items()}
    series: dict[str, list[float]] = {
        k: [] for k in ("app_cpu", "helper_cpu", "app_mb", "helper_mb")
    }
    seen: dict[str, set[str]] = {"app": set(), "helper": set()}
    most = {"app": 0, "helper": 0}
    good = {"app": 0, "helper": 0}
    attempts = failed = 0
    errors: set[str] = set()
    probes: set[str] = set()
    children: set[str] = set()
    others: set[int] = set()
    before, at = table, time.monotonic()
    began = at

    def running(who: str) -> bool:
        # A helper whose app has quit belongs to pid 1, which is not the app.
        pid = pids[who]
        return pid > 1 and pid in table and table[pid]["comm"] == names[who]

    print(f"camera session: app {pids['app']}, helper {helper}", flush=True)
    while time.monotonic() < until:
        time.sleep(1.0)
        read: list[str] = []
        problems: list[str] = []
        for who, pid in pids.items():
            if not running(who):
                continue
            links, size, trouble = network_use(pid)
            own = {link for link in links if who == "app" and probe_listener(link)}
            probes |= own
            seen[who] |= links - own
            most[who] = max(most[who], size)
            problems += trouble
            read.append(who)
        # Looking up a process that has gone also finds nothing, so a sample is
        # good only if the process is still there afterwards.
        try:
            table, now = processes(), time.monotonic()
        except ToolError as exc:
            problems.append(str(exc))
        if problems:
            attempts += 1
            failed += 1
            errors.update(problems)
            continue
        if not running("helper"):
            break
        attempts += 1
        for who in read:
            if not running(who):
                continue
            good[who] += 1
            pid = pids[who]
            if pid in before:
                used = table[pid]["cpu"] - before[pid]["cpu"]
                series[f"{who}_cpu"].append(100 * used / (now - at))
                series[f"{who}_mb"].append(table[pid]["rss"])
        children |= {p["comm"] for p in table.values() if p["ppid"] == helper}
        others |= set(helpers(table)) - {helper}
        before, at = table, now
    return {
        "pids": pids,
        "programs": names,
        "minutes": round((time.monotonic() - began) / 60, 2),
        "samples": {"attempted": attempts, "failed": failed, "good": good},
        "tool errors": sorted(errors)[:10],
        "connections": {k: sorted(v) for k, v in seen.items()},
        "app listeners on this Mac only": sorted(probes),
        "bytes": most,
        "processes started by the helper": sorted(children),
        "other helpers seen": sorted(others),
        "cpu percent and MB": {k: summary(v) for k, v in series.items()},
        "helper still running": running("helper"),
        "app still running": running("app"),
    }


def refusals(since: float) -> list[str]:
    """What macOS says it refused the helper, with counts (from the system log)."""
    try:
        out = run(
            *("log", "show", "--style", "compact", "--last", f"{int(since / 60) + 1}m"),
            *("--predicate", f'sender == "Sandbox" AND eventMessage CONTAINS "{HELPER}"'),
            timeout=300,
        )
    except ToolError as exc:
        return [f"could not be read ({exc})"]
    counts: dict[str, int] = {}
    for line in out.splitlines():
        if "deny" in line and "network" in line:
            what = line.split("deny", 1)[1].split(")", 1)[-1].strip()
            counts[what] = counts.get(what, 0) + 1
    return [f"{n} x {what}" for what, n in sorted(counts.items())]


def too_many(failed: int, attempts: int) -> bool:
    return failed > max(2, 0.05 * attempts)


def judge(
    controls: dict[str, dict[str, Any]],
    sessions: list[dict[str, Any]],
    lookups: dict[str, int],
    min_minutes: float,
) -> dict[str, Any]:
    """PASS needs evidence: no network use seen AND enough good samples."""
    used, unproven = [], []
    watched = {s["pids"]["helper"] for s in sessions}
    for n, s in enumerate(sessions, 1):
        for who in ("helper", "app"):
            links, size = len(s["connections"][who]), s["bytes"][who]
            if links or size:
                used.append(f"session {n}: the {who} had {links} connection(s), {size} bytes")
        failed, attempted = s["samples"]["failed"], s["samples"]["attempted"]
        if too_many(failed, attempted):
            unproven.append(f"session {n}: {failed} of {attempted} samples failed")
        if s["processes started by the helper"]:
            unproven.append(f"session {n}: the helper started processes that were not watched")
        if set(s["other helpers seen"]) - watched:
            unproven.append(f"session {n}: another helper ran at the same time, not watched")
    need = max(MIN_SAMPLES, round(SAMPLES_PER_MINUTE * min_minutes))
    long_enough = [
        s
        for s in sessions
        if s["minutes"] >= min_minutes and min(s["samples"]["good"].values()) >= need
    ]
    if not long_enough:
        unproven.append(
            f"none of the {len(sessions)} camera session(s) lasted {min_minutes:g} minutes "
            f"with {need} good samples of both helper and app"
        )
    if too_many(lookups["failed"], lookups["attempted"]):
        unproven.append(f"ps failed {lookups['failed']} times while waiting for the camera")
    unproven += [
        f"the positive control at the {when} failed"
        for when, control in controls.items()
        if not control["passed"]
    ]
    if used:
        result, text = "FAIL", "Network use was seen while the camera was on."
    elif unproven:
        result, text = "NOT PROVEN", "No network use was seen, but the evidence is not good enough."
    else:
        longest = max(s["minutes"] for s in long_enough)
        result = "PASS"
        text = (
            "Neither the helper nor the app had a network connection or any traffic in "
            f"{len(sessions)} camera session(s), the longest {longest:g} minutes. Checks are "
            "about a second apart, so something shorter could be missed."
        )
    return {"result": result, "text": text, "reasons": used + unproven}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=45.0, help="how long to watch")
    ap.add_argument(
        "--min-minutes", type=float, default=10.0, help="shortest camera session that can pass"
    )
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    if not 0 < args.min_minutes < args.minutes:
        ap.error("--min-minutes must be more than 0 and less than --minutes")
    controls = {"start": positive_control()}
    print("positive control:", controls["start"], flush=True)
    began = time.monotonic()
    until = began + args.minutes * 60
    sessions: list[dict[str, Any]] = []
    lookups = {"attempted": 0, "failed": 0}
    if controls["start"]["passed"]:
        print("waiting for the camera to be turned on", flush=True)
        while time.monotonic() < until:
            lookups["attempted"] += 1
            try:
                table = processes()
            except ToolError:
                lookups["failed"] += 1
                table = {}
            helper = find_helper(table)
            if helper is None:
                time.sleep(0.5)
                continue
            sessions.append(watch(helper, table, until))
            print(json.dumps(sessions[-1], indent=2), flush=True)
        controls["end"] = positive_control()
        print("positive control:", controls["end"], flush=True)
    verdict = judge(controls, sessions, lookups, args.min_minutes)
    report = {
        "verdict": verdict,
        "minimum minutes": args.min_minutes,
        "control": controls,
        "looking for the helper": lookups,
        "sessions": sessions,
        "refused by macOS": refusals(time.monotonic() - began),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"isolation-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2))
    print(f"Saved {path}")
    print(f"{verdict['result']}: {verdict['text']}")
    for reason in verdict["reasons"]:
        print(f"  - {reason}")
    if not controls["start"]["passed"]:
        return 2
    return 0 if verdict["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
