"""TOML configuration: load with validation, save atomically.

Unknown keys are ignored, invalid values fall back to defaults with a warning,
and a corrupt file is moved aside rather than silently overwritten.
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from moyena.character.movement import Point

log = logging.getLogger(__name__)

APP_NAME = "Moyena"
CONFIG_ENV = "MOYENA_CONFIG"


@dataclass(frozen=True, slots=True)
class Config:
    height: int = 120
    idle_fps: int = 24
    active_fps: int = 60
    reaction_seconds: float = 1.2
    position: Point | None = None

    def with_position(self, position: Point | None) -> Config:
        return replace(self, position=position)


_LIMITS: dict[str, tuple[float, float]] = {
    "height": (48, 400),
    "idle_fps": (1, 60),
    "active_fps": (1, 120),
    "reaction_seconds": (0.1, 10.0),
}


def default_config_path() -> Path:
    override = os.environ.get(CONFIG_ENV)
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support" / APP_NAME
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / APP_NAME
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")) / APP_NAME.lower()
    return base / "config.toml"


def _number(table: dict[str, Any], key: str, default: float, kind: type) -> Any:
    value = table.get(key, default)
    lo, hi = _LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        log.warning("Config %s=%r is not a number; using %r", key, value, default)
        return default
    if kind is int and not isinstance(value, int):
        log.warning("Config %s=%r must be an integer; using %r", key, value, default)
        return default
    if not lo <= value <= hi:
        log.warning("Config %s=%r outside [%s, %s]; using %r", key, value, lo, hi, default)
        return default
    return kind(value)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _position(table: dict[str, Any]) -> Point | None:
    x, y = table.get("x"), table.get("y")
    if x is None and y is None:
        return None
    if _is_int(x) and _is_int(y):
        return Point(int(x), int(y))  # type: ignore[arg-type]
    log.warning("Config window position (%r, %r) is invalid; ignoring", x, y)
    return None


def from_dict(data: dict[str, Any]) -> Config:
    d = Config()
    window = data.get("window", {})
    anim = data.get("animation", {})
    if not isinstance(window, dict):
        window = {}
    if not isinstance(anim, dict):
        anim = {}
    return Config(
        height=_number(window, "height", d.height, int),
        idle_fps=_number(anim, "idle_fps", d.idle_fps, int),
        active_fps=_number(anim, "active_fps", d.active_fps, int),
        reaction_seconds=_number(anim, "reaction_seconds", d.reaction_seconds, float),
        position=_position(window),
    )


def to_toml(config: Config) -> str:
    lines = [
        "# Moyena settings. Edit while Moyena is not running.",
        "",
        "[window]",
        f"height = {config.height}",
    ]
    if config.position is not None:
        lines += [f"x = {config.position.x}", f"y = {config.position.y}"]
    lines += [
        "",
        "[animation]",
        f"idle_fps = {config.idle_fps}",
        f"active_fps = {config.active_fps}",
        f"reaction_seconds = {config.reaction_seconds!r}",
        "",
    ]
    return "\n".join(lines)


def load(path: Path) -> Config:
    """Load config from ``path``. Missing or unreadable files give defaults."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Config()
    except OSError:
        log.exception("Could not read config %s; using defaults", path)
        return Config()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        backup = path.with_suffix(path.suffix + ".corrupt")
        log.warning("Config %s is invalid (%s); moved to %s", path, exc, backup.name)
        try:
            os.replace(path, backup)
        except OSError:
            log.exception("Could not move corrupt config aside")
        return Config()
    return from_dict(data)


def save(config: Config, path: Path) -> None:
    """Write config atomically so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(to_toml(config))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
