from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest

from moyena import config as cfg
from moyena.appearance.skins import DEFAULT_SKIN, PREFERRED_SKIN, skin_named
from moyena.character.movement import Point


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert cfg.load(tmp_path / "nope.toml") == cfg.Config()


def test_round_trip_with_position(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.toml"
    original = cfg.Config(height=100, idle_fps=20, reaction_seconds=0.8, position=Point(-300, 42))
    cfg.save(original, path)
    assert cfg.load(path) == original
    assert tomllib.loads(path.read_text())["window"]["x"] == -300


def test_round_trip_without_position(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config(), path)
    assert cfg.load(path).position is None


def test_save_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config(), path)
    cfg.save(cfg.Config(position=Point(1, 2)), path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["c.toml"]


def test_invalid_values_fall_back(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text(
        "[window]\nheight = 9000\nx = 1.5\ny = 3\n"
        '[animation]\nidle_fps = "fast"\nactive_fps = true\nreaction_seconds = 2\n'
        "unknown = 1\n"
    )
    c = cfg.load(path)
    d = cfg.Config()
    assert (c.height, c.idle_fps, c.active_fps) == (d.height, d.idle_fps, d.active_fps)
    assert c.reaction_seconds == 2.0
    assert c.position is None


def test_corrupt_file_is_moved_aside(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text("this is [not toml")
    assert cfg.load(path) == cfg.Config()
    assert not path.exists()
    assert (tmp_path / "c.toml.corrupt").read_text() == "this is [not toml"


@pytest.mark.parametrize(
    "text",
    [
        "x = " + "[" * 5000 + "]" * 5000 + "\n",  # RecursionError in the parser
        "[window]\nheight = 1" + "0" * 5000 + "\n",  # past the int-string limit
    ],
)
def test_a_file_the_parser_cannot_take_is_corrupt(tmp_path: Path, text: str) -> None:
    path = tmp_path / "c.toml"
    path.write_text(text)
    assert cfg.load(path) == cfg.Config()
    assert not path.exists()
    assert (tmp_path / "c.toml.corrupt").read_text() == text


def test_wrong_table_types_ignored(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('window = "big"\nanimation = 3\n')
    assert cfg.load(path) == cfg.Config()


def test_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(cfg.CONFIG_ENV, str(tmp_path / "x.toml"))
    assert cfg.default_config_path() == tmp_path / "x.toml"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_unreadable_file_gives_defaults(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.mkdir()  # reading a directory raises OSError
    assert cfg.load(path) == cfg.Config()


def test_perception_settings_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    original = cfg.Config(
        perception=cfg.PerceptionSettings(
            camera_index=1,
            capture_width=1280,
            capture_height=720,
            capture_fps=15,
            process_fps=20,
            away_fps=8,
            model_path='~/models/"x"\\face.task',
            diagnostics=True,
        )
    )
    cfg.save(original, path)
    assert cfg.load(path) == original


def test_invalid_perception_values_fall_back(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text(
        "[perception]\ncamera_index = -1\ncapture_fps = 500\nmodel_path = 3\n"
        'diagnostics = "yes"\nenabled = true\n'
    )
    assert cfg.load(path).perception == cfg.PerceptionSettings()


def test_configs_saved_before_away_fps_keep_their_settings(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text("[perception]\nprocess_fps = 20\n")
    assert cfg.load(path).perception == cfg.PerceptionSettings(process_fps=20, away_fps=5)
    path.write_text("[perception]\naway_fps = 1\n")  # gaps would break continuity
    assert cfg.load(path).perception.away_fps == 5


def test_camera_is_never_enabled_from_config() -> None:
    assert not hasattr(cfg.PerceptionSettings(), "enabled")
    perception = cfg.to_toml(cfg.Config()).split("[perception]")[1].split("\n[")[0]
    assert "enabled" not in perception


def test_model_path_default_and_override() -> None:
    assert cfg.model_path(cfg.PerceptionSettings()) == cfg.default_model_path()
    assert cfg.model_path(cfg.PerceptionSettings(model_path="/m/x.task")) == Path("/m/x.task")


# -- Phase 3.1: companion preferences ---------------------------------------------


def test_companion_preferences_default_and_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    d = cfg.load(path).companion
    assert (d.quiet_mode, d.break_reminder, d.break_reminder_minutes) == (False, True, 60)
    conf = cfg.Config().with_companion(
        quiet_mode=True, break_reminder=False, break_reminder_minutes=90
    )
    cfg.save(conf, path)
    back = cfg.load(path).companion
    assert (back.quiet_mode, back.break_reminder, back.break_reminder_minutes) == (True, False, 90)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('quiet_mode = "yes"', (False, True, 60)),  # not a boolean
        ("break_reminder = 1", (False, True, 60)),  # not a boolean
        ("break_reminder_minutes = 5", (False, True, 60)),  # below 15
        ("break_reminder_minutes = 600", (False, True, 60)),  # above 240
        ("break_reminder_minutes = 45.5", (False, True, 60)),  # not an integer
        ("break_reminder_minutes = true", (False, True, 60)),
        ("quiet_mode = true\nbreak_reminder_minutes = 30", (True, True, 30)),
    ],
)
def test_invalid_companion_values_fall_back(
    tmp_path: Path, body: str, expected: tuple[bool, bool, int]
) -> None:
    path = tmp_path / "c.toml"
    path.write_text(f"[companion]\n{body}\n")
    c = cfg.load(path).companion
    assert (c.quiet_mode, c.break_reminder, c.break_reminder_minutes) == expected


def test_preferences_store_nothing_about_the_user(tmp_path: Path) -> None:
    """Only preference keys exist in [companion] (Phase 5C.1 adds the four
    check-in preferences); no measurement, baseline, camera-on flag or
    feedback the user gave on a bubble can be written to the config."""
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config().with_companion(quiet_mode=True), path)
    text = path.read_text()
    section = text.split("[companion]")[1].split("\n[")[0]
    keys = {ln.split("=")[0].strip() for ln in section.splitlines() if "=" in ln}
    assert keys == {
        "quiet_mode",
        "break_reminder",
        "break_reminder_minutes",
        "check_ins",
        "check_in_minutes",
        "do_not_disturb_minutes",
        "remind_later_minutes",
    }
    for word in ("ear", "blink", "baseline", "camera_enabled", "enabled ="):
        assert word not in section.replace("break_reminder", "")


# -- Phase 4: the character's personality and calm mode ------------------------------


def test_character_defaults_are_calm_and_restrained(tmp_path: Path) -> None:
    c = cfg.load(tmp_path / "missing.toml").character
    assert (c.energy, c.curiosity, c.sleepiness, c.restraint, c.calm_mode) == (
        0.3,
        0.5,
        0.3,
        0.8,
        False,
    )
    assert c.personality.gap_scale() == pytest.approx(1.0)


def test_character_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    conf = cfg.Config().with_character(energy=0.9, curiosity=0, restraint=1.0, calm_mode=True)
    cfg.save(conf, path)
    assert cfg.load(path) == conf
    table = tomllib.loads(path.read_text())["character"]
    assert table["calm_mode"] is True and table["energy"] == 0.9


@pytest.mark.parametrize(
    ("body", "expected", "warned"),
    [
        ("energy = 1.5", 0.3, True),  # above 1
        ("curiosity = -0.1", 0.5, True),  # below 0
        ('sleepiness = "high"', 0.3, True),  # not a number
        ("restraint = true", 0.8, True),  # a boolean is not a number
        ("restraint = nan", 0.8, True),
        ("energy = inf", 0.3, True),
        ("energy = 1", 1.0, False),  # integers are fine
        ('calm_mode = "yes"', False, True),
        ("calm_mode = true", True, False),
    ],
)
def test_invalid_character_values_fall_back(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    body: str,
    expected: object,
    warned: bool,
) -> None:
    field = body.split("=", maxsplit=1)[0].strip()
    path = tmp_path / "c.toml"
    path.write_text(f"[character]\n{body}\n")
    c = cfg.load(path).character
    assert getattr(c, field) == expected
    assert c.personality is not None  # whatever was in the file, it is valid
    assert ("Config" in caplog.text) is warned


def test_character_table_holds_only_the_characters_own_settings(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config(), path)
    section = path.read_text().split("[character]")[1].split("[")[0]
    keys = {ln.split("=")[0].strip() for ln in section.splitlines() if "=" in ln}
    assert keys == {
        "energy", "curiosity", "sleepiness", "restraint", "calm_mode",
        "hop_frequency", "activity_frequency", "arrival_jump", "skin",
    }  # fmt: skip


def test_a_new_config_starts_with_jelly_mochi_and_classic_stays_the_fallback(
    tmp_path: Path,
) -> None:

    assert PREFERRED_SKIN == "jelly_mochi" and DEFAULT_SKIN == "classic"
    assert cfg.load(tmp_path / "missing.toml").character.skin == "jelly_mochi"
    assert skin_named("no such skin").id == "classic"
