"""Milestone 1: the [awareness] settings in config.toml.

App Awareness is off unless the file says ``enabled = true`` cleanly; a
missing, corrupt or wrong-typed config leaves it off. Bundle ids are checked
on the way in and never logged. Every string round-trips, so no value can
make the file unreadable and send it to the ``.corrupt`` fallback.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path

import pytest

from moyena import config as cfg
from moyena.awareness.model import AwarenessSettings, InteractionMode

CANARY = "com.zzcanary.app"
HOSTILE = [
    "line\nbreak",
    "carriage\rreturn",
    "del\x7fchar",
    "nul\x00char",
    "esc\x1bchar",
    "c1\x85char",
    'quote"inside',
    "back\\slash\\",
    '\\"',
    "'single'",
    "]#[x]",
    "\u2028line separator",
    "\u202esafari",
    "tab\there",
    "emoji 😀",
    "",
]


def files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.is_file())


# -- off by default ---------------------------------------------------------------


def test_awareness_is_off_by_default(tmp_path: Path) -> None:
    assert cfg.Config().awareness == AwarenessSettings()
    assert not cfg.Config().awareness.enabled
    assert not cfg.load(tmp_path / "missing.toml").awareness.enabled


def test_a_corrupt_config_leaves_awareness_off(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('[awareness]\nenabled = true\nprivate_apps = ["a"\n')
    assert not cfg.load(path).awareness.enabled


@pytest.mark.parametrize(
    "body",
    [
        'awareness = "on"',
        "awareness = true",
        "[awareness]\nenabled = 1",
        '[awareness]\nenabled = "true"',
        "[awareness]\nenabled = [true]",
        "[awareness.enabled]\nx = 1",
        '[awareness]\nenabled = true\nprivate_apps = "com.zzcanary.app"',
        '[awareness]\nenabled = true\nprivate_apps = ["com.ok.app", 7]',
        '[awareness]\nenabled = true\nprivate_apps = ["has space"]',
        "[awareness]\nenabled = true\nprivate_apps = { a = 1 }",
    ],
)
def test_a_wrong_typed_config_leaves_awareness_off(tmp_path: Path, body: str) -> None:
    path = tmp_path / "c.toml"
    path.write_text(body + "\n")
    assert not cfg.load(path).awareness.enabled


def test_wrong_typed_options_fall_back_to_their_defaults(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text(
        "[awareness]\nenabled = true\ngeneric_names = 1\nmode = 3\n"
        'feedback_store = "yes"\nquiet_apps = "x"\n'
    )
    a = cfg.load(path).awareness
    assert a.enabled  # the private list is clean (absent)
    assert a == AwarenessSettings(enabled=True)


def test_all_settings_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    config = cfg.Config().with_awareness(
        enabled=True,
        generic_names=True,
        private_apps=[CANARY, "org.example.Private-App_2"],
        quiet_apps=["us.zoom.xos"],
        mode=InteractionMode.QUIET,
        feedback_store=True,
    )
    cfg.save(config, path)
    loaded = cfg.load(path)
    assert loaded.awareness == config.awareness
    assert loaded.awareness.private_apps == frozenset({CANARY, "org.example.Private-App_2"})


# -- bundle ids ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "",
        "has space",
        "new\nline",
        "tab\tid",
        "del\x7f",
        "nul\x00",
        'quote"d',
        "back\\slash",
        "com.ünicode",
        "com.app/../x",
        "x" * 256,
        "\ud800",
        None,
        7,
        b"com.bytes",
    ],
)
def test_bundle_ids_outside_the_alphabet_are_refused(value: object) -> None:
    assert not cfg.valid_bundle_id(value)
    assert cfg.bundle_ids([value]) == (frozenset(), 1)


def test_bundle_ids_are_casefold_deduplicated() -> None:
    ids, refused = cfg.bundle_ids(["com.Apple.Safari", "COM.APPLE.SAFARI", "x" * 255, "a-b_c.9"])
    assert refused == 0
    assert ids == frozenset({"com.Apple.Safari", "x" * 255, "a-b_c.9"})
    assert cfg.bundle_ids("com.apple.Safari") == (frozenset(), 1)  # a string, not a list


def test_refused_values_are_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "c.toml"
    path.write_text(
        "[awareness]\n"
        'enabled = "zzcanary-enabled"\n'
        'mode = "zzcanary-mode"\n'
        'private_apps = ["com.zzcanary.app ok", "zzcanary\\n"]\n'
        'quiet_apps = "zzcanary-quiet"\n'
        "[window]\n"
        'mode = "zzcanary-window"\n'
        "x = 'zzcanary-x'\n"
        "y = 1\n"
        "[perception]\n"
        "model_path = 7\n"
        "camera_index = 'zzcanary-index'\n"
    )
    cfg.load(path)
    assert caplog.records  # warnings were given...
    assert "zzcanary" not in caplog.text.casefold()  # ...naming keys, never values


# -- hostile strings -------------------------------------------------------------------


@pytest.mark.parametrize("value", HOSTILE)
def test_any_string_round_trips(tmp_path: Path, value: str) -> None:
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config(perception=cfg.PerceptionSettings(model_path=value)), path)
    assert cfg.load(path).perception.model_path == value
    assert [p.name for p in files(tmp_path)] == ["c.toml"]  # no .corrupt, no .tmp


def test_every_code_point_round_trips() -> None:
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        value = f'a{chr(code)}\\"'
        assert tomllib.loads(f"x = {cfg._toml_string(value)}")["x"] == value


def test_a_lone_surrogate_fails_the_save_and_keeps_the_old_file(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    good = cfg.Config().with_awareness(private_apps=[CANARY])
    cfg.save(good, path)
    before = path.read_bytes()
    bad = cfg.Config(perception=cfg.PerceptionSettings(model_path="x\ud800y"))
    with pytest.raises(ValueError) as err:
        cfg.save(bad, path)
    assert "\ud800" not in str(err.value)
    assert path.read_bytes() == before
    assert [p.name for p in files(tmp_path)] == ["c.toml"]
    assert cfg.load(path).awareness.private_apps == frozenset({CANARY})


def test_hostile_bundle_ids_never_reach_the_file(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    config = cfg.Config().with_awareness(
        private_apps=[*HOSTILE, CANARY, "\ud800"], quiet_apps=[*HOSTILE, CANARY]
    )
    assert config.awareness.private_apps == frozenset({CANARY})
    cfg.save(config, path)
    loaded = cfg.load(path)
    assert loaded.awareness.private_apps == loaded.awareness.quiet_apps == frozenset({CANARY})
    assert [p.name for p in files(tmp_path)] == ["c.toml"]


def test_the_canary_appears_only_in_the_two_lists(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config().with_awareness(private_apps=[CANARY], quiet_apps=[CANARY]), path)
    lines = [ln for ln in path.read_text().splitlines() if CANARY in ln]
    assert lines == [f'private_apps = ["{CANARY}"]', f'quiet_apps = ["{CANARY}"]']


# -- a damaged private list is never saved over ----------------------------------------


def test_surrounding_whitespace_is_trimmed_before_validating(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text(
        '[awareness]\nenabled = true\nprivate_apps = ["com.zzcanary.app ", "\\torg.example.b\\n"]\n'
    )
    loaded = cfg.load(path)
    assert loaded.awareness.enabled and not loaded.private_apps_damaged
    assert loaded.awareness.private_apps == frozenset({CANARY, "org.example.b"})
    assert not cfg.valid_bundle_id(CANARY + " ")  # the stored form has none
    cfg.save(loaded, path)
    assert f'private_apps = ["{CANARY}", "org.example.b"]' in path.read_text()


DAMAGED = (
    "[awareness]\nenabled = true\n"
    'private_apps = ["com.ok.app", "com.zz canary", 7, { a = 1, "b c" = [1.5, inf, -inf] },'
    " 1979-05-27T07:32:00Z, 1979-05-27, true]\n"
)


def test_a_damaged_private_list_keeps_awareness_off_and_survives_every_save(
    tmp_path: Path,
) -> None:
    path = tmp_path / "c.toml"
    path.write_text(DAMAGED)
    loaded = cfg.load(path)
    assert not loaded.awareness.enabled and loaded.private_apps_damaged
    assert loaded.awareness.private_apps == frozenset({"com.ok.app"})
    assert "zz canary" not in repr(loaded)
    on = loaded.with_awareness(enabled=True, generic_names=True)
    assert not on.awareness.enabled and on.awareness.generic_names  # the rest applies
    cfg.save(on.with_awareness(private_apps=[*on.awareness.private_apps, CANARY]), path)
    again = cfg.load(path)
    assert not again.awareness.enabled and again.private_apps_damaged
    assert again.awareness.private_apps == frozenset({"com.ok.app", CANARY})
    raw = tomllib.loads(path.read_text())["awareness"]["private_apps"]
    assert raw[2:] == tomllib.loads(DAMAGED)["awareness"]["private_apps"][1:]
    assert raw[2] == "com.zz canary"


def test_a_private_list_that_is_not_a_list_is_kept_too(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text(f'[awareness]\nenabled = true\nprivate_apps = "{CANARY} "\n')
    loaded = cfg.load(path)
    assert not loaded.awareness.enabled and loaded.private_apps_damaged
    cfg.save(loaded, path)
    # Written back as the one entry of a list: from now on a private app.
    assert cfg.load(path).awareness.private_apps == frozenset({CANARY})


def test_a_list_is_never_cut_to_fit(tmp_path: Path) -> None:
    full = [f"org.example.app{i}" for i in range(cfg.MAX_LISTED_APPS)]
    config = cfg.Config().with_awareness(private_apps=full)
    assert len(config.awareness.private_apps) == cfg.MAX_LISTED_APPS
    with pytest.raises(ValueError):
        config.with_awareness(private_apps=[*full, CANARY])
    with pytest.raises(ValueError):
        config.with_awareness(quiet_apps=[*full, CANARY])
    path = tmp_path / "c.toml"
    path.write_text(f"[awareness]\nenabled = true\nprivate_apps = {[*full, CANARY]!r}\n")
    loaded = cfg.load(path)  # one too many in the file: kept, and awareness stays off
    assert loaded.private_apps_damaged and not loaded.awareness.enabled
    cfg.save(loaded, path)
    assert CANARY in tomllib.loads(path.read_text())["awareness"]["private_apps"]
