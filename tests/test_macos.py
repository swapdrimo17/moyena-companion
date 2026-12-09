"""macOS window behaviour, checked against a fake Objective-C runtime."""

from __future__ import annotations

from typing import Any

import pytest

from moyena.ui import macos

VIEW = 0x1000
WINDOW = 0x2000


class FakeObjC:
    """Records every message sent, as (receiver, selector, argument)."""

    def __init__(self, window: int | None = WINDOW) -> None:
        self.window = window
        self.sent: list[tuple[int, bytes, object]] = []

    def cls(self, name: bytes) -> int:
        return 0x9000

    def sel(self, name: bytes) -> bytes:
        return name

    def send0(self, receiver: int, sel: bytes) -> int | None:
        self.sent.append((receiver, sel, None))
        return self.window if sel == b"window" else None

    def set_ulong(self, receiver: int, sel: bytes, value: int) -> None:
        self.sent.append((receiver, sel, value))

    def set_long(self, receiver: int, sel: bytes, value: int) -> None:
        self.sent.append((receiver, sel, value))

    def set_bool(self, receiver: int, sel: bytes, value: bool) -> None:
        self.sent.append((receiver, sel, value))


def use(monkeypatch: pytest.MonkeyPatch, fake: Any) -> None:
    monkeypatch.setattr(macos, "IS_MACOS", True)
    monkeypatch.setattr(macos, "_objc", lambda: fake)


def test_off_macos_it_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeObjC()
    monkeypatch.setattr(macos, "IS_MACOS", False)
    monkeypatch.setattr(macos, "_objc", lambda: fake)
    assert macos.float_above_all_spaces(VIEW) is False
    assert fake.sent == []


def test_sets_spaces_behaviour_level_and_keeps_showing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeObjC()
    use(monkeypatch, fake)
    assert macos.float_above_all_spaces(VIEW) is True
    assert fake.sent == [
        (VIEW, b"window", None),
        (WINDOW, b"setCollectionBehavior:", 1 | 16 | 64 | 256),
        (WINDOW, b"setLevel:", 25),
        (WINDOW, b"setHidesOnDeactivate:", False),
    ]
    assert macos.OVERLAY_COLLECTION_BEHAVIOR == 337
    # Only window properties: nothing that orders the window front or activates the app.
    sent = {sel for _r, sel, _a in fake.sent}
    assert not sent & {b"makeKeyAndOrderFront:", b"orderFront:", b"activateIgnoringOtherApps:"}


def test_view_without_a_window_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeObjC(window=None)
    use(monkeypatch, fake)
    assert macos.float_above_all_spaces(VIEW) is False
    assert fake.sent == [(VIEW, b"window", None)]


def test_no_view_or_no_runtime_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeObjC()
    use(monkeypatch, fake)
    assert macos.float_above_all_spaces(0) is False
    assert fake.sent == []
    monkeypatch.setattr(macos, "_objc", lambda: None)
    assert macos.float_above_all_spaces(VIEW) is False


def test_runtime_errors_are_logged_not_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken(FakeObjC):
        def set_long(self, receiver: int, sel: bytes, value: int) -> None:
            raise OSError("boom")

    use(monkeypatch, Broken())
    assert macos.float_above_all_spaces(VIEW) is False
    assert "Could not keep the window above all Spaces" in caplog.text

    def no_library() -> None:
        raise OSError("no libobjc")

    monkeypatch.setattr(macos, "_objc", no_library)
    assert macos.float_above_all_spaces(VIEW) is False
