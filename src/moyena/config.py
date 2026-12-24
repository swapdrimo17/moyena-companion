"""TOML configuration: load with validation, save atomically.

Unknown keys are ignored, invalid values fall back to defaults with a warning,
and a corrupt file is moved aside rather than silently overwritten.

Warnings name the key, never the value found: a value may be an app's bundle
id (App Awareness) or something else the user would not want in a log. Every
string is written with TOML escapes for quotes, backslashes and control
characters, so no value can make the file unreadable; a string that cannot be
written (a lone surrogate) fails the save and leaves the old file in place.
"""

from __future__ import annotations

import datetime
import logging
import math
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from moyena.appearance.skins import PREFERRED_SKIN, SKINS
from moyena.awareness.model import AwarenessSettings, InteractionMode
from moyena.character.behaviours import (
    ACTIVITY_FREQUENCIES,
    DEFAULT_ACTIVITY_FREQUENCY,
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
    WHOLE_SCREEN,
)
from moyena.character.movement import Point
from moyena.character.personality import Personality
from moyena.memory.contract import RETENTION_MAX_DAYS, RETENTION_MIN_DAYS, MemorySettings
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
    activity_frequency: str = DEFAULT_ACTIVITY_FREQUENCY  # off, now_and_then or often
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

    mode: str = DEFAULT_MOVEMENT_MODE  # "stationary", "explore" or "wander"
    frequency: str = DEFAULT_EXPLORE_FREQUENCY  # "fewer", "normal" or "more"
    range_fraction: float = DEFAULT_RANGE  # how far from its resting place, of the screen width

    @property
    def explores(self) -> bool:
        return self.mode != "stationary"

    @property
    def reach(self) -> float:
        """How far from its resting place it may go, as a share of the screen."""
        return WHOLE_SCREEN if self.mode == "wander" else self.range_fraction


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
    # Milestone 1: App Awareness, off by default. ``awareness_explained``: the
    # short explanation was shown once, when the user first turned it on.
    awareness: AwarenessSettings = field(default_factory=AwarenessSettings)
    awareness_explained: bool = False
    # Entries of awareness.private_apps that could not be read, kept as found
    # and written back by every save, so no save drops one silently. While any
    # is here App Awareness stays off (``private_apps_damaged``): the entry
    # may be an app the user made private. Never in the repr or a log.
    damaged_private_apps: tuple[Any, ...] = field(default=(), repr=False)
    # Milestone 2: persistent memory, off by default. Preferences only: the
    # user's consent is kept in the memory file, so nothing here can give it.
    memory: MemorySettings = field(default_factory=MemorySettings)
    # Conversations the user opened while memory was off, counted only up to
    # ``MEMORY_OFFER_AT``: at that one she offers once to remember, never again.
    memory_offer_chats: int = 0

    @property
    def private_apps_damaged(self) -> bool:
        """The private-app list in the file has an entry Moyena cannot read."""
        return bool(self.damaged_private_apps)

    def with_position(self, position: Point | None) -> Config:
        return replace(self, position=position)

    def with_companion(self, **changes: Any) -> Config:
        return replace(self, companion=replace(self.companion, **changes))

    def with_character(self, **changes: Any) -> Config:
        return replace(self, character=replace(self.character, **changes))

    def with_movement(self, **changes: Any) -> Config:
        return replace(self, movement=replace(self.movement, **changes))

    def with_awareness(self, **changes: Any) -> Config:
        """Bundle-id lists in ``changes`` are validated (``bundle_ids``).

        ``ValueError`` for a list over ``MAX_LISTED_APPS`` apps: which one to
        drop is not this method's choice (callers refuse the new one first).
        With the private-app list damaged, App Awareness stays off."""
        for key in ("private_apps", "quiet_apps"):
            if key in changes:
                kept, _refused, over = _sort_bundle_ids(changes[key])
                if over:
                    raise ValueError(f"more than {MAX_LISTED_APPS} {key}")
                changes[key] = frozenset(kept.values())
        if self.damaged_private_apps and changes.get("enabled"):
            changes["enabled"] = False
        return replace(self, awareness=replace(self.awareness, **changes))

    def with_memory(self, **changes: Any) -> Config:
        """``ValueError`` for a retention outside 30 to 365 days. Whoever has
        turned memory on knows the way: she never offers it to them."""
        new = replace(self, memory=replace(self.memory, **changes))
        return replace(new, memory_offer_chats=MEMORY_OFFER_AT) if new.memory.enabled else new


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
    "offer_chats": (0, 3),
    "retain_activity_days": (RETENTION_MIN_DAYS, RETENTION_MAX_DAYS),
    "retain_answers_days": (RETENTION_MIN_DAYS, RETENTION_MAX_DAYS),
    "retain_summaries_days": (RETENTION_MIN_DAYS, RETENTION_MAX_DAYS),
    "retain_history_days": (RETENTION_MIN_DAYS, RETENTION_MAX_DAYS),
}

MODEL_FILENAME = "face_landmarker.task"
MEMORY_OFFER_AT = 3  # the conversation in which she offers to remember, once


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


def memory_dir(config_path: Path) -> Path:
    """Where persistent memory keeps its file: ``memory`` beside the config
    file, so a config moved with ``MOYENA_CONFIG`` (a test profile) gets a
    memory of its own. Only the path: nothing is created here."""
    return config_path.parent / "memory"


def default_model_path() -> Path:
    return default_data_dir() / "models" / MODEL_FILENAME


def model_path(settings: PerceptionSettings) -> Path:
    if settings.model_path:
        return Path(settings.model_path).expanduser()
    return default_model_path()


def _number(table: dict[str, Any], key: str, default: float, kind: type, name: str = "") -> Any:
    """``name``: what a warning calls the key, where the key alone would not
    say which table it is in."""
    name = name or key
    value = table.get(key, default)
    lo, hi = _LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        log.warning("Config %s is not a number; using %s", name, default)
        return default
    if kind is int and not isinstance(value, int):
        log.warning("Config %s must be an integer; using %s", name, default)
        return default
    if not lo <= value <= hi:
        log.warning("Config %s is outside [%s, %s]; using %s", name, lo, hi, default)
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
    log.warning("Config window position is invalid; ignoring it")
    return None


def _perception(table: dict[str, Any]) -> PerceptionSettings:
    d = PerceptionSettings()
    path = table.get("model_path", d.model_path)
    if not isinstance(path, str):
        log.warning("Config model_path is not a string; using the default")
        path = d.model_path
    diagnostics = table.get("diagnostics", d.diagnostics)
    if not isinstance(diagnostics, bool):
        log.warning("Config diagnostics is not true/false; using false")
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


def _bool(table: dict[str, Any], key: str, default: bool, name: str = "") -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        log.warning("Config %s is not true/false; using %s", name or key, _toml_bool(default))
        return default
    return value


def _choice(table: dict[str, Any], key: str, default: str, allowed: tuple[str, ...]) -> str:
    value = table.get(key, default)
    if not isinstance(value, str) or value not in allowed:
        log.warning("Config %s is not one of %s; using %s", key, ", ".join(allowed), default)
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
        activity_frequency=_choice(
            table, "activity_frequency", d.activity_frequency, tuple(ACTIVITY_FREQUENCIES)
        ),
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


_TOML_ESCAPES = {"\\": "\\\\", '"': '\\"'}


def _toml_string(value: str) -> str:
    """A TOML basic string that reads back as exactly ``value``.

    Backslashes and quotes are escaped; every control character (C0, DEL and
    C1) is written as ``\\uXXXX``, so a newline or DEL can never break the
    file. A lone surrogate cannot be written as UTF-8 or TOML: ``ValueError``
    (whose message never holds the value), and ``save`` keeps the old file.
    """
    out: list[str] = []
    for ch in value:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            raise ValueError("a config string holds a lone surrogate")
        if ch in _TOML_ESCAPES:
            out.append(_TOML_ESCAPES[ch])
        elif code < 0x20 or 0x7F <= code <= 0x9F:
            out.append(f"\\u{code:04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_list(values: frozenset[str], extra: tuple[Any, ...] = ()) -> str:
    """The sorted ``values``, then ``extra`` (entries kept as found)."""
    items = [_toml_string(v) for v in sorted(values, key=lambda v: (v.casefold(), v))]
    items += [_toml_value(v) for v in extra]
    return "[" + ", ".join(items) + "]"


def _toml_value(value: Any) -> str:  # noqa: PLR0911 (one return per TOML type)
    """Any value ``tomllib`` reads, written back as a TOML inline value that
    reads as the same. ``ValueError`` for anything else (nothing is saved)."""
    if isinstance(value, bool):
        return _toml_bool(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, datetime.date | datetime.time):  # datetime is a date
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        pairs = (f"{_toml_string(str(k))} = {_toml_value(v)}" for k, v in value.items())
        return "{" + ", ".join(pairs) + "}"
    raise ValueError("a config value cannot be written")


# -- Milestone 1: App Awareness ----------------------------------------------------

BUNDLE_ID_MAX = 255
MAX_LISTED_APPS = 500  # private or quiet apps kept; more is not a real list
_BUNDLE_ID = re.compile(rf"[A-Za-z0-9._-]{{1,{BUNDLE_ID_MAX}}}", re.ASCII)
MODES = tuple(m.value for m in InteractionMode)


def valid_bundle_id(value: object) -> bool:
    """A bundle id Moyena will store: printable ASCII letters, digits, dots,
    hyphens and underscores, 1 to 255 characters. Anything else is refused."""
    return isinstance(value, str) and _BUNDLE_ID.fullmatch(value) is not None


def _sort_bundle_ids(values: object) -> tuple[dict[str, str], list[Any], bool]:
    """The valid, casefold-distinct bundle ids in ``values`` by casefolded
    key (surrounding whitespace trimmed; the first spelling of each wins),
    the entries refused as found, and whether any was refused only because
    the list was full (``MAX_LISTED_APPS``)."""
    if isinstance(values, str | bytes) or not hasattr(values, "__iter__"):
        return {}, [values], False
    kept: dict[str, str] = {}
    refused: list[Any] = []
    over = False
    for value in values:
        bundle_id = value.strip() if isinstance(value, str) else value
        if not valid_bundle_id(bundle_id):
            refused.append(value)
            continue
        key = bundle_id.casefold()
        if key not in kept:
            if len(kept) >= MAX_LISTED_APPS:
                refused.append(value)
                over = True
                continue
            kept[key] = bundle_id
    return kept, refused, over


def bundle_ids(values: object) -> tuple[frozenset[str], int]:
    """The valid, casefold-distinct bundle ids in ``values`` (surrounding
    whitespace trimmed; the first spelling of each wins) and how many
    entries were refused. Never logs."""
    kept, refused, _over = _sort_bundle_ids(values)
    return frozenset(kept.values()), len(refused)


def _app_list(table: dict[str, Any], key: str) -> tuple[frozenset[str], tuple[Any, ...]]:
    """A bundle-id list from the config, and the entries refused, as found
    (a value that is not a list is one refused entry)."""
    if key not in table:
        return frozenset(), ()
    raw = table[key]
    if not isinstance(raw, list):
        log.warning("Config awareness.%s is not a list; ignoring it", key)
        return frozenset(), (raw,)
    kept, refused, _over = _sort_bundle_ids(raw)
    if refused:
        log.warning("Config awareness.%s: %d entries refused (not bundle ids)", key, len(refused))
    return frozenset(kept.values()), tuple(refused)


def _awareness(table: dict[str, Any]) -> tuple[AwarenessSettings, bool, tuple[Any, ...]]:
    """The [awareness] table, whether the explanation was shown, and the
    private-app entries refused. Anything wrong-typed reads as its default,
    and App Awareness stays off unless ``enabled`` is exactly ``true`` and
    the private-app list was read without a refused entry (a broken list
    must not let an app the user made private be read)."""
    d = AwarenessSettings()
    private, damaged = _app_list(table, "private_apps")
    quiet, _ = _app_list(table, "quiet_apps")
    enabled = _bool(table, "enabled", d.enabled)
    if damaged:
        log.warning("Config awareness.private_apps is damaged; App Awareness stays off")
        enabled = False
    settings = AwarenessSettings(
        enabled=enabled,
        generic_names=_bool(table, "generic_names", d.generic_names),
        private_apps=private,
        quiet_apps=quiet,
        mode=InteractionMode(_choice(table, "mode", d.mode.value, MODES)),
        feedback_store=_bool(table, "feedback_store", d.feedback_store),
    )
    return settings, _bool(table, "explained", False), damaged


# -- Milestone 2: persistent memory ------------------------------------------------


def _memory(table: dict[str, Any]) -> MemorySettings:
    """The [memory] table. A value of the wrong type, or a retention outside
    30 to 365 days, reads as that key's default. Memory is on only if
    ``enabled`` is exactly ``true``, and app history only if ``apps`` is:
    whatever else is found there, they are off. Being on here is not yet
    consent, which is kept in the memory file."""
    d = MemorySettings()

    def days(key: str, default: int) -> int:
        return int(_number(table, key, default, int, f"memory.{key}"))

    return MemorySettings(
        enabled=_bool(table, "enabled", False, "memory.enabled"),
        answers=_bool(table, "answers", d.answers, "memory.answers"),
        activity=_bool(table, "activity", d.activity, "memory.activity"),
        apps=_bool(table, "apps", False, "memory.apps"),
        retain_activity_days=days("retain_activity_days", d.retain_activity_days),
        retain_answers_days=days("retain_answers_days", d.retain_answers_days),
        retain_summaries_days=days("retain_summaries_days", d.retain_summaries_days),
        retain_history_days=days("retain_history_days", d.retain_history_days),
    )


def _offer_chats(table: dict[str, Any]) -> int:
    """A damaged count reads as "already offered": one offer too few is better
    than a second one."""
    if table.get("enabled") is True:  # they know memory already
        return MEMORY_OFFER_AT
    return int(_number({"offer_chats": 0} | table, "offer_chats", MEMORY_OFFER_AT, int))


def from_dict(data: dict[str, Any]) -> Config:
    d = Config()
    window = _table(data, "window")
    anim = _table(data, "animation")
    awareness, explained, damaged = _awareness(_table(data, "awareness"))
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
        awareness=awareness,
        awareness_explained=explained,
        damaged_private_apps=damaged,
        memory=_memory(_table(data, "memory")),
        memory_offer_chats=_offer_chats(_table(data, "memory")),
    )


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def to_toml(config: Config) -> str:
    p = config.perception
    c = config.companion
    ch = config.character
    a = config.awareness
    m = config.memory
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
        "# How often she reads, plays or naps by herself: off, now_and_then or often.",
        f"activity_frequency = {_toml_string(ch.activity_frequency)}",
        "# One jump when you switch app or desktop (macOS).",
        f"arrival_jump = {_toml_bool(ch.arrival_jump)}",
        "# Appearance: fold (default), jelly_mochi, classic,",
        "# or a prototype: fluffy_puff, cosmic_bubble.",
        f"skin = {_toml_string(ch.skin)}",
        "",
        "[movement]",
        '# "stationary": stays where you put it. "explore": now and then goes a short way',
        '# from it. "wander": the same, over the whole width of the screen. Always',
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
        "[awareness]",
        "# App Awareness, off unless you turn it on from Moyena's menu. When on, Moyena",
        "# reads which app is in front (its name and identifier), for how long, app",
        "# switches and idle time; never window titles, web addresses, documents,",
        "# keystrokes, the clipboard or the screen. It stays in memory on this Mac.",
        f"enabled = {_toml_bool(a.enabled)}",
        f"explained = {_toml_bool(config.awareness_explained)}",
        '# Say "your editor" instead of an app\'s name.',
        f"generic_names = {_toml_bool(a.generic_names)}",
        "# How often Moyena may start a conversation: quiet, balanced or companion.",
        f"mode = {_toml_string(a.mode.value)}",
        "# Bundle identifiers. Private: never named, timed or kept. Quiet: Moyena stays",
        "# silent while one is in front.",
        f"private_apps = {_toml_list(a.private_apps, config.damaged_private_apps)}",
        f"quiet_apps = {_toml_list(a.quiet_apps)}",
        "# Keep counts of your replies (no app, no time, no words) in feedback.json.",
        f"feedback_store = {_toml_bool(a.feedback_store)}",
        "",
        "[memory]",
        "# Memory across restarts, off unless you turn it on in Moyena. Turning it on",
        "# here is not enough: your consent is kept in the memory file, not in this",
        "# file, and Moyena asks before it keeps anything.",
        f"enabled = {_toml_bool(m.enabled)}",
        "# What is kept: your stated preferences and answers; when you were active;",
        "# which apps were in front (never a private one).",
        f"answers = {_toml_bool(m.answers)}",
        f"activity = {_toml_bool(m.activity)}",
        f"apps = {_toml_bool(m.apps)}",
        "# How many days each kind is kept (30 to 365).",
        f"retain_activity_days = {m.retain_activity_days}",
        f"retain_answers_days = {m.retain_answers_days}",
        f"retain_summaries_days = {m.retain_summaries_days}",
        f"retain_history_days = {m.retain_history_days}",
        "# Moyena offers once, in your third conversation with her, to turn memory on.",
        "# This counts them up to 3, and then she never offers again.",
        f"offer_chats = {config.memory_offer_chats}",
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
    except (ValueError, RecursionError) as exc:
        # ValueError covers TOMLDecodeError, UnicodeDecodeError and an integer
        # past Python's int-string limit; RecursionError a deeply nested value.
        backup = path.with_suffix(path.suffix + ".corrupt")
        # The type only: a parser message may quote the file.
        log.warning("Config %s is invalid (%s); moved to %s", path, type(exc).__name__, backup.name)
        try:
            os.replace(path, backup)
        except OSError:
            log.exception("Could not move corrupt config aside")
        return Config()
    return from_dict(data)


def save(config: Config, path: Path) -> None:
    """Write config atomically so a crash never leaves a half-written file.

    ``ValueError`` (a string that cannot be written) is raised before any
    file is touched."""
    try:
        text = to_toml(config)
    except RecursionError:
        raise ValueError("a config value is nested too deeply to write") from None
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
