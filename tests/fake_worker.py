"""Misbehaving stand-ins for the isolated worker, run as a script by the
client tests: ``python fake_worker.py MODE PIDFILE --probe-port4 N
--probe-port6 N [...]``.

``forged-*`` modes send a handshake that claims perfect isolation without
any; the client must still catch what is wrong, or at least the parts that
show (a connection to its probe, extra descriptors, a wrong pid), and must
always be able to kill and reap the process.
"""

from __future__ import annotations

import dataclasses
import os
import signal
import socket
import subprocess
import sys
import time
from typing import Any

from moyena.perception.isolation import protocol, selfcheck, worker
from moyena.perception.isolation.protocol import MessageType

OUT, IN = 1, 0
STRAY = b"printed by native code"


def forged_report(fds: tuple[int, ...] = (0, 1, 2)) -> selfcheck.Report:
    return selfcheck.Report(
        probes=tuple(selfcheck.Probe(n, True, "EPERM") for n in selfcheck.PROBE_NAMES),
        listeners=tuple(selfcheck.Listener(n, 0, "EPERM") for n in selfcheck.LISTENER_NAMES),
        fds=fds,
        socket_fds=(),
        pipes_ok=True,
        proxy_env=(),
        os_sandbox=True,
    )


def send_handshake(
    report: selfcheck.Report, pid: int | None = None, version: int = protocol.PROTOCOL_VERSION
) -> None:
    hs = protocol.Handshake(version, os.getpid() if pid is None else pid, report)
    protocol.write_message(OUT, MessageType.HANDSHAKE, [hs.to_payload()])


def wait_start() -> protocol.MessageReader:
    reader = protocol.MessageReader(IN)
    kind, _ = reader.read({MessageType.START, MessageType.QUIT})
    if kind is MessageType.QUIT:
        sys.exit(0)
    return reader


def answer_frames(reader: protocol.MessageReader, frames: int, *, bad: bool = False) -> None:
    for _ in range(frames):
        kind, payload = reader.read({MessageType.FRAME, MessageType.QUIT})
        if kind is MessageType.QUIT:
            sys.exit(0)
        _, image = protocol.decode_frame(payload)
        h, w = image.shape[:2]
        body = protocol.RESULT_HEADER.pack(w, h, 3 if bad else 0)
        protocol.write_message(OUT, MessageType.RESULT, [body])


def trace(mode: str, path: str, rest: list[str]) -> None:
    """The real worker, recording the order of its steps. ``trace-refused`` uses the
    true self-check, which fails here; every other mode a forged passing one, and:

    ``trace-visited``        a connection reaches one of the worker's listeners;
    ``trace-leftover``       a socket is still open when the model is due;
    ``trace-core-limit``     records the core dump limit in force at loading;
    ``trace-stray-output``   loading prints to stdout, as native code may;
    ``trace-stuck``          loading never returns."""

    def note(step: str) -> None:
        with open(path, "a", encoding="ascii") as f:
            f.write(step + "\n")

    real_check = selfcheck.run

    def check(*args: Any) -> Any:
        note("check")
        if mode == "trace-refused":
            return real_check(*args)
        listeners = []
        if mode == "trace-visited":
            listeners.append(socket.create_server(("127.0.0.1", 0)))
            # Closed again at once, so it is not also a leftover socket.
            socket.create_connection(listeners[0].getsockname(), timeout=1).close()
        return forged_report(), listeners

    def load(*_args: Any) -> Any:
        note("load")
        if mode == "trace-core-limit":
            import resource  # noqa: PLC0415  (not on Windows)

            note("core:{}:{}".format(*resource.getrlimit(resource.RLIMIT_CORE)))
        elif mode == "trace-stray-output":
            os.write(OUT, STRAY)
        elif mode == "trace-stuck":
            time.sleep(60)
        return worker._TestExtractor("faces:0")

    patched: Any = worker
    checks: Any = selfcheck
    checks.run = check
    patched._make_extractor = load
    patched.lock_down = lambda: note("lock")  # the real one would stop note() too
    leftover = socket.socketpair() if mode == "trace-leftover" else ()
    code = worker.main(rest)
    for s in leftover:
        s.close()
    sys.exit(code)


def forged_listener(name: str) -> None:
    """Claims isolation but listens where the app can connect."""
    with socket.create_server(("127.0.0.1", 0)) as s:
        report = forged_report()
        listeners = (selfcheck.Listener(name, s.getsockname()[1], "x"), *report.listeners[1:])
        send_handshake(dataclasses.replace(report, listeners=listeners))
        time.sleep(60)


def main() -> None:  # noqa: PLR0912 (one branch per way to misbehave)
    mode, pidfile, *rest = sys.argv[1:]
    with open(pidfile, "w", encoding="ascii") as f:
        f.write(str(os.getpid()))
    port4 = int(rest[rest.index("--probe-port4") + 1])

    if mode == "socket-then-worker":
        # A socket the worker did not get from the app: the real worker must refuse.
        keep = socket.socketpair()
        code = worker.main(rest)
        keep[0].close()
        sys.exit(code)
    if mode.startswith("trace-"):
        trace(mode, pidfile + ".trace", rest)
    if mode == "forged-environment":
        with open(pidfile + ".env", "w", encoding="utf-8") as f:
            f.write("\n".join(os.environ))
        sys.exit(1)
    if mode in ("forged-listener", "forged-unknown-listener"):
        forged_listener("surprise" if "unknown" in mode else "ipv4_loopback")
    if mode == "silent":
        time.sleep(60)
    elif mode == "garbage":
        os.write(OUT, b"HTTP/1.1 200 OK\r\n\r\n")
        time.sleep(60)
    elif mode == "oversize":
        os.write(OUT, protocol.HEADER.pack(protocol.MAGIC, MessageType.HANDSHAKE, 50_000_000))
        time.sleep(60)
    elif mode == "exit-early":
        sys.exit(1)
    elif mode == "forged-connect":
        with socket.create_connection(("127.0.0.1", port4), timeout=1):
            send_handshake(forged_report())
            time.sleep(60)
    elif mode == "forged-extra-fd":
        send_handshake(forged_report((0, 1, 2, 7)))
        time.sleep(60)
    elif mode == "forged-wrong-pid":
        send_handshake(forged_report(), pid=os.getpid() + 1)
        time.sleep(60)
    elif mode == "forged-bad-version":
        send_handshake(forged_report(), version=99)
        time.sleep(60)
    else:
        serve_forged(mode)


def serve_forged(mode: str) -> None:
    send_handshake(forged_report())
    reader = wait_start()
    if mode == "forged-model-error":
        protocol.write_message(OUT, MessageType.ERROR, [b"model failed to load: OSError"])
        sys.exit(5)
    protocol.write_message(OUT, MessageType.READY)
    if mode == "forged-crash-after-one":
        answer_frames(reader, 1)
        os._exit(1)
    elif mode == "forged-bad-result":
        answer_frames(reader, 1, bad=True)
    elif mode == "forged-hang":
        time.sleep(60)
    elif mode == "forged-slow-first":
        # Slow on the first frame (one-time setup), on time for the second, then
        # as slow on the third.
        for delay in (0.8, 0.0, 0.8):
            time.sleep(delay)
            answer_frames(reader, 1)
    elif mode == "forged-ignore-quit":
        # Ignores QUIT and SIGTERM and has a helper process in its group.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open(sys.argv[2] + ".helper", "w", encoding="ascii") as f:
            f.write(str(helper.pid))
        answer_frames(reader, 1)
        time.sleep(60)
    elif mode == "forged-quit-leaves-helper":
        # Quits at once when asked, leaving a helper process in its group.
        helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open(sys.argv[2] + ".helper", "w", encoding="ascii") as f:
            f.write(str(helper.pid))
        answer_frames(reader, 1)
        reader.read({MessageType.QUIT})
        os._exit(0)
    time.sleep(60)


if __name__ == "__main__":
    main()
