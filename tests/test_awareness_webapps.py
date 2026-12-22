"""Web apps count as their browser: a web app is never named or kept as
itself (its name is a site's name), and a private browser covers its web apps."""

from __future__ import annotations

import logging
from collections.abc import Collection

import pytest

from moyena import config
from moyena.awareness import webapps
from moyena.awareness.categories import category_for
from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    sanitize_display_name,
)
from moyena.awareness.webapps import (
    GENERIC_BROWSER_NAME,
    browser_name,
    canonical_bundle_id,
    covered_by_private,
    is_web_app,
)
from tests.test_awareness_apps import OFF, ON, POLL, SWITCH, FakeRuntime, make, read_app

SITE_NAME = "ZZSITE Bank"
UUID = "5E3A1F0C-9B7D-4C2A-8F1E-0A1B2C3D4E5F"
SAFARI = "com.apple.Safari"
SAFARI_WEB_APP = f"{SAFARI}.WebApp.{UUID}"
CHROME = "com.google.Chrome"
CHROME_WEB_APP = f"{CHROME}.app.kjgfgldnnfoeklkmfkjfagphfepbbdan"

WEB_APPS = [
    (SAFARI_WEB_APP, "com.apple.safari"),
    (f"com.apple.SafariTechnologyPreview.WebApp.{UUID}", "com.apple.safaritechnologypreview"),
    (CHROME_WEB_APP, "com.google.chrome"),
    ("com.google.Chrome.app.Default-kjgfgldnnfoeklkmfkjfagphfepbbdan", "com.google.chrome"),
    ("com.google.Chrome.app.Profile-1-kjgfgldnnfoeklkmfkjfagphfepbbdan", "com.google.chrome"),
    ("com.google.Chrome.beta.app.abcdef", "com.google.chrome.beta"),
    ("com.google.Chrome.dev.app.abcdef", "com.google.chrome.dev"),
    ("com.google.Chrome.canary.app.abcdef", "com.google.chrome.canary"),
    ("org.chromium.Chromium.app.abcdef", "org.chromium.chromium"),
    ("com.microsoft.edgemac.app.abcdef", "com.microsoft.edgemac"),
    ("com.microsoft.edgemac.Beta.app.abcdef", "com.microsoft.edgemac.beta"),
    ("com.microsoft.edgemac.Dev.app.abcdef", "com.microsoft.edgemac.dev"),
    ("com.microsoft.edgemac.Canary.app.abcdef", "com.microsoft.edgemac.canary"),
    ("com.brave.Browser.app.abcdef", "com.brave.browser"),
    ("com.brave.Browser.beta.app.abcdef", "com.brave.browser.beta"),
    ("com.brave.Browser.dev.app.abcdef", "com.brave.browser.dev"),
    ("com.brave.Browser.nightly.app.abcdef", "com.brave.browser.nightly"),
    ("com.vivaldi.Vivaldi.app.abcdef", "com.vivaldi.vivaldi"),
    ("com.vivaldi.Vivaldi.snapshot.app.abcdef", "com.vivaldi.vivaldi.snapshot"),
    ("com.operasoftware.Opera.app.abcdef", "com.operasoftware.opera"),
    ("com.operasoftware.OperaNext.app.abcdef", "com.operasoftware.operanext"),
    ("com.operasoftware.OperaDeveloper.app.abcdef", "com.operasoftware.operadeveloper"),
    ("com.operasoftware.OperaGX.app.abcdef", "com.operasoftware.operagx"),
    ("company.thebrowser.Browser.app.abcdef", "company.thebrowser.browser"),
]

ORDINARY_APPS = [
    SAFARI,
    CHROME,
    "com.google.Chrome.beta",
    "com.google.Chrome.helper",
    "com.google.Chrome.framework.AlertNotificationService",
    "com.apple.Safari.WebApplication.abcdef",
    "com.apple.SafariWebApp.abcdef",
    "com.apple.Safari.WebAppx",
    "com.google.Chrome.apple.abcdef",
    "com.google.Chrome-app.abcdef",
    "xcom.google.Chrome.app.abcdef",
    "com.zzcanary.Chrome.app.abcdef",
    "com.zzcanary.app.abcdef",
    "com.zzcanary.WebApp.abcdef",
    "app.com.google.Chrome",
    "com.apple.dt.Xcode",
    "US.ZOOM.XOS",
]

HOSTILE_IDS: list[object] = [
    "",
    " ",
    "\t\n",
    "nodots",
    ".",
    "..",
    ".app.",
    ".WebApp.",
    "app",
    "\x00",
    "com.apple.Safari.WebApp.\x00\x1b[31m\n",
    "\x1b]0;title\x07",
    "com.apple.Safari\n.WebApp.abcdef",
    "\u202ecom.apple.Safari.WebApp.abcdef",
    "com.apple.Safari.WebApp." + "x" * 200_000,
    "a" * 1_000_000,
    "." * 100_000,
    ".app" * 50_000,
    "com.google.Chrome" + ".app" * 50_000,
    "Lone\ud800Surrogate",
    "\u0130stanbul.app.x",
    "{0}%s%(name)s",
    None,
    0,
    b"com.apple.Safari",
    ("com.apple.Safari",),
]


# -- the pure rules -------------------------------------------------------------------


@pytest.mark.parametrize(("web_app", "browser"), WEB_APPS)
def test_a_web_app_is_known_as_its_browser(web_app: str, browser: str) -> None:
    assert is_web_app(web_app)
    assert canonical_bundle_id(web_app) == browser
    assert not is_web_app(browser)
    assert canonical_bundle_id(browser) == browser


def test_every_browser_in_the_table_covers_both_kinds_of_web_app_id() -> None:
    assert len(webapps._BROWSERS) >= 20
    for browser in webapps._BROWSERS:
        key = browser.casefold()
        assert canonical_bundle_id(browser) == key and not is_web_app(browser)
        for web_app in (f"{browser}.app.abcdef", f"{browser}.WebApp.{UUID}"):
            assert is_web_app(web_app)
            assert canonical_bundle_id(web_app) == key
            assert canonical_bundle_id(web_app.upper()) == key


def test_the_examples_cover_every_browser_in_the_table() -> None:
    assert {browser for _, browser in WEB_APPS} == {b.casefold() for b in webapps._BROWSERS}


@pytest.mark.parametrize("bundle_id", ORDINARY_APPS)
def test_an_id_that_fits_no_browser_is_only_casefolded(bundle_id: str) -> None:
    assert not is_web_app(bundle_id)
    assert canonical_bundle_id(bundle_id) == bundle_id.casefold()


@pytest.mark.parametrize("bundle_id", [f"{SAFARI}.WebApp", f"{SAFARI}.WebApp.", f"{CHROME}.app"])
def test_a_web_app_id_with_nothing_after_the_marker_still_counts_as_the_browser(
    bundle_id: str,
) -> None:
    # Erring this way can only hide a site, never name one.
    assert is_web_app(bundle_id)
    assert canonical_bundle_id(bundle_id) in ("com.apple.safari", "com.google.chrome")


def test_a_browser_channel_is_its_own_browser_not_a_web_app_of_the_stable_one() -> None:
    assert canonical_bundle_id("com.google.Chrome.beta.app.abcdef") == "com.google.chrome.beta"
    assert not covered_by_private("com.google.Chrome.beta.app.abcdef", [CHROME])
    assert covered_by_private("com.google.Chrome.beta.app.abcdef", ["com.google.Chrome.beta"])


@pytest.mark.parametrize(
    "variant",
    ["COM.APPLE.Safari", "com.apple.safari", "Com.Apple.SAFARI", " com.apple.Safari ", SAFARI],
)
def test_case_variants_are_the_same_app(variant: str) -> None:
    assert canonical_bundle_id(variant) == "com.apple.safari"
    web_app = f"{variant.strip()}.WEBAPP.{UUID}"
    assert is_web_app(web_app)
    assert canonical_bundle_id(web_app) == "com.apple.safari"
    assert covered_by_private(SAFARI, [variant])
    assert covered_by_private(variant, [SAFARI])
    assert covered_by_private(SAFARI_WEB_APP, [variant])
    assert covered_by_private(web_app, [SAFARI])


@pytest.mark.parametrize("bundle_id", [b for b, _ in WEB_APPS] + ORDINARY_APPS)
def test_the_canonical_id_of_a_canonical_id_is_itself(bundle_id: str) -> None:
    once = canonical_bundle_id(bundle_id)
    assert canonical_bundle_id(once) == once
    assert once == once.casefold()


@pytest.mark.parametrize("bundle_id", HOSTILE_IDS)
def test_hostile_input_never_raises(bundle_id: object) -> None:
    canonical = canonical_bundle_id(bundle_id)  # type: ignore[arg-type]
    assert isinstance(canonical, str)
    assert isinstance(is_web_app(bundle_id), bool)  # type: ignore[arg-type]
    assert covered_by_private(bundle_id, []) is False  # type: ignore[arg-type]
    assert isinstance(covered_by_private(bundle_id, [SAFARI, "", " "]), bool)  # type: ignore[arg-type]
    assert isinstance(covered_by_private(SAFARI, [bundle_id]), bool)  # type: ignore[list-item]
    assert browser_name(bundle_id)  # type: ignore[arg-type]
    if not isinstance(bundle_id, str):
        assert canonical == "" and not is_web_app(bundle_id)  # type: ignore[arg-type]


@pytest.mark.parametrize("bundle_id", ["nodots", "a" * 1_000_000, "\x00", "{0}%s%(name)s"])
def test_hostile_text_that_is_no_web_app_is_only_casefolded(bundle_id: str) -> None:
    assert canonical_bundle_id(bundle_id) == bundle_id.casefold()
    assert not is_web_app(bundle_id)


# -- a private browser covers its web apps ---------------------------------------------


@pytest.mark.parametrize(
    "private",
    [
        [SAFARI],
        (SAFARI,),
        {SAFARI},
        frozenset({SAFARI}),
        ["com.zzcanary.app", " COM.APPLE.SAFARI "],
    ],
)
def test_a_private_safari_covers_its_web_apps(private: Collection[str]) -> None:
    assert covered_by_private(SAFARI_WEB_APP, private)
    assert covered_by_private(SAFARI_WEB_APP.casefold(), private)
    assert covered_by_private(SAFARI, private)
    assert not covered_by_private(CHROME_WEB_APP, private)
    assert not covered_by_private(CHROME, private)


@pytest.mark.parametrize(("web_app", "browser"), WEB_APPS)
def test_every_private_browser_covers_its_web_apps(web_app: str, browser: str) -> None:
    assert covered_by_private(web_app, [browser])
    assert covered_by_private(web_app, [browser.upper()])
    assert not covered_by_private(web_app, ["com.zzcanary.app"])
    assert not covered_by_private(web_app, [])


def test_a_web_app_listed_by_its_own_id_is_private_alone() -> None:
    private = [SAFARI_WEB_APP]
    assert covered_by_private(SAFARI_WEB_APP, private)
    assert covered_by_private(SAFARI_WEB_APP.upper(), private)
    assert not covered_by_private(SAFARI, private)
    assert not covered_by_private(f"{SAFARI}.WebApp.another", private)


@pytest.mark.parametrize("private", [[], [""], [" "], ["", SAFARI]])
def test_an_empty_id_is_covered_by_nothing(private: list[str]) -> None:
    assert not covered_by_private("", private)
    assert not covered_by_private("  ", private)


def test_an_ordinary_private_app_is_still_matched_exactly() -> None:
    assert covered_by_private("com.zzcanary.app", ["COM.ZZCANARY.APP"])
    assert not covered_by_private("com.zzcanary.app.helper", ["com.zzcanary.app"])
    assert not covered_by_private("com.zzcanary.app", ["com.zzcanary"])


# -- the built-in browser names ----------------------------------------------------------


def test_browser_names_are_plain_already_and_say_nothing_about_a_site() -> None:
    for browser, name in webapps._BROWSERS.items():
        assert name and sanitize_display_name(name) == name
        assert browser_name(browser) == name
        assert browser_name(f"{browser}.app.abcdef") == name
        assert browser_name(f"{browser.upper()}.WEBAPP.{UUID}") == name
        assert config.valid_bundle_id(browser)
    assert sanitize_display_name(GENERIC_BROWSER_NAME) == GENERIC_BROWSER_NAME


@pytest.mark.parametrize("bundle_id", ["com.zzcanary.app", "", "nodots", "com.zzcanary.app.x"])
def test_a_browser_the_table_does_not_know_gets_the_generic_name(bundle_id: str) -> None:
    assert browser_name(bundle_id) == GENERIC_BROWSER_NAME


# -- the sensor ----------------------------------------------------------------------------


def web_app_in_front(bundle_id: str = SAFARI_WEB_APP) -> FakeRuntime:
    return FakeRuntime(bundle_id=bundle_id, name=SITE_NAME)


def assert_no_site(*things: object) -> None:
    for thing in things:
        for text in (repr(thing), str(thing)):
            assert "zzsite" not in text.casefold()
            assert UUID.casefold() not in text.casefold()


@pytest.mark.parametrize("listed", [SAFARI, "COM.APPLE.Safari", " com.apple.safari "])
def test_a_web_app_of_a_private_browser_is_private_and_its_name_is_never_read(
    listed: str,
) -> None:
    sensor, rt = make(web_app_in_front())
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({listed})))
    obs = sensor.read(1.0, SWITCH)
    assert obs == ForegroundObservation(1.0, PRIVATE_APP, SWITCH)
    assert sensor.read(2.0, POLL) == ForegroundObservation(2.0, PRIVATE_APP, POLL)
    assert b"localizedName" not in rt.calls
    assert_no_site(obs, sensor)


@pytest.mark.parametrize(("web_app", "browser"), WEB_APPS)
def test_every_private_browser_makes_its_web_app_private_in_the_sensor(
    web_app: str, browser: str
) -> None:
    sensor, rt = make(web_app_in_front(web_app))
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({browser})))
    assert read_app(sensor) is PRIVATE_APP
    assert b"localizedName" not in rt.calls


def test_the_private_browser_itself_is_still_private() -> None:
    sensor, rt = make(FakeRuntime(bundle_id=SAFARI, name="Safari"))
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({SAFARI})))
    assert read_app(sensor) is PRIVATE_APP
    assert b"localizedName" not in rt.calls


def test_a_web_app_is_observed_as_its_browser_and_the_site_appears_nowhere(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    sensor, rt = make(web_app_in_front())
    sensor.set_settings(ON)
    obs = sensor.read(12.5, POLL)
    assert obs == ForegroundObservation(
        12.5, AppIdentity("com.apple.safari", "Safari", AppCategory.BROWSER), POLL
    )
    assert obs is not None and obs.app is not None
    assert b"localizedName" not in rt.calls  # the site's name was never asked for
    for value in (obs.app.bundle_id, obs.app.display_name, obs.app.category.value):
        assert "zzsite" not in value.casefold() and UUID.casefold() not in value.casefold()
    assert_no_site(obs, obs.app, sensor)
    assert "zzsite" not in caplog.text.casefold()
    assert UUID.casefold() not in caplog.text.casefold()


@pytest.mark.parametrize(("web_app", "browser"), WEB_APPS)
def test_every_web_app_carries_its_browsers_identity(web_app: str, browser: str) -> None:
    sensor, rt = make(web_app_in_front(web_app))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None and not found.is_private
    assert found.bundle_id == browser
    assert found.display_name == browser_name(browser) != GENERIC_BROWSER_NAME
    assert found.category is category_for(browser)
    assert "zzsite" not in found.display_name.casefold()
    assert b"localizedName" not in rt.calls


@pytest.mark.parametrize(
    "web_app", [SAFARI_WEB_APP.upper(), SAFARI_WEB_APP.casefold(), f" {SAFARI_WEB_APP} "]
)
def test_a_web_app_id_in_any_case_is_the_same_browser(web_app: str) -> None:
    sensor, rt = make(web_app_in_front(web_app))
    sensor.set_settings(ON)
    assert read_app(sensor) == AppIdentity("com.apple.safari", "Safari", AppCategory.BROWSER)
    assert b"localizedName" not in rt.calls
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({SAFARI})))
    assert read_app(sensor) is PRIVATE_APP
    assert b"localizedName" not in rt.calls


def test_two_web_apps_of_one_browser_cannot_be_told_apart() -> None:
    seen = []
    for web_app in (SAFARI_WEB_APP, f"{SAFARI}.WebApp.another-site"):
        sensor, _ = make(web_app_in_front(web_app))
        sensor.set_settings(ON)
        seen.append(sensor.read(1.0, SWITCH))
    assert seen[0] == seen[1]


def test_a_web_app_and_its_browser_are_one_app_by_canonical_id() -> None:
    sensor, _ = make(web_app_in_front())
    sensor.set_settings(ON)
    web_app = read_app(sensor)
    sensor, _ = make(FakeRuntime(bundle_id=SAFARI, name="Safari"))
    sensor.set_settings(ON)
    browser = read_app(sensor)
    assert web_app is not None and browser is not None
    assert browser.bundle_id == SAFARI  # an ordinary app keeps the id it reported
    assert canonical_bundle_id(web_app.bundle_id) == canonical_bundle_id(browser.bundle_id)
    assert (web_app.display_name, web_app.category) == (browser.display_name, browser.category)


def test_the_browser_a_web_app_is_named_as_can_be_made_private() -> None:
    sensor, rt = make(web_app_in_front(CHROME_WEB_APP))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None
    listed = config.bundle_ids([found.bundle_id])
    assert listed == (frozenset({found.bundle_id}), 0)
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=listed[0]))
    assert read_app(sensor) is PRIVATE_APP
    assert b"localizedName" not in rt.calls


def test_a_web_app_whose_browser_is_made_private_later_is_private_from_the_next_read() -> None:
    sensor, rt = make(web_app_in_front())
    sensor.set_settings(ON)
    first = read_app(sensor)
    assert first is not None and not first.is_private
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({SAFARI})))
    assert read_app(sensor) is PRIVATE_APP
    sensor.set_settings(ON)
    assert read_app(sensor) == first
    assert b"localizedName" not in rt.calls


def test_a_web_app_listed_by_its_own_id_is_private_and_its_siblings_are_the_browser() -> None:
    private = AwarenessSettings(enabled=True, private_apps=frozenset({SAFARI_WEB_APP}))
    sensor, rt = make(web_app_in_front())
    sensor.set_settings(private)
    assert read_app(sensor) is PRIVATE_APP
    assert b"localizedName" not in rt.calls
    sensor, rt = make(web_app_in_front(f"{SAFARI}.WebApp.another-site"))
    sensor.set_settings(private)
    assert read_app(sensor) == AppIdentity("com.apple.safari", "Safari", AppCategory.BROWSER)
    assert b"localizedName" not in rt.calls


def test_another_private_app_does_not_hide_a_web_app() -> None:
    sensor, _ = make(web_app_in_front())
    sensor.set_settings(AwarenessSettings(enabled=True, private_apps=frozenset({CHROME})))
    found = read_app(sensor)
    assert found is not None and found.bundle_id == "com.apple.safari"


def test_a_web_app_in_front_is_not_read_while_app_awareness_is_off() -> None:
    sensor, rt = make(web_app_in_front())
    assert sensor.read(1.0, SWITCH) is None
    sensor.set_settings(OFF)
    assert sensor.read(2.0, POLL) is None
    sensor.set_settings(AwarenessSettings(enabled=False, private_apps=frozenset({SAFARI})))
    assert sensor.read(3.0, SWITCH) is None
    assert rt.calls == [] and rt.violations == []


@pytest.mark.parametrize(
    "bundle_id",
    [f"{SAFARI}.WebApp.zz site", f"{SAFARI}.WebApp.caf\u00e9", f"{CHROME}.app." + "a" * 250],
)
def test_a_web_app_id_the_config_cannot_store_is_unknown(bundle_id: str) -> None:
    sensor, rt = make(web_app_in_front(bundle_id))
    sensor.set_settings(ON)
    assert sensor.read(3.0, SWITCH) == ForegroundObservation(3.0, None, SWITCH)
    assert b"localizedName" not in rt.calls


def test_a_web_app_read_failing_logs_no_identity(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    rt = web_app_in_front()
    rt.fail_on = b"string"
    sensor, _ = make(rt)
    sensor.set_settings(ON)
    assert sensor.read(5.0, SWITCH) == ForegroundObservation(5.0, None, SWITCH)
    assert "Could not read the front app" in caplog.text
    for word in ("zzsite", "safari", UUID.casefold()):
        assert word not in caplog.text.casefold()


def test_an_ordinary_app_still_has_its_own_name_read() -> None:
    sensor, rt = make(FakeRuntime(bundle_id="com.zzcanary.app.helper", name="ZZCANARY App"))
    sensor.set_settings(ON)
    found = read_app(sensor)
    assert found is not None
    assert (found.bundle_id, found.display_name) == ("com.zzcanary.app.helper", "ZZCANARY App")
    assert rt.calls.count(b"localizedName") == 1
