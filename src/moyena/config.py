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
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from moyena.appearance.skins import PREFERRED_SKIN, SKINS
from moyena.character.behaviours import (
    DEFAULT_EXPLORE_FREQUENCY,
    DEFAULT_HOP_FREQUENCY,
    EXPLORE_FREQUENCIES,
    HOP_FREQUENCIES,
)
from moyena.character.locomotion import (
    DEFAULT_MOVEMENT_MODE,
    DEFAULT_RANGE,
    MOVEMENT_MODES,
    RANGE_LIMITS,
)
from moyena.character.movement import Point
from moyena.character.personality import Personality
from moyena.state.policy import FREQUENCIES

log = logging.getLogger(__name__)

APP_NAME = "Moyena"
CONFIG_ENV = "MOYENA_CONFIG"


@dataclass(frozen=True, slots=True)
class PerceptionSettings:
    """Camera and model settings. The camera itself is never switched on from
    the config: it always starts disabled and needs an explicit user action."""

    camera_index: int = 0
    capture_width: int = 640
    capture_height: int = 480
    capture_fps: int = 30
    process_fps: int = 30  # model runs on at most this many frames per second
    away_fps: int = 5  # the same while nobody is there; a face restores process_fps
    model_path: str = ""  # empty: the default location from default_model_path()
    diagnostics: bool = False  # offer the developer diagnostics panel in the menu


@dataclass(frozen=True, slots=True)
class CompanionSettings:
    """User preferences about the companion's behaviour. Non-sensitive: no
    measurement, baseline or anything about the user is ever stored here."""

    quiet_mode: bool = False
    break_reminder: bool = True  # time-on-task reminder (separate from fatigue)
    break_reminder_minutes: int = 60
    # Phase 5C.1: proactive check-ins (short bubbles). Preferences only; what
    # the user clicks on a bubble never changes these.
    check_ins: str = "normal"  # off, fewer or normal
    check_in_minutes: int = 25  # of continuous computer activity
    do_not_disturb_minutes: int = 60  # how long "Don't disturb" holds check-ins
    remind_later_minutes: int = 10  # how soon "Remind me later" offers again


_PERSONALITY = Personality()


@dataclass(frozen=True, slots=True)
class CharacterSettings:
    """The character's own temperament, each in [0, 1], and calm mode. These
    describe Moyena, never the user; nothing learned or measured goes here."""

    energy: float = _PERSONALITY.energy
    curiosity: float = _PERSONALITY.curiosity
    sleepiness: float = _PERSONALITY.sleepiness
    restraint: float = _PERSONALITY.restraint
    calm_mode: bool = False  # breathing and blinking only
    hop_frequency: str = DEFAULT_HOP_FREQUENCY  # off, fewer, normal or more
    arrival_jump: bool = True  # jump once on an app or desktop switch (macOS)
    # Phase 5A: appearance preset. "classic" until the maintainer approves other artwork.
    skin: str = PREFERRED_SKIN

    @property
    def personality(self) -> Personality:
        return Personality(self.energy, self.curiosity, self.sleepiness, self.restraint)


@dataclass(frozen=True, slots=True)
class MovementSettings:
    """Phase 5B: whether the character may move about on its own. Stationary
    by default: nothing moves unless the user chooses "Explore a Little"."""

    mode: str = DEFAULT_MOVEMENT_MODE  # "stationary" or "explore"
    frequency: str = DEFAULT_EXPLORE_FREQUENCY  # "fewer", "normal" or "more"
    range_fraction: float = DEFAULT_RANGE  # how far from its resting place, of the screen width

    @property
    def explores(self) -> bool:
        return self.mode == "explore"


# macOS window behaviour. "always_visible": on every desktop and above
# full-screen apps, at the status-window level. "floating": on every desktop
# too, but at the ordinary floating level, below menus, panels and alerts.
WINDOW_MODES = ("always_visible", "floating")


@dataclass(frozen=True, slots=True)
class Config:
    height: int = 120
    window_mode: str = WINDOW_MODES[0]
    idle_fps: int = 24
    active_fps: int = 60
    reaction_seconds: float = 1.2
    position: Point | None = None
    perception: PerceptionSettings = field(default_factory=PerceptionSettings)
    companion: CompanionSettings = field(default_factory=CompanionSettings)
    character: CharacterSettings = field(default_factory=CharacterSettings)
    movement: MovementSettings = field(default_factory=MovementSettings)

    def with_position(self, position: Point | None) -> Config:
        return replace(self, position=position)

    def with_companion(self, **changes: Any) -> Config:
        return replace(self, companion=replace(self.companion, **changes))

    def with_character(self, **changes: Any) -> Config:
        return replace(self, character=replace(self.character, **changes))

    def with_movement(self, **changes: Any) -> Config:
        return replace(self, movement=replace(self.movement, **changes))


_LIMITS: dict[str, tuple[float, float]] = {
    "height": (48, 400),
    "idle_fps": (1, 60),
    "active_fps": (1, 120),
    "reaction_seconds": (0.1, 10.0),
    "camera_index": (0, 16),
    "capture_width": (160, 1920),
    "capture_height": (120, 1080),
    "capture_fps": (5, 60),
    "process_fps": (5, 60),
    "away_fps": (5, 60),
    "break_reminder_minutes": (15, 240),
    "check_in_minutes": (5, 120),
    "do_not_disturb_minutes": (10, 480),
    "remind_later_minutes": (5, 60),
    "energy": (0.0, 1.0),
    "curiosity": (0.0, 1.0),
    "sleepiness": (0.0, 1.0),
    "restraint": (0.0, 1.0),
    "range": RANGE_LIMITS,
}

MODEL_FILENAME = "face_landmarker.task"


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


def default_data_dir() -> Path:
    home = Path.home()
    # if/elif/else (not early returns) so strict mypy accepts it on every platform.
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support" / APP_NAME
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / APP_NAME
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", home / ".local" / "share")) / APP_NAME.lower()
    return base


def default_model_path() -> Path:
    return default_data_dir() / "models" / MODEL_FILENAME


def model_path(settings: PerceptionSettings) -> Path:
    if settings.model_path:
        return Path(settings.model_path).expanduser()
    return default_model_path()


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


def _perception(table: dict[str, Any]) -> PerceptionSettings:
    d = PerceptionSettings()
    path = table.get("model_path", d.model_path)
    if not isinstance(path, str):
        log.warning("Config model_path=%r is not a string; using the default", path)
        path = d.model_path
    diagnostics = table.get("diagnostics", d.diagnostics)
    if not isinstance(diagnostics, bool):
        log.warning("Config diagnostics=%r is not true/false; using false", diagnostics)
        diagnostics = d.diagnostics
    return PerceptionSettings(
        camera_index=_number(table, "camera_index", d.camera_index, int),
        capture_width=_number(table, "capture_width", d.capture_width, int),
        capture_height=_number(table, "capture_height", d.capture_height, int),
        capture_fps=_number(table, "capture_fps", d.capture_fps, int),
        process_fps=_number(table, "process_fps", d.process_fps, int),
        away_fps=_number(table, "away_fps", d.away_fps, int),
        model_path=path,
        diagnostics=diagnostics,
    )


def _bool(table: dict[str, Any], key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        log.warning("Config %s=%r is not true/false; using %r", key, value, default)
        return default
    return value


def _choice(table: dict[str, Any], key: str, default: str, allowed: tuple[str, ...]) -> str:
    value = table.get(key, default)
    if value not in allowed:
        log.warning("Config %s=%r is not one of %s; using %r", key, value, allowed, default)
        return default
    return str(value)


def _companion(table: dict[str, Any]) -> CompanionSettings:
    d = CompanionSettings()
    settings = CompanionSettings(
        quiet_mode=_bool(table, "quiet_mode", d.quiet_mode),
        break_reminder=_bool(table, "break_reminder", d.break_reminder),
        break_reminder_minutes=_number(
            table, "break_reminder_minutes", d.break_reminder_minutes, int
        ),
        check_ins=_choice(table, "check_ins", d.check_ins, FREQUENCIES),
        check_in_minutes=_number(table, "check_in_minutes", d.check_in_minutes, int),
        do_not_disturb_minutes=_number(
            table, "do_not_disturb_minutes", d.do_not_disturb_minutes, int
        ),
        remind_later_minutes=_number(table, "remind_later_minutes", d.remind_later_minutes, int),
    )
    if settings.break_reminder and settings.check_in_minutes >= settings.break_reminder_minutes:
        log.warning(
            "Config check_in_minutes=%d is not before break_reminder_minutes=%d; "
            "the activity check-in will not be shown",
            settings.check_in_minutes,
            settings.break_reminder_minutes,
        )
    return settings


def _character(table: dict[str, Any]) -> CharacterSettings:
    d = CharacterSettings()
    return CharacterSettings(
        energy=_number(table, "energy", d.energy, float),
        curiosity=_number(table, "curiosity", d.curiosity, float),
        sleepiness=_number(table, "sleepiness", d.sleepiness, float),
        restraint=_number(table, "restraint", d.restraint, float),
        calm_mode=_bool(table, "calm_mode", d.calm_mode),
        hop_frequency=_choice(table, "hop_frequency", d.hop_frequency, tuple(HOP_FREQUENCIES)),
        arrival_jump=_bool(table, "arrival_jump", d.arrival_jump),
        # Phase 5A: an unknown skin falls back to the preferred skin with a warning.
        skin=_choice(table, "skin", d.skin, tuple(SKINS)),
    )


def _movement(table: dict[str, Any]) -> MovementSettings:
    d = MovementSettings()
    return MovementSettings(
        mode=_choice(table, "mode", d.mode, MOVEMENT_MODES),
        frequency=_choice(table, "frequency", d.frequency, tuple(EXPLORE_FREQUENCIES)),
        range_fraction=_number(table, "range", d.range_fraction, float),
    )


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    return value if isinstance(value, dict) else {}


def _toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def from_dict(data: dict[str, Any]) -> Config:
    d = Config()
    window = _table(data, "window")
    anim = _table(data, "animation")
    return Config(
        height=_number(window, "height", d.height, int),
        window_mode=_choice(window, "mode", d.window_mode, WINDOW_MODES),
        idle_fps=_number(anim, "idle_fps", d.idle_fps, int),
        active_fps=_number(anim, "active_fps", d.active_fps, int),
        reaction_seconds=_number(anim, "reaction_seconds", d.reaction_seconds, float),
        position=_position(window),
        perception=_perception(_table(data, "perception")),
        companion=_companion(_table(data, "companion")),
        character=_character(_table(data, "character")),
        movement=_movement(_table(data, "movement")),
    )


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def to_toml(config: Config) -> str:
    p = config.perception
    c = config.companion
    ch = config.character
    lines = [
        "# Moyena settings. Edit while Moyena is not running.",
        "",
        "[window]",
        f"height = {config.height}",
        "# always_visible: above every app, full-screen ones included (macOS).",
        "# floating: a gentler level, below menus, dialogs and alerts.",
        f"mode = {_toml_string(config.window_mode)}",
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
        "[perception]",
        "# The camera always starts off. Turn it on from Moyena's menu.",
        f"camera_index = {p.camera_index}",
        f"capture_width = {p.capture_width}",
        f"capture_height = {p.capture_height}",
        f"capture_fps = {p.capture_fps}",
        f"process_fps = {p.process_fps}",
        f"away_fps = {p.away_fps}",
        f"model_path = {_toml_string(p.model_path)}",
        f"diagnostics = {'true' if p.diagnostics else 'false'}",
        "",
        "[character]",
        "# Moyena's own temperament, each from 0 to 1. It describes the character, not you.",
        f"energy = {ch.energy!r}",
        f"curiosity = {ch.curiosity!r}",
        f"sleepiness = {ch.sleepiness!r}",
        f"restraint = {ch.restraint!r}",
        "# Calm mode keeps only the gentlest idle animation.",
        f"calm_mode = {_toml_bool(ch.calm_mode)}",
        "# How often Moyena hops: off, fewer, normal or more.",
        f"hop_frequency = {_toml_string(ch.hop_frequency)}",
        "# One jump when you switch app or desktop (macOS).",
        f"arrival_jump = {_toml_bool(ch.arrival_jump)}",
        "# Appearance: jelly_mochi (default), classic, or a prototype: fluffy_puff, cosmic_bubble.",
        f"skin = {_toml_string(ch.skin)}",
        "",
        "[movement]",
        '# "stationary": stays where you put it. "explore": now and then rolls a short way',
        "# along the screen edge and back; never while you type, never to another display.",
        f"mode = {_toml_string(config.movement.mode)}",
        "# How often it explores: fewer, normal or more.",
        f"frequency = {_toml_string(config.movement.frequency)}",
        "# How far from where you put it, as a share of the screen width (0.05 to 0.5).",
        f"range = {config.movement.range_fraction!r}",
        "",
        "[companion]",
        "# Preferences only. Nothing measured about you is ever written here.",
        f"quiet_mode = {_toml_bool(c.quiet_mode)}",
        "# A reminder after long continuous activity. It is not a fatigue estimate.",
        f"break_reminder = {_toml_bool(c.break_reminder)}",
        f"break_reminder_minutes = {c.break_reminder_minutes}",
        "# Short check-in bubbles: off, fewer (cooldowns doubled) or normal.",
        f"check_ins = {_toml_string(c.check_ins)}",
        "# Check in after this many minutes of continuous computer activity (5 to 120).",
        "# Activity is input on the computer; it is not taken to mean you are working.",
        f"check_in_minutes = {c.check_in_minutes}",
        '# How long "Quiet time" on a bubble keeps Moyena quiet (10 to 480).',
        "# It lasts for this session only and never changes a setting.",
        f"do_not_disturb_minutes = {c.do_not_disturb_minutes}",
        '# How soon "Remind me later" offers the break again (5 to 60).',
        f"remind_later_minutes = {c.remind_later_minutes}",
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
