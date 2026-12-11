"""The worker's network self-check.

Positive control: run here, without any sandbox, it must report the network
as reachable. The app's loopback probe is the channel that is always
detectable, whatever the machine's outside network is like. Then the same
check, run under a real Linux network namespace, must pass.
"""

from __future__ import annotations

import dataclasses
import errno
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from moyena.perception.isolation import selfcheck
from moyena.perception.isolation.launcher import LinuxNetnsLauncher
from tests.isolation_helpers import netns_works


@pytest.fixture
def app_listener() -> Iterator[socket.socket]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    s.setblocking(False)
    try:
        yield s
    finally:
        s.close()


def test_unsandboxed_selfcheck_reports_the_network_reachable(app_listener: socket.socket) -> None:
    port = app_listener.getsockname()[1]
    report, listeners = selfcheck.run(port, 0)
    try:
        probes = {p.name: p for p in report.probes}
        assert tuple(probes) == selfcheck.PROBE_NAMES
        loop = probes["tcp_ipv4_app_loopback"]
        assert not loop.blocked and loop.detail == "succeeded"
        assert not report.isolated
        assert any("tcp_ipv4_app_loopback" in f for f in report.failures())
        # The connection really reached the app's listener.
        assert selfcheck.connection_arrived([app_listener])
        # Incoming: here the worker can listen, and the app can reach it.
        v4 = next(x for x in report.listeners if x.name == "ipv4_loopback")
        assert v4.port > 0
        with socket.create_connection(("127.0.0.1", v4.port), timeout=1):
            pass
        assert selfcheck.connection_arrived(listeners)
    finally:
        for s in listeners:
            s.close()


def test_every_probe_outcome_has_an_errno_name_or_phrase(app_listener: socket.socket) -> None:
    report, listeners = selfcheck.run(app_listener.getsockname()[1], 0)
    for s in listeners:
        s.close()
    for p in report.probes:
        assert p.detail and not p.detail.isdigit(), p


def test_socket_descriptors_and_proxy_variables_fail_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b = socket.socketpair()
    try:
        fds = selfcheck.open_fds()
        assert a.fileno() in fds
        assert {a.fileno(), b.fileno()} <= set(selfcheck.socket_fds(fds))
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:1")
        report, listeners = selfcheck.run(0, 0, fds)
        for s in listeners:
            s.close()
        failures = " ".join(report.failures())
        assert "socket descriptors" in failures and "HTTPS_PROXY" in failures
    finally:
        a.close()
        b.close()


def test_a_report_missing_a_probe_is_not_isolated() -> None:
    blocked = tuple(selfcheck.Probe(n, True, "EPERM") for n in selfcheck.PROBE_NAMES)
    listeners = tuple(selfcheck.Listener(n, 0, "EPERM") for n in selfcheck.LISTENER_NAMES)
    full = selfcheck.Report(blocked, listeners, (0, 1, 2), (), True, (), True)
    assert full.isolated
    partial = selfcheck.Report(blocked[:-1], listeners, (0, 1, 2), (), True, (), True)
    assert not partial.isolated
    no_sandbox = selfcheck.Report(blocked, listeners, (0, 1, 2), (), True, (), False)
    assert no_sandbox.failures() == ["not in an App Sandbox container"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"pipes_ok": False}, "not pipes"),
        ({"listeners": ()}, "listener list incomplete"),
        ({"socket_fds": (5,)}, "socket descriptors"),
        ({"proxy_env": ("HTTP_PROXY",)}, "proxy variables"),
        ({"os_sandbox": False}, "App Sandbox"),
    ],
)
def test_each_condition_alone_fails_the_report(change: dict[str, Any], reason: str) -> None:
    good = selfcheck.Report(
        tuple(selfcheck.Probe(n, True, "EPERM") for n in selfcheck.PROBE_NAMES),
        tuple(selfcheck.Listener(n, 0, "EPERM") for n in selfcheck.LISTENER_NAMES),
        (0, 1, 2),
        (),
        True,
        (),
        True,
    )
    assert good.isolated
    failures = dataclasses.replace(good, **change).failures()
    assert len(failures) == 1 and reason in failures[0]


def test_an_answer_from_dns_is_not_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a: [])
    assert not selfcheck._dns_probe().blocked
    monkeypatch.setattr(selfcheck, "DNS_TIMEOUT", 0.05)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a: time.sleep(0.5))
    assert not selfcheck._dns_probe().blocked


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS rules")
def test_on_macos_being_offline_is_not_being_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    assert {errno.EPERM} == selfcheck.BLOCKED_ERRNOS == selfcheck.LOOPBACK_BLOCKED_ERRNOS
    monkeypatch.delenv(selfcheck.CONTAINER_ENV, raising=False)
    report, listeners = selfcheck.run(0, 0)
    for s in listeners:
        s.close()
    assert not report.os_sandbox


def _ipv6_sockets_work() -> bool:
    try:
        socket.socket(socket.AF_INET6, socket.SOCK_STREAM).close()
    except OSError:
        return False
    return True


@pytest.mark.skipif(
    not _ipv6_sockets_work(),
    reason="this host cannot create IPv6 sockets, so IPv6 probes stay blocked",
)
def test_every_probe_really_tries_and_reports_a_way_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every attempt succeeds here, without leaving this process."""
    tried: list[object] = []

    def succeed(_socket: socket.socket, *args: object) -> None:
        tried.append(args[-1])  # the address

    monkeypatch.setattr(socket.socket, "connect", succeed)
    monkeypatch.setattr(socket.socket, "sendto", succeed)
    monkeypatch.setattr(socket, "getaddrinfo", lambda name, _port: tried.append(name))
    report, listeners = selfcheck.run(1111, 2222)
    for s in listeners:
        s.close()
    assert [p.name for p in report.probes if not p.blocked] == list(selfcheck.PROBE_NAMES)
    assert tried == [
        selfcheck.PUBLIC_TCP4,
        selfcheck.PUBLIC_TCP6,
        selfcheck.PUBLIC_UDP4,
        selfcheck.PUBLIC_UDP6,
        selfcheck.DNS_NAME,
        ("127.0.0.1", 1111),
        ("::1", 2222),
        selfcheck.UNIX_SOCKETS[0],  # one way out is enough
    ]


@pytest.mark.parametrize("code", [errno.ECONNREFUSED, errno.ECONNRESET, errno.EIO])
def test_an_unexpected_error_is_not_blocked(code: int) -> None:
    def fail_with(number: int) -> selfcheck.Probe:
        def fail() -> None:
            raise OSError(number, "x")

        return selfcheck._attempt("x", fail, selfcheck.BLOCKED_ERRNOS)

    assert fail_with(errno.EPERM).blocked
    assert not fail_with(code).blocked


def test_timeouts_never_count_as_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang() -> None:
        raise TimeoutError

    assert not selfcheck._attempt("x", hang, selfcheck.BLOCKED_ERRNOS).blocked


@pytest.mark.skipif(not netns_works(), reason="unshare cannot create a network namespace here")
def test_selfcheck_passes_inside_a_network_namespace(app_listener: socket.socket) -> None:
    port = app_listener.getsockname()[1]
    cmd = LinuxNetnsLauncher().wrap(
        [
            sys.executable,
            "-I",
            "-m",
            "moyena.perception.isolation.selfcheck",
            "--probe-port4",
            str(port),
        ]
    )
    done = subprocess.run(
        cmd,
        input=b"",
        stdout=subprocess.PIPE,
        timeout=30,
        check=False,
        env={"PATH": "/usr/bin:/bin"},
    )
    report = json.loads(done.stdout)
    assert done.returncode == 0, report
    assert report["isolated"] is True
    assert all(blocked for _, blocked, _ in report["probes"])
    assert report["socket_fds"] == [] and set(report["fds"]) <= {0, 1, 2}
    # Nothing reached the app's loopback from inside the namespace.
    assert not selfcheck.connection_arrived([app_listener])


# -- local sockets --------------------------------------------------------------


@pytest.fixture
def short_path() -> Iterator[Path]:
    """Socket paths are limited to about 100 bytes, which pytest's own temporary
    folders exceed on macOS."""
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        yield Path(folder)


def test_a_reachable_local_socket_fails_the_unix_probe(short_path: Path) -> None:
    path = str(short_path / "bus")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(path)
        server.listen(1)
        probe = selfcheck._unix_probe([str(short_path / "missing"), path])
    assert not probe.blocked and probe.detail == f"{path}: succeeded"


def test_hidden_refused_or_dead_local_sockets_count_as_blocked(short_path: Path) -> None:
    dead = str(short_path / "dead")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.bind(dead)  # a socket file nobody listens on: ECONNREFUSED
    probe = selfcheck._unix_probe([str(short_path / "missing"), dead, f"{dead}/below"])
    assert probe.blocked
    assert probe.detail == "ECONNREFUSED, ENOENT, ENOTDIR"


def test_the_unix_probe_looks_for_every_users_session_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a user namespace the worker's uid is 0, not the user's."""
    for uid in ("0", "1000"):
        (tmp_path / uid).mkdir()
    monkeypatch.setattr(selfcheck, "USER_RUNTIME", str(tmp_path))
    paths = selfcheck.unix_socket_paths()
    assert f"{tmp_path}/1000/bus" in paths and f"{tmp_path}/1000/systemd/private" in paths
    assert "/run/dbus/system_bus_socket" in paths and selfcheck.MDNS_SOCKET in paths
    assert selfcheck.PROBE_NAMES[-1] == "unix_sockets"


@pytest.mark.parametrize(
    ("refused", "blocked"), [((True, "EPERM"), True), ((False, "ENOENT"), False)]
)
def test_on_macos_dns_counts_as_blocked_only_if_the_sandbox_refused_it(
    monkeypatch: pytest.MonkeyPatch, refused: tuple[bool, str], blocked: bool
) -> None:
    def no_answer(*_a: object) -> None:
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    monkeypatch.setattr(selfcheck, "DARWIN", True)
    monkeypatch.setattr(socket, "getaddrinfo", no_answer)
    monkeypatch.setattr(selfcheck, "_mdns_refused", lambda: refused)
    probe = selfcheck._dns_probe()
    assert probe.blocked is blocked
    assert probe.detail == f"EAI_NONAME; mDNSResponder {refused[1]}"


def test_on_linux_an_unanswered_lookup_counts_as_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_answer(*_a: object) -> None:
        raise socket.gaierror(socket.EAI_AGAIN, "again")

    monkeypatch.setattr(selfcheck, "DARWIN", False)
    monkeypatch.setattr(socket, "getaddrinfo", no_answer)
    assert selfcheck._dns_probe() == selfcheck.Probe("dns", True, "EAI_AGAIN")


@pytest.mark.skipif(not netns_works(), reason="unshare cannot create a network namespace here")
def test_the_namespace_hides_the_hosts_local_sockets(tmp_path: Path) -> None:
    """A socket the host listens on in /tmp is invisible, and so is the same
    socket reached through the app's /proc/PID/root."""
    path = str(tmp_path / "host.sock")
    code = (
        "import socket, sys\n"
        "for p in sys.argv[1:]:\n"
        "    s = socket.socket(socket.AF_UNIX)\n"
        "    try:\n"
        "        s.connect(p); print('connected')\n"
        "    except OSError as e:\n"
        "        print(e.errno)\n"
    )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(path)
        server.listen(4)
        via_proc = f"/proc/{os.getpid()}/root{path}"
        done = subprocess.run(
            LinuxNetnsLauncher().wrap([sys.executable, "-I", "-c", code, path, via_proc]),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env={"PATH": os.defpath},
        )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [str(errno.ENOENT), str(errno.EACCES)]
    # Outside the namespace the same socket is reachable: the test means something.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(path + "2")
        server.listen(1)
        assert not selfcheck._unix_probe([path + "2"]).blocked
