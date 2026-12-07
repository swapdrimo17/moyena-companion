"""Download the MediaPipe Face Landmarker model and verify its checksum.

Usage:  uv run python scripts/fetch_model.py [--dest PATH]

This is the only step in Moyena that uses the network, and it runs only when
you run it. The app itself never downloads anything; it loads the model from
disk and runs it locally.

The model is Google's "face_landmarker.task" (float16, version 1), published
under the Apache License 2.0 per its model card. It is not stored in the git
repository. The SHA-256 below was computed from the file on 7 December 2026;
the "latest" URL served the identical file at that time.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
import urllib.request
from pathlib import Path

from moyena.config import default_model_path

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)
MODEL_SHA256 = "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
MODEL_SIZE = 3_758_596


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dest", type=Path, default=default_model_path())
    args = parser.parse_args(argv)
    dest: Path = args.dest.expanduser()

    if dest.is_file() and sha256(dest) == MODEL_SHA256:
        print(f"Model already present and verified: {dest}")
        return 0

    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".model-", dir=dest.parent)
    tmp = Path(tmp_name)
    try:
        print(f"Downloading {MODEL_URL}")
        with urllib.request.urlopen(MODEL_URL, timeout=60) as response, os.fdopen(fd, "wb") as fh:
            while chunk := response.read(1 << 16):
                fh.write(chunk)
        actual = sha256(tmp)
        if actual != MODEL_SHA256:
            print(f"Checksum mismatch: expected {MODEL_SHA256}, got {actual}", file=sys.stderr)
            return 1
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"Saved and verified ({MODEL_SIZE:,} bytes): {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
