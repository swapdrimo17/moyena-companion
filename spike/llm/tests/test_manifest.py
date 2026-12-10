"""models.toml: the real entries, and the rules that make the fetcher refuse."""

from __future__ import annotations

import pytest

from llm_spike.manifest import ManifestError, load_manifest, parse_manifest

SHA = "ab" * 32
REV = "0123456789abcdef0123456789abcdef01234567"


def entry(**overrides: object) -> str:
    fields: dict[str, object] = {
        "id": "tiny",
        "name": "Tiny",
        "tier": "B",
        "repo": "someone/tiny-GGUF",
        "revision": REV,
        "filename": "tiny.gguf",
        "url": f"https://huggingface.co/someone/tiny-GGUF/resolve/{REV}/tiny.gguf",
        "size": 1000,
        "sha256": SHA,
        "licence": "Apache-2.0",
        "licence_url": "https://example.org/licence",
        "verified": True,
        "verified_on": "2026-12-10",
        "verified_source": "https://huggingface.co/api/models/someone/tiny-GGUF",
    }
    fields.update(overrides)
    lines = ["[[model]]"]
    for key, value in fields.items():
        if isinstance(value, bool):
            lines.append(f"{key} = {'true' if value else 'false'}")
        elif isinstance(value, int):
            lines.append(f"{key} = {value}")
        else:
            lines.append(f'{key} = "{value}"')
    return "\n".join(lines) + "\n"


def test_real_manifest_lists_the_architecture_candidates() -> None:
    models = load_manifest()
    assert set(models) == {"qwen3.5-0.8b-q4km", "qwen3.5-2b-q4km", "llama3.2-1b-q4km"}
    assert models["qwen3.5-2b-q4km"].tier == "A"
    assert models["qwen3.5-0.8b-q4km"].tier == "B"
    for m in models.values():
        assert m.fetchable, m.id
        assert m.revision in m.url  # pinned to a commit, never a branch
        assert m.sampling


def test_real_sizes_match_the_architecture_table() -> None:
    models = load_manifest()
    assert round(models["qwen3.5-0.8b-q4km"].size / 1e6) == 528
    assert round(models["qwen3.5-2b-q4km"].size / 1e9, 2) == 1.28
    assert 0.7e9 < models["llama3.2-1b-q4km"].size < 0.9e9


def test_unverified_entry_parses_but_is_not_fetchable() -> None:
    m = parse_manifest(entry(sha256="", verified=False, verified_on="", verified_source=""))
    tiny = m["tiny"]
    assert not tiny.fetchable
    assert tiny.refusal is not None and "sha256 is empty" in tiny.refusal


def test_hash_present_but_not_marked_verified_is_refused() -> None:
    tiny = parse_manifest(entry(verified=False))["tiny"]
    assert not tiny.fetchable
    assert tiny.refusal is not None and "unverified" in tiny.refusal


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"sha256": "", "verified": True}, "needs a sha256"),
        ({"sha256": "xyz"}, "64 hex"),
        (
            {
                "revision": "main",
                "url": "https://huggingface.co/someone/tiny-GGUF/resolve/main/tiny.gguf",
            },
            "commit",
        ),
        ({"url": f"https://huggingface.co/other/repo/resolve/{REV}/tiny.gguf"}, "does not match"),
        ({"url": "http://example.org/tiny.gguf"}, "url must be"),
        ({"tier": "C"}, "tier"),
        ({"size": 0}, "size"),
        ({"id": "Bad Id"}, "id"),
        ({"verified_on": ""}, "verified_on"),
    ],
)
def test_malformed_entries_are_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ManifestError, match=message):
        parse_manifest(entry(**overrides))


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(ManifestError, match="duplicate"):
        parse_manifest(entry() + entry())


def test_empty_manifest_is_rejected() -> None:
    with pytest.raises(ManifestError):
        parse_manifest("")
