"""App side of the isolated worker: ``IsolatedFaceLandmarker``.

Setting up, in the constructor (called on the inference thread, never the UI
thread):

1. Pick a launcher; none available -> IsolationUnavailable.
2. Listen on the app's loopback (127.0.0.1 and ::1, any port) as a probe.
3. Start the worker with pipes for stdin and stdout, no other descriptors
   (``close_fds``, nothing passed), its own session, and an environment holding
   only PATH and what the launcher needs.
4. Wait (bounded) for the handshake and check it: protocol version, that the
   pid is the process we started (no wrapper or helper in between), every
   self-check probe blocked, no descriptors besides 0-2, no sockets, no proxy
   variables. Then check that nothing connected to the app's probe listeners,
   and that the app cannot connect to any listener the worker managed to open.
5. Send START with the model's bytes and wait (bounded) for READY while the worker loads the model.

Any failure kills the worker, reaps it, and raises IsolationUnavailable. There
is no code path that runs MediaPipe in the app process instead.

``detect`` is bounded: 2 s by default, 5 s for the first frame (the worker
warms MediaPipe up on a blank image before READY, but a first frame of another
size can still cost extra setup). ``close`` sends QUIT, waits 1 s for the
worker to exit without reaping it, then kills the worker's process group (only
while it is unreaped, so its pid cannot have been reused) and reaps it, so no
zombie or helper outlives it. After any failure the instance is dead: every
later call raises IsolatedWorkerLost. The engine then turns camera perception off.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from moyena.perception.isolation import protocol
from moyena.perception.isolation.errors import IsolatedWorkerLost, IsolationUnavailable
from moyena.perception.isolation.launcher import (
    NoIsolationAvailable,
    WorkerLauncher,
    select_launcher,
)
from moyena.perception.isolation.protocol import MessageType, ProtocolError
from moyena.perception.isolation.selfcheck import LISTENER_ADDRESSES, connection_arrived
from moyena.perception.isolation.worker import TEST_EXTRACTOR_ENV, TEST_EXTRACTOR_FLAG
from moyena.perception.landmarks import ModelMissingError
from moyena.perception.schema import Frame, LandmarkResult

log = logging.getLogger(__name__)

ALLOWED_FDS = frozenset({0, 1, 2})
INBOUND_TIMEOUT = 0.5
TIMINGS_KEPT = 20_000  # about 11 minutes at 30 fps


class _ProbeListeners:
    """Listening sockets on the app's loopback. The worker tries to connect;
    if any connection arrives, the worker can reach the app's loopback."""

    def __init__(self) -> None:
        self.sockets: list[socket.socket] = []
        self.port4 = self._listen(socket.AF_INET, "127.0.0.1")
        self.port6 = self._listen(socket.AF_INET6, "::1")

    def _listen(self, family: socket.AddressFamily, address: str) -> int:
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            return 0
        try:
            s.bind((address, 0))
            s.listen(4)
        except OSError:
            s.close()
            return 0
        self.sockets.append(s)
        return int(s.getsockname()[1])

    def reached(self) -> bool:
        return connection_arrived(self.sockets)

    def close(self) -> None:
        for s in self.sockets:
            s.close()
        self.sockets = []


def verify_handshake(handshake: protocol.Handshake, pid: int) -> list[str]:
    """Everything wrong with a handshake; empty means acceptable."""
    problems = []
    if handshake.version != protocol.PROTOCOL_VERSION:
        problems.append(f"protocol version {handshake.version}")
    if handshake.pid != pid:
        problems.append(f"handshake from pid {handshake.pid}, started {pid}")
    report = handshake.report
    problems += report.failures()
    extra = sorted(set(report.fds) - ALLOWED_FDS)
    if extra:
        problems.append(f"unexpected inherited descriptors {extra}")
    return problems


def _inbound_reachable(handshake: protocol.Handshake) -> list[str]:
    """Try to connect to every listener the worker could open."""
    reached = []
    for listener in handshake.report.listeners:
        if listener.port == 0:
            continue
        address = LISTENER_ADDRESSES[listener.name]
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(INBOUND_TIMEOUT)
                s.connect((address, listener.port))
        except OSError:
            continue
        reached.append(f"the app reached the worker's {listener.name} listener")
    return reached


class IsolatedFaceLandmarker:
    """A ``LandmarkExtractor`` whose MediaPipe runs in a network-isolated process."""

    def __init__(
        self,
        model_path: Path,
        *,
        launcher: WorkerLauncher | None = None,
        handshake_timeout: float = 10.0,
        ready_timeout: float = 15.0,
        detect_timeout: float = 2.0,
        first_detect_timeout: float = 5.0,
        close_timeout: float = 1.0,
        test_extractor: str | None = None,
    ) -> None:
        """``test_extractor`` is for tests only: it asks the worker to use a
        scripted extractor instead of MediaPipe, after every isolation check."""
        if not model_path.is_file():
            raise ModelMissingError(f"Face landmarker model not found at {model_path}")
        self._detect_timeout = detect_timeout
        self._first_detect_timeout = max(first_detect_timeout, detect_timeout)
        self._detected_once = False
        self._close_timeout = close_timeout
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self.worker_pid: int | None = None
        self.handshake: protocol.Handshake | None = None
        # Seconds per call: durations only, never anything about a face.
        self._timings: deque[float] = deque(maxlen=TIMINGS_KEPT)

        chosen = launcher if launcher is not None else select_launcher()
        if isinstance(chosen, NoIsolationAvailable):
            raise IsolationUnavailable(chosen.reason)
        if not chosen.available():
            raise IsolationUnavailable(f"{chosen.name} is not available")
        self.launcher_name = chosen.name

        probes = _ProbeListeners()
        try:
            self._start(chosen, model_path.read_bytes(), probes, test_extractor, handshake_timeout)
        except IsolationUnavailable:
            self._terminate()
            raise
        except (ProtocolError, OSError, ValueError) as exc:
            self._terminate()
            raise IsolationUnavailable(f"isolated worker failed to start: {exc}") from exc
        except BaseException:  # whatever else goes wrong, never leave it running
            self._terminate()
            raise
        finally:
            probes.close()
        try:
            self._await_ready(ready_timeout)
        except IsolationUnavailable:
            self._terminate()
            raise
        except (ProtocolError, OSError) as exc:
            self._terminate()
            raise IsolationUnavailable(f"isolated worker did not load the model: {exc}") from exc
        log.info("Perception runs in an isolated process (%s)", self.launcher_name)

    # -- setup -------------------------------------------------------------------

    def _start(
        self,
        launcher: WorkerLauncher,
        model: bytes,
        probes: _ProbeListeners,
        test_extractor: str | None,
        handshake_timeout: float,
    ) -> None:
        worker_args = [
            "--probe-port4",
            str(probes.port4),
            "--probe-port6",
            str(probes.port6),
        ]
        env: dict[str, str] = {"PATH": os.defpath}
        if test_extractor is not None:
            worker_args.append(TEST_EXTRACTOR_FLAG)
            env[TEST_EXTRACTOR_ENV] = test_extractor
        argv, needed = launcher.command(worker_args)
        env |= needed
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                close_fds=True,
                start_new_session=True,
                env=env,
                cwd="/",
            )
        except OSError as exc:
            raise IsolationUnavailable(f"could not start the worker: {exc}") from exc
        self._proc = proc
        self.worker_pid = proc.pid
        assert proc.stdin is not None and proc.stdout is not None
        os.set_blocking(proc.stdin.fileno(), False)
        self._to_worker = proc.stdin.fileno()
        self._reader = protocol.MessageReader(proc.stdout.fileno())

        # From here, not from before: preparing the helper has its own limit.
        deadline = time.monotonic() + handshake_timeout
        _, payload = self._reader.read({MessageType.HANDSHAKE}, deadline)
        handshake = protocol.Handshake.from_payload(payload)
        self.handshake = handshake
        problems = verify_handshake(handshake, proc.pid)
        if probes.reached():
            problems.append("the worker reached the app's loopback")
        probes.close()  # before probing inward, so the app cannot reach itself
        if not problems:  # otherwise the report itself cannot be relied on
            problems += _inbound_reachable(handshake)
        if problems:
            raise IsolationUnavailable("worker is not isolated: " + "; ".join(problems))
        protocol.write_message(self._to_worker, MessageType.START, [model], deadline)

    def _await_ready(self, ready_timeout: float) -> None:
        kind, payload = self._reader.read(
            {MessageType.READY, MessageType.ERROR}, time.monotonic() + ready_timeout
        )
        if kind is MessageType.ERROR:
            raise IsolationUnavailable(f"worker error: {protocol.decode_error(payload)}")

    # -- LandmarkExtractor ---------------------------------------------------------

    def detect(self, image_bgr: Frame, timestamp_ms: int) -> LandmarkResult:
        with self._lock:
            if self._proc is None:
                raise IsolatedWorkerLost("the isolated worker is not running")
            # Bad input is the caller's error; checked first, so the worker survives it.
            try:
                parts = protocol.frame_parts(image_bgr, timestamp_ms)
            except ProtocolError as exc:
                raise ValueError(str(exc)) from None
            height, width = int(image_bgr.shape[0]), int(image_bgr.shape[1])
            began = time.monotonic()
            timeout = self._detect_timeout if self._detected_once else self._first_detect_timeout
            deadline = began + timeout
            try:
                protocol.write_message(self._to_worker, MessageType.FRAME, parts, deadline)
                kind, payload = self._reader.read({MessageType.RESULT, MessageType.ERROR}, deadline)
                if kind is MessageType.ERROR:
                    raise IsolatedWorkerLost(f"worker error: {protocol.decode_error(payload)}")
                result = protocol.decode_result(payload, width, height)
                self._detected_once = True
                self._timings.append(time.monotonic() - began)
                return result
            except IsolatedWorkerLost:
                self._terminate_locked()
                raise
            except (ProtocolError, OSError) as exc:
                self._terminate_locked()
                raise IsolatedWorkerLost(f"isolated worker failed: {exc!r}") from exc

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            if self._timings:
                median, p95 = np.percentile(np.array(self._timings) * 1000, (50, 95))
                log.info("Isolated detection: median %.1f ms, 95%% within %.1f ms", median, p95)
            with contextlib.suppress(ProtocolError, OSError):
                protocol.write_message(
                    self._to_worker, MessageType.QUIT, (), time.monotonic() + 0.2
                )
            self._close_pipes(proc)
            if not _exited(proc, self._close_timeout):
                log.warning("Isolated worker did not quit in time; killing it")
            self._terminate_locked()

    @property
    def running(self) -> bool:
        return self._proc is not None

    # -- teardown ------------------------------------------------------------------

    def _terminate(self) -> None:
        with self._lock:
            self._terminate_locked()

    def _terminate_locked(self) -> None:
        """Kill the worker's whole process group and reap it."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        # The group id is the worker's pid (start_new_session). Signalled only
        # while the worker is not reaped: until then (running or a zombie) its pid
        # cannot be reused, so this can only reach the worker's own group. After
        # a polite quit the worker is a zombie here, and this ends anything left
        # in its group.
        if proc.returncode is None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        self._close_pipes(proc)
        try:
            proc.wait(2.0)
        except subprocess.TimeoutExpired:
            log.error("Isolated worker %d did not exit after SIGKILL", proc.pid)

    @staticmethod
    def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
        for stream in (proc.stdin, proc.stdout):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


def _exited(proc: subprocess.Popen[bytes], timeout: float) -> bool:
    """Wait up to ``timeout`` seconds for the worker to exit, without reaping it:
    it stays a zombie, so its pid and group id stay reserved for the ``killpg``
    that follows."""
    if sys.platform == "darwin":
        # No os.waitid on macOS before Python 3.13; kqueue sees the exit without
        # reaping. A process that already exited cannot be registered (ESRCH).
        import select  # noqa: PLC0415

        queue = select.kqueue()
        try:
            exit_event = select.kevent(
                proc.pid,
                filter=select.KQ_FILTER_PROC,
                flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                fflags=select.KQ_NOTE_EXIT,
            )
            try:
                queue.control([exit_event], 0, 0)
            except ProcessLookupError:
                return True
            return bool(queue.control(None, 1, timeout))
        finally:
            queue.close()
    else:
        deadline = time.monotonic() + timeout
        while True:
            try:
                flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
                if os.waitid(os.P_PID, proc.pid, flags) is not None:
                    return True
            except ChildProcessError:
                # Reaped elsewhere: poll() records that, so no killpg follows.
                proc.poll()
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)


def describe(handshake: protocol.Handshake | None) -> Mapping[str, str]:
    """Probe outcomes for diagnostics (errno names only)."""
    if handshake is None:
        return {}
    out = {
        p.name: ("blocked: " if p.blocked else "OPEN: ") + p.detail for p in handshake.report.probes
    }
    for listener in handshake.report.listeners:
        out[f"listen_{listener.name}"] = (
            f"refused: {listener.detail}"
            if listener.port == 0
            else "opened, unreachable from the app"
        )
    return out
