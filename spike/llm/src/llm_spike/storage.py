"""Where downloaded models and results live: always outside the repository.

macOS: ~/Library/Application Support/Moyena/models-spike/ (models) and
~/Library/Application Support/Moyena/llm-spike-results/ (results). Never under
Moyena/private/, which is reserved for the app's private recordings.
Elsewhere: the XDG cache and state folders.
"""

from __future__ import annotations

import hashlib
import os
import platform
from pathlib import Path

from llm_spike.manifest import SPIKE_ROOT, ModelEntry


class StorageError(ValueError):
    """A path is not allowed for models or results."""


def _app_support() -> Path:
    return Path.home() / "Library" / "Application Support" / "Moyena"


def default_store() -> Path:
    if platform.system() == "Darwin":
        return _app_support() / "models-spike"
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "moyena-models-spike"


def default_results_dir() -> Path:
    if platform.system() == "Darwin":
        return _app_support() / "llm-spike-results"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "moyena-llm-spike-results"


def repository_root() -> Path | None:
    """The git checkout this spike lives in, if any."""
    for parent in (SPIKE_ROOT, *SPIKE_ROOT.parents):
        if (parent / ".git").exists():
            return parent
    return None


def check_location(path: Path, *, repo_root: Path | None = None) -> Path:
    """Resolve `path` and refuse locations inside the repository or a private folder."""
    resolved = path.expanduser().resolve()
    parts = [p.lower() for p in resolved.parts]
    for i, part in enumerate(parts[:-1]):
        if part == "moyena" and parts[i + 1] == "private":
            raise StorageError(f"refusing a path under Moyena/private: {resolved}")
    root = repo_root if repo_root is not None else repository_root()
    if root is not None and resolved.is_relative_to(root.resolve()):
        raise StorageError(f"refusing a path inside the repository: {resolved}")
    return resolved


def model_path(store: Path, entry: ModelEntry) -> Path:
    return store / entry.id / entry.filename


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def home_relative(path: Path | str) -> str:
    """A path for printing and results, with the home folder shown as ~."""
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home) :] if text.startswith(home) else text
