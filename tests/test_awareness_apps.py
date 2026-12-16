"""The app sensor reads the front app only with App Awareness on, and keeps
names and bundle ids out of logs, reprs and exceptions."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Callable

import pytest

from moyena import config
from moyena.awareness import apps
from moyena.awareness.apps import (
    OWN_BUNDLE_ID,
    MacAppSensor,
    NullAppSensor,
    create_app_sensor,
)
from moyena.awareness.categories import category_for
from moyena.awareness.model import (
    BLANK_FILLERS,
    DISPLAY_NAME_MAX,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    sanitize_display_name,
)

CANARY_NAME = "ZZCANARY App"
CANARY_ID = "com.zzcanary.app"
OWN_PID = 4242
OTHER_PID = 777

WS_CLASS, WS, FRONT, ID_STRING, NAME_STRING = 0x10, 0x20, 0x30, 0x40, 0x50
IDENTITY_SELECTORS = (b"bundleIdentifier", b"localizedName")

ON = AwarenessSettings(enabled=True)
OFF = AwarenessSettings(enabled=False)
SWITCH, POLL = ForegroundSource.SWITCH, ForegroundSource.POLL


class FakeRuntime:
    """A fake Objective-C layer for one frontmost app.

    It may only be used while ``allowed()`` is true (App Awareness on): any
    call otherwise is recorded as a violation and raises.
    """

    def __init__(
        self,
        bundle_id: str | None = CANARY_ID,
        name: str | None = CANARY_NAME,
        pid: int = OTHER_PID,
    ) -> None:
        self.bundle_id = bundle_id
        self.name = name
        self.pid = pid
        self.front: int | None = FRONT
        self.calls: list[bytes] = []
        self.violations: list[bytes] = []
        self.allowed: Callable[[], bool] = lambda: True
        self.fail_on: bytes | None = None

    def _call(self, what: bytes) -> None:
        self.calls.append(what)
        if not self.allowed():
            self.violations.append(what)
            raise AssertionError("runtime used while App Awareness is off")
        if what == self.fail_on:
            raise OSError("the app went away")

    def class_named(self, name: bytes) -> int | None:
        self._call(b"class " + name)
        return WS_CLASS if name == b"NSWorkspace" else None

    def send_object(self, receiver: int, selector: bytes) -> int | None:
        self._call(selector)
        if (receiver, selector) == (WS_CLASS, b"sharedWorkspace"):
            return WS
        if (receiver, selector) == (WS, b"frontmostApplication"):
            return self.front
        if (receiver, selector) == (FRONT, b"bundleIdentifier"):
            return ID_STRING if self.bundle_id is not None else None
        if (receiver, selector) == (FRONT, b"localizedName"):
            return NAME_STRING if self.name is not None else None
        raise AssertionError(f"unexpected message {selector!r}")

    def send_int(self, receiver: int, selector: bytes) -> int:
        self._call(selector)
        assert (receiver, selector) == (FRONT, b"processIdentifier")
        return self.pid

    def string(self, ns_string: int | None) -> str | None:
        self._call(b"string")
        if ns_string == ID_STRING:
            return self.bundle_id
        if ns_string == NAME_STRING:
            return self.name
        return None

    @property
    def identity_reads(self) -> list[bytes]:
        return [c for c in self.calls if c in IDENTITY_SELECTORS]


def make(runtime: FakeRuntime | None = None) -> tuple[MacAppSensor, FakeRuntime]:
    rt = runtime or FakeRuntime()
    sensor = MacAppSensor(rt, own_pid=OWN_PID)
    rt.allowed = lambda: sensor.enabled
    return sensor, rt


def read_app(sensor: MacAppSensor, at: float = 1.0) -> AppIdentity | None:
    obs = sensor.read(at, SWITCH)
    assert obs is not None
    return obs.app


# -- nothing is read while App Awareness is off ---------------------------------


def test_at_start_nothing_is_read() -> None:
    sensor, rt = make()
    assert not sensor.enabled
    assert sensor.read(1.0, POLL) is None
    assert rt.calls == [] and rt.violations == []


def test_100_switches_while_off_read_nothing() -> None:
    sensor, rt = make()
    for i in range(100):
        assert sensor.read(float(i), SWITCH) is None
    assert rt.calls == [] and rt.violations == []


def test_on_then_off_stops_reading_at_once() -> None:
    sensor, rt = make()
    sensor.set_settings(ON)
    assert read_app(sensor) is not None
    reads = len(rt.calls)
    sensor.set_settings(OFF)
    for i in range(100):
        assert sensor.read(float(i), SWITCH) is None
        assert sensor.read(float(i), POLL) is None
    assert len(rt.calls) == reads
    assert rt.violations == []


def test_settings_with_private_apps_but_off_still_read_nothing() -> None:
    sensor, rt = make()
    sensor.set_settings(AwarenessSettings(enabled=False, private_apps=frozenset({CANARY_ID})))
    assert sensor.read(1.0, SWITCH) is None
    assert rt.calls == []


# -- reading --------------------------------------------------------------------


def test_reads_identity_category_and_keeps_time_and_source() -> None:
    sensor, _ = make(FakeRuntime("com.apple.Safari", "Safari"))
    sensor.set_settings(ON)
    obs = sensor.read(12.5, POLL)
    assert obs == ForegroundObservation(
        12.5, AppIdentity("com.apple.Safari", "Safari", AppCategory.BROWSER), POLL
    )


def test_moyena_itself_is_skipped_by_pid() -> None:
    sensor, rt = make(FakeRuntime(pid=OWN_PID))
    sensor.set_settings(ON)
    assert sensor.read(1.0, SWITCH) is None
    assert rt.identity_reads == []


@pytest.mark.parametrize(
    "bundle_id",
    [OWN_BUNDLE_ID, OWN_BUNDLE_ID.upper(), OWN_BUNDLE_ID + ".perception", f" {OWN_BUNDLE_ID} "],
)
def test_moyena_itself_is_skipped_by_bundle_id(bundle_id: str) -> None:
    sensor, rt = make(FakeRuntime(bundle_id=bundle_id))
    sensor.set_settings(ON)
    assert sensor.read(1.0, SWITCH) is None
    assert b"localizedName" not in rt.calls


def test_a_lookalike_bundle_id_is_not_moyena() -> None:
    sensor, _ = make(FakeRuntime(bundle_id=OWN_BUNDLE_ID + "-fake"))
    sensor.set_settings(ON)
    assert read_app(sensor) is not None


@pytest.mark.parametrize(
    "bundle_id",
    [
        "com.apple.loginwindow",
        "COM.APPLE.LOGINWINDOW",
        "com.apple.ScreenSaver.Engine",
        "com.apple.ScreenSaver.Engine.legacyScreenSaver",
        "com.apple.screensaver",
    ],
)
def test_the_login_window_and_screen_saver_are_not_apps(bundle_id: str) -> None:
    # They come to the front around a lock, sometimes a tick before the lock is
    # seen: reported like Moyena itself, so no stint starts, ends or is named.
    sensor, rt = make(FakeRuntime(bundle_id=bundle_id, name="loginwindow"))
    sensor.set_settings(ON)
    assert sensor.read(1.0, SWITCH) is None
    assert sensor.read(2.0, POLL) is None
    assert b"localizedName" not in rt.calls


@pytest.mark.parametrize("bundle_id", ["com.apple.loginwindowhelper", "com.example.screensaver"])
def test_lookalikes_of_the_login_window_are_apps(bundle_id: str) -> None:
    sensor, _ = make(FakeRuntime(bundle_id=bundle_id))
    sensor.set_settings(ON)
    assert read_app(sensor) is not None


@pytest.mark.parametrize(
    "bundle_id",
    ["com.zz canary.app", "com.zzcanary.app\tx", "com.café.app", "com/zzcanary/app", "a" * 256],
)
def test_an_identifier_the_config_cannot_store_is_unknown(bundle_id: str) -> None:
    # Every app Moyena can name must be one the user can make private.
    sensor, rt = make(FakeRuntime(bundle_id=bundle_id))
    sensor.set_settings(ON)
    assert sensor.read(3.0, SWITCH) == ForegroundObservation(3.0, None, SWITCH)
    assert b"localizedName" not in rt.calls


@pytest.mark.parametrize(
    "bundle_id",
    [
        CANARY_ID,
        " com.zzcanary.app ",
        "com.zz canary.app",
        "com.café.app",
        "com.x_y-z.App2",
        "a" * 255,
        "a" * 256,
        "com.x;rm",
        "com.x\u200b",
        "-",
    ],
)
def test_any_app_the_sensor_names_can_be_made_private(bundle_id: str) -> None:
    sensor, _ = make(FakeRuntime(bundle_id=bundle_id))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert (found is not None) == config.valid_bundle_id(bundle_id.strip())
    if found is not None:
        listed = config.bundle_ids([found.bundle_id])
        assert listed == (frozenset({found.bundle_id}), 0)
        sensor.set_settings(AwarenessSettings(enabled=True, private_apps=listed[0]))
        assert read_app(sensor) is PRIVATE_APP


@pytest.mark.parametrize("listed", [CANARY_ID, CANARY_ID.upper(), " Com.ZZCanary.App "])
def test_private_app_is_private_and_its_name_is_never_read(listed: str) -> None:
    sensor, rt = make()
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({listed})))
    assert read_app(sensor) is PRIVATE_APP
    assert b"localizedName" not in rt.calls


def test_private_app_compare_ignores_the_apps_own_case() -> None:
    sensor, _ = make(FakeRuntime(bundle_id="COM.ZZCANARY.APP"))
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({CANARY_ID})))
    assert read_app(sensor) is PRIVATE_APP


def test_an_app_made_private_later_is_private_from_the_next_read() -> None:
    sensor, rt = make()
    sensor.set_settings(ON)
    first = read_app(sensor)
    assert first is not None and not first.is_private
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({CANARY_ID})))
    names_before = rt.calls.count(b"localizedName")
    assert read_app(sensor) is PRIVATE_APP
    assert rt.calls.count(b"localizedName") == names_before


@pytest.mark.parametrize("bundle_id", [None, "", "   ", "a" * 300, "com.x\ny"])
def test_missing_or_unusable_identifier_is_unknown(bundle_id: str | None) -> None:
    sensor, rt = make(FakeRuntime(bundle_id=bundle_id))
    sensor.set_settings(ON)
    obs = sensor.read(3.0, SWITCH)
    assert obs == ForegroundObservation(3.0, None, SWITCH)
    assert b"localizedName" not in rt.calls


def test_no_frontmost_app_is_unknown() -> None:
    rt = FakeRuntime()
    rt.front = None
    sensor, _ = make(rt)
    sensor.set_settings(ON)
    assert read_app(sensor) is None
    assert rt.identity_reads == []


def test_identifier_case_differences_keep_the_category() -> None:
    sensor, _ = make(FakeRuntime(bundle_id="US.ZOOM.XOS", name="zoom.us"))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None and found.category is AppCategory.MEETING
    assert found.bundle_id == "US.ZOOM.XOS"


def test_app_quitting_mid_read_without_a_name_keeps_the_app() -> None:
    sensor, _ = make(FakeRuntime(name=None))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None and found.display_name == "" and found.bundle_id == CANARY_ID


@pytest.mark.parametrize(
    "fail_on", [b"processIdentifier", b"bundleIdentifier", b"localizedName", b"string"]
)
def test_app_quitting_mid_read_is_unknown_and_logs_no_identity(
    fail_on: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    rt = FakeRuntime()
    rt.fail_on = fail_on
    sensor, _ = make(rt)
    sensor.set_settings(ON)
    assert sensor.read(5.0, SWITCH) == ForegroundObservation(5.0, None, SWITCH)
    assert "Could not read the front app" in caplog.text
    assert "zzcanary" not in caplog.text.casefold()


def test_without_a_runtime_the_app_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apps, "_ctypes_runtime", lambda: None)
    sensor = MacAppSensor(own_pid=OWN_PID)
    assert sensor.read(1.0, SWITCH) is None  # off: not even the runtime is loaded
    sensor.set_settings(ON)
    assert sensor.read(1.0, SWITCH) == ForegroundObservation(1.0, None, SWITCH)


def test_the_runtime_is_loaded_only_once_awareness_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[int] = []
    rt = FakeRuntime()

    def load() -> FakeRuntime:
        loads.append(1)
        return rt

    monkeypatch.setattr(apps, "_ctypes_runtime", load)
    sensor = MacAppSensor(own_pid=OWN_PID)
    for i in range(10):
        sensor.read(float(i), SWITCH)
    assert loads == []
    sensor.set_settings(ON)
    sensor.read(1.0, SWITCH)
    sensor.read(2.0, SWITCH)
    assert loads == [1]


def test_real_runtime_off_macos_or_without_objc_is_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(apps, "IS_MACOS", False)
    assert apps._ctypes_runtime() is None
    monkeypatch.setattr(apps, "IS_MACOS", True)
    monkeypatch.setattr("moyena.ui.macos._objc", lambda: None)
    assert apps._ctypes_runtime() is None
    assert "App awareness unavailable" in caplog.text


def test_null_sensor_and_factory_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    null = NullAppSensor()
    null.set_settings(ON)
    assert null.read(1.0, SWITCH) is None
    monkeypatch.setattr(apps, "IS_MACOS", False)
    assert isinstance(create_app_sensor(), NullAppSensor)
    monkeypatch.setattr(apps, "IS_MACOS", True)
    assert isinstance(create_app_sensor(), MacAppSensor)


# -- hostile names ----------------------------------------------------------------

HOSTILE_NAMES: list[str | None] = [
    "",
    None,
    "   \t ",
    "\u200b",
    "\u200b\u200b\u200b",
    "Line\nBreak",
    "Carriage\rReturn",
    "Nul\x00Byte",
    "Esc\x1b[31mRed",
    "Del\x7f",
    "Line\u2028Separator",
    "Para\u2029Separator",
    "\u202eSafari",
    "\u2066Unclosed isolate",
    "Mark\u200fRTL",
    "Soft\u00adHyphen",
    "\ufeffBOM",
    "Tag\U000e0041",
    "a" + "\u0301" * 200,
    "\u0301" * 200,
    "Lone\ud800Surrogate",
    "x" * 10_000,
    "\U0001f600" * 300,
    "{minutes}",
    "{0}",
    "{",
    "%s",
    "%(name)s",
    "<b>x</b>",
    "&Quit",
    "\"Quoted\" 'App'",
    "Back\\slash\\\\",
    "`tick`",
    "C1\x85\x9bcontrol",
    "Wide\u3000space",
    "Tab\tbed",
    "Vertical\x0bTab\x0cFeed",
    "Next\x85Line",
    "\u3164",
    "\u115f\u1160",
    "\uffa0\uffa0",
    "\u2800\u2800\u2800",
    "\u17b4\u17b5",
    "\u034f\u180b",
    "\u3164Hidden\u2800Filler\uffa0",
]


def _assert_plain_line(text: str) -> None:
    assert isinstance(text, str)
    assert len(text) <= DISPLAY_NAME_MAX
    assert text == text.strip()
    assert "  " not in text
    for ch in text:
        cat = unicodedata.category(ch)
        assert cat not in {"Cc", "Cf", "Co", "Cs", "Zl", "Zp"}, repr(ch)
        assert ch not in '{}<>\\`"\n\r\t'
        assert ch not in BLANK_FILLERS, repr(ch)
    run = 0
    for ch in text:
        run = run + 1 if unicodedata.category(ch).startswith("M") else 0
        assert run <= 3


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_hostile_names_become_one_bounded_plain_line(name: str | None) -> None:
    _assert_plain_line(sanitize_display_name(name))
    sensor, _ = make(FakeRuntime(name=name))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None
    _assert_plain_line(found.display_name)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        (None, ""),
        ("   ", ""),
        ("\u200b", ""),
        ("Line\nBreak", "Line Break"),
        ("Carriage\r\nReturn", "Carriage Return"),
        ("Tab\tbed", "Tab bed"),
        ("Next\x85Line", "Next Line"),
        ("Para\u2029Separator", "Para Separator"),
        ("Nul\x00Byte", "NulByte"),
        ("\u3164", ""),
        ("\u115f\u1160\uffa0\u2800", ""),
        ("\u3164 \u2800 \u17b4", ""),
        ("Hangul\u3164Filler", "Hangul Filler"),
        ("\u2800Braille\u2800", "Braille"),
        ("Line\u2028Separator", "Line Separator"),
        ("\u202eSafari", "Safari"),
        ("\u2066Unclosed", "Unclosed"),
        ("Soft\u00adHyphen", "SoftHyphen"),
        ("\ufeffBOM", "BOM"),
        ("Tag\U000e0041", "Tag"),
        ("Lone\ud800", "Lone"),
        ("{minutes}", "minutes"),
        ("{0}", "0"),
        ("{", ""),
        ("%s", "%s"),
        ("<b>x</b>", "bx/b"),
        ("&Quit", "&Quit"),
        ("Ti\u1ebfng Vi\u1ec7t", "Ti\u1ebfng Vi\u1ec7t"),
        ("e\u0301", "\u00e9"),
        ("a" + "\u0301" * 200, "\u00e1" + "\u0301" * 3),
        ("\u0301" * 200, ""),
        ("x \u0301y", "x y"),
        ("x" * 10_000, "x" * (DISPLAY_NAME_MAX - 1) + "\u2026"),
    ],
)
def test_sanitize_examples(raw: str | None, expected: str) -> None:
    assert sanitize_display_name(raw) == expected


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_sanitizing_twice_changes_nothing(name: str | None) -> None:
    once = sanitize_display_name(name)
    assert sanitize_display_name(once) == once


@pytest.mark.parametrize(
    "blank", ["\u3164", "\u115f", "\u1160", "\uffa0", "\u2800", "\u3164 \u2800"]
)
def test_a_name_that_draws_blank_is_no_name(blank: str) -> None:
    assert sanitize_display_name(blank) == ""
    sensor, _ = make(FakeRuntime(name=blank))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None and found.display_name == ""  # generic wording, not a blank


# -- the identity contract ----------------------------------------------------------


def test_only_private_app_may_be_private() -> None:
    assert PRIVATE_APP.is_private
    for bundle_id, name, category in [
        (CANARY_ID, CANARY_NAME, AppCategory.OTHER),
        (CANARY_ID, "", AppCategory.OTHER),
        ("", CANARY_NAME, AppCategory.OTHER),
        ("", "", AppCategory.CODE),
    ]:
        with pytest.raises(ValueError) as caught:
            AppIdentity(bundle_id, name, category, is_private=True)
        assert "zzcanary" not in str(caught.value).casefold()
    assert AppIdentity("", "", AppCategory.OTHER, True) == PRIVATE_APP


@pytest.mark.parametrize("raw", ["Line\nBreak", " padded ", "\u202eSafari", "{x}", "x" * 40])
def test_an_unsanitised_name_is_refused_and_create_sanitises(raw: str) -> None:
    with pytest.raises(ValueError) as caught:
        AppIdentity(CANARY_ID, raw, AppCategory.OTHER)
    assert raw not in str(caught.value)
    app = AppIdentity.create(CANARY_ID, raw, AppCategory.OTHER)
    assert app.display_name == sanitize_display_name(raw)
    assert app.bundle_id == CANARY_ID and not app.is_private
    assert AppIdentity.create(CANARY_ID, None, AppCategory.CODE).display_name == ""


def test_the_sensor_builds_identities_through_create(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[str | None] = []
    real = AppIdentity.create.__func__  # type: ignore[attr-defined]

    def spy(
        cls: type[AppIdentity], bundle_id: str, raw: str | None, cat: AppCategory
    ) -> AppIdentity:
        made.append(raw)
        return real(cls, bundle_id, raw, cat)  # type: ignore[no-any-return]

    monkeypatch.setattr(AppIdentity, "create", classmethod(spy))
    sensor, _ = make(FakeRuntime(name="Line\nBreak"))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert made == ["Line\nBreak"]
    assert found is not None and found.display_name == "Line Break"


def test_settings_repr_hides_the_app_lists() -> None:
    settings = AwarenessSettings(
        enabled=True,
        private_apps=frozenset({CANARY_ID}),
        quiet_apps=frozenset({"com.zzcanary.quiet", "com.zzcanary.other"}),
    )
    for text in (repr(settings), str(settings), f"{settings!r}"):
        assert "zzcanary" not in text.casefold()
        assert "private_apps=<1 hidden>" in text and "quiet_apps=<2 hidden>" in text
        assert "enabled=True" in text


def test_names_with_marks_and_emoji_are_cut_at_the_limit() -> None:
    assert len(sanitize_display_name("\U0001f600" * 300)) == DISPLAY_NAME_MAX
    zalgo = sanitize_display_name(("a" + "\u0301" * 5) * 50)
    _assert_plain_line(zalgo)
    assert zalgo.endswith("\u2026")


# -- nothing leaks ------------------------------------------------------------------


def test_repr_never_shows_the_app(caplog: pytest.LogCaptureFixture) -> None:
    sensor, _ = make()
    sensor.set_settings(ON)
    obs = sensor.read(1.0, SWITCH)
    assert obs is not None and obs.app is not None
    assert obs.app.display_name == CANARY_NAME  # it was read...
    for thing in (sensor, obs, obs.app, NullAppSensor()):
        for text in (repr(thing), str(thing)):  # ...and never shown
            assert "zzcanary" not in text.casefold()


def test_debug_logging_never_shows_the_app(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    sensor, rt = make()
    sensor.set_settings(ON)
    for i in range(20):
        sensor.read(float(i), SWITCH if i % 2 else POLL)
    rt.fail_on = b"localizedName"
    sensor.read(30.0, SWITCH)
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({CANARY_ID})))
    sensor.read(31.0, SWITCH)
    assert "zzcanary" not in caplog.text.casefold()


# -- categories ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bundle_id", "category"),
    [
        ("com.apple.dt.Xcode", AppCategory.CODE),
        ("com.microsoft.vscode", AppCategory.CODE),
        ("COM.APPLE.TERMINAL", AppCategory.CODE),
        ("com.jetbrains.pycharm.ce", AppCategory.CODE),
        ("com.google.Chrome", AppCategory.BROWSER),
        ("com.apple.Safari", AppCategory.BROWSER),
        ("com.anthropic.claudefordesktop", AppCategory.CHAT_AI),
        ("com.openai.chat", AppCategory.CHAT_AI),
        ("com.tinyspeck.slackmacgap", AppCategory.MESSAGING),
        ("com.apple.mail", AppCategory.MESSAGING),
        ("us.zoom.xos", AppCategory.MEETING),
        ("com.microsoft.teams2", AppCategory.MEETING),
        ("com.apple.FaceTime", AppCategory.MEETING),
        ("Cisco-Systems.Spark", AppCategory.MEETING),
        ("com.microsoft.Word", AppCategory.DOCUMENTS),
        ("com.figma.Desktop", AppCategory.DESIGN),
        ("com.spotify.client", AppCategory.MEDIA),
        ("com.valvesoftware.steam", AppCategory.GAMES),
        ("com.apple.finder", AppCategory.SYSTEM),
        ("com.apple.systempreferences", AppCategory.SYSTEM),
        (CANARY_ID, AppCategory.OTHER),
        ("", AppCategory.OTHER),
        (None, AppCategory.OTHER),
    ],
)
def test_categories(bundle_id: str | None, category: AppCategory) -> None:
    assert category_for(bundle_id) is category
