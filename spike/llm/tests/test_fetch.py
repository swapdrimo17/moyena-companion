"""The fetcher: --yes, hash refusal, verification, and where files may go."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import BinaryIO

import pytest

from llm_spike import fetch
from llm_spike.storage import StorageError, check_location

PAYLOAD = b"GGUF" + b"x" * 996
REV = "0123456789abcdef0123456789abcdef01234567"


def write_manifest(tmp_path: Path, *, sha: str, verified: bool = True) -> Path:
    path = tmp_path / "models.toml"
    path.write_text(
        f"""
[[model]]
id = "tiny"
name = "Tiny"
tier = "B"
repo = "someone/tiny-GGUF"
revision = "{REV}"
filename = "tiny.gguf"
url = "https://huggingface.co/someone/tiny-GGUF/resolve/{REV}/tiny.gguf"
size = {len(PAYLOAD)}
sha256 = "{sha}"
licence = "Apache-2.0"
licence_url = "https://example.org/licence"
verified = {"true" if verified else "false"}
verified_on = "{"2026-12-10" if verified else ""}"
verified_source = "{"https://example.org" if verified else ""}"
""",
        encoding="utf-8",
    )
    return path


class Opener:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.calls: list[str] = []

    def __call__(self, url: str) -> BinaryIO:
        self.calls.append(url)
        return io.BytesIO(self.body)


GOOD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def run(
    tmp_path: Path, opener: Opener, *args: str, sha: str = GOOD_SHA, verified: bool = True
) -> int:
    manifest = write_manifest(tmp_path, sha=sha, verified=verified)
    store = tmp_path / "store"
    return fetch.main(["--manifest", str(manifest), "--store", str(store), *args], opener=opener)


def test_without_yes_nothing_is_downloaded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = Opener(PAYLOAD)
    assert run(tmp_path, opener, "tiny") == fetch.EXIT_NEEDS_YES
    assert opener.calls == []
    out = capsys.readouterr().out
    assert "0 MB" in out and "--yes" in out  # the size is shown first
    assert not (tmp_path / "store" / "tiny" / "tiny.gguf").exists()


def test_empty_hash_is_refused_before_any_connection(tmp_path: Path) -> None:
    opener = Opener(PAYLOAD)
    assert run(tmp_path, opener, "tiny", "--yes", sha="", verified=False) == fetch.EXIT_REFUSED
    assert opener.calls == []


def test_unverified_hash_is_refused(tmp_path: Path) -> None:
    opener = Opener(PAYLOAD)
    assert run(tmp_path, opener, "tiny", "--yes", verified=False) == fetch.EXIT_REFUSED
    assert opener.calls == []


def test_download_is_verified_and_saved(tmp_path: Path) -> None:
    opener = Opener(PAYLOAD)
    assert run(tmp_path, opener, "tiny", "--yes") == fetch.EXIT_OK
    saved = tmp_path / "store" / "tiny" / "tiny.gguf"
    assert saved.read_bytes() == PAYLOAD
    assert len(opener.calls) == 1
    # A second call finds the verified file and does not download again.
    assert run(tmp_path, opener, "tiny", "--yes") == fetch.EXIT_OK
    assert len(opener.calls) == 1


def test_hash_mismatch_leaves_no_file(tmp_path: Path) -> None:
    opener = Opener(b"EVIL" + b"x" * 996)
    assert run(tmp_path, opener, "tiny", "--yes") == fetch.EXIT_ERROR
    assert list((tmp_path / "store" / "tiny").iterdir()) == []


@pytest.mark.parametrize("body", [PAYLOAD[:-1], PAYLOAD + b"!"])
def test_size_mismatch_leaves_no_file(tmp_path: Path, body: bytes) -> None:
    assert run(tmp_path, Opener(body), "tiny", "--yes") == fetch.EXIT_ERROR
    assert list((tmp_path / "store" / "tiny").iterdir()) == []


def test_delete_removes_the_file(tmp_path: Path) -> None:
    opener = Opener(PAYLOAD)
    run(tmp_path, opener, "tiny", "--yes")
    assert run(tmp_path, opener, "tiny", "--delete") == fetch.EXIT_OK
    assert not (tmp_path / "store" / "tiny" / "tiny.gguf").exists()


def test_listing_shows_every_model(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(tmp_path, Opener(PAYLOAD)) == fetch.EXIT_OK
    assert "tiny: Tiny" in capsys.readouterr().out


def test_unknown_model_is_an_error(tmp_path: Path) -> None:
    assert run(tmp_path, Opener(PAYLOAD), "nope", "--yes") == fetch.EXIT_ERROR


def test_private_folder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="private"):
        check_location(tmp_path / "Moyena" / "private" / "models")
    manifest = write_manifest(tmp_path, sha=GOOD_SHA)
    opener = Opener(PAYLOAD)
    store = tmp_path / "Moyena" / "private" / "x"
    code = fetch.main(["tiny", "--yes", "--manifest", str(manifest), "--store", str(store)], opener)
    assert code == fetch.EXIT_ERROR
    assert opener.calls == []


def test_repository_folder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="repository"):
        check_location(tmp_path / "models", repo_root=tmp_path)
    check_location(tmp_path / "models", repo_root=tmp_path / "elsewhere")


def test_default_store_is_outside_this_checkout() -> None:
    from llm_spike.storage import default_results_dir, default_store  # noqa: PLC0415

    check_location(default_store())
    check_location(default_results_dir())
