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
