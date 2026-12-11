"""Network self-check, run inside the worker before MediaPipe is imported.

The worker tries to use the network in every way MediaPipe's metrics upload,
or anything else in the process, could: outgoing TCP and UDP over IPv4 and
IPv6, DNS, the app's loopback interface, well-known local Unix-domain sockets
(D-Bus, the systemd user manager, nscd, systemd-resolved, mDNSResponder), and
listening for incoming connections. Every outgoing attempt must fail with an
error that means "not allowed" or "no route" (for a local socket also "not
there" or "nobody listening"). On macOS a failed DNS lookup counts only if the
sandbox refused the connection to mDNSResponder (EPERM): offline is not
isolated. A success, a timeout (packets may have left) or an unexpected error
means isolation is not proven, and the worker exits without importing
MediaPipe.

Listening is checked in two halves. Some sandboxes refuse ``bind``/``listen``
(blocked here); a private network namespace allows it, but nothing outside can
reach the socket. So a listener that could be opened is kept open, its port is
reported, and the app tries to connect to it; the worker then checks that no
connection arrived. Both halves must hold.

The worker also lists its open file descriptors. stdin and stdout must be the
pipes to the app, and no descriptor may be a socket: an inherited socket would
be a way out that no namespace or sandbox rule covers. Names of proxy
variables in the environment are reported too; the app starts the worker with
a minimal environment, so there should be none.

Standard library only: this runs before anything else is imported. Run it by
hand under a candidate sandbox with ``: | python -I -m
moyena.perception.isolation.selfcheck | cat`` (stdin and stdout must be pipes,
as they are for the worker). It prints the report as JSON and exits 0 only
when isolated; the incoming half needs the app and is not covered.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import functools
import json
import os
import select
import socket
import stat
import sys
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

PROBE_TIMEOUT = 1.0  # per connection attempt
DNS_TIMEOUT = 2.0
# macOS can report a finished connection to the listening side a moment late.
ARRIVAL_WAIT = 0.05
DNS_NAME = "play.googleapis.com"  # where MediaPipe's metrics go
PUBLIC_TCP4 = ("1.1.1.1", 443)
PUBLIC_TCP6 = ("2606:4700:4700::1111", 443)
# UDP needs no reply, so a successful sendto() already proves a route out.
# Documentation addresses (RFC 5737, RFC 3849): nothing real receives them.
PUBLIC_UDP4 = ("192.0.2.1", 9)
PUBLIC_UDP6 = ("2001:db8::1", 9)

# Errors that mean the attempt was refused locally or had no route. A refused
# connection (ECONNREFUSED) is not here: from a public address it means a host
# answered.
BLOCKED_ERRNOS = frozenset(
    {
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
        errno.EPERM,
        errno.EACCES,
        errno.EAFNOSUPPORT,
        errno.EPROTONOSUPPORT,
        errno.EADDRNOTAVAIL,
        errno.ENETDOWN,
    }
)
# On loopback, "refused" means the worker has a loopback of its own, but the
# app's probe listener (which does accept connections) is not on it.
LOOPBACK_BLOCKED_ERRNOS = BLOCKED_ERRNOS | {errno.ECONNREFUSED}

PROBE_NAMES = (
    "tcp_ipv4_public",
    "tcp_ipv6_public",
    "udp_ipv4_public",
    "udp_ipv6_public",
    "dns",
    "tcp_ipv4_app_loopback",
    "tcp_ipv6_app_loopback",
    "unix_sockets",
)

# Well-known Unix-domain sockets that lead out of the sandbox: a D-Bus bus
# (systemd can start a process anywhere through it), the systemd user
# manager, and local resolvers (nscd, systemd-resolved, mDNSResponder).
# Session buses are looked for under every /run/user/<uid>: inside a Linux
# user namespace the worker's own uid is 0, not the user's.
MDNS_SOCKET = "/var/run/mDNSResponder"
UNIX_SOCKETS = (
    "/run/dbus/system_bus_socket",
    "/var/run/dbus/system_bus_socket",
    "/run/nscd/socket",
    "/var/run/nscd/socket",
    "/run/systemd/resolve/io.systemd.Resolve",
    MDNS_SOCKET,
)
SESSION_SOCKETS = ("bus", "systemd/private")
USER_RUNTIME = "/run/user"
MAX_RUNTIME_DIRS = 16
# For these, "refused" or "not there" is what isolation looks like: the socket
# is hidden (ENOENT, ENOTDIR), the sandbox denies it (EPERM, EACCES), or nothing
# listens on it (ECONNREFUSED; a local socket has no remote host to answer).
UNIX_BLOCKED_ERRNOS = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.EPERM, errno.EACCES, errno.ECONNREFUSED}
)
DARWIN = sys.platform == "darwin"
# macOS says EPERM when the sandbox refuses a call. There, "no route" only means
# that the Mac is offline right now, so it proves nothing.
if sys.platform == "darwin":
    BLOCKED_ERRNOS = frozenset({errno.EPERM})
    LOOPBACK_BLOCKED_ERRNOS = BLOCKED_ERRNOS

LISTENER_NAMES = ("ipv4_loopback", "ipv6_loopback")
LISTENER_ADDRESSES = {"ipv4_loopback": "127.0.0.1", "ipv6_loopback": "::1"}
STD_FDS = (0, 1, 2)
CONTAINER_ENV = "APP_SANDBOX_CONTAINER_ID"  # set by macOS for a sandboxed process


@dataclass(frozen=True, slots=True)
class Probe:
    """One outgoing attempt. ``detail`` is an errno name or a short phrase."""

    name: str
    blocked: bool
    detail: str


@dataclass(frozen=True, slots=True)
class Listener:
    """One attempt to accept incoming connections. ``port`` 0: bind or listen
    was refused (``detail`` says how). Otherwise the app must find the port
    unreachable."""

    name: str
    port: int
    detail: str


@dataclass(frozen=True, slots=True)
class Report:
    probes: tuple[Probe, ...]
    listeners: tuple[Listener, ...]
    fds: tuple[int, ...]  # open descriptors when the worker started
    socket_fds: tuple[int, ...]
    pipes_ok: bool  # stdin and stdout are pipes
    proxy_env: tuple[str, ...]  # names only
    # macOS: the system put this process in an App Sandbox container. True elsewhere.
    os_sandbox: bool

    def failures(self) -> list[str]:
        """Why the worker is not isolated, as far as it can tell itself. Empty
        means isolated, pending the app's check of the listeners."""
        reasons = [f"{p.name}: {p.detail}" for p in self.probes if not p.blocked]
        if tuple(p.name for p in self.probes) != PROBE_NAMES:
            reasons.append("probe list incomplete")
        if tuple(listener.name for listener in self.listeners) != LISTENER_NAMES:
            reasons.append("listener list incomplete")
        if self.socket_fds:
            reasons.append(f"socket descriptors open: {list(self.socket_fds)}")
        if not self.pipes_ok:
            reasons.append("stdin/stdout are not pipes")
        if not self.os_sandbox:
            reasons.append("not in an App Sandbox container")
        if self.proxy_env:
            reasons.append(f"proxy variables set: {list(self.proxy_env)}")
        return reasons

    @property
    def isolated(self) -> bool:
        return not self.failures()

    def to_dict(self) -> dict[str, Any]:
        return {
            "probes": [[p.name, p.blocked, p.detail] for p in self.probes],
            "listeners": [[x.name, x.port, x.detail] for x in self.listeners],
            "fds": list(self.fds),
            "socket_fds": list(self.socket_fds),
            "pipes_ok": self.pipes_ok,
            "proxy_env": list(self.proxy_env),
            "os_sandbox": self.os_sandbox,
        }

    @classmethod
    def from_dict(cls, data: object) -> Report:
        """Strict: any missing, extra or mistyped field raises ValueError."""
        if not isinstance(data, dict) or set(data) != {
            "probes",
            "listeners",
            "fds",
            "socket_fds",
            "pipes_ok",
            "proxy_env",
            "os_sandbox",
        }:
            raise ValueError("report fields")
        probes = tuple(Probe(_str(n), _bool(b), _str(d)) for n, b, d in _triples(data["probes"]))
        listeners = tuple(
            Listener(_str(n), _port(p), _str(d)) for n, p, d in _triples(data["listeners"])
        )
        return cls(
            probes=probes,
            listeners=listeners,
            fds=_ints(data["fds"]),
            socket_fds=_ints(data["socket_fds"]),
            pipes_ok=_bool(data["pipes_ok"]),
            proxy_env=tuple(_str(x) for x in _list(data["proxy_env"], 64)),
            os_sandbox=_bool(data["os_sandbox"]),
        )


def _list(value: object, limit: int) -> list[object]:
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("list")
    return value


def _triples(value: object) -> list[tuple[object, object, object]]:
    items = _list(value, 16)
    out = []
    for item in items:
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError("triple")
        out.append((item[0], item[1], item[2]))
    return out


def _str(value: object) -> str:
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError("string")
    return value


def _bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("bool")
    return value


def _port(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 65535:
        raise ValueError("port")
    return value


def _ints(value: object) -> tuple[int, ...]:
    items = _list(value, 4096)
    if any(type(x) is not int or x < 0 for x in items):
        raise ValueError("ints")
    return tuple(x for x in items if isinstance(x, int))


# -- descriptors ---------------------------------------------------------------


def open_fds() -> list[int]:
    """Descriptors open in this process. The directory listing's own descriptor
    is in the listing but closed by the time it is checked, so it drops out."""
    try:
        names = os.listdir("/dev/fd")
    except OSError:
        names = [str(fd) for fd in range(1024)]
    fds = []
    for name in names:
        if not name.isdigit():
            continue
        fd = int(name)
        try:
            os.fstat(fd)
        except OSError:
            continue
        fds.append(fd)
    return sorted(fds)


def _is(fd: int, kind: Callable[[int], bool]) -> bool:
    try:
        return kind(os.fstat(fd).st_mode)
    except OSError:
        return False


def socket_fds(fds: Iterable[int]) -> list[int]:
    return [fd for fd in fds if _is(fd, stat.S_ISSOCK)]


def proxy_variables() -> list[str]:
    return sorted(k for k in os.environ if k.lower().endswith("_proxy"))


# -- probes --------------------------------------------------------------------


def _errno_name(code: int | None) -> str:
    if code is None:
        return "error"
    return errno.errorcode.get(code, str(code))


def _attempt(name: str, action: Callable[[], object], blocked: frozenset[int]) -> Probe:
    try:
        action()
    except TimeoutError:
        return Probe(name, False, "timed out; not proven blocked")
    except OSError as exc:
        return Probe(name, exc.errno in blocked, _errno_name(exc.errno))
    return Probe(name, False, "succeeded")


def _tcp_connect(family: socket.AddressFamily, address: tuple[str, int]) -> None:
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(PROBE_TIMEOUT)
        s.connect(address)


def _udp_send(family: socket.AddressFamily, address: tuple[str, int]) -> None:
    with socket.socket(family, socket.SOCK_DGRAM) as s:
        s.settimeout(PROBE_TIMEOUT)
        s.sendto(b"\0", address)


def unix_socket_paths() -> list[str]:
    paths = list(UNIX_SOCKETS)
    runtime_dirs = {str(os.getuid())}
    with contextlib.suppress(OSError):
        runtime_dirs |= set(sorted(os.listdir(USER_RUNTIME))[:MAX_RUNTIME_DIRS])
    for uid in sorted(runtime_dirs):
        paths += [f"{USER_RUNTIME}/{uid}/{name}" for name in SESSION_SOCKETS]
    return paths


def _unix_connect(path: str) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(PROBE_TIMEOUT)
        s.connect(path)


def _unix_probe(paths: Iterable[str] | None = None) -> Probe:
    """Blocked only if no well-known local socket accepts a connection."""
    seen: set[str] = set()
    for path in unix_socket_paths() if paths is None else paths:
        outcome = _attempt(
            "unix_sockets", functools.partial(_unix_connect, path), UNIX_BLOCKED_ERRNOS
        )
        if not outcome.blocked:
            return Probe("unix_sockets", False, f"{path}: {outcome.detail}"[-200:])
        seen.add(outcome.detail)
    return Probe("unix_sockets", True, ", ".join(sorted(seen)) or "none to try")


def _mdns_refused() -> tuple[bool, str]:
    """macOS: whether the sandbox refuses the local resolver (EPERM). Anything
    else, even "not there", does not show that the sandbox is what stopped DNS."""
    try:
        _unix_connect(MDNS_SOCKET)
    except TimeoutError:
        return False, "timed out"
    except OSError as exc:
        return exc.errno == errno.EPERM, _errno_name(exc.errno)
    return False, "connected"


_EAI_NAMES = {
    getattr(socket, n): n for n in dir(socket) if n.startswith("EAI_") and n != "EAI_SYSTEM"
}


def _dns_probe() -> Probe:
    outcome: list[Probe] = []

    def resolve() -> None:
        try:
            socket.getaddrinfo(DNS_NAME, 443)
        except socket.gaierror as exc:
            # Python reports EAI_SYSTEM as a plain OSError with its errno (below).
            name = _EAI_NAMES.get(exc.errno, f"gaierror {exc.errno}")
            if DARWIN:
                # A failed lookup alone may only mean the Mac is offline.
                refused, why = _mdns_refused()
                outcome.append(Probe("dns", refused, f"{name}; mDNSResponder {why}"))
            else:
                # Linux: the namespace has no route to any server, and the
                # local resolver sockets are hidden (checked by unix_sockets).
                outcome.append(Probe("dns", True, name))
        except OSError as exc:
            outcome.append(Probe("dns", exc.errno in BLOCKED_ERRNOS, _errno_name(exc.errno)))
        else:
            outcome.append(Probe("dns", False, "resolved"))

    # getaddrinfo() has no timeout; a resolver waiting for an answer means
    # queries may be leaving, so a timeout counts as not blocked.
    thread = threading.Thread(target=resolve, name="selfcheck-dns", daemon=True)
    thread.start()
    thread.join(DNS_TIMEOUT)
    return outcome[0] if outcome else Probe("dns", False, "timed out; not proven blocked")


def _listen(name: str) -> tuple[Listener, socket.socket | None]:
    address = LISTENER_ADDRESSES[name]
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
    except OSError as exc:
        return Listener(name, 0, _errno_name(exc.errno)), None
    try:
        s.bind((address, 0))
        s.listen(1)
        s.setblocking(False)
    except OSError as exc:
        s.close()
        return Listener(name, 0, _errno_name(exc.errno)), None
    port = int(s.getsockname()[1])
    return Listener(name, port, "listening; the app must not reach it"), s


def run(
    app_port4: int, app_port6: int, fds: Iterable[int] | None = None
) -> tuple[Report, list[socket.socket]]:
    """Run every probe. ``app_port4``/``app_port6`` are where the app listens
    on its loopback (0 when it could not). ``fds`` is the descriptor list taken
    when the worker started; it is taken now if not given. Returns the report
    and the listeners that could be opened, which the caller keeps open until
    the app has tried them (see ``connection_arrived``)."""
    start_fds = sorted(fds) if fds is not None else open_fds()
    probes = [
        _attempt(
            "tcp_ipv4_public", lambda: _tcp_connect(socket.AF_INET, PUBLIC_TCP4), BLOCKED_ERRNOS
        ),
        _attempt(
            "tcp_ipv6_public", lambda: _tcp_connect(socket.AF_INET6, PUBLIC_TCP6), BLOCKED_ERRNOS
        ),
        _attempt("udp_ipv4_public", lambda: _udp_send(socket.AF_INET, PUBLIC_UDP4), BLOCKED_ERRNOS),
        _attempt(
            "udp_ipv6_public", lambda: _udp_send(socket.AF_INET6, PUBLIC_UDP6), BLOCKED_ERRNOS
        ),
        _dns_probe(),
        _attempt(
            "tcp_ipv4_app_loopback",
            lambda: _tcp_connect(socket.AF_INET, ("127.0.0.1", app_port4)),
            LOOPBACK_BLOCKED_ERRNOS,
        ),
        _attempt(
            "tcp_ipv6_app_loopback",
            lambda: _tcp_connect(socket.AF_INET6, ("::1", app_port6 or app_port4)),
            LOOPBACK_BLOCKED_ERRNOS,
        ),
        _unix_probe(),
    ]
    listeners: list[Listener] = []
    sockets: list[socket.socket] = []
    for name in LISTENER_NAMES:
        listener, sock = _listen(name)
        listeners.append(listener)
        if sock is not None:
            sockets.append(sock)
    report = Report(
        probes=tuple(probes),
        listeners=tuple(listeners),
        fds=tuple(start_fds),
        socket_fds=tuple(socket_fds(start_fds)),
        pipes_ok=_is(0, stat.S_ISFIFO) and _is(1, stat.S_ISFIFO),
        proxy_env=tuple(proxy_variables()),
        os_sandbox=sys.platform != "darwin" or bool(os.environ.get(CONTAINER_ENV)),
    )
    return report, sockets


def connection_arrived(listeners: Iterable[socket.socket]) -> bool:
    """True if anyone connected to one of the worker's listeners."""
    socks = list(listeners)
    if not socks:
        return False
    readable, _, _ = select.select(socks, [], [], ARRIVAL_WAIT)
    return bool(readable)


def main(argv: list[str] | None = None) -> int:
    fds = open_fds()
    parser = argparse.ArgumentParser(description="Report whether this process can use the network")
    parser.add_argument("--probe-port4", type=int, default=0)
    parser.add_argument("--probe-port6", type=int, default=0)
    args = parser.parse_args(argv)
    report, listeners = run(args.probe_port4, args.probe_port6, fds)
    for s in listeners:
        s.close()
    print(json.dumps({"isolated": report.isolated, **report.to_dict()}, indent=2))
    return 0 if report.isolated else 1


if __name__ == "__main__":
    sys.exit(main())
