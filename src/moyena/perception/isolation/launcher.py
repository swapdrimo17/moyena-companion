"""How the operating system's network restriction is applied to the worker.

A launcher turns the worker's arguments into the command line that starts it
already restricted: the restriction must be in force before the interpreter
runs a single line, so it is applied by what executes the worker, not by the
worker itself. The worker's self-check and the app's checks then verify it;
a launcher is never trusted on its word.

Contract for every launcher (the macOS one included):

* ``available()`` is cheap (no process started) and says whether the mechanism
  exists on this machine. False means "do not try"; True is not a promise.
* ``command(worker_args)`` returns the full command and the environment variables
  the worker needs besides PATH, or raises IsolationUnavailable. It may take a
  moment (macOS checks the helper's signature). The process it starts must
  BE the worker (exec in place, no wrapper process left running): the app
  checks that the pid in the handshake is the pid it spawned. It must pass
  ``worker_args`` through unchanged and keep stdin and stdout as the app's
  pipes. The worker needs no files of the user: the model comes over the pipe.
* It must cut off outgoing and incoming network access, DNS, the host's
  loopback and the host's Unix-domain sockets (a session bus can start
  processes elsewhere; a local resolver answers DNS), for the worker and
  anything it starts.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from moyena.perception.isolation.errors import IsolationUnavailable
from moyena.perception.isolation.macos import MacAppSandboxLauncher

WORKER_MODULE = "moyena.perception.isolation.worker"


def python_worker_command() -> list[str]:
    """The interpreter command that runs the worker (without its arguments).
    ``-I``: ignore PYTHON* variables, the user's site-packages and the current
    directory, so nothing outside the installed app is imported."""
    return [sys.executable, "-I", "-m", WORKER_MODULE]


class WorkerLauncher(Protocol):
    @property
    def name(self) -> str: ...

    def available(self) -> bool: ...

    def command(self, worker_args: list[str]) -> tuple[list[str], dict[str, str]]: ...


@dataclass(frozen=True, slots=True)
class NoIsolationAvailable:
    """No launcher applies on this machine. Camera perception stays off."""

    reason: str


# Absolute paths: the launcher must not run whatever PATH happens to find.
UNSHARE_CANDIDATES = ("/usr/bin/unshare", "/bin/unshare")
MOUNT_CANDIDATES = ("/usr/bin/mount", "/bin/mount")
SHELL = "/bin/sh"
# Where Unix-domain sockets live: the D-Bus session and system buses (through
# which systemd could start a process outside the namespace), nscd and
# systemd-resolved (which resolve names), X11 and the like. Each is covered by
# an empty, private tmpfs in the worker's mount namespace. XDG_RUNTIME_DIR is
# added when it is set and somewhere else.
HIDDEN_DIRS = ("/run", "/var/run", "/tmp", "/var/tmp", "/dev/shm")
# Runs as the namespace's root: mounts a tmpfs on each directory between the
# mount program and "--", then execs the rest in place (same pid). Any failed
# mount ends it before the worker starts, so the app gets no handshake.
MOUNT_SCRIPT = (
    'm=$1; shift; while [ "$1" != -- ]; do '
    '"$m" -t tmpfs -o nosuid,nodev,mode=1777 tmpfs "$1" || exit 70; shift; done; '
    'shift; exec "$@"'
)


def _first_existing(paths: tuple[str, ...]) -> str | None:
    return next((p for p in paths if os.path.isfile(p) and os.access(p, os.X_OK)), None)


def _within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def hidden_dirs(environ: Mapping[str, str] | None = None) -> list[str]:
    """The existing directories to cover, resolved, outermost first, without
    one inside another."""
    environ = os.environ if environ is None else environ
    candidates = list(HIDDEN_DIRS)
    runtime = environ.get("XDG_RUNTIME_DIR", "")
    if os.path.isabs(runtime):
        candidates.append(runtime)
    chosen: list[str] = []
    for candidate in candidates:
        if not os.path.isdir(candidate):
            continue
        real = os.path.realpath(candidate)
        if not any(_within(real, h) for h in chosen):
            chosen.append(real)
    return chosen


def worker_needs() -> list[str]:
    """What the worker must still read: the interpreter, the environment and
    this package. The model needs no file: it comes over the pipe."""
    package = Path(__file__).resolve().parents[2]
    return [
        os.path.realpath(p)
        for p in (sys.executable, sys.prefix, sys.base_prefix, str(package))
        if p
    ]


class LinuxNetnsLauncher:
    """A new user, network and mount namespace (``unshare --user
    --map-root-user --net --mount``). The network namespace has only a
    loopback interface, which is down, and no route anywhere. In the mount
    namespace every directory in HIDDEN_DIRS is covered by an empty tmpfs, so
    the worker cannot reach the host's Unix-domain sockets (D-Bus, nscd,
    systemd-resolved, ...); abstract sockets belong to the network namespace
    and are cut off with it. Other processes' ``/proc/PID/root`` is refused to
    a process in another user namespace. ``unshare`` and the shell exec in
    place, so the pid is the worker's. For development and CI on Linux; the
    app itself targets macOS. The self-check verifies all of it.
    """

    name = "linux-netns"

    def __init__(self, unshare: str | None = None, mount: str | None = None) -> None:
        self._unshare = unshare if unshare is not None else _first_existing(UNSHARE_CANDIDATES)
        self._mount = mount if mount is not None else _first_existing(MOUNT_CANDIDATES)

    def available(self) -> bool:
        return (
            sys.platform.startswith("linux")
            and self._unshare is not None
            and self._mount is not None
            and os.path.isfile(SHELL)
        )

    def wrap(self, argv: list[str]) -> list[str]:
        """The command that runs ``argv`` (an absolute program) isolated, in place."""
        if self._unshare is None or self._mount is None:
            raise IsolationUnavailable("unshare or mount not found")
        return [
            self._unshare,
            "--user",
            "--map-root-user",
            "--net",
            "--mount",
            "--propagation",
            "private",
            "--",
            SHELL,
            "-c",
            MOUNT_SCRIPT,
            "moyena-isolate",
            self._mount,
            *hidden_dirs(),
            "--",
            *argv,
        ]

    def command(self, worker_args: list[str]) -> tuple[list[str], dict[str, str]]:
        hidden = hidden_dirs()
        for needed in worker_needs():
            for folder in hidden:
                if _within(needed, folder):
                    raise IsolationUnavailable(
                        f"the worker's Python ({needed}) is under {folder}, which is hidden from it"
                    )
        return self.wrap([*python_worker_command(), *worker_args]), {}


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
