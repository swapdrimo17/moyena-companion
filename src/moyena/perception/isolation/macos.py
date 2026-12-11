"""macOS: the worker runs in Apple's App Sandbox without a network entitlement.

The sandbox comes from the entitlements in the helper app's code signature. The
kernel applies it when the program starts, before any of the helper's own code,
and everything the helper starts inherits it. An ad hoc signature is enough: no
certificate and no privileges are needed.

* Packaged app: ``Contents/Helpers/MoyenaPerception.app``, self-contained, with
  the sandbox as its only entitlement (packaging/macos/MoyenaPerception.spec).
* Source checkout: a copy of this environment's Python, signed on this Mac. A
  sandboxed program cannot read the checkout, so its entitlements also name the
  three folders it may read: Python, the virtual environment and the source.

Before every start the app checks that the signature is intact and grants
exactly what is expected. One more entitlement, or one fewer, is a refusal.
"""

from __future__ import annotations

import hashlib
import plistlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers.expat import ExpatError

from moyena.perception.isolation.errors import IsolationUnavailable

HELPER_NAME = "MoyenaPerception"
DEV_IDENTIFIER = "io.github.swapdrimo17.moyena-companion.perception-dev"
SANDBOX = "com.apple.security.app-sandbox"
READ_ONLY = "com.apple.security.temporary-exception.files.absolute-path.read-only"
CODESIGN = "/usr/bin/codesign"
CODESIGN_TIMEOUT = 15.0
LOCK_TIMEOUT = 15.0


@dataclass(frozen=True, slots=True)
class Helper:
    app: Path
    entitlements: Mapping[str, object]
    arguments: tuple[str, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)

    @property
    def executable(self) -> Path:
        return self.app / "Contents" / "MacOS" / HELPER_NAME


def _codesign(*arguments: str) -> bytes:
    try:
        return subprocess.run(
            [CODESIGN, *arguments], check=True, capture_output=True, timeout=CODESIGN_TIMEOUT
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise IsolationUnavailable("the perception helper is not correctly signed") from exc


def verify(helper: Helper) -> None:
    """Raise unless the helper is intact and has exactly the expected entitlements."""
    if not helper.executable.is_file():
        raise IsolationUnavailable("the perception helper is missing")
    _codesign("--verify", "--deep", "--strict", str(helper.app))
    raw = _codesign("--display", "--entitlements", "-", "--xml", str(helper.app))
    try:
        granted = plistlib.loads(raw) if raw.strip() else {}
    except (plistlib.InvalidFileException, ValueError, ExpatError) as exc:
        raise IsolationUnavailable("the perception helper has unreadable entitlements") from exc
    if granted != dict(helper.entitlements):
        raise IsolationUnavailable("the perception helper has unexpected entitlements")


def packaged_helper() -> Helper:
    contents = Path(sys.executable).resolve().parents[1]
    return Helper(contents / "Helpers" / f"{HELPER_NAME}.app", {SANDBOX: True})


def development_helper() -> Helper:
    """The helper for this source checkout, built on first use and reused while
    Python and its entitlements stay the same."""
    import fcntl  # noqa: PLC0415  (not on Windows, where this module is still imported)

    base, prefix = Path(sys.base_prefix).resolve(), Path(sys.prefix).resolve()
    source = Path(__file__).resolve().parents[3]
    granted: dict[str, object] = {
        SANDBOX: True,
        READ_ONLY: [f"{folder}/" for folder in (base, prefix, source)],
    }
    info = {
        "CFBundleIdentifier": DEV_IDENTIFIER,
        "CFBundleName": HELPER_NAME,
        "CFBundleExecutable": HELPER_NAME,
        "CFBundlePackageType": "APPL",
        "LSUIElement": True,
    }
    python = base / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    packages = (sysconfig.get_path("purelib"), sysconfig.get_path("platlib"))
    try:
        recipe = plistlib.dumps([info, granted]) + python.read_bytes()
        folder = prefix / "moyena-helper"
        home = folder / hashlib.sha256(recipe).hexdigest()[:16]
        helper = Helper(
            app=home / f"{HELPER_NAME}.app",
            entitlements=granted,
            # Not -I: it would ignore PYTHONHOME, which a copied Python needs. The
            # client sets the whole environment, so nothing else can slip in.
            arguments=("-s", "-P", "-B", "-m", "moyena.perception.isolation.worker"),
            environment={
                "PYTHONHOME": str(base),
                "PYTHONPATH": ":".join(dict.fromkeys([str(source), *packages])),
            },
        )
        folder.mkdir(exist_ok=True)
        with open(folder / "lock", "wb") as lock:  # one copy of Moyena builds at a time
            deadline = time.monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.05)
            try:
                verify(helper)
            except IsolationUnavailable:
                _build(helper, python, info, folder, home)
    except (OSError, subprocess.SubprocessError) as exc:
        raise IsolationUnavailable(f"could not build the perception helper: {exc}") from exc
    return helper


def _build(helper: Helper, python: Path, info: dict[str, object], folder: Path, home: Path) -> None:
    work = Path(tempfile.mkdtemp(prefix="building-", dir=folder))
    try:
        app = work / "ready" / helper.app.name
        programs = app / "Contents" / "MacOS"
        programs.mkdir(parents=True)
        shutil.copyfile(python, programs / HELPER_NAME)
        (programs / HELPER_NAME).chmod(0o755)
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
        wanted = work / "entitlements.plist"
        wanted.write_bytes(plistlib.dumps(dict(helper.entitlements)))
        _codesign("--force", "--sign", "-", "--entitlements", str(wanted), str(app))
        if home.exists():  # damaged
            home.rename(work / "old")
        app.parent.rename(home)
    finally:
        shutil.rmtree(work, ignore_errors=True)


class MacAppSandboxLauncher:
    """Starts the worker as the signed, sandboxed helper app."""

    name = "macos-app-sandbox"

    def available(self) -> bool:
        # One return (no early one) so strict mypy accepts it on every platform.
        usable = False
        if sys.platform == "darwin" and Path(CODESIGN).is_file():
            usable = not getattr(sys, "frozen", False) or packaged_helper().executable.is_file()
        return usable

    def command(self, worker_args: list[str]) -> tuple[list[str], dict[str, str]]:
        frozen = getattr(sys, "frozen", False)
        helper = packaged_helper() if frozen else development_helper()
        verify(helper)
        return [str(helper.executable), *helper.arguments, *worker_args], dict(helper.environment)
