"""The gate: what may enter memory at all, decided on the caller's thread.

An event passes only if memory and its category are on, the user has agreed,
every value is in the closed vocabulary of ``moyena.memory.vocab``, and its
app, if it has one, is not on the private list as it stands now. No I/O.

An app is known by one identifier: lower case, and a web app as its browser
(``moyena.awareness.webapps``). The private list is taken as the user wrote
it; a listed browser covers its web apps, and a listed web app covers its
browser too, because the two are stored under one identifier and memory
could not keep them apart afterwards.

A refusal is counted under a fixed reason. Nothing is logged here, and a
refused value is never kept, so a count is all that can be learned of it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import replace

from moyena.awareness import webapps
from moyena.memory import vocab
from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    Category,
    MemoryEvent,
    MemorySettings,
    PreferenceStated,
    PrivateTime,
    SettingChanged,
    SittingUpdate,
    StintFinished,
    category_of,
)

MEMORY_OFF = "memory_off"
NO_CONSENT = "no_consent"
CATEGORY_OFF = "category_off"
STORE_FULL = "store_full"
PRIVATE_APP = "private_app"
NOT_IN_VOCABULARY = "not_in_vocabulary"
BAD_SHAPE = "bad_shape"
REASONS = (
    MEMORY_OFF,
    NO_CONSENT,
    CATEGORY_OFF,
    STORE_FULL,
    PRIVATE_APP,
    NOT_IN_VOCABULARY,
    BAD_SHAPE,
)

BUNDLE_ID_MAX = 255
_BUNDLE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,254}\Z")
_NUMBER = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,6})?\Z")
_MAX_SPAN_S = 48 * 3600
_MAX_OFFSET_MIN = 16 * 60
_MAX_HOURS = 48
_MAX_WHOLE = 2**53


class _Refused(Exception):  # noqa: N818 - control flow, not an error
    """Carries the fixed reason, and nothing of the event."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_value(value: str) -> bool:
    """An identifier or a plain number: what a setting's value may be."""
    return vocab.is_ident(value) or _NUMBER.match(value) is not None


def canonical_bundle_id(bundle_id: object) -> str | None:
    """A bundle identifier as it is stored and compared: lower case, and a
    web app as its browser. None when it could not be one: not text, empty,
    too long, or anything but letters, digits, dots, hyphens and underscores
    (so never a sentence, a path or an address)."""
    if not isinstance(bundle_id, str):
        return None
    known_as = webapps.canonical_bundle_id(bundle_id).lower()
    return known_as if _BUNDLE_ID.match(known_as) is not None else None


def private_keys(bundle_ids: Collection[str]) -> frozenset[str]:
    """The private list as memory compares it: every listed identifier as
    written (case and surrounding space aside) and as it would be stored."""
    keys: set[str] = set()
    for listed in bundle_ids:
        if not isinstance(listed, str) or not listed.strip():
            continue
        keys.add(listed.strip().casefold())
        keys.add(webapps.canonical_bundle_id(listed).lower())
    return frozenset(keys)


def _whole(value: object, least: int = 0) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and least <= value < _MAX_WHOLE


def _need(ok: bool, reason: str = NOT_IN_VOCABULARY) -> None:
    if not ok:
        raise _Refused(reason)


def _check_span(at: Span) -> None:
    _need(_whole(at.from_at, 1) and _whole(at.to_at, at.from_at), BAD_SHAPE)
    _need(at.to_at - at.from_at <= _MAX_SPAN_S, BAD_SHAPE)
    _need(_whole(at.utc_offset_min, -_MAX_OFFSET_MIN), BAD_SHAPE)
    _need(at.utc_offset_min <= _MAX_OFFSET_MIN, BAD_SHAPE)
    _need(at.day == memory_day(at.from_at, at.utc_offset_min), BAD_SHAPE)


class MemoryGate:
    """Admits an event, or counts why it did not. The service keeps
    ``settings``, ``consented``, ``full`` and the private list current."""

    def __init__(self, settings: MemorySettings, private_apps: Collection[str] = ()) -> None:
        self.settings = settings
        self.consented = False
        self.full = False  # the file is at its hard cap: no more observations
        self._private: frozenset[str] = private_keys(private_apps)
        self.rejections: dict[str, int] = dict.fromkeys(REASONS, 0)
        self.app_links_removed = 0
        self._checks: dict[type, Callable[[MemoryEvent], MemoryEvent]] = {
            PreferenceStated: self._preference,
            SettingChanged: self._setting,
            AnswerRecorded: self._answer,
            SittingUpdate: self._sitting,
            StintFinished: self._stint,
            PrivateTime: self._private_time,
        }

    def set_private_apps(self, bundle_ids: Collection[str]) -> None:
        """The private list as the user wrote it."""
        self._private = private_keys(bundle_ids)

    @property
    def private_apps(self) -> frozenset[str]:
        """The list as it is compared (see ``private_keys``)."""
        return self._private

    def is_private(self, bundle_id: str) -> bool:
        """Whether the private list covers this app: it is listed, it is a
        web app of a listed browser, or it shares its stored identifier
        with a listed web app."""
        if bundle_id.strip().casefold() in self._private:
            return True
        return webapps.canonical_bundle_id(bundle_id).lower() in self._private

    def admit(self, event: MemoryEvent) -> MemoryEvent | None:
        """The event as it may be stored, or None. An answer keeps its row
        and loses its link to an app that may not be stored."""
        try:
            check = self._checks.get(type(event))
            _need(check is not None, BAD_SHAPE)
            assert check is not None
            self._allowed(event)
            _check_span(event.span)
            return check(event)
        except _Refused as refused:
            self.rejections[refused.reason] += 1
            return None

    def _allowed(self, event: MemoryEvent) -> None:
        category = category_of(event)
        _need(self.settings.enabled, MEMORY_OFF)
        _need(self.consented, NO_CONSENT)
        _need(self.settings.allows(category), CATEGORY_OFF)
        # A full file takes no more observations. Time that must leave it still does.
        kept = category is Category.ANSWERS or isinstance(event, PrivateTime)
        _need(not self.full or kept, STORE_FULL)

    def _app(self, bundle_id: str) -> str:
        """The canonical identifier of an app that may be stored."""
        _need(self.settings.allows(Category.APPS), CATEGORY_OFF)
        canonical = canonical_bundle_id(bundle_id)
        _need(canonical is not None, BAD_SHAPE)
        assert canonical is not None
        _need(not self.is_private(bundle_id), PRIVATE_APP)
        return canonical

    def _preference(self, event: MemoryEvent) -> MemoryEvent:
        assert isinstance(event, PreferenceStated)
        _need(event.subject_kind in vocab.SUBJECT_KINDS)
        _need(event.source in vocab.SOURCES)
        values = vocab.PREFERENCE_VALUES.get(event.attribute)
        _need(values is not None and event.value in values)
        _need((event.subject_kind == "topic") == (event.topic is not None), BAD_SHAPE)
        _need((event.subject_kind == "app") == (event.bundle_id is not None), BAD_SHAPE)
        _need(event.topic is None or event.topic in vocab.TOPICS)
        if event.bundle_id is None:
            return event
        return replace(event, bundle_id=self._app(event.bundle_id))

    def _setting(self, event: MemoryEvent) -> MemoryEvent:
        assert isinstance(event, SettingChanged)
        _need(vocab.is_ident(event.setting))
        _need(is_value(event.new_value))
        _need(event.old_value is None or is_value(event.old_value))
        _need(event.source in vocab.SOURCES)
        _need(event.topic is None or event.topic in vocab.TOPICS)
        if event.bundle_id is None:
            return event
        return replace(event, bundle_id=self._app(event.bundle_id))

    def _answer(self, event: MemoryEvent) -> MemoryEvent:
        assert isinstance(event, AnswerRecorded)
        _need(event.kind in vocab.KINDS and event.topic in vocab.TOPICS)
        _need(event.reply in vocab.REPLIES and event.mode in vocab.MODES)
        _need(vocab.storable_answer(event.topic, event.reply))
        _need(event.started_by in vocab.STARTED_BY)
        _need(event.moment is None or event.moment in vocab.MOMENTS)
        _need(event.line_id is None or vocab.is_ident(event.line_id))
        _need(_whole(event.thread_id) and _whole(event.policy_version), BAD_SHAPE)
        _need(event.sitting_key is None or _whole(event.sitting_key), BAD_SHAPE)
        _need(event.sitting_min is None or _whole(event.sitting_min), BAD_SHAPE)
        if event.bundle_id is None:
            _need(event.app_category is None, BAD_SHAPE)
            return event
        _need(event.app_category in vocab.APP_CATEGORIES)
        canonical = canonical_bundle_id(event.bundle_id)
        storable = (
            canonical is not None
            and self.settings.allows(Category.APPS)
            and not self.is_private(event.bundle_id)
        )
        if not storable:
            self.app_links_removed += 1
            return replace(event, bundle_id=None, app_category=None)
        return replace(event, bundle_id=canonical)

    def _sitting(self, event: MemoryEvent) -> MemoryEvent:
        assert isinstance(event, SittingUpdate)
        _need(event.start_kind in vocab.START_KINDS)
        _need(event.end_reason in vocab.END_REASONS)
        _need(_whole(event.key) and _whole(event.active_s), BAD_SHAPE)
        _need(len(event.hours) <= _MAX_HOURS, BAD_SHAPE)
        for delta in event.hours:
            _need(_whole(delta.hour) and delta.hour <= 23, BAD_SHAPE)
            _need(_whole(delta.active_s) and _whole(delta.observed_s), BAD_SHAPE)
            _need(_is_day(delta.day), BAD_SHAPE)
        return event

    def _private_time(self, event: MemoryEvent) -> MemoryEvent:
        assert isinstance(event, PrivateTime)
        _need(_whole(event.active_s), BAD_SHAPE)
        _need(event.sitting_key is None or _whole(event.sitting_key), BAD_SHAPE)
        return event

    def _stint(self, event: MemoryEvent) -> MemoryEvent:
        assert isinstance(event, StintFinished)
        _need(event.app_category in vocab.APP_CATEGORIES)
        _need(_whole(event.active_s), BAD_SHAPE)
        _need(event.sitting_key is None or _whole(event.sitting_key), BAD_SHAPE)
        canonical = self._app(event.bundle_id)
        return event if canonical == event.bundle_id else replace(event, bundle_id=canonical)


_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def _is_day(value: object) -> bool:
    return isinstance(value, str) and _DAY.match(value) is not None
