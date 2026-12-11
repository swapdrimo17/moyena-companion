"""The real App Sandbox on a real Mac. Every refusal has a positive control: the
same attempt from an ordinary process succeeds, so a pass means something."""

from __future__ import annotations

import errno
import os
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from moyena.perception.isolation import IsolationUnavailable, macos
from moyena.perception.isolation.client import IsolatedFaceLandmarker
from moyena.perception.isolation.macos import CODESIGN, SANDBOX, Helper, verify
from tests.isolation_helpers import process_gone

if sys.platform != "darwin":
    pytest.skip("App Sandbox is macOS only", allow_module_level=True)


@pytest.fixture(scope="module")
def helper() -> Helper:
    made = macos.development_helper()
    verify(made)
    return made


def run(helper: Helper, code: str, *, sandboxed: bool = True, fds: tuple[int, ...] = ()) -> str:
    python = helper.executable if sandboxed else Path(sys.executable)
    done = subprocess.run(
        [str(python), "-s", "-P", "-B", "-c", code],
        env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin", **helper.environment},
        cwd="/",
        pass_fds=fds,
        stdin=subprocess.PIPE,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return done.stdout.strip()


@pytest.fixture
def listener() -> Iterator[int]:
    with socket.create_server(("127.0.0.1", 0)) as s:
        yield s.getsockname()[1]


def attempt(body: str) -> str:
    return (
        "import os, socket, subprocess\n"
        f"try:\n    {body}\n    print('allowed')\n"
        "except OSError as e: print(e.errno)"
    )


@pytest.mark.parametrize(
    "body",
    [
        "socket.create_connection(('127.0.0.1', PORT), 3)",
        "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('127.0.0.1', PORT))",
        "socket.socket(socket.AF_INET6, socket.SOCK_DGRAM).sendto(b'x', ('::1', PORT))",
        "socket.create_server(('127.0.0.1', 0))",
        "socket.create_server(('::1', 0), family=socket.AF_INET6)",
        "socket.create_server(('0.0.0.0', 0))",
        "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).bind(('127.0.0.1', 0))",
    ],
)
def test_local_network_calls_work_outside_and_are_refused_inside(
    helper: Helper, listener: int, body: str
) -> None:
    code = attempt(body.replace("PORT", str(listener)))
    assert run(helper, code, sandboxed=False) == "allowed"
    assert run(helper, code) == str(errno.EPERM)


def test_programs_started_inside_are_confined_too(helper: Helper, listener: int) -> None:
    code = f"""
import subprocess
r = subprocess.run(["/usr/bin/nc", "-z", "-G", "3", "127.0.0.1", "{listener}"], capture_output=True)
print("reached" if r.returncode == 0 else "refused")
"""
    assert run(helper, code, sandboxed=False) == "reached"
    assert run(helper, code) == "refused"


def test_the_self_check_passes_only_inside_the_sandbox(helper: Helper) -> None:
    code = (
        "from moyena.perception.isolation import selfcheck\n"
        "report, _ = selfcheck.run(0, 0)\n"
        "print(report.isolated, {p.detail for p in report.probes if p.name not in LOCAL})\n"
        "print(*(p.detail for p in report.probes if p.name in LOCAL), sep='; ')"
    ).replace("LOCAL", "('dns', 'unix_sockets')")
    direct, local = run(helper, code).splitlines()
    assert direct == "True {'EPERM'}"
    # The resolver's socket is there but refused; the others do not exist on macOS.
    assert local == "EAI_NONAME; mDNSResponder EPERM; ENOENT, EPERM"
    assert run(helper, code, sandboxed=False).startswith("False")


def test_an_inherited_connection_works_inside_so_the_self_check_must_find_it(
    helper: Helper,
) -> None:
    """The one real way around the sandbox: a socket that was already connected."""
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.create_connection(server.getsockname()) as leaked,
    ):
        peer, _ = server.accept()
        fd = leaked.fileno()
        run(helper, f"import os; os.write({fd}, b'leak')", fds=(fd,))
        peer.settimeout(3)
        assert peer.recv(10) == b"leak"
        peer.close()
        code = (
            "from moyena.perception.isolation import selfcheck\n"
            "print(selfcheck.run(0, 0)[0].failures())"
        )
        assert "socket descriptors open" in run(helper, code, fds=(fd,))


def test_locked_down_worker_cannot_write_files_or_start_programs(helper: Helper) -> None:
    code = """
import os
from moyena.perception.isolation import worker
def attempt(f):
    try: f(); return "allowed"
    except OSError: return "refused"
def write():
    with open(os.path.join(os.path.expanduser("~"), "probe"), "wb", buffering=0) as f: f.write(b"x")
def spawn(): os.waitpid(os.posix_spawn("/usr/bin/true", ["true"], {}), 0)
import signal; signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
before = attempt(write), attempt(spawn)
worker.lock_down()
print(*before, attempt(write), attempt(spawn), attempt(os.fork))
"""
    assert run(helper, code).split() == ["allowed"] * 2 + ["refused"] * 3


def test_the_rest_of_the_disk_is_out_of_reach(helper: Helper, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("x")
    code = attempt(f"open({str(secret)!r}).read()")
    assert run(helper, code, sandboxed=False) == "allowed"
    assert run(helper, code) == str(errno.EPERM)


@pytest.mark.parametrize("change", ["network", "no-sandbox", "tampered", "unsigned", "missing"])
def test_a_changed_helper_is_refused(helper: Helper, tmp_path: Path, change: str) -> None:
    app = tmp_path / helper.app.name
    shutil.copytree(helper.app, app)
    copy = Helper(app, helper.entitlements)
    verify(copy)
    if change == "tampered":
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "x"}))
    elif change == "missing":
        copy.executable.unlink()
    elif change == "unsigned":
        subprocess.run([CODESIGN, "--remove-signature", str(app)], check=True)
    else:
        granted = dict(helper.entitlements)
        if change == "network":
            granted["com.apple.security.network.client"] = True
        else:
            del granted[SANDBOX]
        wanted = tmp_path / "e.plist"
        wanted.write_bytes(plistlib.dumps(granted))
        signing = [CODESIGN, "-f", "-s", "-", "--entitlements", str(wanted), str(app)]
        subprocess.run(signing, check=True, capture_output=True)
    with pytest.raises(IsolationUnavailable):
        verify(copy)


def test_the_packaged_helper_is_only_sandboxed() -> None:
    wanted = {SANDBOX: True}
    plist = Path(__file__).parents[1] / "packaging/macos/perception.entitlements"
    assert plistlib.loads(plist.read_bytes()) == wanted
    assert dict(macos.packaged_helper().entitlements) == wanted


def test_a_packaged_app_without_its_helper_has_no_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Moyena.app/Contents/MacOS/Moyena"))
    assert not macos.MacAppSandboxLauncher().available()


def test_the_launcher_starts_nothing_when_the_check_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "m.task"
    model.write_bytes(b"m")

    def refuse(_helper: Helper) -> None:
        raise IsolationUnavailable("unexpected entitlements")

    def no_start(*_a: object, **_k: object) -> None:
        raise AssertionError("a process was started")

    monkeypatch.setattr(macos, "development_helper", lambda: Helper(tmp_path, {}))
    monkeypatch.setattr(macos, "verify", refuse)
    monkeypatch.setattr(subprocess, "Popen", no_start)
    with pytest.raises(IsolationUnavailable, match="unexpected entitlements"):
        IsolatedFaceLandmarker(model)


def test_building_the_helper_twice_at_once_is_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    made: list[Helper] = []
    failures: list[BaseException] = []

    def build() -> None:
        try:
            made.append(macos.development_helper())
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=build) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert failures == [] and len(made) == 4
    verify(made[0])


def test_the_worker_leaves_when_the_app_is_killed(helper: Helper, tmp_path: Path) -> None:
    model = tmp_path / "m.task"
    model.write_bytes(b"m")
    code = f"""
import time
from pathlib import Path
from moyena.perception.isolation.client import IsolatedFaceLandmarker
lm = IsolatedFaceLandmarker(Path({str(model)!r}), test_extractor="hang")
print(lm.worker_pid, flush=True)
time.sleep(60)
"""
    app = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert app.stdout is not None
    worker = int(app.stdout.readline())
    assert not process_gone(worker)
    os.kill(app.pid, signal.SIGKILL)
    app.wait()
    for _ in range(50):
        if process_gone(worker):
            break
        threading.Event().wait(0.1)
    assert process_gone(worker)
