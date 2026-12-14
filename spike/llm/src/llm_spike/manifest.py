"""The model manifest (models.toml): parsing and the rules a usable entry must meet."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SPIKE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = SPIKE_ROOT / "models.toml"

_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_ID = re.compile(r"[a-z0-9][a-z0-9.\-]{0,63}")
_URL = re.compile(
    r"https://huggingface\.co/(?P<repo>[^/]+/[^/]+)/resolve/(?P<rev>[^/]+)/(?P<file>[^/?#]+)"
)
_TIERS = ("A", "B")
_SAMPLING_KEYS = ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "repeat_penalty")
_INT_SAMPLING_KEYS = frozenset({"top_k"})
# Provenance a verified entry must carry, each with where it was read (see models.toml).
PROVENANCE_FIELDS = (
    "publisher",
    "base_publisher",
    "licence_id",
    "licence_source",
    "provenance_checked_on",
    "provenance_source",
    "chat_template_thinking",
)
THINKING_TEMPLATES = ("off_unless_enable_thinking_true", "none")


class ManifestError(ValueError):
    """The manifest is malformed. The message names the entry and the field."""


@dataclass(frozen=True, slots=True)
class ModelEntry:
    id: str
    name: str
    tier: str
    repo: str
    revision: str
    filename: str
    url: str
    size: int
    sha256: str
    licence: str
    licence_url: str
    verified: bool
    verified_on: str = ""
    verified_source: str = ""
    base_model: str = ""
    notes: str = ""
    sampling: dict[str, float | int] = field(default_factory=dict)
    publisher: str = ""  # owner of the GGUF repository
    base_publisher: str = ""  # owner of the base model
    licence_id: str = ""  # the Hugging Face licence tag of the GGUF repository at `revision`
    licence_source: str = ""
    provenance_checked_on: str = ""
    provenance_source: str = ""
    chat_template_thinking: str = ""

    @property
    def api_tree_url(self) -> str:
        return f"https://huggingface.co/api/models/{self.repo}/tree/{self.revision}"

    @property
    def api_revision_url(self) -> str:
        return f"https://huggingface.co/api/models/{self.repo}/revision/{self.revision}"

    @property
    def fetchable(self) -> bool:
        """Only an entry with a verified, well-formed hash may be downloaded or loaded."""
        return self.verified and bool(_SHA256.fullmatch(self.sha256))

    @property
    def refusal(self) -> str | None:
        """Why the fetcher refuses this entry, or None."""
        if not self.sha256:
            return f"{self.id}: sha256 is empty; fill it from an authoritative source first"
        if not self.verified:
            return f"{self.id}: marked unverified; check the hash and set verified = true"
        return None


def _str(raw: dict[str, Any], key: str, where: str, *, required: bool = True) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise ManifestError(f"{where}: {key} must be a string")
    if required and not value:
        raise ManifestError(f"{where}: {key} is required")
    return value


def _sampling(sampling_raw: object, where: str) -> dict[str, float | int]:
    if not isinstance(sampling_raw, dict):
        raise ManifestError(f"{where}: sampling must be a table")
    sampling: dict[str, float | int] = {}
    for key, value in sampling_raw.items():
        if key not in _SAMPLING_KEYS or not isinstance(value, int | float):
            raise ManifestError(f"{where}: bad sampling key {key!r}")
        if key in _INT_SAMPLING_KEYS:
            # llama.cpp's sampler takes top_k as a C int; a float raises a ctypes TypeError.
            if isinstance(value, bool) or not float(value).is_integer():
                raise ManifestError(f"{where}: {key} must be a whole number")
            sampling[key] = int(value)
        else:
            sampling[key] = float(value)
    return sampling


def parse_entry(raw: dict[str, Any], index: int) -> ModelEntry:  # noqa: PLR0912 - flat checks
    where = f"model[{index}]"
    model_id = _str(raw, "id", where)
    if not _ID.fullmatch(model_id):
        raise ManifestError(f"{where}: id {model_id!r} must be lower case letters, digits, . or -")
    where = f"model {model_id!r}"
    tier = _str(raw, "tier", where)
    if tier not in _TIERS:
        raise ManifestError(f"{where}: tier must be one of {_TIERS}")
    size = raw.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ManifestError(f"{where}: size must be a positive integer (bytes)")
    sha = _str(raw, "sha256", where, required=False).lower()
    if sha and not _SHA256.fullmatch(sha):
        raise ManifestError(f"{where}: sha256 must be 64 hex characters or empty")
    verified = raw.get("verified", False)
    if not isinstance(verified, bool):
        raise ManifestError(f"{where}: verified must be true or false")
    if verified and not sha:
        raise ManifestError(f"{where}: verified = true needs a sha256")
    repo = _str(raw, "repo", where)
    revision = _str(raw, "revision", where)
    if not _COMMIT.fullmatch(revision):
        raise ManifestError(f"{where}: revision must be a 40-character commit id, not a branch")
    filename = _str(raw, "filename", where)
    url = _str(raw, "url", where)
    match = _URL.fullmatch(url)
    if not match:
        raise ManifestError(
            f"{where}: url must be https://huggingface.co/<repo>/resolve/<rev>/<file>"
        )
    if (match["repo"], match["rev"], match["file"]) != (repo, revision, filename):
        raise ManifestError(f"{where}: url does not match repo, revision and filename")
    if not filename.endswith(".gguf"):
        raise ManifestError(f"{where}: filename must be a .gguf file")
    sampling = _sampling(raw.get("sampling", {}), where)
    provenance = {key: _str(raw, key, where, required=verified) for key in PROVENANCE_FIELDS}
    if verified and provenance["publisher"] != repo.split("/")[0]:
        raise ManifestError(f"{where}: publisher must be the owner of repo {repo!r}")
    if verified and provenance["base_publisher"] != base_model_owner(raw):
        raise ManifestError(f"{where}: base_publisher must be the owner of base_model")
    if provenance["chat_template_thinking"] and (
        provenance["chat_template_thinking"] not in THINKING_TEMPLATES
    ):
        raise ManifestError(f"{where}: chat_template_thinking must be one of {THINKING_TEMPLATES}")
    return ModelEntry(
        id=model_id,
        name=_str(raw, "name", where),
        tier=tier,
        repo=repo,
        revision=revision,
        filename=filename,
        url=url,
        size=size,
        sha256=sha,
        licence=_str(raw, "licence", where),
        licence_url=_str(raw, "licence_url", where),
        verified=verified,
        verified_on=_str(raw, "verified_on", where, required=verified),
        verified_source=_str(raw, "verified_source", where, required=verified),
        base_model=_str(raw, "base_model", where, required=False),
        notes=_str(raw, "notes", where, required=False),
        sampling=sampling,
        **provenance,
    )


def base_model_owner(raw: dict[str, Any]) -> str:
    base = raw.get("base_model", "")
    return base.split("/")[0] if isinstance(base, str) and "/" in base else ""


def parse_manifest(text: str) -> dict[str, ModelEntry]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"not valid TOML: {exc}") from exc
    raw_models = data.get("model")
    if not isinstance(raw_models, list) or not raw_models:
        raise ManifestError("the manifest needs at least one [[model]] table")
    entries: dict[str, ModelEntry] = {}
    for index, raw in enumerate(raw_models):
        if not isinstance(raw, dict):
            raise ManifestError(f"model[{index}] must be a table")
        entry = parse_entry(raw, index)
        if entry.id in entries:
            raise ManifestError(f"duplicate model id {entry.id!r}")
        entries[entry.id] = entry
    return entries


def load_manifest(path: Path = DEFAULT_MANIFEST) -> dict[str, ModelEntry]:
    return parse_manifest(path.read_text(encoding="utf-8"))
