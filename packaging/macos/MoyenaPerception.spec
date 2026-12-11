# PyInstaller spec for the isolated face-tracking helper inside Moyena.app.
# Built by scripts/build_macos_app.sh. It is self-contained, so its only
# entitlement is the App Sandbox: no network, no camera, no files.
# ruff: noqa
import os
import sys

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
VERSION = os.environ.get("MOYENA_VERSION", "0.1.0")
NAME = "MoyenaPerception"

mp_datas, mp_binaries, mp_hidden = collect_all("mediapipe")

a = Analysis(
    [os.path.join(SPECPATH, "perception.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=mp_binaries,
    datas=mp_datas,
    hiddenimports=mp_hidden,
    excludes=["tkinter", "matplotlib.tests", "numpy.tests", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,
    target_arch="arm64" if sys.platform == "darwin" else None,
    codesign_identity=None,  # None = ad-hoc signature; no paid certificate
    entitlements_file=os.path.join(SPECPATH, "perception.entitlements"),
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)
app = BUNDLE(
    coll,
    name=NAME + ".app",
    bundle_identifier="io.github.swapdrimo17.moyena-companion.perception",
    version=VERSION,
    info_plist={
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "12.0",
        "LSUIElement": True,
    },
)
