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
        "base_model": "Upstream/Tiny",
        "publisher": "someone",
        "base_publisher": "Upstream",
        "licence_id": "apache-2.0",
        "licence_source": "https://example.org/card",
        "provenance_checked_on": "2026-12-10",
        "provenance_source": "https://huggingface.co/api/models/someone/tiny-GGUF/revision/x",
        "chat_template_thinking": "none",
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


def test_real_manifest_provenance_is_populated() -> None:
    """Every candidate says who published the GGUF, the base model's owner, the licence
    tag, and where each of those was read."""
    models = load_manifest()
    for m in models.values():
        assert m.publisher == m.repo.split("/")[0], m.id
        assert m.base_model and m.base_publisher == m.base_model.split("/")[0], m.id
        assert m.licence and m.licence_id and m.licence_source.startswith("https://"), m.id
        assert m.provenance_checked_on and m.revision in m.provenance_source, m.id
        assert m.revision in m.verified_source, m.id
        assert m.sampling.get("repeat_penalty") == 1.0, m.id  # not llama-cpp-python's 1.1
    assert models["qwen3.5-0.8b-q4km"].licence_id == "apache-2.0"
    assert models["qwen3.5-2b-q4km"].licence_id == "apache-2.0"
    assert models["llama3.2-1b-q4km"].licence_id == "llama3.2"
    for qwen in ("qwen3.5-0.8b-q4km", "qwen3.5-2b-q4km"):
        assert models[qwen].chat_template_thinking == "off_unless_enable_thinking_true"
        assert models[qwen].base_publisher == "Qwen"
    assert models["llama3.2-1b-q4km"].chat_template_thinking == "none"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"publisher": "someone-else"}, "publisher must be the owner"),
        ({"base_publisher": "Other"}, "base_publisher"),
        ({"licence_source": ""}, "licence_source"),
        ({"provenance_source": ""}, "provenance_source"),
        ({"chat_template_thinking": "maybe"}, "chat_template_thinking"),
    ],
)
def test_provenance_rules(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ManifestError, match=message):
        parse_manifest(entry(**overrides))


def test_top_k_is_an_integer() -> None:
    """llama-cpp-python passes top_k to a C int; 20.0 raises a ctypes TypeError."""
    for m in load_manifest().values():
        if "top_k" in m.sampling:
            assert type(m.sampling["top_k"]) is int, m.id
        for key, value in m.sampling.items():
            if key != "top_k":
                assert type(value) is float, (m.id, key)


@pytest.mark.parametrize("bad", ["true", "20.5", "inf"])
def test_top_k_must_be_a_whole_number(bad: str) -> None:
    text = entry() + f"sampling = {{ top_k = {bad} }}\n"
    with pytest.raises(ManifestError, match="top_k must be a whole number"):
        parse_manifest(text)
