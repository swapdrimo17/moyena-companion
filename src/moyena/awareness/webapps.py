"""Web apps count as their browser. Pure functions: no I/O, no Qt, no macOS.

A web app put in the Dock from Safari, or installed from a Chromium browser,
is an app of its own to macOS: it has its own bundle id
(``com.apple.Safari.WebApp.<UUID>``, ``com.google.Chrome.app.<id>``) and a
name that is usually the site's or the page's title. Kept with times, that
identity would be browser history, which Moyena never collects. So a web app
is known only as the browser it belongs to, and a browser the user made
private covers its web apps as well.

The table below lists the browsers whose web apps are recognised. A web app's
bundle id is the browser's own id, then ``.app`` or ``.WebApp``, then a dot
and whatever the browser adds. An id that fits no entry is an ordinary app.

Bundle ids are compared as everywhere else in Moyena: surrounding space
dropped, then casefolded. Nothing here reads, logs or stores an identity, and
nothing here raises, whatever text it is given.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Final

GENERIC_BROWSER_NAME: Final = "Browser"
"""The name for a browser the table has no name for."""

_BROWSERS: Final[dict[str, str]] = {
    # Safari ("Add to Dock"): <browser>.WebApp.<UUID>
    "com.apple.Safari": "Safari",
    "com.apple.SafariTechnologyPreview": "Safari Technology Preview",
    # Chromium browsers (app shims): <browser>.app.<id>
    "com.google.Chrome": "Google Chrome",
    "com.google.Chrome.beta": "Google Chrome Beta",
    "com.google.Chrome.dev": "Google Chrome Dev",
    "com.google.Chrome.canary": "Google Chrome Canary",
    "org.chromium.Chromium": "Chromium",
    "com.microsoft.edgemac": "Microsoft Edge",
    "com.microsoft.edgemac.Beta": "Microsoft Edge Beta",
    "com.microsoft.edgemac.Dev": "Microsoft Edge Dev",
    "com.microsoft.edgemac.Canary": "Microsoft Edge Canary",
    "com.brave.Browser": "Brave Browser",
    "com.brave.Browser.beta": "Brave Browser Beta",
    "com.brave.Browser.dev": "Brave Browser Dev",
    "com.brave.Browser.nightly": "Brave Browser Nightly",
    "com.vivaldi.Vivaldi": "Vivaldi",
    "com.vivaldi.Vivaldi.snapshot": "Vivaldi Snapshot",
    "com.operasoftware.Opera": "Opera",
    "com.operasoftware.OperaNext": "Opera Beta",
    "com.operasoftware.OperaDeveloper": "Opera Developer",
    "com.operasoftware.OperaGX": "Opera GX",
    "company.thebrowser.Browser": "Arc",
}
"""Browser bundle id -> the browser's own name. Data only."""

_MARKERS: Final = (".app", ".webapp")
"""What follows the browser's id in a web app's id (casefolded). Either one is
accepted under every browser: a wrong guess here could only hide a site."""

_NAMES: Final[dict[str, str]] = {parent.casefold(): name for parent, name in _BROWSERS.items()}
"""Browser bundle id (casefolded) -> name."""

_STEMS: Final[tuple[tuple[str, str], ...]] = tuple(
    (parent + marker, parent) for parent in _NAMES for marker in _MARKERS
)
"""(start of a web app's id, its browser's id), both casefolded."""


def _key(bundle_id: object) -> str:
    """A bundle id as it is compared; "" for anything that is not text."""
    return bundle_id.strip().casefold() if isinstance(bundle_id, str) else ""


def _parent(key: str) -> str | None:
    """The browser a casefolded id is a web app of, or ``None``."""
    for stem, parent in _STEMS:
        if key.startswith(stem) and (len(key) == len(stem) or key[len(stem)] == "."):
            return parent
    return None


def canonical_bundle_id(bundle_id: str) -> str:
    """The id an app is known by: casefolded, and for a web app the bundle id
    of its browser (lower case). Any other id is only casefolded."""
    key = _key(bundle_id)
    parent = _parent(key)
    return key if parent is None else parent


def is_web_app(bundle_id: str) -> bool:
    """Whether the id is a web app of a browser in the table."""
    return _parent(_key(bundle_id)) is not None


def covered_by_private(bundle_id: str, private: Collection[str]) -> bool:
    """Whether the private list covers this app: the id itself is listed, or
    it is a web app of a listed browser. Case and surrounding space do not
    matter on either side. An empty id is covered by nothing."""
    key = _key(bundle_id)
    if not key:
        return False
    wanted = (key, _parent(key) or key)
    return any(_key(listed) in wanted for listed in private)


def browser_name(bundle_id: str) -> str:
    """The built-in name of the browser this id is, or is a web app of;
    ``GENERIC_BROWSER_NAME`` when the table has none. It comes from the table
    only, so a web app's own name (a site's name) is never needed."""
    return _NAMES.get(canonical_bundle_id(bundle_id)) or GENERIC_BROWSER_NAME
