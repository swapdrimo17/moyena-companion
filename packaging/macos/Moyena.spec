# PyInstaller spec for the Moyena macOS .app prototype (Phase 2.1, A6).
# Build with scripts/build_macos_app.sh, not directly.
#
# The MediaPipe face model is NOT bundled (we do not redistribute it). The app
# looks for it in ~/Library/Application Support/Moyena/models/, where
# scripts/fetch_model.py puts it after verifying its SHA-256.
#
# MediaPipe is NOT in this app: it is only in the sandboxed helper built by
# MoyenaPerception.spec, which build_macos_app.sh puts in Contents/Helpers.
# ruff: noqa
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
VERSION = os.environ.get("MOYENA_VERSION", "0.1.0")

# The speech bubble's fonts (Fraunces for the message, Nunito for the answers;
# both SIL Open Font License, each with its licence): the whole fonts folder.
fonts = (os.path.join(ROOT, "src", "moyena", "assets", "fonts"), "moyena/assets/fonts")

a = Analysis(
    [os.path.join(SPECPATH, "launch.py")],
    pathex=[os.path.join(ROOT, "src")],
    datas=[fonts],
    excludes=["tkinter", "mediapipe", "matplotlib", "PySide6.QtWebEngineCore"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Moyena",
    console=False,
    target_arch="arm64" if sys.platform == "darwin" else None,
    codesign_identity=None,  # None = ad-hoc signature; no paid certificate
    entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Moyena")
app = BUNDLE(
    coll,
    name="Moyena.app",
    bundle_identifier="io.github.swapdrimo17.moyena-companion",
    version=VERSION,
    info_plist={
        "CFBundleName": "Moyena",
        "CFBundleDisplayName": "Moyena",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSMinimumSystemVersion": "12.0",
        # Menu-bar companion: no Dock icon (matches the app's own activation policy).
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSCameraUsageDescription": (
            "Moyena can use the camera, only when you turn it on, to notice whether "
            "you are at your desk and signs of tiredness such as long blinks. Video is processed on this Mac and never saved "
            "or sent anywhere."
        ),
    },
)
