"""Recorders for answers and preferences: what the user clicked or chose.

Thin adapters on the UI thread over signals that already exist. An answer
is a click on one of a bubble's options, as the behaviour policy reports it
to its ``FeedbackSink``; a preference is something the user stated or a
setting they changed. Each becomes one small frozen event for a
``MemoryPort``. Nothing here reads a sensor, touches a file or keeps more
than a few numbers.

A bubble that was not answered leaves nothing: closed with a click on its
words, left until it timed out, read, withdrawn or cut off, it is never an
event, a count or a number kept here. That is also why a thread's number is
not the policy's request id. Request ids count every bubble she asked for
and start again at 1 with every launch, so the gaps between stored ones
would say how many went unanswered, and two launches would share numbers.
A thread gets a random number when its first answer is recorded, and the
request id is only the key it is looked up by.

Every value is checked against the closed lists (``vocab``) before an event
is built. What does not fit is refused and counted; the value itself is
never logged, kept or put in an error.

A topic the camera decides is stored under the name it shares with its plain
twin, and so only an answer that both twins offer is stored under that name
(``vocab.storable_answer``). An answer only one of them offers is left out,
and so is the answer to the bubble that follows it up, which would otherwise
be a follow-up with nothing before it. What is stored of such a conversation
is then exactly what an unanswered bubble leaves: nothing.
"""

from __future__ import annotations

import os
import re
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from moyena.awareness.model import Moment
from moyena.dialogue.feedback import Reply
from moyena.memory.clock import Span, span
from moyena.memory.contract import (
    AnswerRecorded,
    ForgetScope,
    MemoryPort,
    MemoryState,
    PreferenceKey,
    PreferenceStated,
    SettingChanged,
)
from moyena.memory.vocab import (
    APP_CATEGORIES,
    KINDS,
    MODES,
    MOMENTS,
    PLAIN_TOPICS,
    PREFERENCE_VALUES,
    REPLIES,
    SOURCES,
    STARTED_BY,
    SUBJECT_KINDS,
    is_ident,
    storable_answer,
    storable_topic,
)
from moyena.state.schema import Topic

if TYPE_CHECKING:
    from moyena.dialogue.feedback import FeedbackRecord, Outcome

THREADS_KEPT = 64  # answered bubbles whose thread is remembered; a follow-up comes soon or never
_LEFT_OUT = 0  # in place of a thread: the answer was not stored, nor is what follows it up
_THREAD_BITS = 53  # a whole number every JSON reader keeps exactly

# A bundle id as memory keeps it: lower case, as the sensor and tracker
# compare them. The schema allows 1 to 255 characters.
_BUNDLE_ID = re.compile(r"[a-z0-9._-]{1,255}\Z")

_CONVERSATION = "conversation"  # InteractionKind.CONVERSATION: the user clicked her
# The behaviour policy's episode keys (``InteractionRequest.episode[0]``)
# that say something an answer's row keeps. A test holds them to the policy.
_EPISODE_FOLLOW_UP = "follow_up"
_EPISODE_MOMENT = "moment:"
# Topics that only a bubble the user asked for has ("Remind me in a bit"
# from a conversation, "Remind me later" on a break offer).
_ASKED_FOR: frozenset[Topic] = frozenset({Topic.FOLLOW_UP, Topic.BREAK_REMINDER})


def _new_thread_id() -> int:
    """A random positive number for a thread. Not a counter and not a time:
    it says nothing about what happened before it or when."""
    return (int.from_bytes(os.urandom(7), "big") >> (56 - _THREAD_BITS)) or 1


def episode_facts(episode_kind: str | None) -> tuple[str | None, Moment | None]:
    """What the policy's episode key of a request says about its bubble:
    ``started_by`` ('follow_up', or None: not told by the key) and the
    moment that prompted it (None: none, or not a moment memory knows).
    Any other key says nothing here; a break offer's is never read, because
    it can say that the camera prompted it."""
    if episode_kind == _EPISODE_FOLLOW_UP:
        return "follow_up", None
    if isinstance(episode_kind, str) and episode_kind.startswith(_EPISODE_MOMENT):
        try:
            return None, Moment(episode_kind.removeprefix(_EPISODE_MOMENT))
        except ValueError:
            return None, None
    return None, None


def canonical_bundle_id(bundle_id: object) -> str | None:
    """``bundle_id`` as memory keeps it, or None when it is not one."""
    if not isinstance(bundle_id, str):
        return None
    key = bundle_id.strip().casefold()
    return key if _BUNDLE_ID.match(key) is not None else None


class AnswerRecorder:
    """Turns each answer the user clicked into one ``AnswerRecorded``.

    It is a ``FeedbackSink``, so the policy can report to it as it reports
    to the reply counts. ``answered`` takes what a ``FeedbackRecord`` does
    not hold (who started the bubble, the moment behind it, the line). The
    plain ``record`` works out what it can from the record, and from the
    policy's episode key of the request when ``episode`` is given: a
    lookup from a request id to ``InteractionRequest.episode[0]``.

    The callables are asked at the moment of the click: ``wall`` for the
    time, ``mode`` for the interaction mode, ``sitting`` for the sitting's
    key and the whole minutes into it (None: not known), and ``front_app``
    for the canonical bundle id and category of the app in front, which is
    asked only while ``apps_on()`` is true and must be None for a private
    app. With memory off or paused nothing is asked and nothing is built.
    """

    def __init__(
        self,
        port: MemoryPort,
        *,
        wall: Callable[[], float],
        utc_offset_min: Callable[[], int],
        mode: Callable[[], str],
        apps_on: Callable[[], bool],
        front_app: Callable[[], tuple[str, str] | None],
        sitting: Callable[[], tuple[int, int] | None],
        policy_version: int,
        episode: Callable[[int], str | None] | None = None,
    ) -> None:
        self._port = port
        self._wall = wall
        self._utc_offset_min = utc_offset_min
        self._mode = mode
        self._apps_on = apps_on
        self._front_app = front_app
        self._sitting = sitting
        self._policy_version = policy_version
        self._episode = episode
        self.refused = 0  # answers not handed on: a value outside the closed lists
        self.left_out = 0  # answers that would have told a camera's topic from its twin
        self.apps_left_out = 0  # answers handed on without an app that did not fit
        # Request id of an answered bubble -> its thread. Bounded: the oldest goes.
        self._threads: OrderedDict[int, int] = OrderedDict()
        # The thread of the latest "Remind me in a bit" and "Remind me
        # later": the policy keeps one of each, so the next bubble the user
        # asked for belongs to it.
        self._again: int | None = None
        self._later: int | None = None
        self._listening = False  # to forgets: asked for with the first answer kept

    # -- sinks ---------------------------------------------------------------

    def record(self, feedback: FeedbackRecord) -> None:
        """An explicit click on an option (``FeedbackSink``)."""
        started_by: str | None = None
        moment: Moment | None = None
        if self._episode is not None and self._port.state is MemoryState.ON:
            started_by, moment = episode_facts(self._episode(feedback.request_id))
        self.answered(feedback, started_by=started_by, moment=moment)

    def record_outcome(self, topic: Topic, outcome: Outcome) -> None:
        """A bubble that ended without an answer (``OutcomeSink``): closed
        with a click on its words or left until it timed out. Not an answer.
        Nothing is built, kept or counted, so that no figure anywhere can
        say how many there were."""
        return None

    def answered(
        self,
        feedback: FeedbackRecord,
        *,
        started_by: str | None = None,
        moment: Moment | None = None,
        line_id: str | None = None,
        follows: int | None = None,
    ) -> bool:
        """The user clicked ``feedback.reply``. True if it was handed to
        memory.

        ``started_by``: 'moyena', 'user' (she was clicked) or 'follow_up' (a
        bubble the user asked for); None works it out from the kind and the
        topic, which cannot tell a follow-up of a moment from the moment.
        ``moment``: what prompted the bubble, if anything. ``line_id``: the
        catalogue line's identifier, never its words. ``follows``: the
        request id of the bubble this one follows up, when the caller knows
        it; otherwise a follow-up joins the thread of the latest "Remind me
        in a bit" (or "Remind me later", for a break reminder).

        One answer per bubble: a second report of the same request is
        dropped, so the policy may call this and also hold the recorder as
        its sink (call this first: the first report stands).
        """
        if self._port.state is not MemoryState.ON:
            self._forget_threads()  # not recording: no thread carries over
            return False
        request_id = feedback.request_id
        if request_id in self._threads:
            return False
        try:
            topic = Topic(feedback.topic)
        except ValueError:
            return self._refuse()
        reply = feedback.reply
        kind = feedback.kind.value
        who = started_by if started_by is not None else _started_by(kind, topic)
        mode = self._mode()
        if (
            not isinstance(reply, Reply)
            or reply.value not in REPLIES
            or kind not in KINDS
            or who not in STARTED_BY
            or mode not in MODES
            or (moment is not None and not _is_moment(moment))
            or (line_id is not None and not is_ident(line_id))
        ):
            return self._refuse()
        if not storable_answer(storable_topic(topic), reply.value) or self._follows_left_out(
            who, topic, follows
        ):
            return self._leave_out(request_id, who, topic, reply)
        if not self._listening:
            self._listening = True
            self._port.add_forget_listener(self._forgotten)
        thread = self._thread(request_id, who, topic, reply, follows)
        sitting_key, sitting_min = self._sitting_now()
        bundle_id, app_category = self._app_now()
        now = self._wall()
        self._port.submit(
            AnswerRecorded(
                span=span(now, now, self._utc_offset_min()),
                thread_id=thread,
                kind=kind,
                topic=storable_topic(topic),
                started_by=who,
                reply=reply.value,
                mode=mode,
                policy_version=self._policy_version,
                moment=moment.value if moment is not None else None,
                line_id=line_id,
                sitting_key=sitting_key,
                sitting_min=sitting_min,
                bundle_id=bundle_id,
                app_category=app_category,
            )
        )
        return True

    # -- threads -------------------------------------------------------------

    def _thread(
        self, request_id: int, who: str, topic: Topic, reply: Reply, follows: int | None
    ) -> int:
        """The thread of this answer: that of the bubble it follows up, or a
        new one. Remembers it for the follow-up this answer may ask for."""
        reminder = topic is Topic.BREAK_REMINDER
        thread: int | None = None
        if who == "follow_up":
            if follows is not None:
                thread = self._threads.get(follows)
            else:
                thread = self._later if reminder else self._again
            # The bubble that was asked for is answered: the asking is used up.
            if reminder:
                self._later = None
            else:
                self._again = None
        if not thread:  # none, or the asking was left out
            thread = _new_thread_id()
        self._threads[request_id] = thread
        while len(self._threads) > THREADS_KEPT:
            self._threads.popitem(last=False)
        if reply is Reply.REMIND_IN_A_BIT:
            self._again = thread
        elif reply is Reply.REMIND_LATER:
            self._later = thread
        return thread

    def _follows_left_out(self, who: str, topic: Topic, follows: int | None) -> bool:
        """Whether this is the answer to a bubble asked for in an answer that
        was left out."""
        if who != "follow_up" or topic is Topic.BREAK_REMINDER:
            return False
        asked_in = self._again if follows is None else self._threads.get(follows)
        return asked_in == _LEFT_OUT

    def _leave_out(self, request_id: int, who: str, topic: Topic, reply: Reply) -> bool:
        """Not stored, and remembered as such for the bubble it may ask for."""
        self.left_out += 1
        self._threads[request_id] = _LEFT_OUT
        while len(self._threads) > THREADS_KEPT:
            self._threads.popitem(last=False)
        if reply is Reply.REMIND_IN_A_BIT:
            self._again = _LEFT_OUT
        elif who == "follow_up" and topic is not Topic.BREAK_REMINDER:
            self._again = None  # the bubble that was asked for is answered
        return False

    def _forget_threads(self) -> None:
        if self._threads:
            self._threads.clear()
        self._again = self._later = None

    def _forgotten(self, scope: ForgetScope) -> None:
        """Something is being forgotten: no answer after it may carry the
        number of a thread that may be gone."""
        self._forget_threads()

    # -- what is known at the click --------------------------------------------

    def _sitting_now(self) -> tuple[int | None, int | None]:
        found = self._sitting()
        if found is None:
            return None, None
        key, minutes = found
        if type(key) is not int or type(minutes) is not int or key < 0 or minutes < 0:
            return None, None  # unknown is stored as missing, never as a guess
        return key, minutes

    def _app_now(self) -> tuple[str | None, str | None]:
        """The app in front, only with app memory on. One that does not fit
        is left out and the answer is kept: the answer is what was asked for."""
        if not self._apps_on():
            return None, None
        front = self._front_app()
        if front is None:
            return None, None
        bundle_id, category = canonical_bundle_id(front[0]), front[1]
        if bundle_id is None or category not in APP_CATEGORIES:
            self.apps_left_out += 1
            return None, None
        return bundle_id, category

    def _refuse(self) -> bool:
        self.refused += 1
        return False


def _is_moment(moment: object) -> bool:
    return isinstance(moment, Moment) and moment.value in MOMENTS


def _started_by(kind: str, topic: Topic) -> str:
    if kind == _CONVERSATION:
        return "user"
    return "follow_up" if topic in _ASKED_FOR else "moyena"


# -- Preferences and settings ---------------------------------------------------

_ON, _OFF, _CHANGED = "on", "off", "changed"
_NUMBER_MAX = 100_000  # minutes and days; anything larger is not a setting of ours


@dataclass(frozen=True, slots=True)
class _Setting:
    """One key of config.toml whose changes go into the history: where it
    is on a ``Config`` and what its values are (``bool``: a flag, written
    'on' or 'off'; ``int``: a whole number; or the words it may be)."""

    name: str
    section: str
    field: str
    values: type[bool] | type[int] | frozenset[str] = bool


# The closed list. A setting that is not here is never recorded; the names
# are fixed words, never read from the config.
SETTINGS: tuple[_Setting, ...] = (
    _Setting("interaction_mode", "awareness", "mode", MODES),
    _Setting("quiet_mode", "companion", "quiet_mode"),
    _Setting("break_reminder", "companion", "break_reminder"),
    _Setting("break_reminder_minutes", "companion", "break_reminder_minutes", int),
    _Setting("check_ins", "companion", "check_ins", frozenset({"off", "fewer", "normal"})),
    _Setting("check_in_minutes", "companion", "check_in_minutes", int),
    _Setting("do_not_disturb_minutes", "companion", "do_not_disturb_minutes", int),
    _Setting("remind_later_minutes", "companion", "remind_later_minutes", int),
    _Setting("app_awareness", "awareness", "enabled"),
    _Setting("generic_names", "awareness", "generic_names"),
    _Setting("feedback_store", "awareness", "feedback_store"),
    _Setting("memory_enabled", "memory", "enabled"),
    _Setting("memory_answers", "memory", "answers"),
    _Setting("memory_activity", "memory", "activity"),
    _Setting("memory_apps", "memory", "apps"),
    _Setting("memory_retain_activity_days", "memory", "retain_activity_days", int),
    _Setting("memory_retain_answers_days", "memory", "retain_answers_days", int),
    _Setting("memory_retain_summaries_days", "memory", "retain_summaries_days", int),
    _Setting("memory_retain_history_days", "memory", "retain_history_days", int),
)
# Lists of bundle ids. Only that one changed is recorded: never the list,
# its length or an id.
APP_LIST_SETTINGS: tuple[_Setting, ...] = (
    _Setting("private_apps", "awareness", "private_apps"),
    _Setting("quiet_apps", "awareness", "quiet_apps"),
)
SETTING_NAMES: frozenset[str] = frozenset(s.name for s in (*SETTINGS, *APP_LIST_SETTINGS))

_MISSING = object()


def _read(config: object, setting: _Setting) -> object:
    section = getattr(config, setting.section, _MISSING)
    return _MISSING if section is _MISSING else getattr(section, setting.field, _MISSING)


def _written(value: object, setting: _Setting) -> str | None:
    """A setting's value as the history keeps it: an identifier or a whole
    number. None for anything else."""
    if isinstance(setting.values, frozenset):
        word = value.value if isinstance(value, Enum) else value
        return word if isinstance(word, str) and word in setting.values else None
    if setting.values is bool:
        return (_ON if value else _OFF) if type(value) is bool else None
    return str(value) if type(value) is int and 0 <= value <= _NUMBER_MAX else None


class PreferenceRecorder:
    """Hands what the user stated, and the settings they changed, to memory.

    ``state`` is for a preference config.toml has no key for (how often she
    may bring a topic up); ``settings_changed`` is for the history of the
    keys it has. With memory off or paused by the user's choice both do
    nothing. A file that is failing is not that choice: a preference stated
    then is still handed on, so that it is in force from the service's RAM
    and written when the file takes it again.
    """

    def __init__(
        self,
        port: MemoryPort,
        wall: Callable[[], float],
        utc_offset_min: Callable[[], int],
    ) -> None:
        self._port = port
        self._wall = wall
        self._utc_offset_min = utc_offset_min
        self.refused = 0  # statements and changes not handed on: a value outside the lists

    def state(
        self,
        subject_kind: str,
        attribute: str,
        value: str,
        source: str,
        *,
        topic: Topic | str | None = None,
        bundle_id: str | None = None,
    ) -> bool:
        """The user stated a preference. True if it was handed to memory:
        a ``PreferenceStated``, in force at once, and a ``SettingChanged``
        for the history when the value is not the one already stated.

        ``subject_kind`` 'global' takes neither a topic nor an app, 'topic'
        a topic (a camera-derived one counts as the plain topic of its
        kind), 'app' a bundle id. Anything else is refused and counted."""
        if not self._keeps_preferences():
            return False
        subject = _subject(subject_kind, topic, bundle_id)
        allowed = PREFERENCE_VALUES.get(attribute) if isinstance(attribute, str) else None
        if (
            subject is None
            or allowed is None
            or not isinstance(value, str)
            or value not in allowed
            or source not in SOURCES
        ):
            self.refused += 1
            return False
        stored_topic, stored_app = subject
        key = PreferenceKey(subject_kind, attribute, stored_topic, stored_app)
        before = self._port.stated_preferences.get(key)  # read first: stating replaces it
        at = self._now()
        self._port.submit(
            PreferenceStated(
                at, subject_kind, attribute, value, source, topic=stored_topic, bundle_id=stored_app
            )
        )
        if before != value:
            self._port.submit(
                SettingChanged(
                    at,
                    attribute,
                    value,
                    source,
                    old_value=before,
                    topic=stored_topic,
                    bundle_id=stored_app,
                )
            )
        return True

    def _keeps_preferences(self) -> bool:
        """Whether a preference stated now is kept. The service says so
        itself (``keeps_preferences``: on by the user's choice, whatever the
        file is doing); a port that does not is asked for its state."""
        keeps = getattr(self._port, "keeps_preferences", None)
        if isinstance(keeps, bool):
            return keeps
        return self._port.state is MemoryState.ON

    def settings_changed(self, old_config: object, new_config: object, source: str) -> int:
        """The config changed from ``old_config`` to ``new_config`` (two
        ``moyena.config.Config`` values). One ``SettingChanged`` for each
        key of ``SETTINGS`` whose value differs, with both values; one
        without values for each app list that differs. Returns how many
        were handed to memory. A key the config does not have is passed
        over; a value that cannot be written is refused and counted."""
        if self._port.state is not MemoryState.ON or old_config is new_config:
            return 0
        if source not in SOURCES:
            self.refused += 1
            return 0
        at: Span | None = None
        sent = 0
        for setting in SETTINGS:
            old, new = _read(old_config, setting), _read(new_config, setting)
            if old is _MISSING or new is _MISSING or old == new:
                continue
            new_value = _written(new, setting)
            if new_value is None:
                self.refused += 1
                continue
            at = at or self._now()
            self._port.submit(
                SettingChanged(
                    at, setting.name, new_value, source, old_value=_written(old, setting)
                )
            )
            sent += 1
        for setting in APP_LIST_SETTINGS:
            old, new = _read(old_config, setting), _read(new_config, setting)
            if old is _MISSING or new is _MISSING or old == new:
                continue
            at = at or self._now()
            self._port.submit(SettingChanged(at, setting.name, _CHANGED, source))
            sent += 1
        return sent

    def _now(self) -> Span:
        now = self._wall()
        return span(now, now, self._utc_offset_min())


def _subject(
    subject_kind: object, topic: Topic | str | None, bundle_id: str | None
) -> tuple[str | None, str | None] | None:
    """The topic and app a preference is about, as stored, or None when
    they do not fit ``subject_kind``."""
    if not isinstance(subject_kind, str) or subject_kind not in SUBJECT_KINDS:
        return None
    if subject_kind == "global":
        return (None, None) if topic is None and bundle_id is None else None
    if subject_kind == "topic":
        stored = _stored_topic(topic)
        return (stored, None) if stored is not None and bundle_id is None else None
    app = canonical_bundle_id(bundle_id)
    return (None, app) if app is not None and topic is None else None


def _stored_topic(topic: Topic | str | None) -> str | None:
    if isinstance(topic, Topic):
        return storable_topic(topic)
    if not isinstance(topic, str):
        return None
    if topic in PLAIN_TOPICS:
        return topic
    try:
        return storable_topic(Topic(topic))
    except ValueError:
        return None
