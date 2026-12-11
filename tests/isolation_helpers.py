"""Launchers and checks shared by the isolation tests."""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from moyena.perception.isolation.launcher import LinuxNetnsLauncher, python_worker_command

FAKE_WORKER = Path(__file__).with_name("fake_worker.py")


@functools.cache
def netns_works() -> bool:
    """True when ``unshare --user --map-root-user --net`` can run here."""
    unshare = shutil.which("unshare")
    if not sys.platform.startswith("linux") or unshare is None:
        return False
    try:
        done = subprocess.run(
            [unshare, "--user", "--map-root-user", "--net", "true"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


class NoSandboxLauncher:
    """Runs the real worker with no restriction at all. The worker's own
    self-check must refuse to load MediaPipe."""

    name = "test-no-sandbox"

    def available(self) -> bool:
        return True

    def argv(self, worker_args: Sequence[str]) -> list[str]:
        return [*python_worker_command(), *worker_args]


class ScriptLauncher:
    """Runs tests/fake_worker.py in ``mode``; it writes its pid to ``pidfile``.
    With ``netns`` the script runs inside a real network namespace."""

    name = "test-script"

    def __init__(self, mode: str, pidfile: Path, *, netns: bool = False) -> None:
        self.mode = mode
        self.pidfile = pidfile
        self.netns = netns

    def available(self) -> bool:
        return True

    def argv(self, worker_args: Sequence[str]) -> list[str]:
        cmd = [sys.executable, str(FAKE_WORKER), self.mode, str(self.pidfile), *worker_args]
        if self.netns:
            unshare = shutil.which("unshare")
            assert unshare is not None
            return [unshare, "--user", "--map-root-user", "--net", "--", *cmd]
        return cmd

    def pid(self) -> int:
        return int(self.pidfile.read_text(encoding="ascii"))


def process_gone(pid: int) -> bool:
    """True when ``pid`` has exited and been reaped (no zombie left)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def process_dead(pid: int) -> bool:
    """True when ``pid`` no longer runs: gone, or a zombie that only its new
    parent can reap (for grandchildren reparented to init)."""
    if process_gone(pid):
        return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except OSError:
        return True
    return stat.rsplit(")", 1)[1].split()[0] in ("Z", "X")


def netns_launcher() -> LinuxNetnsLauncher:
    return LinuxNetnsLauncher()
