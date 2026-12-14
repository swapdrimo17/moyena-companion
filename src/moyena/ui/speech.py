"""Puts the policy's proactive requests into words on screen (Phase 5C.1).

The behaviour policy has decided that Moyena may speak, and the character has
entered the matching state (GREETING, CHECKING_IN or SUGGESTING_BREAK). Just
before the request counts as DISPLAYED, ``present`` picks a line for its topic
from the predefined catalogue, shows it in the speech bubble beside the
character and gives the character the line's expression.

What ends a bubble:

* An option clicked: the character answers (ANSWERED, a short
  acknowledgement reaction), the policy applies the feedback, and the bubble
  shows a short acknowledgement line for ``ACK_SECONDS``.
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
    ELAPSED_FIELDS,
    REPLY_LABELS,
    Durations,
    LineChooser,
    elapsed_minutes,
    lead_in,
    render,
)
from moyena.dialogue.feedback import Reply
from moyena.state.policy import BehaviourPolicy
from moyena.state.schema import BehaviourDecision, DecisionKind, Topic
from moyena.ui import overlay as overlay_module
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import BubbleTone, SpeechBubble

log = logging.getLogger(__name__)

ACK_SECONDS = 2.6  # the acknowledgement line after a click
LINGER_MIN, LINGER_MAX, LINGER_PER_CHAR = 3.0, 6.0, 0.06  # greetings

OFFER_STATES = frozenset({CharacterState.CHECKING_IN, CharacterState.SUGGESTING_BREAK})
_HIDE_IN = {CharacterState.DRAGGING: "picked up", CharacterState.SLEEPING: "asleep"}
_DEFAULT_TOPIC = {
    DecisionKind.GREET: Topic.GREET_RESUMED,
    DecisionKind.CHECK_IN: Topic.CHECK_IN_ACTIVE,
    DecisionKind.SUGGEST_BREAK: Topic.BREAK_SESSION,
}


class Showing(Enum):
    OFFER = "offer"  # a check-in or break offer, with options
    GREETING = "greeting"
    ACK = "ack"  # the acknowledgement after a click


@dataclass(frozen=True, slots=True)
class Spoken:
    """What the bubble shows now (for the app, tests and the demo)."""

    request_id: int | None
    showing: Showing
    topic: Topic | None
    text: str
    expression: Expression
    replies: tuple[Reply, ...]
    lead: str = ""  # the line's lead-in, from the catalogue (``Line.lead``)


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
        self.spoken: Spoken | None = None
        self.said = 0  # lines shown since start (diagnostics, demo)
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
            Topic.BREAK_SESSION: c.session_limit,
        }.get(topic)
        if threshold is None:
            return None
        return elapsed_minutes(self._policy.session_seconds(self._clock()), threshold)

    def durations(self, elapsed: int | None = None) -> Durations:
        """The placeholders' minutes: the measured ``elapsed`` time for
        ``{minutes}`` and ``{duration}`` (None: no line may name it), the
        settings for ``{snooze}`` and ``{quiet}``."""
        c = self._policy.config
        return Durations(
            check_in=elapsed,
            session=elapsed,
            snooze=c.remind_later / 60.0,
            quiet=c.do_not_disturb / 60.0,
        )

    # -- showing -----------------------------------------------------------------------

    def present(self, decision: BehaviourDecision) -> None:
        """The character has just shown a proactive request: put its words up.
        Called by ``StateReactions`` before it reports DISPLAYED."""
        topic = decision.topic or _DEFAULT_TOPIC.get(decision.kind)
        if topic is None:
            return
        elapsed = self.elapsed(topic)
        # Unsure how long it has been: a line that names no time.
        line = self.chooser.choose(topic, ELAPSED_FIELDS if elapsed is None else frozenset())
        text = render(line, self.durations(elapsed))
        lead = lead_in(line, text)
        rid = decision.request_id
        replies = line.replies
        if Reply.REMIND_LATER in replies and (rid is None or self._policy.reminders_left(rid) < 1):
            replies = tuple(r for r in replies if r is not Reply.REMIND_LATER)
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
        log.info(
            "Bubble #%s: %s (%s, %d option(s))",
            rid,
            topic.value,
            line.expression.value,
            len(replies),
        )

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
            [(r, REPLY_LABELS[r]) for r in spoken.replies],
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
            log.info("Bubble #%s hidden: %s", self.spoken.request_id, why)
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
        if not valid or not self._model.answer():
            self.hide("option no longer valid")
            return
        self._renderer.reactions.answered(reply)  # her hop, nod or settle
        accepted = self._policy.feedback(spoken.request_id, reply, self._clock())
        # Which reply was chosen is the user's own answer about themselves
        # ("just browsing", "still working"), so the log records only that
        # one was given. The file outlives the session; the answer must not.
        log.info(
            "Bubble #%d answered%s",
            spoken.request_id,
            "" if accepted else " (not applied)",
        )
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
            ACK_SECONDS,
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
