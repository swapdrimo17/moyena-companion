"""Download one model from the manifest, only when asked by id and with --yes.

    uv run llm-spike-fetch                         # list models, sizes and licences
    uv run llm-spike-fetch qwen3.5-0.8b-q4km       # show what would be downloaded
    uv run llm-spike-fetch qwen3.5-0.8b-q4km --yes # download and verify
    uv run llm-spike-fetch qwen3.5-0.8b-q4km --delete
    uv run llm-spike-fetch qwen3.5-0.8b-q4km --verify-remote   # metadata only

This (and --verify-remote, which reads two small JSON documents from the
Hugging Face API) is the spike's only network use. Nothing is downloaded without --yes, an
entry without a verified SHA-256 is refused before any connection, and a file
whose size or hash differs is deleted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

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
        f"  by       {entry.publisher} (GGUF), base {entry.base_model}"
        f" by {entry.base_publisher or '-'}\n"
        f"  sha256   {entry.sha256 or '(empty)'} [{status}]\n"
        f"  from     {entry.url}\n"
        f"  to       {home_relative(model_path(store, entry))}"
    )


def _json(opener: Opener, url: str) -> Any:
    with opener(url) as response:
        return json.loads(response.read().decode("utf-8"))


def verify_remote(entry: ModelEntry, opener: Opener = _open_url) -> list[str]:
    """Compare the manifest with the Hugging Face API at the pinned commit: size and SHA-256
    of the file, publisher, licence tag, base model, and the thinking branch of the chat
    template. Returns the mismatches (empty when everything agrees)."""
    problems: list[str] = []
    tree = _json(opener, entry.api_tree_url)
    item = next((f for f in tree if f.get("path") == entry.filename), None)
    if item is None:
        problems.append(f"{entry.filename} not in the tree at {entry.revision[:12]}")
    else:
        lfs = item.get("lfs") or {}
        if lfs.get("oid") != entry.sha256:
            problems.append(f"sha256: manifest {entry.sha256}, remote {lfs.get('oid')}")
        if lfs.get("size", item.get("size")) != entry.size:
            problems.append(f"size: manifest {entry.size}, remote {lfs.get('size')}")
    info = _json(opener, entry.api_revision_url)
    if info.get("sha") != entry.revision:
        problems.append(f"revision: remote reports {info.get('sha')}")
    if info.get("author") != entry.publisher:
        problems.append(f"publisher: manifest {entry.publisher}, remote {info.get('author')}")
    card = info.get("cardData") or {}
    if str(card.get("license", "")).lower() != entry.licence_id.lower():
        problems.append(f"licence: manifest {entry.licence_id}, remote {card.get('license')}")
    base = card.get("base_model")
    bases = base if isinstance(base, list) else [base]
    if entry.base_model and entry.base_model not in bases:
        problems.append(f"base_model: manifest {entry.base_model}, remote {base}")
    template = str((info.get("gguf") or {}).get("chat_template") or "")
    found = "none"
    if "<think>" in template or "enable_thinking" in template:
        closed = "<think>\\n\\n</think>" in template or "<think>\n\n</think>" in template
        gated = "enable_thinking is defined and enable_thinking is true" in template
        found = "off_unless_enable_thinking_true" if closed and gated else "other"
    if template and found != entry.chat_template_thinking:
        problems.append(
            f"chat template thinking: manifest {entry.chat_template_thinking}, remote {found}"
        )
    return problems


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


def main(  # noqa: PLR0911, PLR0912, PLR0915 - one exit per outcome
    argv: list[str] | None = None, opener: Opener = _open_url
) -> int:
    parser = argparse.ArgumentParser(description="Download one spike model (see README.md).")
    parser.add_argument("model", nargs="?", help="model id from models.toml")
    parser.add_argument("--yes", action="store_true", help="really download")
    parser.add_argument("--delete", action="store_true", help="delete the downloaded file")
    parser.add_argument(
        "--verify-remote",
        action="store_true",
        help="re-check hash, size, publisher, licence and template on the Hugging Face API "
        "(metadata only, no model download)",
    )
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

    if args.verify_remote:
        try:
            problems = verify_remote(entry, opener)
        except (OSError, ValueError) as exc:
            print(f"error: could not read the Hugging Face API: {exc}", file=sys.stderr)
            return EXIT_ERROR
        for problem in problems:
            print(f"MISMATCH {problem}")
        if problems:
            return EXIT_ERROR
        print(
            f"{entry.id}: sha256, size, publisher {entry.publisher}, licence {entry.licence_id}, "
            f"base model and template thinking ({entry.chat_template_thinking}) match "
            f"{entry.repo}@{entry.revision[:12]}"
        )
        return EXIT_OK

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
