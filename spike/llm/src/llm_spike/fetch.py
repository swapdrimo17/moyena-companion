"""Download one model from the manifest, only when asked by id and with --yes.

    uv run llm-spike-fetch                         # list models, sizes and licences
    uv run llm-spike-fetch qwen3.5-0.8b-q4km       # show what would be downloaded
    uv run llm-spike-fetch qwen3.5-0.8b-q4km --yes # download and verify
    uv run llm-spike-fetch qwen3.5-0.8b-q4km --delete

This is the spike's only network use. Nothing is downloaded without --yes, an
entry without a verified SHA-256 is refused before any connection, and a file
whose size or hash differs is deleted.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from llm_spike.manifest import DEFAULT_MANIFEST, ManifestError, ModelEntry, load_manifest
from llm_spike.storage import (
    StorageError,
    check_location,
    default_store,
    home_relative,
    model_path,
    sha256_file,
)

USER_AGENT = "moyena-llm-spike/0.1"
EXIT_OK, EXIT_ERROR, EXIT_NEEDS_YES, EXIT_REFUSED = 0, 1, 2, 3

Opener = Callable[[str], BinaryIO]


def _open_url(url: str) -> BinaryIO:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    response: BinaryIO = urllib.request.urlopen(request, timeout=60)
    return response


def _mb(size: int) -> str:
    return f"{size / 1e6:,.0f} MB"


def describe(entry: ModelEntry, store: Path) -> str:
    status = "verified" if entry.fetchable else "UNVERIFIED (fetch refused)"
    return (
        f"{entry.id}: {entry.name}\n"
        f"  size     {_mb(entry.size)} ({entry.size:,} bytes), tier {entry.tier}\n"
        f"  licence  {entry.licence} ({entry.licence_url})\n"
        f"  sha256   {entry.sha256 or '(empty)'} [{status}]\n"
        f"  from     {entry.url}\n"
        f"  to       {home_relative(model_path(store, entry))}"
    )


def download(entry: ModelEntry, store: Path, opener: Opener = _open_url) -> Path:
    """Download into `store`, verifying size and hash. Raises ValueError on mismatch."""
    dest = model_path(store, entry)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".partial-", dir=dest.parent)
    tmp = Path(tmp_name)
    digest = hashlib.sha256()
    received = 0
    next_report = 0.0
    try:
        with opener(entry.url) as response, os.fdopen(fd, "wb") as out:
            while chunk := response.read(1 << 20):
                received += len(chunk)
                if received > entry.size:
                    raise ValueError(f"more data than the manifest size ({entry.size:,} bytes)")
                digest.update(chunk)
                out.write(chunk)
                if received / entry.size >= next_report:
                    print(f"  {received / entry.size:4.0%}  {_mb(received)}", flush=True)
                    next_report += 0.1
        if received != entry.size:
            raise ValueError(f"size mismatch: expected {entry.size:,}, got {received:,} bytes")
        actual = digest.hexdigest()
        if actual != entry.sha256:
            raise ValueError(f"SHA-256 mismatch: expected {entry.sha256}, got {actual}")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def main(argv: list[str] | None = None, opener: Opener = _open_url) -> int:  # noqa: PLR0911
    parser = argparse.ArgumentParser(description="Download one spike model (see README.md).")
    parser.add_argument("model", nargs="?", help="model id from models.toml")
    parser.add_argument("--yes", action="store_true", help="really download")
    parser.add_argument("--delete", action="store_true", help="delete the downloaded file")
    parser.add_argument("--store", type=Path, default=None, help="folder for model files")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args(argv)

    try:
        manifest = load_manifest(args.manifest)
        store = check_location(args.store or default_store())
    except (ManifestError, StorageError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    if args.model is None:
        for item in manifest.values():
            print(describe(item, store), end="\n\n")
        print("Download one with: uv run llm-spike-fetch <id> --yes")
        return EXIT_OK
    chosen = manifest.get(args.model)
    if chosen is None:
        print(f"error: unknown model {args.model!r}; known: {', '.join(manifest)}", file=sys.stderr)
        return EXIT_ERROR
    entry = chosen

    dest = model_path(store, entry)
    if args.delete:
        if dest.exists():
            dest.unlink()
            print(f"Deleted {home_relative(dest)}")
        else:
            print(f"Nothing to delete at {home_relative(dest)}")
        return EXIT_OK

    print(describe(entry, store))
    refusal = entry.refusal
    if refusal:
        print(f"refused: {refusal}", file=sys.stderr)
        return EXIT_REFUSED
    if dest.is_file() and dest.stat().st_size == entry.size and sha256_file(dest) == entry.sha256:
        print("Already present and verified.")
        return EXIT_OK
    if not args.yes:
        print(f"\nThis downloads {_mb(entry.size)}. Re-run with --yes to download.")
        print(f"By downloading you accept the model licence: {entry.licence}.")
        return EXIT_NEEDS_YES
    existing = next(p for p in (store, *store.parents) if p.exists())
    free = shutil.disk_usage(existing).free
    if free < entry.size * 1.1 + 2e9:
        print(f"refused: only {_mb(free)} free disk; need the file plus 2 GB", file=sys.stderr)
        return EXIT_REFUSED
    print(f"Downloading {_mb(entry.size)} ...")
    try:
        path = download(entry, store, opener)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}; partial file deleted", file=sys.stderr)
        return EXIT_ERROR
    print(f"Saved and verified: {home_relative(path)}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
