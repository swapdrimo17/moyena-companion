"""How the operating system's network restriction is applied to the worker.

A launcher turns the worker's arguments into the command line that starts it
already restricted: the restriction must be in force before the interpreter
runs a single line, so it is applied by what executes the worker, not by the
worker itself. The worker's self-check and the app's checks then verify it;
a launcher is never trusted on its word.

Contract for every launcher (the macOS one included):

* ``available()`` is cheap (no process started) and says whether the mechanism
  exists on this machine. False means "do not try"; True is not a promise.
* ``argv(worker_args)`` returns the full command. The process it starts must
  BE the worker (exec in place, no wrapper process left running): the app
  checks that the pid in the handshake is the pid it spawned. It must pass
  ``worker_args`` through unchanged and keep stdin and stdout as the app's
  pipes. The worker must reach only the model file, read-only.
* It must cut off outgoing and incoming network access, DNS, and the host's
  loopback, for the worker and anything it starts.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from moyena.perception.isolation.errors import IsolationUnavailable

WORKER_MODULE = "moyena.perception.isolation.worker"
# A frozen app has no ``-m``: __main__ hands this flag to the worker.
FROZEN_WORKER_FLAG = "--perception-worker"


def python_worker_command() -> list[str]:
    """The interpreter command that runs the worker (without its arguments).
    ``-I``: ignore PYTHON* variables, the user's site-packages and the current
    directory, so nothing outside the installed app is imported."""
    if getattr(sys, "frozen", False):
        return [sys.executable, FROZEN_WORKER_FLAG]
    return [sys.executable, "-I", "-m", WORKER_MODULE]


class WorkerLauncher(Protocol):
    @property
    def name(self) -> str: ...

    def available(self) -> bool: ...

    def argv(self, worker_args: Sequence[str]) -> list[str]: ...


@dataclass(frozen=True, slots=True)
class NoIsolationAvailable:
    """No launcher applies on this machine. Camera perception stays off."""

    reason: str


class LinuxNetnsLauncher:
    """A new user and network namespace (``unshare --user --map-root-user
    --net``). The namespace has only a loopback interface, which is down, and
    no route anywhere. ``unshare`` execs the worker, so the pid is the
    worker's. For development and CI on Linux; the app itself targets macOS.

    Not covered by the namespace: Unix-domain sockets on the file system. The
    worker gets none (it inherits no descriptors, and the self-check fails if
    it does), and DNS through a local resolver socket is caught by the DNS
    probe; a production Linux build would add a mount namespace or seccomp.
    """

    name = "linux-netns"

    def __init__(self, unshare: str | None = None) -> None:
        self._unshare = unshare if unshare is not None else shutil.which("unshare")

    def available(self) -> bool:
        return sys.platform.startswith("linux") and self._unshare is not None

    def argv(self, worker_args: Sequence[str]) -> list[str]:
        if self._unshare is None:
            raise IsolationUnavailable("unshare not found")
        return [
            self._unshare,
            "--user",
            "--map-root-user",
            "--net",
            "--",
            *python_worker_command(),
            *worker_args,
        ]


class MacAppSandboxLauncher:
    """macOS: to be implemented (App Sandbox helper or sandbox-exec profile).

    Until it is, it reports itself unavailable, so on macOS camera perception
    stays off with a visible reason. It must satisfy the contract in this
    module's docstring; the worker's self-check and the client's checks are
    platform-independent and need no change.
    """

    name = "macos-app-sandbox"

    def available(self) -> bool:
        return False

    def argv(self, worker_args: Sequence[str]) -> list[str]:
        raise IsolationUnavailable("the macOS perception sandbox is not implemented yet")


def candidate_launchers() -> list[WorkerLauncher]:
    # if/elif/else (not early returns) so strict mypy accepts it on every platform.
    candidates: list[WorkerLauncher] = []
    if sys.platform == "darwin":
        candidates.append(MacAppSandboxLauncher())
    elif sys.platform.startswith("linux"):
        candidates.append(LinuxNetnsLauncher())
    return candidates


def select_launcher() -> WorkerLauncher | NoIsolationAvailable:
    """The first available launcher for this platform, or why there is none."""
    candidates = candidate_launchers()
    for launcher in candidates:
        if launcher.available():
            return launcher
    names = ", ".join(c.name for c in candidates) or "none for this platform"
    return NoIsolationAvailable(f"no network isolation available ({names}) on {sys.platform}")
