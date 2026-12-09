from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest

from moyena import config as cfg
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


def test_camera_is_never_enabled_from_config() -> None:
    assert not hasattr(cfg.PerceptionSettings(), "enabled")
    assert "enabled" not in cfg.to_toml(cfg.Config())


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
    """Only the three preference keys exist in [companion]; no measurement,
    baseline or camera-on flag can be written to the config."""
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config().with_companion(quiet_mode=True), path)
    text = path.read_text()
    section = text.split("[companion]")[1]
    keys = {ln.split("=")[0].strip() for ln in section.splitlines() if "=" in ln}
    assert keys == {"quiet_mode", "break_reminder", "break_reminder_minutes"}
    for word in ("ear", "blink", "baseline", "camera_enabled", "enabled ="):
        assert word not in section.replace("break_reminder", "")
