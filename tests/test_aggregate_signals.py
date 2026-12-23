"""The two aggregate signals (the display kept awake, a microphone in use) and
the dark display: one yes, no or "could not tell" each, read seldom, and never
who is behind them. The frameworks are stand-ins, except in the last test."""

from __future__ import annotations

import inspect
import logging
import sys
from typing import Any

import pytest

from moyena.state import activity as mod
from moyena.state.activity import (
    SLOW_POLL_SECONDS,
    NullActivitySource,
    SlowSignal,
    _DisplayKeptAwake,
    _four,
    _MicInUse,
)

MIC, SPEAKERS = 41, 52


def test_a_slow_signal_is_read_every_five_seconds_not_every_tick() -> None:
    reads: list[int] = []

    def read() -> bool:
        reads.append(1)
        return len(reads) % 2 == 1

    signal = SlowSignal("test", read)
    values = [signal.value(100.0 + t) for t in range(11)]
    assert len(reads) == 3 and SLOW_POLL_SECONDS == 5.0
    assert values == [True] * 5 + [False] * 5 + [True]


def test_a_reading_that_fails_is_unknown_and_logged_once_without_its_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken() -> bool:
        raise OSError("secret detail")

    signal = SlowSignal("test", broken)
    with caplog.at_level(logging.DEBUG):
        assert [signal.value(t) for t in (0.0, 5.0, 10.0)] == [None] * 3
    assert len(caplog.records) == 1 and "secret" not in caplog.text


class Audio:
    """The two calls' worth of CoreAudio that is used."""

    def __init__(self, *, mic: int = MIC, out: int = SPEAKERS, running: int = 0) -> None:
        self.answers = {
            (1, "dIn "): mic,
            (1, "dOut"): out,
            (mic, "gone"): running,
        }
        self.status = 0
        self.AudioObjectGetPropertyData = self._get

    # Set by the caller as on a real function, and not used here.
    def _get(self, *args: Any) -> int:
        device, address, _qs, _q, _size, value = args
        code = address._obj.selector.to_bytes(4, "big").decode()
        value._obj.value = self.answers[device, code]
        return self.status


class Function:
    """A callable that takes ``restype`` and ``argtypes`` as ctypes ones do."""

    def __init__(self, call: Any) -> None:
        self.call = call

    def __call__(self, *args: Any) -> Any:
        return self.call(*args)


def mic(audio: Audio) -> bool | None:
    audio.AudioObjectGetPropertyData = Function(audio._get)
    return _MicInUse(audio).read()  # type: ignore[arg-type]


def test_the_microphone_is_in_use_when_its_device_runs() -> None:
    assert mic(Audio(running=1)) is True
    assert mic(Audio(running=0)) is False
    assert mic(Audio(mic=0)) is False  # no input device at all


def test_a_headset_that_is_one_device_both_ways_says_nothing() -> None:
    """It runs while it only plays sound too: that is no call."""
    assert mic(Audio(mic=MIC, out=MIC, running=1)) is None


def test_a_refused_audio_read_is_unknown() -> None:
    audio = Audio(running=1)
    audio.status = -50
    assert mic(audio) is None


class Core:
    """CoreFoundation, for a dictionary of counts."""

    def __init__(self, totals: dict[str, int]) -> None:
        self.names: list[str] = []
        self.totals = totals
        self.released = 0
        self.lib = self

    def string(self, text: str) -> int:
        self.names.append(text)
        return len(self.names)

    def CFDictionaryGetValue(self, _d: object, key: int) -> int | None:  # noqa: N802
        n = self.totals.get(self.names[key - 1])
        return None if n is None else n + 1000

    def integer(self, ref: int | None) -> int | None:
        return None if ref is None else ref - 1000

    def CFRelease(self, _ref: object) -> None:  # noqa: N802
        self.released += 1


class Power:
    def __init__(self, status: int = 0, dictionary: int = 7) -> None:
        def copy(ref: Any) -> int:
            ref._obj.value = dictionary
            return status

        self.IOPMCopyAssertionsStatus = Function(copy)


@pytest.mark.parametrize(
    ("totals", "expected"),
    [
        ({"PreventUserIdleDisplaySleep": 1}, True),
        ({"PreventUserIdleDisplaySleep": 0, "NoDisplaySleepAssertion": 2}, True),
        ({"PreventUserIdleDisplaySleep": 0, "NoDisplaySleepAssertion": 0}, False),
        ({"PreventUserIdleDisplaySleep": 0, "PreventUserIdleSystemSleep": 3}, False),
        ({"PreventUserIdleSystemSleep": 3}, None),  # the kinds that matter are not told
    ],
)
def test_the_display_is_kept_awake_when_anything_asks_for_it(
    totals: dict[str, int], expected: bool | None
) -> None:
    core = Core(totals)
    signal = _DisplayKeptAwake(core, Power())  # type: ignore[arg-type]
    assert signal.read() is expected
    assert core.released == 1


def test_a_refused_assertion_read_is_unknown() -> None:
    assert _DisplayKeptAwake(Core({}), Power(status=5)).read() is None  # type: ignore[arg-type]
    assert _DisplayKeptAwake(Core({}), Power(dictionary=0)).read() is None  # type: ignore[arg-type]


def test_other_platforms_cannot_tell() -> None:
    s = NullActivitySource(lambda: 1.0).sample()
    assert (s.display_kept_awake, s.mic_in_use, s.display_asleep) == (None, None, None)


def test_who_asks_is_never_asked_and_no_audio_is_opened() -> None:
    code = inspect.getsource(mod)
    calls = {name for name in ("IOPMCopyAssertionsByProcess",) if f".{name}" in code}
    assert calls == set()
    for opener in ("AudioDeviceStart", "AudioUnit", "AudioQueue", "AVCapture", "IOProcID"):
        assert opener not in code
    assert _four("gone") == 0x676F6E65


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the real macOS signals")
def test_the_real_signals_answer_on_a_mac() -> None:
    source = mod.MacActivitySource()
    try:
        s = source.sample()
    finally:
        source.close()
    assert s.display_kept_awake in (True, False)
    assert s.mic_in_use in (True, False, None) and s.display_asleep in (True, False)
