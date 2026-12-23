"""Puts the policy's proactive requests into words on screen (Phase 5C.1).

The behaviour policy has decided that Moyena may speak, and the character has
entered the matching state (GREETING, CHECKING_IN or SUGGESTING_BREAK). Just
before the request counts as DISPLAYED, ``present`` picks a line for its topic
from the predefined catalogue, shows it in the speech bubble beside the
character and gives the character the line's expression.

What ends a bubble:

* An option clicked: the character answers (ANSWERED, a short
  acknowledgement reaction), the policy applies the feedback, and the bubble
  shows a short acknowledgement line for ``ACK_SECONDS`` (a joke, the answer
  to "Tell me a joke", for ``JOKE_SECONDS``).
* A click on the bubble's text: the same as a click on the character during
  an offer (the app's dismissal: "not now" for a break offer, a plain close
  for a check-in). A greeting or acknowledgement simply closes.
* The offer's own deadline (ignored: COMPLETED, never a "no"), quiet mode,
  check-ins switched off, a drag (the bubble hides at once rather than chase
  the pointer), pause, hide, or the app quitting.

Greetings have no options; their bubble stays a little longer than the
greeting bounce (``linger``) so the words can be read. A check-in that asks
nothing (the hello after a quiet stretch) shows for the same reading time
and then ends COMPLETED.

Milestone 1: a context moment (CHECKING_IN) and a conversation the user
started with a click (CONVERSING) are offers too. Their line may name the
front app through ``{app}``, filled here from the policy's ``speech_context``
(``app_label``: the sanitised name, generic wording, or no app line at all
for a private or unknown app). Which replies show is the policy's call
(``offerable``). "Not in this app" publishes ``QuietAppRequested`` and "What
do you know?" ``TransparencyRequested`` for the app to act on; neither names
the app in a log line. A line that suggests a break is chosen only while the
policy allows a break mention, and is reported to it (``note_break_mention``)
so break offers and such lines share one spacing. A follow-up that comes well
after it was due says so (``LATE_LINES``).

A line may also say how long the stretch or the gap was that the moment is
about (``{span}``, ``span_minutes``), and a follow-up that comes late says how
late (``SpeechContext.late_seconds``). The buttons that start a timer name its length from
the settings (``reply_label``).

Logging: a bubble shown or hidden is logged at DEBUG only, with no words, no
reply and no reason it ended, so the log file never holds a history of the
user's interactions. ``Spoken``'s ``repr`` hides its words.

The bubble follows the character when its window moves (a roll, a reclamp,
a return to its resting place). Nothing here takes focus, polls or runs a
timer while the bubble is static.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QObject

from moyena.appearance.expressions import Expression
from moyena.awareness.model import AppCategory
from moyena.character.movement import Rect
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import (
    CharacterState,
    CharacterStateChanged,
    ExitCause,
    PausedChanged,
    VisibilityChanged,
)
from moyena.dialogue.catalogue import (
    MEMORY_OFFER,
    Durations,
    LineChooser,
    app_label,
    category_for,
    elapsed_minutes,
    late_lines,
    late_minutes,
    lead_in,
    leave_out_for,
    render,
    reply_label,
    span_minutes,
)
from moyena.dialogue.feedback import (
    MemoryConsentRequested,
    QuietAppRequested,
    RecallStopRequested,
    Reply,
    TransparencyRequested,
)
from moyena.dialogue.recollections import RECOLLECTIONS, Recollection, render_recollection
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui import overlay as overlay_module
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import BubbleTone, SpeechBubble

log = logging.getLogger(__name__)

ACK_SECONDS = 2.6  # the acknowledgement line after a click
JOKE_SECONDS = 6.0  # a joke (the answer to "Tell me a joke") needs reading time
LINGER_MIN, LINGER_MAX, LINGER_PER_CHAR = 3.0, 6.0, 0.06  # greetings

OFFER_STATES = frozenset(
    {CharacterState.CHECKING_IN, CharacterState.SUGGESTING_BREAK, CharacterState.CONVERSING}
)
_HIDE_IN = {CharacterState.DRAGGING: "picked up", CharacterState.SLEEPING: "asleep"}
_DEFAULT_TOPIC = {
    DecisionKind.GREET: Topic.GREET_RESUMED,
    DecisionKind.CHECK_IN: Topic.CHECK_IN_ACTIVE,
    DecisionKind.SUGGEST_BREAK: Topic.BREAK_SESSION,
    DecisionKind.CONTEXT: Topic.MOMENT_SETTLED,
    DecisionKind.CONVERSATION: Topic.CHAT_PLAIN,
}
_SNOOZES = frozenset({Reply.REMIND_LATER, Reply.REMIND_IN_A_BIT})


class Showing(Enum):
    OFFER = "offer"  # a check-in, moment, break offer or conversation, with options
    GREETING = "greeting"
    ACK = "ack"  # the acknowledgement after a click


@dataclass(frozen=True, slots=True)
class Spoken:
    """What the bubble shows now (for the app, tests and the demo). ``repr``
    hides the words: a line may name an app."""

    request_id: int | None
    showing: Showing
    topic: Topic | None
    text: str
    expression: Expression
    replies: tuple[Reply, ...]
    lead: str = ""  # the line's lead-in, from the catalogue (``Line.lead``)

    def __repr__(self) -> str:
        topic = self.topic.value if self.topic is not None else None
        return (
            f"Spoken(request_id={self.request_id}, showing={self.showing.value}, "
            f"topic={topic}, text=<hidden>, replies={len(self.replies)})"
        )

    __str__ = __repr__


def _never() -> bool:
    return False


def _available_areas() -> Sequence[Rect]:
    # Looked up on each call, so a mock screen (the demo, tests) applies here too.
    return overlay_module.available_areas()


_BREAK_TOPICS = frozenset({Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.BREAK_REMINDER})


def tone_for(showing: Showing, topic: Topic | None) -> BubbleTone:
    """The bubble's look: greeting, check-in, break offer or acknowledgement."""
    if showing is Showing.GREETING:
        return BubbleTone.GREETING
    if showing is Showing.ACK:
        return BubbleTone.ACK
    return BubbleTone.BREAK if topic in _BREAK_TOPICS else BubbleTone.CHECK_IN


def linger(text: str) -> float:
    return min(max(len(text) * LINGER_PER_CHAR, LINGER_MIN), LINGER_MAX)


class SpeechController(QObject):
    def __init__(
        self,
        bus: EventBus,
        model: CharacterModel,
        policy: BehaviourPolicy,
        overlay: OverlayWindow,
        renderer: CharacterRenderer,
        *,
        chooser: LineChooser | None = None,
        bubble: SpeechBubble | None = None,
        on_dismiss: Callable[[], bool] | None = None,
        areas: Callable[[], Sequence[Rect]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        calm: Callable[[], bool] = _never,
        reduce_motion: Callable[[], bool] = _never,
    ) -> None:
        super().__init__()
        self._bus = bus
        self._model = model
        self._policy = policy
        self._overlay = overlay
        self._renderer = renderer
        self.chooser = chooser or LineChooser()
        self.bubble = bubble or SpeechBubble(overlay.window_mode)
        self._on_dismiss = on_dismiss
        self._areas = areas or _available_areas
        self._clock = clock
        # How the bubble moves: config.character.calm_mode, and the system's
        # Reduce Motion setting (``moyena.ui.macos.reduce_motion_enabled``,
        # kept current by the app).
        self._calm = calm
        self._reduce_motion = reduce_motion
        # Milestone 3A: hands over the fact a recollection is about, once, as
        # it is said. None: no memory, or nothing left to bring up.
        self.recollect: Callable[[], Recollection | None] | None = None
        # Asked once for each conversation the user opens: whether this is the
        # one, ever, in which she offers to remember. None: she never does.
        self.offer_memory: Callable[[], bool] | None = None
        self.spoken: Spoken | None = None
        self.said = 0  # lines shown since start (diagnostics, demo)
        self.answered = 0  # answers clicked since start: a number, never which
        self._unsubscribe: list[Callable[[], None]] = []

    # -- wiring ----------------------------------------------------------------------

    def attach(self) -> None:
        if self._unsubscribe:
            return
        self._unsubscribe = [
            self._bus.subscribe(CharacterStateChanged, self._on_state),
            self._bus.subscribe(PausedChanged, self._on_paused),
            self._bus.subscribe(VisibilityChanged, self._on_visibility),
        ]
        self._overlay.position_changed.connect(self.follow)
        self.bubble.replied.connect(self._on_reply)
        self.bubble.closed.connect(self._on_closed)
        self.bubble.timed_out.connect(self._on_timed_out)

    def shutdown(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        self.hide("quit")
        self.bubble.close()

    def elapsed(self, topic: Topic) -> int | None:
        """How long the user has been active, in minutes, for a topic that
        says so (a check-in after ``check_in_after``, a break offer after
        ``session_limit``): the policy's own session measure now, as the
        bubble shows, so a bubble held back by a cooldown, quiet time or a
        pause still says the real time. None when the topic names no time or
        the figure is uncertain (``elapsed_minutes`` has the rule); then the
        line names none. Never logged."""
        c = self._policy.config
        threshold = {
            Topic.CHECK_IN_ACTIVE: c.check_in_after,
            Topic.CHAT_STRETCH: c.check_in_after,
            Topic.BREAK_SESSION: c.session_limit,
        }.get(topic)
        if threshold is None:
            return None
        return elapsed_minutes(self._policy.session_seconds(self._clock()), threshold)

    def durations(
        self, elapsed: int | None = None, span: int | None = None, late: int | None = None
    ) -> Durations:
        """The placeholders' minutes: the measured ``elapsed`` time for
        ``{minutes}`` and ``{duration}``, the moment's own ``{span}`` and how
        ``{late}`` a follow-up is (None: no line may name it), the settings
        for ``{snooze}`` and ``{quiet}``."""
        c = self._policy.config
        return Durations(
            check_in=elapsed,
            session=elapsed,
            snooze=c.remind_later / 60.0,
            quiet=c.do_not_disturb / 60.0,
            span=span,
            late=late,
        )

    def span(self, request_id: int | None) -> int | None:
        """The figure of the moment this request is about, as a line may say
        it (``span_minutes``), or None."""
        context = None if request_id is None else self._policy.speech_context(request_id)
        return None if context is None else span_minutes(context.minutes)

    def late(self, request_id: int | None) -> int | None:
        """How late a bubble the user asked for comes, in minutes, or None:
        on time, not asked for, or the policy does not say
        (``SpeechContext.late_seconds``)."""
        context = None if request_id is None else self._policy.speech_context(request_id)
        return late_minutes(getattr(context, "late_seconds", None))

    # -- showing -----------------------------------------------------------------------

    def present(self, decision: BehaviourDecision) -> None:
        """The character has just shown a proactive request: put its words up.
        Called by ``StateReactions`` before it reports DISPLAYED."""
        topic = decision.topic or _DEFAULT_TOPIC.get(decision.kind)
        if topic is None:
            return
        elapsed = self.elapsed(topic)
        rid = decision.request_id
        app = self.app_words(rid)
        # Unsure how long it has been: a line that names no time. No app that
        # may be named: a line that names none. A break mentioned recently
        # (or turned down): a line that suggests none.
        # A break the user asked to hear about again may be mentioned.
        asked = rid is not None and self._policy.asked_for(rid)
        breaks = asked or self._policy.break_mention_allowed(self._clock())
        span, late = self.span(rid), self.late(rid)
        leave_out = leave_out_for(
            topic, elapsed_known=elapsed is not None, app=app, span_known=span is not None
        )
        # Milestone 1.1: an app that may be named also says what kind of app
        # it is, for the topics with lines for one kind (``category_for``).
        category = self.app_category(rid, topic) if app else None
        said = self._recollection() if topic is Topic.COMPANION_RECALL else None
        if said is not None:
            line = self.chooser.pick(said.shape, RECOLLECTIONS[said.shape])
        elif topic is Topic.COMPANION_RECALL:
            # The policy asked a moment ago, so this is a fault: small talk,
            # rather than a claim about a day nobody can vouch for.
            line = self.chooser.choose(Topic.COMPANION_CHAT, break_mentions=breaks)
        elif late is not None:
            lines = late_lines(topic)
            line = self.chooser.pick(lines, lines)
        elif decision.kind is DecisionKind.CONVERSATION and self._offers_memory():
            line = MEMORY_OFFER
        elif category is None:
            line = self.chooser.choose(topic, leave_out, break_mentions=breaks)
        else:
            line = self.chooser.choose(topic, leave_out, break_mentions=breaks, category=category)
        if line.break_themed and rid is not None:
            self._policy.note_break_mention(rid)
        if said is not None:
            text = render_recollection(line, said)
        else:
            text = render(line, self.durations(elapsed, span, late), app)
        lead = lead_in(line, text)
        replies = () if rid is None else self._policy.offerable(rid, line.replies)
        if decision.kind is DecisionKind.GREET:
            self._show(
                Spoken(rid, Showing.GREETING, topic, text, line.expression, (), lead),
                linger(text),
            )
        else:
            # An offer waits for an answer until the character's own deadline;
            # one that asks nothing (a hello) only needs reading time.
            timeout = None if replies else linger(text)
            self._show(
                Spoken(rid, Showing.OFFER, topic, text, line.expression, replies, lead), timeout
            )
        # DEBUG only: the policy logs the topic and the mode (identifiers, for
        # judging her timing), nothing logs the words or a reply.
        log.debug("Bubble #%s shown: %s", rid, topic.value)

    def _offers_memory(self) -> bool:
        return self.offer_memory is not None and self.offer_memory()

    def _recollection(self) -> Recollection | None:
        try:
            return self.recollect() if self.recollect is not None else None
        except Exception as exc:
            log.warning("A recollection could not be read (%s)", type(exc).__name__)
            return None

    def app_words(self, request_id: int | None) -> str:
        """How this request's line names the app ("" when it must not)."""
        if request_id is None:
            return ""
        context = self._policy.speech_context(request_id)
        if context is None:
            return ""
        return app_label(context.app, generic=context.generic_names)

    def app_category(self, request_id: int | None, topic: Topic) -> AppCategory | None:
        """The kind of app this request's line may lean on (None when it may
        name no app, or the topic has no lines for kinds of app). A category
        says what kind of app it is, never what the user does in it, and it
        only ever picks a line: it is never shown or logged."""
        if request_id is None:
            return None
        context = self._policy.speech_context(request_id)
        return category_for(topic, context.app if context is not None else None)

    def _show(self, spoken: Spoken, timeout: float | None) -> None:
        self.spoken = spoken
        self.said += 1
        self._renderer.speech_expression = spoken.expression
        if spoken.showing is not Showing.ACK:
            # Moyena winds up as her words appear (she ignores it in quiet
            # mode and under Reduce Motion). The two overlap by design.
            self._renderer.reactions.wind_up()
        self.bubble.calm = self._calm()
        self.bubble.reduce_motion = self._reduce_motion()
        self.bubble.present(
            spoken.text,
            [(r, reply_label(r, self.durations())) for r in spoken.replies],
            anchor=self.anchor(),
            areas=self._areas(),
            clear=self.click_area(),
            timeout=timeout,
            tone=tone_for(spoken.showing, spoken.topic),
            lead=spoken.lead,
        )
        self._overlay.update()

    def hide(self, why: str = "") -> None:
        if self.spoken is None and not self.bubble.isVisible():
            return
        if self.spoken is not None and why:
            log.debug("Bubble #%s hidden", self.spoken.request_id)
        self.spoken = None
        self.bubble.dismiss()
        self._renderer.speech_expression = None
        self._overlay.update()

    def anchor(self) -> Rect:
        """The character's body, in global coordinates."""
        o = self._overlay
        body = self._renderer.body_rect(o.width(), o.height())
        return Rect(
            o.x() + round(body.x()),
            o.y() + round(body.y()),
            max(1, round(body.width())),
            max(1, round(body.height())),
        )

    def click_area(self) -> Rect:
        """Where the character takes clicks (its body and the room it hops
        into, ``CharacterRenderer.hit_rect``), in global coordinates, rounded
        outwards. The bubble's window keeps clear of it."""
        o = self._overlay
        r = self._renderer.hit_rect(o.width(), o.height()).toAlignedRect()
        return Rect(o.x() + r.x(), o.y() + r.y(), max(1, r.width()), max(1, r.height()))

    def follow(self) -> None:
        if self.bubble.isVisible():
            self.bubble.follow(self.anchor(), self._areas(), self.click_area())

    def set_window_mode(self, mode: str) -> None:
        self.bubble.set_window_mode(mode)

    # -- the user's clicks ------------------------------------------------------------

    def _on_reply(self, reply: Reply) -> None:
        spoken = self.spoken
        if spoken is None or spoken.showing is not Showing.OFFER or spoken.request_id is None:
            return
        # Check with the policy first, so the ledger never ends ANSWERED (and
        # no acknowledgement shows) for a click the policy would refuse.
        valid = reply in spoken.replies and self._policy.accepts(spoken.request_id, reply)
        # Looked up before the feedback, which may make the app quiet.
        quiet_app = (
            self._policy.quiet_app_for(spoken.request_id) if reply is Reply.QUIET_HERE else None
        )
        if not valid or not self._model.answer():
            self.hide("option no longer valid")
            return
        self._renderer.reactions.answered(reply)  # her hop, nod or settle
        accepted = self._policy.feedback(spoken.request_id, reply, self._clock())
        self.answered += accepted
        # Which reply was chosen, or even that one was, is the user's own
        # answer: nothing about it is logged. The file outlives the session.
        if accepted and spoken.topic is not None and reply in _SNOOZES:
            self.chooser.note_snoozed(spoken.topic)  # its next offer today may nudge
        if accepted and quiet_app is not None:
            self._bus.publish(QuietAppRequested(app=quiet_app))
        if accepted and reply is Reply.WHAT_DO_YOU_KNOW:
            self._bus.publish(TransparencyRequested())
        if accepted and reply is Reply.NO_RECALL:
            self._bus.publish(RecallStopRequested())
        if accepted and reply is Reply.SHOW_ME_HOW:
            self._bus.publish(MemoryConsentRequested())
        ack = self.chooser.acknowledgement(reply)
        text = render(ack, self.durations())
        self._show(
            Spoken(
                spoken.request_id,
                Showing.ACK,
                spoken.topic,
                text,
                ack.expression,
                (),
                lead_in(ack, text),
            ),
            JOKE_SECONDS if reply is Reply.TELL_JOKE else ACK_SECONDS,
        )
        self._overlay.sync()  # the acknowledgement reaction

    def _on_closed(self) -> None:
        spoken = self.spoken
        if spoken is not None and spoken.showing is Showing.OFFER and self._on_dismiss is not None:
            self._on_dismiss()  # as a click on the character during an offer
        self.hide("closed by a click")

    def _on_timed_out(self) -> None:
        spoken = self.spoken
        self.hide()
        # Read, and nothing to answer: the check-in ends COMPLETED, not a "no".
        hello = spoken is not None and spoken.showing is Showing.OFFER and not spoken.replies
        if hello and self._model.complete_check_in():
            self._overlay.sync()

    # -- what else ends it ------------------------------------------------------------

    def _on_state(self, event: CharacterStateChanged) -> None:
        spoken = self.spoken
        if spoken is None:
            return
        if event.current in _HIDE_IN:
            self.hide(_HIDE_IN[event.current])
        elif (
            spoken.showing is Showing.OFFER
            and event.previous in OFFER_STATES
            and event.cause is not ExitCause.ANSWERED
        ):
            self.hide(f"offer ended ({event.cause.value})")

    def _on_paused(self, event: PausedChanged) -> None:
        if event.paused:
            self.hide("paused")

    def _on_visibility(self, event: VisibilityChanged) -> None:
        if not event.visible:
            self.hide("hidden")
