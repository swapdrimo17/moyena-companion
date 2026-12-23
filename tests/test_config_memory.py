"""Milestone 2: the [memory] settings in config.toml.

Memory is off unless the file says ``enabled = true`` cleanly; a missing,
corrupt or wrong-typed config leaves it off, and app history likewise needs a
clean ``apps = true``. Any other damaged key reads as its default. The table
holds four switches, four retention periods and the small count behind her
one offer of memory, and nothing else: consent is kept in the memory file,
never here.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from moyena import config as cfg
from moyena.character.movement import Point
from moyena.memory.contract import (
    RETENTION_MAX_DAYS,
    RETENTION_MIN_DAYS,
    Category,
    MemorySettings,
)

SWITCHES = ("enabled", "answers", "activity", "apps")
RETENTIONS = (
    "retain_activity_days",
    "retain_answers_days",
    "retain_summaries_days",
    "retain_history_days",
)
KEYS = (*SWITCHES, *RETENTIONS)
OFFER = "offer_chats"  # how often she was asked for a chat with memory off, up to 3
WRITTEN = {*KEYS, OFFER}

# Values no key of the table accepts, as TOML. (true and 90 are each right
# for one kind of key and wrong for the other; they are tested on their own.)
HOSTILE = [
    "1",
    "0",
    "-1",
    "29",
    "366",
    "-90",
    str(10**30),
    str(-(10**30)),
    "0x7fffffffffffffff",
    "90.0",
    "1.0",
    "1e3",
    "inf",
    "-inf",
    "nan",
    '"true"',
    '"zzcanary"',
    '"90"',
    '""',
    "[true]",
    "[90]",
    "[]",
    "{ enabled = true }",
    "{ zzcanary = { enabled = true, apps = true } }",
    "1979-05-27",
    "1979-05-27T07:32:00Z",
]


def files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.is_file())


def load_text(tmp_path: Path, text: str) -> cfg.Config:
    path = tmp_path / "c.toml"
    path.write_text(text)
    return cfg.load(path)


# -- off by default ---------------------------------------------------------------


def test_memory_is_off_by_default(tmp_path: Path) -> None:
    m = cfg.Config().memory
    assert m == MemorySettings()
    assert (m.enabled, m.answers, m.activity, m.apps) == (False, True, True, False)
    assert (
        m.retain_activity_days,
        m.retain_answers_days,
        m.retain_summaries_days,
        m.retain_history_days,
    ) == (90, 180, 365, 365)
    assert not any(m.allows(category) for category in Category)
    assert cfg.load(tmp_path / "missing.toml").memory == MemorySettings()
    assert files(tmp_path) == []  # loading creates nothing


def test_a_config_without_the_table_has_memory_off(tmp_path: Path) -> None:
    loaded = load_text(tmp_path, "[window]\nheight = 200\n\n[awareness]\nenabled = true\n")
    assert loaded.memory == MemorySettings()
    assert loaded.height == 200 and loaded.awareness.enabled


def test_a_corrupt_config_leaves_memory_off(tmp_path: Path) -> None:
    loaded = load_text(tmp_path, "[memory]\nenabled = true\napps = true\nanswers = [\n")
    assert loaded.memory == MemorySettings()


@pytest.mark.parametrize(
    "body",
    [
        'memory = "on"',
        "memory = true",
        "memory = 1",
        "memory = [true]",
        "memory = [{ enabled = true, apps = true }]",
        "[[memory]]\nenabled = true\napps = true",
        "[memory]\nenabled = 1",
        '[memory]\nenabled = "true"',
        "[memory]\nenabled = [true]",
        "[memory]\nenabled = { enabled = true }",
        "[memory.enabled]\nenabled = true",
        "[memory]\nEnabled = true",
        "[memory]\nenable = true\non = true",
        "[memory.memory]\nenabled = true",
        "[awareness]\nenabled = true\n[awareness.memory]\nenabled = true",
        "enabled = true\napps = true",
    ],
)
def test_a_wrong_typed_config_leaves_memory_off(tmp_path: Path, body: str) -> None:
    m = load_text(tmp_path, body + "\n").memory
    assert m.enabled is False and m.apps is False


# -- one damaged key --------------------------------------------------------------


@pytest.mark.parametrize("value", [*HOSTILE, "90"])
def test_a_damaged_enabled_leaves_memory_off(tmp_path: Path, value: str) -> None:
    m = load_text(tmp_path, f"[memory]\nenabled = {value}\napps = true\nanswers = false\n").memory
    assert m.enabled is False
    assert not any(m.allows(category) for category in Category)
    assert m.apps is True and m.answers is False  # the clean keys are read as written


@pytest.mark.parametrize("value", [*HOSTILE, "90"])
def test_a_damaged_apps_leaves_app_history_off(tmp_path: Path, value: str) -> None:
    m = load_text(tmp_path, f"[memory]\nenabled = true\napps = {value}\n").memory
    assert m.apps is False and not m.allows(Category.APPS)
    assert m == MemorySettings(enabled=True)  # the clean key is read as written


@pytest.mark.parametrize("key", ["answers", "activity"])
@pytest.mark.parametrize("value", [*HOSTILE, "90"])
def test_a_damaged_switch_reads_as_its_default(tmp_path: Path, key: str, value: str) -> None:
    m = load_text(tmp_path, f"[memory]\n{key} = {value}\n").memory
    assert m == MemorySettings()


@pytest.mark.parametrize("key", RETENTIONS)
@pytest.mark.parametrize("value", [*HOSTILE, "true", "false"])
def test_a_damaged_retention_reads_as_its_default(tmp_path: Path, key: str, value: str) -> None:
    others = {k: 31 + i for i, k in enumerate(RETENTIONS) if k != key}
    body = "".join(f"{k} = {v}\n" for k, v in others.items())
    m = load_text(tmp_path, f"[memory]\n{key} = {value}\n{body}").memory
    assert getattr(m, key) == getattr(MemorySettings(), key)
    assert {k: getattr(m, k) for k in others} == others  # the clean keys are read as written
    assert not m.enabled and not m.apps


@pytest.mark.parametrize("key", RETENTIONS)
def test_retention_is_30_to_365_days(tmp_path: Path, key: str) -> None:
    default = getattr(MemorySettings(), key)
    for days in (RETENTION_MIN_DAYS, RETENTION_MAX_DAYS):
        assert getattr(load_text(tmp_path, f"[memory]\n{key} = {days}\n").memory, key) == days
    for days in (RETENTION_MIN_DAYS - 1, RETENTION_MAX_DAYS + 1, 0, -30):
        assert getattr(load_text(tmp_path, f"[memory]\n{key} = {days}\n").memory, key) == default
    assert (RETENTION_MIN_DAYS, RETENTION_MAX_DAYS) == (30, 365)


def test_every_key_damaged_at_once_reads_as_the_defaults(tmp_path: Path) -> None:
    for value in HOSTILE:
        body = "".join(f"{key} = {value}\n" for key in KEYS)
        assert load_text(tmp_path, "[memory]\n" + body).memory == MemorySettings()
    assert [p.name for p in files(tmp_path)] == ["c.toml"]  # never the .corrupt fallback


def test_a_number_too_long_to_read_leaves_memory_off(tmp_path: Path) -> None:
    # Past Python's limit for reading an integer: the whole file is unreadable.
    loaded = load_text(tmp_path, f"[memory]\nenabled = true\nretain_activity_days = {'9' * 5000}\n")
    assert loaded == cfg.Config()


def test_unknown_keys_are_ignored(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "c.toml"
    path.write_text(
        "[memory]\nenabled = true\nretain_answers_days = 45\n"
        'consent = true\nconsent_version = 3\nzzcanary = "zzcanary"\n'
        "retain_everything_days = 9999\nprivate = [1, 2]\n"
        "[memory.extra]\nenabled = true\napps = true\n"
    )
    loaded = cfg.load(path)
    assert loaded.memory == MemorySettings(enabled=True, retain_answers_days=45)
    assert not caplog.records  # nothing to warn about
    cfg.save(loaded, path)
    assert set(tomllib.loads(path.read_text())["memory"]) == WRITTEN  # and not written back


def test_damaged_values_are_noted_by_key_and_never_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    load_text(
        tmp_path,
        "[memory]\n"
        'enabled = "zzcanary-enabled"\n'
        'answers = ["zzcanary-answers"]\n'
        'activity = { zzcanary = "zzcanary-activity" }\n'
        'apps = "zzcanary-apps"\n'
        'retain_activity_days = "zzcanary-days"\n'
        "retain_answers_days = 77777\n"
        "retain_summaries_days = 88.125\n"
        "retain_history_days = true\n",
    )
    assert len(caplog.records) == len(KEYS)  # one warning for each damaged key...
    for key in KEYS:
        assert f"memory.{key}" in caplog.text  # ...naming the key and its table...
    for value in ("zzcanary", "77777", "88.125"):
        assert value not in caplog.text.casefold()  # ...never the value


def test_a_clean_table_is_read_without_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config().with_memory(enabled=True, apps=True, retain_history_days=30), path)
    cfg.load(path)
    assert not caplog.records


# -- round trip -------------------------------------------------------------------


def test_all_settings_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    config = cfg.Config().with_memory(
        enabled=True,
        answers=False,
        activity=False,
        apps=True,
        retain_activity_days=30,
        retain_answers_days=31,
        retain_summaries_days=364,
        retain_history_days=200,
    )
    cfg.save(config, path)
    loaded = cfg.load(path)
    assert loaded.memory == config.memory
    assert loaded == config
    assert [p.name for p in files(tmp_path)] == ["c.toml"]


@pytest.mark.parametrize("key", SWITCHES)
@pytest.mark.parametrize("value", [True, False])
def test_each_switch_round_trips_on_its_own(tmp_path: Path, key: str, value: bool) -> None:
    path = tmp_path / "c.toml"
    config = cfg.Config().with_memory(**{key: value})
    cfg.save(config, path)
    loaded = cfg.load(path)
    assert getattr(loaded.memory, key) is value
    assert loaded == config
    # One switch moves nothing else.
    assert loaded.memory == MemorySettings(**{key: value})


@pytest.mark.parametrize("key", RETENTIONS)
def test_every_valid_retention_round_trips(tmp_path: Path, key: str) -> None:
    path = tmp_path / "c.toml"
    for days in range(RETENTION_MIN_DAYS, RETENTION_MAX_DAYS + 1):
        config = cfg.Config().with_memory(**{key: days})
        cfg.save(config, path)
        assert cfg.load(path) == config
        assert getattr(cfg.load(path).memory, key) == days


def test_memory_round_trips_beside_every_other_table(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    config = (
        cfg.Config(height=200, awareness_explained=True)
        .with_companion(quiet_mode=True)
        .with_awareness(enabled=True, private_apps=["com.zzcanary.app"])
        .with_memory(enabled=True, apps=True, retain_activity_days=45)
    )
    cfg.save(config, path)
    assert cfg.load(path) == config
    # Changing memory changes nothing else, and the other way round.
    assert replace(cfg.load(path), memory=MemorySettings()) == config.with_memory(
        enabled=False, apps=False, retain_activity_days=90
    )
    assert config.with_awareness(enabled=False).memory == config.memory
    assert config.with_memory(enabled=False).awareness == config.awareness


def test_a_retention_out_of_range_cannot_be_set() -> None:
    for days in (RETENTION_MIN_DAYS - 1, RETENTION_MAX_DAYS + 1, 0, -1, 10**30):
        for key in RETENTIONS:
            with pytest.raises(ValueError):
                cfg.Config().with_memory(**{key: days})


# -- what the file holds ----------------------------------------------------------


def memory_section(text: str) -> list[str]:
    return text.split("[memory]\n")[1].split("\n[", maxsplit=1)[0].splitlines()


def test_the_table_is_written_with_its_defaults() -> None:
    table = tomllib.loads(cfg.to_toml(cfg.Config()))["memory"]
    assert table == {
        "enabled": False,
        "answers": True,
        "activity": True,
        "apps": False,
        "retain_activity_days": 90,
        "retain_answers_days": 180,
        "retain_summaries_days": 365,
        "retain_history_days": 365,
        "offer_chats": 0,
    }


def test_the_file_says_memory_is_off_until_turned_on_and_where_consent_is() -> None:
    text = cfg.to_toml(cfg.Config())
    assert text.count("[memory]") == 1
    comments = " ".join(
        line.lstrip("# ") for line in memory_section(text) if line.startswith("#")
    ).casefold()
    assert "off unless you turn it on" in comments
    assert "consent is kept in the memory file, not in this file" in comments


def test_the_written_table_holds_these_keys_and_nothing_else(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    config = cfg.Config().with_memory(enabled=True, apps=True, retain_answers_days=45)
    cfg.save(config, path)
    text = path.read_text()
    assert set(tomllib.loads(text)["memory"]) == WRITTEN
    # Every line of the section is a comment or one of the nine keys, each
    # once, each a bare true/false or a whole number.
    written: dict[str, str] = {}
    for line in memory_section(text):
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition(" = ")
        assert key in WRITTEN and key not in written
        written[key] = value
    assert set(written) == WRITTEN
    assert all(written[key] in ("true", "false") for key in SWITCHES)
    assert all(written[key].isascii() and written[key].isdigit() for key in RETENTIONS)
    # The memory table is the last thing in the file.
    assert text.endswith(memory_section(text)[-1] + "\n")


def test_nothing_of_memory_is_written_outside_its_table() -> None:
    quiet = tomllib.loads(cfg.to_toml(cfg.Config()))
    loud = tomllib.loads(
        cfg.to_toml(cfg.Config().with_memory(enabled=True, apps=True, retain_history_days=30))
    )
    assert quiet.pop("memory") != loud.pop("memory")
    assert quiet == loud
    assert "consent" not in {key for table in loud.values() for key in table}


# -- a config from an older version -----------------------------------------------


def older_toml(config: cfg.Config) -> str:
    """The file as a version before Milestone 2 wrote it: no [memory] table."""
    text = cfg.to_toml(config)
    head, _, _ = text.partition("[memory]\n")
    assert "memory" not in tomllib.loads(head)
    return head


def test_an_older_config_loads_unchanged_and_gains_the_table_on_save(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    before = (
        cfg.Config(height=200, awareness_explained=True)
        .with_position(Point(12, 34))
        .with_companion(check_ins="fewer", break_reminder_minutes=90)
        .with_character(calm_mode=True)
        .with_movement(mode="explore")
        .with_awareness(enabled=True, private_apps=["com.zzcanary.app"], quiet_apps=["us.zoom.xos"])
    )
    path.write_text(older_toml(before))
    loaded = cfg.load(path)
    assert loaded == before  # every older setting as it was, memory off
    assert loaded.memory == MemorySettings()
    cfg.save(loaded, path)
    assert tomllib.loads(path.read_text())["memory"]["enabled"] is False
    assert cfg.load(path) == before
    assert [p.name for p in files(tmp_path)] == ["c.toml"]
    # Apart from the new table the file is the one the older version wrote.
    assert older_toml(cfg.load(path)) == older_toml(before)


def test_a_damaged_private_list_still_survives_a_save_with_the_new_table(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('[awareness]\nenabled = true\nprivate_apps = ["com.ok.app", "zz canary", 7]\n')
    loaded = cfg.load(path)
    assert loaded.private_apps_damaged and loaded.memory == MemorySettings()
    cfg.save(loaded.with_memory(enabled=True), path)
    again = cfg.load(path)
    assert again.private_apps_damaged and not again.awareness.enabled
    assert again.memory == MemorySettings(enabled=True)
    assert tomllib.loads(path.read_text())["awareness"]["private_apps"][1:] == ["zz canary", 7]


# -- where memory lives -----------------------------------------------------------


def test_memory_lives_in_a_folder_beside_the_config_file(tmp_path: Path) -> None:
    assert cfg.memory_dir(tmp_path / "config.toml") == tmp_path / "memory"
    assert cfg.memory_dir(tmp_path / "profile" / "other name.toml") == tmp_path / "profile/memory"
    assert cfg.memory_dir(Path("config.toml")) == Path("memory")
    assert list(tmp_path.iterdir()) == []  # only a path: nothing is created


def test_an_overridden_config_path_moves_memory_with_it_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(cfg.CONFIG_ENV, raising=False)
    usual = cfg.default_config_path()
    data, model = cfg.default_data_dir(), cfg.default_model_path()
    assert cfg.memory_dir(usual) == usual.parent / "memory"
    monkeypatch.setenv(cfg.CONFIG_ENV, str(tmp_path / "profile" / "c.toml"))
    assert cfg.memory_dir(cfg.default_config_path()) == tmp_path / "profile" / "memory"
    assert (cfg.default_data_dir(), cfg.default_model_path()) == (data, model)
    path = cfg.default_config_path()
    cfg.save(cfg.Config().with_memory(enabled=True, apps=True), path)
    assert cfg.load(path).memory.enabled
    # Saving and loading a config with memory on writes the config and nothing more.
    assert [p.name for p in (tmp_path / "profile").iterdir()] == ["c.toml"]


# -- with memory off nothing new is loaded -----------------------------------------


def test_reading_the_settings_loads_neither_sqlite_nor_qt(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    cfg.save(cfg.Config().with_memory(enabled=True, apps=True), path)
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from moyena import config as cfg\n"
        "c = cfg.load(Path(sys.argv[1]))\n"
        "assert c.memory.enabled and cfg.memory_dir(Path(sys.argv[1])).name == 'memory'\n"
        "cfg.save(c, Path(sys.argv[1]))\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in "
        "('sqlite3', '_sqlite3', 'PySide6', 'shiboken6'))\n"
        "assert not bad, bad\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(path)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_the_settings_are_the_contract_type() -> None:
    fields: dict[str, Any] = cfg.Config.__dataclass_fields__
    assert fields["memory"].default_factory is MemorySettings
    assert isinstance(cfg.Config().memory, MemorySettings)
    assert tuple(MemorySettings.__dataclass_fields__) == KEYS


# -- the count behind her one offer -----------------------------------------------------


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_the_count_of_conversations_survives_a_restart(tmp_path: Path, count: int) -> None:
    path = tmp_path / "c.toml"
    cfg.save(replace(cfg.Config(), memory_offer_chats=count), path)
    assert cfg.load(path).memory_offer_chats == count


@pytest.mark.parametrize("value", ["-1", "4", "true", '"2"', "1.5", "[1]", "nan"])
def test_a_damaged_count_never_makes_her_ask(tmp_path: Path, value: str) -> None:
    loaded = load_text(tmp_path, f"[memory]\noffer_chats = {value}\n")
    assert loaded.memory_offer_chats == cfg.MEMORY_OFFER_AT
    assert loaded.memory == MemorySettings()


def test_who_has_memory_on_is_never_offered_it() -> None:
    """Also when they turn it off later: an older file has no count."""
    assert cfg.from_dict({"memory": {"enabled": True}}).memory_offer_chats == 3
    assert cfg.from_dict({"memory": {"enabled": False}}).memory_offer_chats == 0
