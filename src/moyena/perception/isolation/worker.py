"""The isolated perception process: ``python -m moyena.perception.isolation.worker``.

The launcher has already applied the operating system's network restriction
before this interpreter started. In order:

1. List the inherited descriptors, then run the network self-check. Only the
   standard library is loaded at this point.
2. Send the handshake. If the self-check found any way out, exit (status 3)
   without importing MediaPipe.
3. Wait for the app's START, which carries the model and is sent only after the
   app checked the handshake and its own probes. QUIT or end of input: exit.
4. Check that no connection reached the worker's listeners, close them, check
   that no socket descriptor is open, then load MediaPipe and warm it up on a
   blank image (one-time setup must not eat the first frame's deadline). Give up
   ordinary file writes and (on macOS) starting processes, for good, and send READY.
5. Answer each FRAME with a RESULT until QUIT or end of input (the app closed
   the pipe or died).

The worker logs nothing, keeps nothing between frames except MediaPipe's own
tracking state, and never writes a frame or a measurement anywhere but the pipe
to the app. Errors are reported by exception class name only.

For tests only, ``--allow-test-extractor`` together with the
``MOYENA_ISOLATION_TEST_EXTRACTOR`` variable replaces MediaPipe with a scripted
extractor. It takes effect at step 4, so it cannot skip any isolation check;
either one alone is ignored.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import socket
import sys
import threading
import time
from typing import TYPE_CHECKING

from moyena.perception.isolation import selfcheck

if TYPE_CHECKING:
    from moyena.perception.isolation.protocol import MessageReader
    from moyena.perception.landmarks import LandmarkExtractor
    from moyena.perception.schema import Frame, LandmarkResult

EXIT_OK = 0
EXIT_NOT_ISOLATED = 3
EXIT_PROTOCOL = 4
EXIT_MODEL = 5

TEST_EXTRACTOR_ENV = "MOYENA_ISOLATION_TEST_EXTRACTOR"
TEST_EXTRACTOR_FLAG = "--allow-test-extractor"


class _Exit(Exception):  # noqa: N818 - control flow, not an error
    def __init__(self, code: int, error: str | None = None) -> None:
        super().__init__(error)
        self.code = code
        self.error = error


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="moyena-perception-worker", add_help=False)
    p.add_argument("--probe-port4", type=int, required=True)
    p.add_argument("--probe-port6", type=int, required=True)
    p.add_argument(TEST_EXTRACTOR_FLAG, dest="allow_test_extractor", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    inherited = selfcheck.open_fds()  # before this process opens anything
    _forbid("RLIMIT_CORE")  # a crash must not write memory, so frames, to disk
    threading.Thread(target=_exit_with_parent, args=(os.getppid(),), daemon=True).start()
    try:
        args = parse_args(argv)
    except SystemExit:
        return EXIT_PROTOCOL
    report, listeners = selfcheck.run(args.probe_port4, args.probe_port6, inherited)
    try:
        return _run(args, report, listeners)
    finally:
        for s in listeners:
            s.close()


def _forbid(limit: str) -> None:
    import resource  # noqa: PLC0415  (not on Windows, where this module is still imported)

    resource.setrlimit(getattr(resource, limit), (0, 0))


def lock_down() -> None:
    """After the model is loaded: no ordinary file writes and no new processes, for
    good. A second line of defence behind the sandbox, not a complete one.
    Linux counts threads as processes, so there only the first applies."""
    _forbid("RLIMIT_FSIZE")
    if sys.platform == "darwin":
        _forbid("RLIMIT_NPROC")


def _exit_with_parent(parent: int) -> None:
    """End of input ends the worker when the app dies. This covers the one case
    that misses: the app died while the worker was stuck in native code."""
    while os.getppid() == parent:
        time.sleep(1.0)
    os._exit(EXIT_OK)


def _run(args: argparse.Namespace, report: selfcheck.Report, listeners: list[socket.socket]) -> int:
    # Imported only now: numpy is not needed for the self-check.
    from moyena.perception.isolation import protocol as p  # noqa: PLC0415

    to_app = 1
    try:
        reader, model = _handshake(report, listeners)
        # Keep stray writes to stdout by native code out of the message stream.
        to_app = os.dup(1)
        os.dup2(2, 1)
        try:
            extractor = _make_extractor(args, model)
            del model
            lock_down()
        except Exception as exc:
            raise _Exit(EXIT_MODEL, f"model failed to load: {type(exc).__name__}") from None
        try:
            p.write_message(to_app, p.MessageType.READY)
            _serve(reader, to_app, extractor)
        finally:
            extractor.close()
    except _Exit as stop:
        if stop.error:
            _send_error(to_app, stop.error)
        return stop.code
    except p.PeerClosedError:
        return EXIT_OK
    except p.ProtocolError as exc:
        _send_error(to_app, f"protocol error: {exc}")
        return EXIT_PROTOCOL
    except OSError:  # the app closed the pipe
        return EXIT_PROTOCOL
    return EXIT_OK


def _handshake(
    report: selfcheck.Report, listeners: list[socket.socket]
) -> tuple[MessageReader, bytes]:
    """Send the report; continue, with the model, only if isolated and the app
    says START."""
    from moyena.perception.isolation import protocol as p  # noqa: PLC0415

    handshake = p.Handshake(p.PROTOCOL_VERSION, os.getpid(), report)
    p.write_message(1, p.MessageType.HANDSHAKE, [handshake.to_payload()])
    if not report.isolated:
        raise _Exit(EXIT_NOT_ISOLATED)
    reader = p.MessageReader(0)
    kind, model = reader.read({p.MessageType.START, p.MessageType.QUIT})
    if kind is p.MessageType.QUIT:
        raise _Exit(EXIT_OK)
    # The app tried to connect to the listeners before it sent START.
    if selfcheck.connection_arrived(listeners):
        raise _Exit(EXIT_NOT_ISOLATED, "an incoming connection reached the worker")
    for s in listeners:
        s.close()
    leftover = selfcheck.socket_fds(selfcheck.open_fds())
    if leftover:
        raise _Exit(EXIT_NOT_ISOLATED, f"socket descriptors open: {leftover}")
    return reader, model


def _serve(reader: MessageReader, to_app: int, extractor: LandmarkExtractor) -> None:
    from moyena.perception.isolation import protocol as p  # noqa: PLC0415

    wanted = {p.MessageType.FRAME, p.MessageType.QUIT}
    while True:
        kind, payload = reader.read(wanted)
        if kind is p.MessageType.QUIT:
            return
        timestamp_ms, image = p.decode_frame(payload)
        try:
            body = p.encode_result(extractor.detect(image, timestamp_ms))
        except Exception as exc:
            raise _Exit(EXIT_MODEL, f"detection failed: {type(exc).__name__}") from None
        p.write_message(to_app, p.MessageType.RESULT, [body])


def _send_error(to_app: int, text: str) -> None:
    from moyena.perception.isolation import protocol as p  # noqa: PLC0415

    with contextlib.suppress(OSError, p.ProtocolError):
        p.write_message(to_app, p.MessageType.ERROR, [p.encode_error(text)])


def test_extractor_spec(args: argparse.Namespace) -> str | None:
    """The scripted extractor to use, if both the flag and the variable ask
    for one. Called only after every isolation check has passed."""
    spec = os.environ.get(TEST_EXTRACTOR_ENV)
    return spec if args.allow_test_extractor and spec else None


def _make_extractor(args: argparse.Namespace, model: bytes) -> LandmarkExtractor:
    spec = test_extractor_spec(args)
    if spec is not None:
        return _TestExtractor(spec)
    from moyena.perception.landmarks import MediaPipeFaceLandmarker  # noqa: PLC0415

    MediaPipeFaceLandmarker.allow_in_isolated_worker()
    landmarker = MediaPipeFaceLandmarker(model)
    warm_up(landmarker)
    return landmarker


WARM_UP_SHAPE = (480, 640, 3)  # the default capture size


def warm_up(extractor: LandmarkExtractor) -> None:
    """Run one inference on a blank image before READY, so MediaPipe's one-time
    setup does not count against the app's deadline for the first real frame.
    Never a camera frame: the worker has none yet. Timestamp 0 comes before any
    real frame's, as VIDEO mode requires."""
    import numpy as np  # noqa: PLC0415

    extractor.detect(np.zeros(WARM_UP_SHAPE, dtype=np.uint8), 0)


class _TestExtractor:
    """Scripted stand-in for MediaPipe, for tests and latency measurement.

    ``faces:N`` reports N synthetic faces (N <= 2); ``hang`` never answers;
    ``crash`` exits the process on the first frame."""

    def __init__(self, spec: str) -> None:
        self._spec = spec

    def detect(self, image_bgr: Frame, timestamp_ms: int) -> LandmarkResult:
        import numpy as np  # noqa: PLC0415

        from moyena.perception.schema import FaceDetection, LandmarkResult  # noqa: PLC0415

        height, width = image_bgr.shape[:2]
        if self._spec == "hang":
            time.sleep(3600)
        if self._spec == "crash":
            os._exit(9)
        count = int(self._spec.removeprefix("faces:"))
        grid = np.linspace(0.3, 0.7, 478, dtype=np.float32)
        landmarks = np.stack([grid, grid[::-1], np.zeros_like(grid)], axis=1)
        face = FaceDetection(landmarks=landmarks, transform=np.eye(4, dtype=np.float32))
        return LandmarkResult(faces=(face,) * count, frame_width=width, frame_height=height)

    def close(self) -> None:
        pass


if __name__ == "__main__":
    code = main()
    # Skip interpreter teardown: MediaPipe would try to flush its metrics there.
    os._exit(code)
