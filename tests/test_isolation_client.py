"""IsolatedFaceLandmarker fails closed, and never leaves a process behind.

Fake workers (tests/fake_worker.py) misbehave in every way the client must
catch; the real worker is run without a sandbox (it must refuse) and inside a
real sandbox or network namespace (it must work, and its failures must be contained).
"""

from __future__ import annotations

import os
import signal
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from moyena.perception import landmarks
from moyena.perception.isolation import (
    IsolatedWorkerLost,
    IsolationUnavailable,
    protocol,
    selfcheck,
    worker,
)
from moyena.perception.isolation import launcher as launcher_module
from moyena.perception.isolation.client import IsolatedFaceLandmarker
from moyena.perception.isolation.launcher import (
    LinuxNetnsLauncher,
    NoIsolationAvailable,
    select_launcher,
)
from moyena.perception.isolation.macos import MacAppSandboxLauncher
from tests.fake_worker import STRAY
from tests.isolation_helpers import (
    NoSandboxLauncher,
    ScriptLauncher,
    isolation_works,
    netns_works,
    process_dead,
    process_gone,
    real_launcher,
)

needs_isolation = pytest.mark.skipif(not isolation_works(), reason="cannot isolate here")
needs_netns = pytest.mark.skipif(not netns_works(), reason="no network namespace isolation here")
FRAME = np.zeros((480, 640, 3), dtype=np.uint8)
PROBE_ARGS = ["--probe-port4", "1", "--probe-port6", "0"]
START, QUIT = (
    protocol.HEADER.pack(protocol.MAGIC, kind, 0)
    for kind in (protocol.MessageType.START, protocol.MessageType.QUIT)
)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "face_landmarker.task"
    path.write_bytes(b"model")  # the test extractor never reads it
    return path


def fake(mode: str, tmp_path: Path, **kwargs: bool) -> ScriptLauncher:
    return ScriptLauncher(mode, tmp_path / f"{mode}.pid", **kwargs)


def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def wait_gone(pid: int, timeout: float = 5.0) -> bool:
    return wait_until(lambda: process_dead(pid), timeout)


# -- refusing to start ---------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("garbage", "magic"),
        ("oversize", "over the limit"),
        ("exit-early", "end of stream"),
        ("forged-connect", "reached the app's loopback"),
        ("forged-extra-fd", "unexpected inherited descriptors [7]"),
        ("forged-wrong-pid", "handshake from pid"),
        ("forged-bad-version", "protocol version 99"),
        ("forged-model-error", "model failed to load"),
        ("forged-listener", "the app reached the worker's ipv4_loopback listener"),
        ("forged-unknown-listener", "listener list incomplete"),
    ],
)
def test_bad_workers_are_refused_killed_and_reaped(
    mode: str, reason: str, model: Path, tmp_path: Path
) -> None:
    launcher = fake(mode, tmp_path)
    with pytest.raises(IsolationUnavailable) as caught:
        IsolatedFaceLandmarker(model, launcher=launcher, handshake_timeout=5)
    assert reason in str(caught.value)
    assert process_gone(launcher.pid())  # killed and reaped: no zombie


def run_worker(mode: str, tmp_path: Path) -> subprocess.CompletedProcess[bytes]:
    """Run the real worker and send START whatever it reported, so that only its
    own refusal stands between a failed self-check and the model."""
    argv, _ = fake(mode, tmp_path).command(PROBE_ARGS)
    return subprocess.run(argv, input=START + QUIT, capture_output=True, timeout=30, check=False)


def drive_worker(mode: str, tmp_path: Path) -> tuple[int, list[str]]:
    done = run_worker(mode, tmp_path)
    return done.returncode, (tmp_path / f"{mode}.pid.trace").read_text("ascii").split()


def test_the_worker_checks_then_loads_then_locks_down(tmp_path: Path) -> None:
    assert drive_worker("trace-isolated", tmp_path) == (worker.EXIT_OK, ["check", "load", "lock"])


@pytest.mark.parametrize("mode", ["trace-refused", "trace-visited", "trace-leftover"])
def test_the_worker_itself_refuses_when_its_check_fails(mode: str, tmp_path: Path) -> None:
    """Its self-check, a connection to its listener, or a socket left open."""
    assert drive_worker(mode, tmp_path) == (worker.EXIT_NOT_ISOLATED, ["check"])


def test_the_worker_cannot_dump_its_memory_to_disk(tmp_path: Path) -> None:
    resource = pytest.importorskip("resource")
    if resource.getrlimit(resource.RLIMIT_CORE)[1] == 0:
        pytest.skip("core dumps are already forbidden here, so this would prove nothing")
    _, steps = drive_worker("trace-core-limit", tmp_path)
    assert "core:0:0" in steps


def test_stray_output_stays_out_of_the_message_stream(tmp_path: Path) -> None:
    done = run_worker("trace-stray-output", tmp_path)
    assert done.returncode == worker.EXIT_OK
    assert STRAY in done.stderr and STRAY not in done.stdout


def test_a_stuck_worker_leaves_when_the_app_is_killed(tmp_path: Path) -> None:
    """Stuck while loading, it never sees the end of its input: only its watch
    on the app can end it."""
    launcher = fake("trace-stuck", tmp_path)
    trace = Path(f"{launcher.pidfile}.trace")
    code = f"""
import subprocess, time
pipe = subprocess.PIPE
worker = subprocess.Popen({launcher.command(PROBE_ARGS)[0]!r}, stdin=pipe, stdout=pipe)
worker.stdin.write({START!r})
worker.stdin.flush()
time.sleep(60)
"""
    app = subprocess.Popen([sys.executable, "-c", code])
    try:
        assert wait_until(lambda: trace.exists() and "load" in trace.read_text("ascii"), 15)
        assert not process_dead(launcher.pid())
    finally:
        app.kill()
        app.wait()
    gone = wait_gone(launcher.pid())
    if not gone:
        os.kill(launcher.pid(), signal.SIGKILL)  # leave nothing behind
    assert gone


def test_the_worker_gets_a_minimal_environment(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOYENA_TEST_SECRET", "x")
    with pytest.raises(IsolationUnavailable):
        IsolatedFaceLandmarker(model, launcher=fake("forged-environment", tmp_path))
    names = set((tmp_path / "forged-environment.pid.env").read_text("utf-8").split())
    assert names - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"} == {"PATH"}  # the two: added by the OS


def test_a_silent_worker_times_out(model: Path, tmp_path: Path) -> None:
    launcher = fake("silent", tmp_path)
    start = time.monotonic()
    with pytest.raises(IsolationUnavailable, match="deadline"):
        IsolatedFaceLandmarker(model, launcher=launcher, handshake_timeout=0.5)
    assert time.monotonic() - start < 3.0
    assert process_gone(launcher.pid())


def test_the_real_worker_refuses_to_run_unsandboxed(model: Path) -> None:
    """Positive control end to end: no sandbox, so the worker's self-check
    must find the network and the worker must not get as far as MediaPipe."""
    with pytest.raises(IsolationUnavailable, match="not isolated") as caught:
        IsolatedFaceLandmarker(model, launcher=NoSandboxLauncher(), test_extractor="faces:1")
    assert "tcp_ipv4_app_loopback: succeeded" in str(caught.value)
    assert "mediapipe" not in sys.modules


def test_no_launcher_means_no_perception(model: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from moyena.perception.isolation import client  # noqa: PLC0415

    monkeypatch.setattr(client, "select_launcher", lambda: NoIsolationAvailable("none here"))
    with pytest.raises(IsolationUnavailable, match="none here"):
        IsolatedFaceLandmarker(model)


def test_an_unavailable_launcher_is_never_asked_to_start(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = fake("exit-early", tmp_path)
    monkeypatch.setattr(launcher, "available", lambda: False)
    with pytest.raises(IsolationUnavailable, match="test-script is not available"):
        IsolatedFaceLandmarker(model, launcher=launcher)
    assert not launcher.pidfile.exists()


def test_launcher_selection() -> None:
    chosen = select_launcher()
    if sys.platform == "darwin":
        assert isinstance(chosen, MacAppSandboxLauncher)
    elif sys.platform.startswith("linux") and LinuxNetnsLauncher().available():
        assert isinstance(chosen, LinuxNetnsLauncher)
    launcher = LinuxNetnsLauncher("/usr/bin/unshare", "/usr/bin/mount")
    argv = launcher.command(["--probe-port4", "1"])[0]
    assert argv[:8] == [
        "/usr/bin/unshare",
        "--user",
        "--map-root-user",
        "--net",
        "--mount",
        "--propagation",
        "private",
        "--",
    ]
    assert argv[-2:] == ["--probe-port4", "1"] and "-I" in argv


def test_the_linux_launcher_hides_socket_folders_outermost_first(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    hidden = launcher_module.hidden_dirs({"XDG_RUNTIME_DIR": str(runtime)})
    assert hidden == sorted(set(hidden), key=hidden.index)  # no duplicates
    for i, folder in enumerate(hidden):  # none inside an earlier one
        assert not any(launcher_module._within(folder, h) for h in hidden[:i])
    real = os.path.realpath(runtime)  # itself, unless a folder above covers it
    assert sum(launcher_module._within(real, h) for h in hidden) == 1
    assert os.path.realpath("/var/run") in hidden or not Path("/var/run").is_dir()
    assert launcher_module.hidden_dirs({"XDG_RUNTIME_DIR": "relative"}) == (
        launcher_module.hidden_dirs({})
    )


def test_the_linux_launcher_refuses_a_python_it_would_hide(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(launcher_module, "hidden_dirs", lambda: ["/tmp"])
    monkeypatch.setattr(launcher_module, "worker_needs", lambda: ["/tmp/venv"])
    with pytest.raises(IsolationUnavailable, match="hidden from it"):
        LinuxNetnsLauncher("/usr/bin/unshare", "/usr/bin/mount").command([])


def test_the_linux_launcher_uses_absolute_programs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nowhere")
    launcher = LinuxNetnsLauncher()
    if launcher.available():
        argv = launcher.wrap(["/bin/true"])
        assert argv[0] in launcher_module.UNSHARE_CANDIDATES
        assert argv[8] == launcher_module.SHELL
        assert argv[12] in launcher_module.MOUNT_CANDIDATES


# -- failures during a session -------------------------------------------------


def test_crash_mid_session_is_contained(model: Path, tmp_path: Path) -> None:
    launcher = fake("forged-crash-after-one", tmp_path)
    lm = IsolatedFaceLandmarker(model, launcher=launcher)
    assert lm.detect(FRAME, 0).faces == ()
    with pytest.raises(IsolatedWorkerLost):
        lm.detect(FRAME, 33)
    assert not lm.running and process_gone(launcher.pid())
    with pytest.raises(IsolatedWorkerLost):
        lm.detect(FRAME, 66)  # dead for good, no restart
    lm.close()


def test_malformed_result_kills_the_worker(model: Path, tmp_path: Path) -> None:
    launcher = fake("forged-bad-result", tmp_path)
    lm = IsolatedFaceLandmarker(model, launcher=launcher)
    with pytest.raises(IsolatedWorkerLost, match="over the limit"):
        lm.detect(FRAME, 0)
    assert process_gone(launcher.pid())


def test_hung_worker_detect_is_bounded(model: Path, tmp_path: Path) -> None:
    launcher = fake("forged-hang", tmp_path)
    lm = IsolatedFaceLandmarker(
        model, launcher=launcher, detect_timeout=0.3, first_detect_timeout=0.3
    )
    start = time.monotonic()
    with pytest.raises(IsolatedWorkerLost):
        lm.detect(FRAME, 0)
    assert time.monotonic() - start < 2.0
    assert process_gone(launcher.pid())


def test_the_first_frame_has_a_longer_but_bounded_deadline(model: Path, tmp_path: Path) -> None:
    launcher = fake("forged-slow-first", tmp_path)
    lm = IsolatedFaceLandmarker(
        model, launcher=launcher, detect_timeout=0.3, first_detect_timeout=3.0
    )
    lm.detect(FRAME, 0)  # 0.8 s: within the first frame's deadline
    lm.detect(FRAME, 33)
    start = time.monotonic()
    with pytest.raises(IsolatedWorkerLost):
        lm.detect(FRAME, 66)  # 0.8 s again: later frames get the usual deadline
    assert time.monotonic() - start < 2.0
    assert process_gone(launcher.pid())


def test_mediapipe_is_warmed_up_on_a_blank_image_before_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[int, ...], int, int]] = []

    class Recording:
        @classmethod
        def allow_in_isolated_worker(cls) -> None:
            pass

        def __init__(self, model: bytes) -> None:
            pass

        def detect(self, image: np.ndarray, timestamp_ms: int) -> object:
            calls.append((image.shape, int(image.max()), timestamp_ms))
            return None

    monkeypatch.setattr(landmarks, "MediaPipeFaceLandmarker", Recording)
    args = worker.parse_args(["--probe-port4", "0", "--probe-port6", "0"])
    worker._make_extractor(args, b"model")
    assert calls == [((480, 640, 3), 0, 0)]  # blank, and before any real timestamp


def test_bad_frames_are_refused_without_killing_the_worker(model: Path, tmp_path: Path) -> None:
    lm = IsolatedFaceLandmarker(model, launcher=fake("forged-crash-after-one", tmp_path))
    try:
        with pytest.raises(ValueError):
            lm.detect(np.zeros((480, 640), dtype=np.uint8), 0)
        assert lm.running
    finally:
        lm.close()


def test_close_kills_a_worker_that_ignores_quit_and_its_helpers(
    model: Path, tmp_path: Path
) -> None:
    launcher = fake("forged-ignore-quit", tmp_path)
    lm = IsolatedFaceLandmarker(model, launcher=launcher, close_timeout=0.3)
    lm.detect(FRAME, 0)
    helper = int(Path(f"{launcher.pidfile}.helper").read_text(encoding="ascii"))
    start = time.monotonic()
    lm.close()
    assert time.monotonic() - start < 3.0
    assert process_gone(launcher.pid())
    assert wait_gone(helper)  # same process group: killed with it
    lm.close()  # idempotent


def test_a_worker_that_quits_still_has_its_group_ended(model: Path, tmp_path: Path) -> None:
    """The worker is waited for without being reaped, so its group can still be
    signalled safely after it quit."""
    launcher = fake("forged-quit-leaves-helper", tmp_path)
    lm = IsolatedFaceLandmarker(model, launcher=launcher, close_timeout=2.0)
    lm.detect(FRAME, 0)
    helper = int(Path(f"{launcher.pidfile}.helper").read_text(encoding="ascii"))
    lm.close()
    assert process_gone(launcher.pid())
    assert wait_gone(helper)


def test_a_reaped_worker_is_never_signalled(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once reaped, the worker's pid may belong to another process."""
    lm = IsolatedFaceLandmarker(model, launcher=fake("forged-crash-after-one", tmp_path))
    lm.detect(FRAME, 0)
    proc = lm._proc
    assert proc is not None
    proc.wait(5.0)  # reaped before the client cleans up
    signalled: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signalled.append(pid))
    lm.close()
    assert signalled == []
    assert not lm.running


# -- the real worker, really isolated -------------------------------------------


@needs_isolation
def test_real_worker_isolated_serves_frames(model: Path) -> None:
    fds_before = selfcheck.open_fds()
    lm = IsolatedFaceLandmarker(model, launcher=real_launcher(), test_extractor="faces:1")
    pid = lm.worker_pid
    assert pid is not None and lm.handshake is not None
    assert lm.handshake.report.isolated and lm.handshake.pid == pid
    try:
        result = lm.detect(FRAME, 0)
        assert len(result.faces) == 1
        assert result.faces[0].landmarks.shape == (478, 3)
        assert result.faces[0].transform is not None
    finally:
        lm.close()
    assert process_gone(pid)
    assert selfcheck.open_fds() == fds_before  # pipes and probe sockets all closed


def test_test_extractor_needs_the_flag_and_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = ["--probe-port4", "1", "--probe-port6", "0"]
    monkeypatch.delenv(worker.TEST_EXTRACTOR_ENV, raising=False)
    assert (
        worker.test_extractor_spec(worker.parse_args([*base, worker.TEST_EXTRACTOR_FLAG])) is None
    )
    monkeypatch.setenv(worker.TEST_EXTRACTOR_ENV, "faces:1")
    assert worker.test_extractor_spec(worker.parse_args(base)) is None
    flagged = worker.parse_args([*base, worker.TEST_EXTRACTOR_FLAG])
    assert worker.test_extractor_spec(flagged) == "faces:1"


@needs_netns
def test_inherited_socket_in_a_namespace_is_refused(model: Path, tmp_path: Path) -> None:
    launcher = fake("socket-then-worker", tmp_path, netns=True)
    with pytest.raises(IsolationUnavailable, match="socket descriptors open") as caught:
        IsolatedFaceLandmarker(model, launcher=launcher, test_extractor="faces:1")
    # Only the descriptors fail: every network probe was blocked.
    assert "tcp_ipv4" not in str(caught.value)
    assert process_gone(launcher.pid())


@needs_isolation
@pytest.mark.parametrize(("spec", "timeout"), [("crash", 2.0), ("hang", 0.4)])
def test_real_worker_crash_or_hang_is_contained(model: Path, spec: str, timeout: float) -> None:
    lm = IsolatedFaceLandmarker(
        model,
        launcher=real_launcher(),
        test_extractor=spec,
        detect_timeout=timeout,
        first_detect_timeout=timeout,
    )
    pid = lm.worker_pid
    assert pid is not None
    start = time.monotonic()
    with pytest.raises(IsolatedWorkerLost):
        lm.detect(FRAME, 0)
    assert time.monotonic() - start < timeout + 1.0
    assert not lm.running and process_gone(pid)


@needs_isolation
def test_ipc_round_trip_latency_for_a_vga_frame(model: Path) -> None:
    lm = IsolatedFaceLandmarker(model, launcher=real_launcher(), test_extractor="faces:1")
    frame = np.random.default_rng(0).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    try:
        for i in range(10):
            lm.detect(frame, i)
        times = []
        for i in range(10, 210):
            t = time.perf_counter()
            lm.detect(frame, i * 33)
            times.append((time.perf_counter() - t) * 1000)
    finally:
        lm.close()
    times.sort()
    median, p95 = statistics.median(times), times[int(len(times) * 0.95)]
    print(f"IPC round trip, 640x480 BGR, 1 face: median {median:.2f} ms, p95 {p95:.2f} ms")
    assert median < 30.0  # generous: a frame budget at 30 fps is 33 ms
