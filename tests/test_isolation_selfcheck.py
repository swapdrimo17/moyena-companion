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
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from typing import Any

import pytest

from moyena.perception.isolation import selfcheck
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
    cmd = [
        "unshare",
        "--user",
        "--map-root-user",
        "--net",
        "--",
        sys.executable,
        "-I",
        "-m",
        "moyena.perception.isolation.selfcheck",
        "--probe-port4",
        str(port),
    ]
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
