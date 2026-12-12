"""Deterministic behaviour policy: what, if anything, the companion should do.

The companion's default is to stay out of the way. A proactive behaviour
happens only when its evidence is confirmed, its cooldown has passed, it has
not already happened for the same episode, the user has not dismissed it, and
quiet mode is off. Every decision carries its reason and the list of
behaviours that were held back, so the diagnostics panel can show why the
character did or did not act.

Behaviours:
* GREET after a confirmed return, for one of two reasons kept apart
  (``BehaviourDecision.trigger``):
  - VISUAL_RETURN: the camera saw the user leave (presence ABSENT) for at
    least ``min_absence`` and then the user is PRESENT again;
  - SESSION_RESUMED: the computer was locked or asleep for at least
    ``min_session_gap`` and the user is PRESENT again (input or face).
  Inactivity alone never counts: reading without typing makes presence
  UNKNOWN, which is not an absence, so it cannot lead to a greeting. One
  greeting per episode; cooldown between greetings. A greeting is the lowest
  of the bubbles: it is skipped when a break offer or a check-in is due.
* STAY_QUIET while the user is idle or away: no reactions at all.
* SUGGEST_BREAK (optional, dismissible) when either fatigue evidence has been
  ELEVATED for ``fatigue_min_duration``, or the user has been continuously
  active for ``session_limit`` without a break. Once per episode; dismissal
  snoozes all break suggestions.

Delivery (Phase 4). A GREET or SUGGEST_BREAK decision is a *request*
(``decision.request_id``), tracked in ``self.interactions``. The character
side reports what happened through ``acknowledge()``. Only DISPLAYED counts as
delivered: it starts the cooldown. Until then:
  * the episode is spoken for (it is never requested twice), but no cooldown
    runs;
  * a REJECTED request (character busy) is issued again on a later tick, at
    most ``delivery_attempts`` times in all and ``retry_interval`` apart, and
    only while its context still holds (greet: the user is still PRESENT and
    the computer unlocked; break: same episode, user PRESENT and ACTIVE, not
    dismissed), the app is neither paused nor hidden, and quiet mode is off;
  * it EXPIRES ``greet_request_ttl`` / ``break_request_ttl`` after it was
    first made, or when the retry budget is used up; quiet mode or a change
    of context CANCELS it.
An interruption after display is still a delivery and is never retried.
Dismissal applies the dismiss snooze. Acknowledgements that do not fit the
request's current status (duplicates, late, unknown ids) are ignored.

Privacy: a decision's ``reason`` (and a request's) is categorical, such as
"fatigue evidence elevated", and may be logged. The evidence behind it, with
its measurements, goes only into ``decision.detail`` for the on-screen
diagnostics, and is never stored in the interaction ledger.

Phase 5C.1, proactive dialogue. The policy still decides whether and when;
the dialogue catalogue only supplies the words for a request's ``topic``.
* CHECK_IN (topic CHECK_IN_ACTIVE) once the computer has been in continuous
  use for ``check_in_after`` (25 min), once per session episode, only before
  the break offer is due. Computer activity is not proof of work, and the
  words say "active", never "working".
* CHECK_IN (topic CHECK_IN_RESUMED) when input comes back after
  ``extended_inactivity`` without any. Not a greeting: nobody is said to have
  left (reading without typing looks the same). A lock, sleep or camera
  return in that stretch is greeted instead, never both.
* The 60-minute break offer is the session break above (``session_limit``).
* ``frequency``: "off" stops check-ins (greetings and break offers keep their
  own switches: quiet mode and break reminders); "fewer" doubles every
  cooldown; "normal" keeps them.
* Spacing between bubbles of different kinds (greeting, check-in, break
  offer): see ``_held_for_others``. Every bubble waits ``bubble_gap`` after a
  shown bubble of another kind has closed, however it closed (the policy's
  own withdrawals included). Break offers come first: check-ins and greetings
  never start when a break offer is due within that gap, and a break offer
  held by the gap keeps its episode and follows as soon as the gap is over.
  Bubbles of the same kind keep their own cooldowns.
* Every request is revalidated just before it is shown (``revalidate``):
  quiet mode, pause, hide, don't-disturb, a locked screen, the user no longer
  present or active, or the episode over, and it is CANCELLED instead.
* Only an explicit click on an option is feedback (``feedback``), with
  session-only, bounded effects: don't disturb holds everything proactive for
  ``do_not_disturb``; remind me later offers the break again after
  ``remind_later`` (at most ``max_reminders`` per episode); "skip" is the
  same "not now" as closing the break offer: break offers wait
  ``dismiss_snooze``. The rest are acknowledged and passed to the
  ``FeedbackSink``. No reply changes a setting or outlives the session. A
  bubble ignored until it times out ends COMPLETED: no snooze, no
  preference, nothing recorded.

Camera (release fixes).
* ``set_camera_away``: reliable camera observations confirm that the user has
  left, and since when (the engine decides what counts as reliable). Nothing
  proactive starts while it holds, and pending requests are cancelled. An
  offer already on screen is withdrawn (``withdrawals``) only once the absence
  has lasted ``camera_withdraw_after``: CANCELLED, never an answer, never a
  dismissal. Without a camera opinion the rules above apply unchanged.
* A camera hold is not the user's answer, so whatever a request it cancels or
  withdraws had used up is given back (``_release``): its episode is no longer
  spoken for, the cooldown its display started is undone, a reminder it used
  is due again, and a greeting's return is still to be greeted. Once the user
  is back the same offer is eligible again under every other rule, one bubble
  at a time: a break offer first, then a check-in, then a greeting.
* ``forget_camera_data``: the camera ended. Everything the policy kept from it
  goes (the last human state, the camera-seen absence, the fatigue episode),
  and a fatigue break offer, pending or on screen, is withdrawn: its basis is
  gone. Computer-activity timers (session, check-ins, cooldowns) stay.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace

from moyena.character.interactions import (
    CHARACTER_OUTCOMES,
    InteractionKind,
    InteractionLedger,
    InteractionOutcome,
    InteractionRequest,
)
from moyena.dialogue.feedback import (
    REPLIES_FOR,
    FeedbackRecord,
    FeedbackSink,
    NullFeedbackSink,
    Reply,
)
from moyena.state.schema import (
    ActivityState,
    BehaviourDecision,
    ComputerState,
    DecisionKind,
    FatigueEvidence,
    GreetTrigger,
    HumanState,
    PresenceState,
    Topic,
)

# Phase 5C.1: how often Moyena speaks up on its own. "off" stops check-ins;
# "fewer" scales every cooldown by this factor.
FREQUENCIES: tuple[str, ...] = ("off", "fewer", "normal")
FREQUENCY_SCALE: dict[str, float] = {"off": 1.0, "fewer": 2.0, "normal": 1.0}

# Spacing between bubbles of different kinds (``_held_for_others``). A
# bubble's words can stay up a few seconds after its request has ended (a
# greeting's reading time, the acknowledgement after an answer), so the gap
# counts from this long after the end.
WORDS_LINGER = 10.0
# An offer times out on screen well within this (check-in 30 s, break offer
# 45 s). Used to look ahead: a check-in or greeting started now is gone by
# its request's ttl plus this.
ON_SCREEN = 60.0
# A bubble whose end was never reported counts as closed this long after it
# was shown, so a lost acknowledgement cannot hold every other bubble forever.
_MAX_ON_SCREEN = 600.0


@dataclass(frozen=True, slots=True)
class PolicyConfig:
    min_absence: float = 60.0  # camera-confirmed absence before a return is greeted
    min_session_gap: float = 300.0  # lock or sleep this long before a resume is greeted
    greet_cooldown: float = 600.0
    fatigue_min_duration: float = 60.0  # Phase 3.1 study: no added false alerts
    session_limit: float = 3600.0  # continuous activity before a break is offered
    session_reminder: bool = True  # the time-on-task reminder (user preference)
    break_resets_session: float = 300.0  # an idle/away stretch this long is a break
    break_cooldown: float = 1800.0
    dismiss_snooze: float = 3600.0  # "not now" (Skip, or closing the offer): no break offers
    # Delivery of proactive requests (Phase 4): see the module docstring.
    greet_request_ttl: float = 60.0  # a greeting later than this is no longer a welcome
    break_request_ttl: float = 600.0
    delivery_attempts: int = 3  # first try included
    retry_interval: float = 15.0  # at least this long between attempts
    # Phase 5C.1: check-ins, frequency and feedback (see the module docstring).
    check_in_after: float = 1500.0  # 25 min of continuous computer activity
    check_in_cooldown: float = 1800.0
    check_in_request_ttl: float = 60.0
    extended_inactivity: float = 900.0  # no input this long, then input: "hello again"
    resumed_window: float = 30.0  # how long after the input returns that may still be said
    frequency: str = "normal"  # one of FREQUENCIES
    do_not_disturb: float = 3600.0
    remind_later: float = 600.0
    max_reminders: int = 2  # "remind me later" re-offers per break episode
    # Quiet time between bubbles of different kinds, from the earlier one's
    # close (``_held_for_others``). Not scaled by ``frequency``: a minimum.
    bubble_gap: float = 300.0
    # How long the camera must keep confirming that nobody is there, with no
    # keyboard or mouse input either, before an offer already on screen is
    # taken down. New bubbles are held as soon as the absence is confirmed,
    # since holding loses nothing; taking one down mid-read is visible, so a
    # look away, a turned head or leaning out of view (a few seconds) must
    # not do it. Twenty seconds is well past such moments and still well
    # within the time an offer stays up (check-in 30 s, break offer 45 s).
    camera_withdraw_after: float = 20.0


_CANCELLED = InteractionOutcome.CANCELLED
_AWAY = "user away (camera)"

_NAMES = {
    InteractionKind.GREET: "greet",
    InteractionKind.SUGGEST_BREAK: "break",
    InteractionKind.CHECK_IN: "check-in",
}


@dataclass(frozen=True, slots=True)
class _Bubble:
    """The latest request that was shown: when, and when it closed."""

    request_id: int
    kind: InteractionKind
    shown: float
    ended: float | None = None  # None while it is on screen


@dataclass(frozen=True, slots=True)
class _Reminder:
    """A break offer the user asked to see again ("remind me later")."""

    episode: tuple[str, float]
    due: float
    count: int  # reminders asked for in this episode, this one included


@dataclass(frozen=True, slots=True)
class _Return:
    """The return a greeting is for, as the policy kept it before issuing."""

    greeted: float | None
    absent_since: float | None
    absence_credit: float
    unavailable_since: float | None
    unavailable_credit: float


@dataclass(frozen=True, slots=True)
class _Spent:
    """What issuing and showing one request used up, so that a camera hold
    that ends it can give it back (``_release``)."""

    offered: tuple[str, float | None] | None = None  # episode kind, its mark before
    reminder: _Reminder | None = None  # the "remind me later" it fulfilled
    greet: _Return | None = None  # a greeting: the return it covers, as kept before
    resumed: tuple[float, float, float] | None = None  # the input return it covered
    shown_at: float | None = None  # when it was displayed (its cooldown started)
    cooldown_before: float | None = None  # the cooldown's start before that


class BehaviourPolicy:
    def __init__(
        self, config: PolicyConfig | None = None, *, feedback: FeedbackSink | None = None
    ) -> None:
        self.config = config or PolicyConfig()
        if self.config.frequency not in FREQUENCIES:
            raise ValueError(f"frequency must be one of {FREQUENCIES}")
        if self.config.bubble_gap < 0:
            raise ValueError("bubble_gap must not be negative")
        self.quiet = False
        self.interactions = InteractionLedger()
        self.feedback_sink: FeedbackSink = feedback or NullFeedbackSink()
        self.reset()

    def reset(self) -> None:
        self._absent_since: float | None = None
        self._absence_credit = 0.0
        self._unavailable_since: float | None = None  # computer locked or asleep
        self._unavailable_credit = 0.0
        self._greeted_absence: float | None = None
        self._last_greet: float | None = None
        self._last_break: float | None = None
        self._snoozed_until: float | None = None
        # Episodes already spoken for, one entry per episode kind ("fatigue",
        # "session"; Phase 5C.1 adds "check_in" and "resumed"): the start time
        # of the latest one offered.
        # An episode key is (kind, start) and starts only move forward, so an
        # episode that started at or before the stored time is either that
        # episode or one that has already ended; neither is offered again.
        # Four entries at most, however long the app runs.
        self._offered_until: dict[str, float] = {}
        self._session_start: float | None = None
        self._inactive_since: float | None = None
        self._last_state: HumanState | None = None
        self._paused = False
        self._hidden = False
        self._greet_trigger: GreetTrigger | None = None  # of the pending greet request
        # Phase 5C.1
        self._last_check_in: float | None = None
        self._dnd_until: float | None = None  # "don't disturb", session-only
        self._reminder: _Reminder | None = None
        self._reminders_used: tuple[tuple[str, float], int] | None = None  # (episode, count)
        # The inactive stretch that just ended: (start, length, ended at).
        self._resumed: tuple[float, float, float] | None = None
        # The measured detail behind the open check-in, for the diagnostics only.
        self._check_in_detail = ""
        self._answered: deque[int] = deque(maxlen=32)  # request ids given feedback
        self._last_bubble: _Bubble | None = None  # for the spacing between kinds
        self._camera_away_since: float | None = None  # see set_camera_away()
        self._withdrawn: list[tuple[int, str]] = []  # closed on screen, not yet taken down
        self._spent: dict[int, _Spent] = {}  # by request id, see _release()
        for req in self.interactions.undelivered():
            self.interactions.record(req.id, InteractionOutcome.CANCELLED, req.created_at, "reset")

    # -- user controls -----------------------------------------------------

    def set_quiet(self, quiet: bool) -> None:
        self.quiet = quiet

    def set_session_reminder(self, enabled: bool, minutes: float | None = None) -> None:
        """Apply the user's time-on-task reminder preference."""
        changes: dict[str, object] = {"session_reminder": enabled}
        if minutes is not None:
            changes["session_limit"] = minutes * 60.0
        self.config = replace(self.config, **changes)  # type: ignore[arg-type]

    def set_paused(self, paused: bool) -> None:
        self._paused = paused

    def set_hidden(self, hidden: bool) -> None:
        """The character is hidden: nothing proactive could be seen."""
        self._hidden = hidden

    def dismiss(self, now: float) -> None:
        """The user said "not now" to a break offer (closed it, or Skip): no
        break offers for ``dismiss_snooze``. Session-only: no setting,
        frequency or preference changes, and nothing is saved."""
        self._snoozed_until = now + self.config.dismiss_snooze

    def set_frequency(self, level: str) -> None:
        """Phase 5C.1: "off", "fewer" or "normal" (see FREQUENCIES)."""
        if level not in FREQUENCIES:
            raise ValueError(f"frequency must be one of {FREQUENCIES}")
        self.config = replace(self.config, frequency=level)

    def set_check_in(self, minutes: float) -> None:
        """Phase 5C.1: the check-in threshold, in minutes of continuous activity."""
        self.config = replace(self.config, check_in_after=minutes * 60.0)

    def set_dialogue_preferences(
        self,
        *,
        frequency: str,
        check_in_minutes: float,
        do_not_disturb_minutes: float,
        remind_later_minutes: float,
    ) -> None:
        """Phase 5C.1: apply the user's check-in preferences (from the config)."""
        self.set_frequency(frequency)
        self.config = replace(
            self.config,
            check_in_after=check_in_minutes * 60.0,
            do_not_disturb=do_not_disturb_minutes * 60.0,
            remind_later=remind_later_minutes * 60.0,
        )

    def do_not_disturb_left(self, now: float) -> float:
        """Seconds of "don't disturb" left (0 when off)."""
        if self._dnd_until is None:
            return 0.0
        return max(0.0, self._dnd_until - now)

    def end_do_not_disturb(self) -> None:
        self._dnd_until = None

    def set_camera_away(self, since: float | None) -> None:
        """Reliable camera observations have confirmed, without a break, that
        the user has been away since ``since``; or None: the camera has no
        such opinion."""
        if isinstance(since, bool):
            raise TypeError("set_camera_away takes the time the absence began, or None")
        self._camera_away_since = since

    @property
    def _camera_away(self) -> bool:
        return self._camera_away_since is not None

    def forget_camera_data(self, now: float, state: HumanState | None = None) -> None:
        """The camera ended: drop everything taken from it. ``state`` replaces
        the last human state (already without camera data), or None."""
        self._camera_away_since = None
        self._last_state = state
        self._absent_since, self._absence_credit = None, 0.0  # seen by the camera
        self._offered_until.pop("fatigue", None)
        if self._reminder is not None and self._reminder.episode[0] == "fatigue":
            self._reminder = None
        if self._reminders_used is not None and self._reminders_used[0][0] == "fatigue":
            self._reminders_used = None
        for req in (*self.interactions.undelivered(), *self.interactions.displayed()):
            if req.episode[0] == "fatigue":
                if req.status is InteractionOutcome.DISPLAYED:
                    self._withdrawn.append((req.id, "camera off"))
                self._close(req, _CANCELLED, now, "camera off")

    def withdrawals(self, now: float) -> list[tuple[int, str]]:
        """Offers on screen that must be taken down now, with a categorical
        reason each. They are already CANCELLED here, so a late click on one
        is neither an answer nor a dismissal and starts no snooze. A camera
        absence takes an offer down only once it has lasted
        ``camera_withdraw_after``, and gives back what the offer used up."""
        since = self._camera_away_since
        if since is not None and now - since >= self.config.camera_withdraw_after:
            for req in self.interactions.displayed():
                if req.kind is not InteractionKind.GREET:  # a greeting asks nothing
                    self._close(req, _CANCELLED, now, _AWAY)
                    self._release(req)
                    self._withdrawn.append((req.id, _AWAY))
        found, self._withdrawn = self._withdrawn, []
        return found

    def _spend(self, req: InteractionRequest, spent: _Spent) -> None:
        """Note what issuing ``req`` used up. Entries of requests that ended
        any other way are dropped here, so this stays small."""
        for request_id in list(self._spent):
            known = self.interactions.get(request_id)
            if known is None or known.terminal:
                del self._spent[request_id]
        self._spent[req.id] = spent

    def _release(self, req: InteractionRequest) -> None:
        """A camera hold ended ``req``, not the user: give back what it used
        up, so the same offer is eligible again once the user is back."""
        spent = self._spent.pop(req.id, None)
        if spent is None:
            return
        if spent.offered is not None:
            kind, before = spent.offered
            if self._offered_until.get(kind) == req.episode[1]:
                if before is None:
                    del self._offered_until[kind]
                else:
                    self._offered_until[kind] = before
        if spent.reminder is not None and self._reminder is None:
            self._reminder = spent.reminder  # already due: offered again on the return
        if spent.shown_at is not None:
            if req.kind is InteractionKind.CHECK_IN and self._last_check_in == spent.shown_at:
                self._last_check_in = spent.cooldown_before
            elif req.kind is InteractionKind.SUGGEST_BREAK and self._last_break == spent.shown_at:
                self._last_break = spent.cooldown_before
        if spent.greet is not None:
            self._restore_return(spent.greet, req.episode[1])
        if spent.resumed is not None and self._resumed is None:
            self._resumed = spent.resumed  # still within its window, or dropped

    def _restore_return(self, r: _Return, episode: float) -> None:
        """A greeting for ``episode`` was given back: that return is still to
        be greeted. Anything newer the policy has seen since is kept."""
        if self._greeted_absence == episode:
            self._greeted_absence = r.greeted
        if self._absent_since is None and r.absent_since is not None:
            self._absent_since, self._absence_credit = r.absent_since, r.absence_credit
        if self._unavailable_since is None and r.unavailable_since is not None:
            self._unavailable_since = r.unavailable_since
            self._unavailable_credit = r.unavailable_credit

    def _blocked(self, now: float) -> str | None:
        if self._camera_away:
            return _AWAY
        if self.quiet:
            return "quiet mode"
        if self._paused:
            return "app paused"
        if self._hidden:
            return "app hidden"
        if self.do_not_disturb_left(now) > 0:
            return "don't disturb"
        return None

    def _scaled(self, seconds: float) -> float:
        return seconds * FREQUENCY_SCALE[self.config.frequency]

    # -- delivery acknowledgement -------------------------------------------

    def acknowledge(
        self, request_id: int, outcome: InteractionOutcome, now: float, detail: str = ""
    ) -> bool:
        """The character reports what happened to a request. Returns True if
        the outcome was applied; duplicates, outcomes that do not fit the
        request's status, unknown and finished requests are ignored."""
        if outcome not in CHARACTER_OUTCOMES:
            return False
        req = self.interactions.record(request_id, outcome, now, detail)
        if req is None:
            return False
        self._track_bubble(req, outcome, now)
        if outcome is InteractionOutcome.DISPLAYED:
            # Delivered: the cooldown starts now, at presentation.
            before: float | None = None
            if req.kind is InteractionKind.GREET:
                before, self._last_greet = self._last_greet, now
            elif req.kind is InteractionKind.CHECK_IN:
                before, self._last_check_in = self._last_check_in, now
            else:
                before, self._last_break = self._last_break, now
            spent = self._spent.get(req.id)
            if spent is not None:
                self._spent[req.id] = replace(spent, shown_at=now, cooldown_before=before)
        elif outcome is InteractionOutcome.DISMISSED and req.kind is InteractionKind.SUGGEST_BREAK:
            # Closing a break offer means "not now". Closing a check-in is not
            # an answer: the cooldown already runs, nothing else happens.
            self.dismiss(now)
        elif outcome is InteractionOutcome.REJECTED:
            if req.attempts >= self.config.delivery_attempts:
                self.interactions.record(
                    request_id, InteractionOutcome.EXPIRED, now, "retry budget used up"
                )
            elif now >= req.expires_at:
                self.interactions.record(request_id, InteractionOutcome.EXPIRED, now, "too late")
        return True

    def _track_bubble(
        self, req: InteractionRequest, outcome: InteractionOutcome, now: float
    ) -> None:
        """On screen, or just closed: the spacing between kinds runs from the
        close (``_held_for_others``)."""
        last = self._last_bubble
        if outcome is InteractionOutcome.DISPLAYED:
            self._last_bubble = _Bubble(req.id, req.kind, now)
        elif req.terminal and last is not None and last.request_id == req.id:
            self._last_bubble = replace(last, ended=now)

    def _already_offered(self, episode: tuple[str, float]) -> bool:
        kind, start = episode
        last = self._offered_until.get(kind)
        return last is not None and start <= last

    def offered_episodes(self) -> dict[str, float]:
        """Per episode kind, the start of the latest break episode offered."""
        return dict(self._offered_until)

    def _pending(self, kind: InteractionKind) -> InteractionRequest | None:
        found = self.interactions.undelivered(kind)
        return found[-1] if found else None

    def _close(
        self, req: InteractionRequest, outcome: InteractionOutcome, now: float, why: str
    ) -> None:
        """The policy ends a request itself. One that was on screen (taken
        down by ``withdrawals`` or ``forget_camera_data``) closes now for the
        spacing: the character's later acknowledgement of it is ignored, the
        request being finished already. One never shown starts no gap."""
        closed = self.interactions.record(req.id, outcome, now, why)
        if closed is not None:
            self._track_bubble(closed, outcome, now)
        if req.kind is InteractionKind.GREET:
            self._greet_trigger = None

    def _maintain_requests(self, s: HumanState, presence: str, computer: str) -> None:
        """Expire or cancel undelivered requests whose moment has passed."""
        now = s.timestamp
        for req in self.interactions.undelivered():
            if now >= req.expires_at:
                self._close(req, InteractionOutcome.EXPIRED, now, "not shown in time")
            elif self._camera_away:  # never held over: given back, offered on the return
                self._close(req, InteractionOutcome.CANCELLED, now, _AWAY)
                self._release(req)
            elif self.quiet:
                self._close(req, InteractionOutcome.CANCELLED, now, "quiet mode")
            elif self.do_not_disturb_left(now) > 0:
                self._close(req, InteractionOutcome.CANCELLED, now, "don't disturb")
            elif req.kind is InteractionKind.CHECK_IN:
                why = self._check_in_invalid(req, s, presence, computer)
                if why is not None:
                    self._close(req, InteractionOutcome.CANCELLED, now, why)
            elif req.kind is InteractionKind.GREET:
                if (
                    presence != PresenceState.PRESENT.value
                    or computer == ComputerState.LOCKED.value
                ):
                    self._close(req, InteractionOutcome.CANCELLED, now, "user no longer back")
            elif self._snoozed_until is not None and now < self._snoozed_until:
                self._close(req, InteractionOutcome.CANCELLED, now, "break offers dismissed")
            elif (
                presence != PresenceState.PRESENT.value
                or s.activity.state != ActivityState.ACTIVE.value
            ):
                self._close(req, InteractionOutcome.CANCELLED, now, "user no longer active")
            elif self._break_reason(s)[1] != req.episode:
                self._close(req, InteractionOutcome.CANCELLED, now, "break episode over")

    def _retry(
        self,
        kind: InteractionKind,
        now: float,
        blocked: str | None,
        suppressed: list[str],
        state: HumanState | None = None,
    ) -> InteractionRequest | None:
        """Issue a pending, rejected request again if the rules allow it now.
        With ``state``, it also waits for the spacing after other bubbles
        (``_held_for_others``)."""
        req = self._pending(kind)
        if req is None:
            return None
        name = _NAMES[kind]
        if req.status is not InteractionOutcome.REJECTED:
            suppressed.append(f"{name}: request #{req.id} awaiting delivery")
            return None
        if blocked:
            suppressed.append(f"{name}: retry held, {blocked}")
            return None
        wait = req.last_attempt_at + self.config.retry_interval - now
        if wait > 0:
            suppressed.append(f"{name}: character busy, retry in {wait:.0f} s")
            return None
        if state is not None and (why := self._held_for_others(kind, state)) is not None:
            suppressed.append(f"{name}: retry held, {why}")
            return None
        return self.interactions.retry(req.id, now)

    # -- bookkeeping -------------------------------------------------------

    def note_sleep(self, now: float, seconds: float) -> None:
        """The computer slept. Python's monotonic clock may not have counted
        that time, so it is credited to the current computer-unavailable
        episode explicitly. A sleep is not evidence that the user left."""
        if self._unavailable_since is None:
            self._unavailable_since = now
        self._unavailable_credit += seconds
        self._session_start = None  # a sleep is a break

    def session_seconds(self, now: float) -> float:
        if self._session_start is None:
            return 0.0
        if (
            self._inactive_since is not None
            and now - self._inactive_since >= self.config.break_resets_session
        ):
            return 0.0  # the current pause already counts as a break
        return now - self._session_start

    def cooldowns(self, now: float) -> dict[str, float]:
        c = self.config
        out = {}
        for name, last, length in (
            ("greet", self._last_greet, c.greet_cooldown),
            ("break", self._last_break, c.break_cooldown),
            ("check_in", self._last_check_in, c.check_in_cooldown),
        ):
            scaled = self._scaled(length)
            if last is not None and now - last < scaled:
                out[name] = round(scaled - (now - last), 1)
        if self._snoozed_until is not None and now < self._snoozed_until:
            out["dismissed"] = round(self._snoozed_until - now, 1)
        dnd = self.do_not_disturb_left(now)
        if dnd > 0:
            out["do_not_disturb"] = round(dnd, 1)
        if self._reminder is not None:
            out["reminder"] = round(max(0.0, self._reminder.due - now), 1)
        gap = self._gap_left(None, now)
        if gap > 0:
            out["bubble_gap"] = round(gap, 1)  # for bubbles of another kind
        return out

    def _track_session(self, s: HumanState) -> None:
        now = s.timestamp
        engaged = (
            s.activity.state == ActivityState.ACTIVE.value
            and s.presence.state != PresenceState.ABSENT.value
        )
        if engaged:
            if self._inactive_since is not None:
                gap = now - self._inactive_since
                if gap >= self.config.break_resets_session:
                    self._session_start = None  # that pause was a real break
                if gap >= self.config.extended_inactivity:
                    self._resumed = (self._inactive_since, gap, now)  # Phase 5C.1
                self._inactive_since = None
            if self._session_start is None:
                self._session_start = now
        elif self._inactive_since is None:
            self._inactive_since = now

    # -- decision ----------------------------------------------------------

    def decide(self, s: HumanState) -> BehaviourDecision:  # noqa: PLR0911, PLR0912, PLR0915 (flat rule list)
        now = s.timestamp
        self._last_state = s
        self._track_session(s)
        presence = s.presence.state
        if presence == PresenceState.ABSENT.value and self._absent_since is None:
            self._absent_since = s.presence.since
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        if computer == ComputerState.LOCKED.value and self._unavailable_since is None:
            assert s.computer is not None
            self._unavailable_since = s.computer.since
        suppressed: list[str] = []
        cooldowns = self.cooldowns(now)
        blocked = self._blocked(now)
        self._maintain_requests(s, presence, computer)
        if self._resumed is not None and now - self._resumed[2] > self.config.resumed_window:
            self._resumed = None

        # 1. Greeting after a confirmed return. An UNKNOWN stretch in between
        #    does not end an episode; the user must be PRESENT again, and for a
        #    resumed session the computer must be available again.
        #    While the camera sees nobody the return is left for later, not used.
        kept, resumed = self._return_kept(), self._resumed
        greet = self._greeting(s, presence, computer, suppressed, consume=not self._camera_away)
        if greet is not None:
            if not self._camera_away:
                self._resumed = None  # one hello per return: the greeting covers it
            trigger, gap, episode = greet
            if self._greeted_absence == episode:
                suppressed.append("greet: already greeted for this return")
            elif blocked:
                suppressed.append(f"greet: {blocked}")
            elif "greet" in cooldowns:
                suppressed.append(f"greet: cooldown {cooldowns['greet']:.0f} s")
            elif (held := self._held_for_others(InteractionKind.GREET, s)) is not None:
                suppressed.append(f"greet: {held}")
            elif self._check_in_first(s, presence, blocked, cooldowns):
                # One bubble on a return, the higher one: like a greeting
                # before a break offer, this one is skipped, not moved.
                suppressed.append("greet: a check-in comes first")
            else:
                older = self._pending(InteractionKind.GREET)
                if older is not None:
                    self._close(older, InteractionOutcome.CANCELLED, now, "a newer return")
                self._greeted_absence = episode  # spoken for, delivered or not
                # How long is measured by the camera: for the diagnostics, not the log.
                what = (
                    "away"
                    if trigger is GreetTrigger.VISUAL_RETURN
                    else "with the computer locked or asleep"
                )
                topic = (
                    Topic.GREET_RETURN
                    if trigger is GreetTrigger.VISUAL_RETURN
                    else Topic.GREET_RESUMED
                )
                req = self.interactions.issue(
                    InteractionKind.GREET,
                    f"user back after being {what}",
                    ("greet", episode),
                    now,
                    self.config.greet_request_ttl,
                    topic=topic.value,
                )
                self._greet_trigger = trigger
                self._spend(req, _Spent(greet=kept, resumed=resumed))
                return self._request(
                    DecisionKind.GREET,
                    req,
                    now,
                    suppressed,
                    trigger,
                    detail=f"gone for {gap / 60:.1f} min",
                )
        retry = self._retry(InteractionKind.GREET, now, blocked, suppressed, s)
        if retry is not None:
            return self._request(DecisionKind.GREET, retry, now, suppressed, self._greet_trigger)

        # 2. Quiet while idle or away.
        if presence == PresenceState.ABSENT.value or s.activity.state == ActivityState.IDLE.value:
            why = "user away" if presence == PresenceState.ABSENT.value else "user idle"
            return self._out(DecisionKind.STAY_QUIET, why, now, suppressed)
        if self._camera_away:
            return self._out(DecisionKind.STAY_QUIET, "user away (camera)", now, suppressed)

        # 3. Optional break suggestion on sustained evidence.
        reason, episode_key = self._break_reason(s)
        rem = self._reminder
        if rem is not None and rem.episode != episode_key:
            self._reminder = rem = None  # that episode is over: nothing to remind of
        if reason is not None and episode_key is not None:
            held = self._held_for_others(InteractionKind.SUGGEST_BREAK, s)
            if self._pending(InteractionKind.SUGGEST_BREAK) is not None:
                retry = self._retry(InteractionKind.SUGGEST_BREAK, now, blocked, suppressed, s)
                if retry is not None:
                    detail = self._break_detail(s)
                    return self._request(
                        DecisionKind.SUGGEST_BREAK, retry, now, suppressed, detail=detail
                    )
            elif rem is not None:
                # The user asked for this one: no cooldown, but every other rule.
                if now < rem.due:
                    suppressed.append(f"break: reminder in {rem.due - now:.0f} s")
                elif blocked:
                    suppressed.append(f"break: reminder held, {blocked}")
                elif "dismissed" in cooldowns:
                    suppressed.append(f"break: dismissed, {cooldowns['dismissed']:.0f} s left")
                elif presence != PresenceState.PRESENT.value:
                    suppressed.append("break: reminder held, presence not confirmed")
                elif held is not None:
                    suppressed.append(f"break: reminder held, {held}")
                else:
                    self._reminder = None
                    self._yield_to_break(now)
                    req = self.interactions.issue(
                        InteractionKind.SUGGEST_BREAK,
                        f"reminder the user asked for ({reason})",
                        episode_key,
                        now,
                        self.config.break_request_ttl,
                        topic=Topic.BREAK_REMINDER.value,
                    )
                    self._spend(req, _Spent(reminder=rem))
                    detail = self._break_detail(s)
                    return self._request(
                        DecisionKind.SUGGEST_BREAK, req, now, suppressed, detail=detail
                    )
            elif self._already_offered(episode_key):
                suppressed.append("break: already suggested for this episode")
            elif blocked:
                suppressed.append(f"break: {blocked}")
            elif "dismissed" in cooldowns:
                suppressed.append(f"break: dismissed, {cooldowns['dismissed']:.0f} s left")
            elif "break" in cooldowns:
                suppressed.append(f"break: cooldown {cooldowns['break']:.0f} s")
            elif presence != PresenceState.PRESENT.value:
                suppressed.append("break: presence not confirmed")
            elif held is not None:
                # Delayed, not lost: the episode is not spoken for yet.
                suppressed.append(f"break: {held}")
            else:
                before = self._offered_until.get(episode_key[0])
                self._offered_until[episode_key[0]] = episode_key[1]  # spoken for
                self._yield_to_break(now)
                topic = Topic.BREAK_SESSION if episode_key[0] == "session" else Topic.BREAK_FATIGUE
                req = self.interactions.issue(
                    InteractionKind.SUGGEST_BREAK,
                    reason,
                    episode_key,
                    now,
                    self.config.break_request_ttl,
                    topic=topic.value,
                )
                self._spend(req, _Spent(offered=(episode_key[0], before)))
                detail = self._break_detail(s)
                return self._request(
                    DecisionKind.SUGGEST_BREAK, req, now, suppressed, detail=detail
                )

        # 4. Phase 5C.1: a check-in after sustained activity, or when input
        #    returns after a long quiet stretch.
        check = self._check_in(s, presence, blocked, cooldowns, suppressed)
        if check is not None:
            return self._request(
                DecisionKind.CHECK_IN, check, now, suppressed, detail=self._check_in_detail
            )
        if s.fatigue.state == FatigueEvidence.INSUFFICIENT.value:
            why = "nothing to do (fatigue evidence insufficient)"
        else:
            why = "nothing to do"
        return self._out(DecisionKind.NONE, why, now, suppressed)

    def _return_kept(self) -> _Return:
        return _Return(
            self._greeted_absence,
            self._absent_since,
            self._absence_credit,
            self._unavailable_since,
            self._unavailable_credit,
        )

    def _greeting(
        self,
        s: HumanState,
        presence: str,
        computer: str,
        suppressed: list[str],
        *,
        consume: bool = True,
    ) -> tuple[GreetTrigger, float, float] | None:
        """Ends any episode the user has just returned from (unless not
        ``consume``). Returns the trigger, gap and episode key if a greeting
        is warranted (before cooldowns)."""
        c = self.config
        if presence != PresenceState.PRESENT.value:
            return None
        candidates: list[tuple[GreetTrigger, float, float]] = []
        if self._absent_since is not None:
            gap = max(0.0, s.presence.since - self._absent_since) + self._absence_credit
            candidates.append((GreetTrigger.VISUAL_RETURN, gap, self._absent_since))
            if gap < c.min_absence:
                suppressed.append(f"greet: away only {gap:.0f} s")
            if consume:
                self._absent_since, self._absence_credit = None, 0.0
        if self._unavailable_since is not None and computer != ComputerState.LOCKED.value:
            back = s.computer.since if s.computer is not None else s.timestamp
            gap = max(0.0, back - self._unavailable_since) + self._unavailable_credit
            candidates.append((GreetTrigger.SESSION_RESUMED, gap, self._unavailable_since))
            if gap < c.min_session_gap:
                suppressed.append(f"greet: computer unavailable only {gap:.0f} s")
            if consume:
                self._unavailable_since, self._unavailable_credit = None, 0.0
        limits = {
            GreetTrigger.VISUAL_RETURN: c.min_absence,
            GreetTrigger.SESSION_RESUMED: c.min_session_gap,
        }
        good = [x for x in candidates if x[1] >= limits[x[0]]]
        if not good:
            return None
        # A visual return is the stronger evidence; one greeting covers both.
        good.sort(key=lambda x: x[0] is not GreetTrigger.VISUAL_RETURN)
        return good[0]

    def _break_detail(self, s: HumanState) -> str:
        """The evidence behind the current break reason, with its numbers.
        For the on-screen diagnostics only: never logged, never stored."""
        now = s.timestamp
        _reason, episode = self._break_reason(s)
        if episode is None:
            return ""
        if episode[0] == "fatigue":
            f = s.fatigue
            return f"fatigue evidence elevated for {(now - f.since) / 60:.0f} min: " + "; ".join(
                f.evidence
            )
        return f"active for {self.session_seconds(now) / 60:.0f} min without a break"

    def _break_reason(self, s: HumanState) -> tuple[str | None, tuple[str, float] | None]:
        """The categorical reason (safe to log) and episode key of a break
        offer warranted now; ``_break_detail`` has the evidence."""
        c = self.config
        now = s.timestamp
        f = s.fatigue
        if f.state == FatigueEvidence.ELEVATED.value and now - f.since >= c.fatigue_min_duration:
            return "fatigue evidence elevated", ("fatigue", f.since)
        session = self.session_seconds(now)
        if c.session_reminder and self._session_start is not None and session >= c.session_limit:
            return "active without a break", ("session", self._session_start)
        return None, None

    # -- Phase 5C.1: check-ins ----------------------------------------------

    def _check_in_candidate(
        self, s: HumanState
    ) -> tuple[Topic, tuple[str, float], str, str] | None:
        """The check-in warranted now, before any rule that may hold it back:
        its topic, episode, categorical reason and (diagnostics only) detail."""
        c = self.config
        now = s.timestamp
        if self._resumed is not None:
            start, gap, _ended = self._resumed
            return (
                Topic.CHECK_IN_RESUMED,
                ("resumed", start),
                "input again after a long stretch without any",
                f"input again after {gap / 60:.0f} min without any",
            )
        session = self.session_seconds(now)
        before_break = not c.session_reminder or session < c.session_limit
        if self._session_start is not None and session >= c.check_in_after and before_break:
            return (
                Topic.CHECK_IN_ACTIVE,
                ("check_in", self._session_start),
                "computer in continuous use",
                f"computer active for {session / 60:.0f} min",
            )
        return None

    def _check_in(
        self,
        s: HumanState,
        presence: str,
        blocked: str | None,
        cooldowns: dict[str, float],
        suppressed: list[str],
    ) -> InteractionRequest | None:
        now = s.timestamp
        name = _NAMES[InteractionKind.CHECK_IN]
        if self._pending(InteractionKind.CHECK_IN) is not None:
            return self._retry(InteractionKind.CHECK_IN, now, blocked, suppressed, s)
        found = self._check_in_candidate(s)
        if found is None:
            return None
        topic, episode, reason, detail = found
        resumed = self._resumed if topic is Topic.CHECK_IN_RESUMED else None
        if topic is Topic.CHECK_IN_RESUMED:
            self._resumed = None  # said or not, this return is handled now
        held = self._check_in_held(s, episode, presence, blocked, cooldowns)
        if held is not None:
            suppressed.append(f"{name}: {held}")
            return None
        before = self._offered_until.get(episode[0])
        self._offered_until[episode[0]] = episode[1]  # spoken for
        self._check_in_detail = detail  # shown with this request's retries too
        req = self.interactions.issue(
            InteractionKind.CHECK_IN,
            reason,
            episode,
            now,
            self.config.check_in_request_ttl,
            topic=topic.value,
        )
        self._spend(req, _Spent(offered=(episode[0], before), resumed=resumed))
        return req

    def _check_in_held(  # noqa: PLR0911 (rule list)
        self,
        s: HumanState,
        episode: tuple[str, float],
        presence: str,
        blocked: str | None,
        cooldowns: dict[str, float],
    ) -> str | None:
        """Why a check-in for ``episode`` must not start now, or None."""
        if self.config.frequency == "off":
            return "check-ins off"
        if self._already_offered(episode):
            return "already checked in for this episode"
        if blocked:
            return blocked
        if "check_in" in cooldowns:
            return f"cooldown {cooldowns['check_in']:.0f} s"
        if presence != PresenceState.PRESENT.value:
            return "presence not confirmed"
        if s.activity.state != ActivityState.ACTIVE.value:
            return "computer not active"
        return self._held_for_others(InteractionKind.CHECK_IN, s)

    def _check_in_first(
        self, s: HumanState, presence: str, blocked: str | None, cooldowns: dict[str, float]
    ) -> bool:
        """Whether a check-in is pending, or would start on this tick: a
        greeting then gives way to it (break offer, check-in, greeting)."""
        if self._pending(InteractionKind.CHECK_IN) is not None:
            return True
        found = self._check_in_candidate(s)
        if found is None or found[0] is not Topic.CHECK_IN_ACTIVE:
            return False
        return self._check_in_held(s, found[1], presence, blocked, cooldowns) is None

    def _check_in_invalid(
        self, req: InteractionRequest, s: HumanState, presence: str, computer: str
    ) -> str | None:
        """Why a check-in request no longer fits the moment, or None."""
        if self.config.frequency == "off":
            return "check-ins off"
        if computer == ComputerState.LOCKED.value:
            return "screen locked"
        if (
            presence != PresenceState.PRESENT.value
            or s.activity.state != ActivityState.ACTIVE.value
        ):
            return "user no longer active"
        if req.topic == Topic.CHECK_IN_ACTIVE.value and req.episode != (
            "check_in",
            self._session_start,
        ):
            return "session over"
        return None

    # -- spacing between bubbles of different kinds ---------------------------
    #
    # The rule (break offers first, then check-ins, then greetings):
    # 1. A bubble waits until ``bubble_gap`` (plus WORDS_LINGER) has passed
    #    since a shown bubble of another kind closed, however it closed (the
    #    character reported it, or the policy withdrew it: ``_close``); while
    #    that bubble is on screen the gap has not started. Measured from the
    #    close, not from when it was shown, so the user always has the full
    #    gap free of bubbles, however long the earlier one stayed up. A
    #    request that was never shown starts no gap.
    # 2. A check-in or greeting never starts while a break offer is pending,
    #    due, or foreseeably due before the check-in or greeting could be
    #    over and the gap passed (a session about to reach ``session_limit``,
    #    a "remind me later" about to come due, fatigue evidence about to
    #    count). Being that early, it is skipped, not moved.
    # 3. A break offer (a reminder too, and a retry) also waits for rule 1's
    #    gap after a shown bubble of another kind. It is only delayed, never
    #    lost: its episode is not spoken for until it is issued, so it is
    #    issued on the first tick after the gap, if its own rules still allow
    #    it, and revalidated as usual. When it is issued, an undelivered
    #    check-in or greeting gives way to it. Rule 2 means no check-in or
    #    greeting stands in front of a break offer that could be foreseen, so
    #    only one that could not (fatigue evidence that turns elevated right
    #    after a check-in) is delayed.
    # Bubbles of the same kind keep their own cooldowns.

    def _gap_left(self, kind: InteractionKind | None, now: float) -> float:
        """Seconds before a bubble of ``kind`` may follow the latest bubble of
        another kind (None: of any kind)."""
        last = self._last_bubble
        gap = self.config.bubble_gap
        if last is None or last.kind is kind or gap <= 0:
            return 0.0
        end = last.ended if last.ended is not None else min(now, last.shown + _MAX_ON_SCREEN)
        return max(0.0, end + WORDS_LINGER + gap - now)

    def _break_ahead(self, s: HumanState, within: float) -> bool:
        """Whether a break offer is pending, or will be due within ``within``
        seconds as far as can be foreseen now (rule 2 above)."""
        if self._pending(InteractionKind.SUGGEST_BREAK) is not None:
            return True
        c = self.config
        now = s.timestamp
        horizon = now + within
        snoozed = self._snoozed_until or now
        cooled = now
        if self._last_break is not None:
            cooled = self._last_break + self._scaled(c.break_cooldown)
        rem = self._reminder
        if rem is not None and rem.episode == self._break_reason(s)[1]:
            return max(rem.due, snoozed) <= horizon  # it does not wait for the cooldown
        due: list[float] = []
        f = s.fatigue
        if f.state == FatigueEvidence.ELEVATED.value and not self._already_offered(
            ("fatigue", f.since)
        ):
            due.append(f.since + c.fatigue_min_duration)
        start = self._session_start
        if (
            c.session_reminder
            and start is not None
            and self.session_seconds(now) > 0
            and not self._already_offered(("session", start))
        ):
            due.append(start + c.session_limit)
        return any(max(d, snoozed, cooled) <= horizon for d in due)

    def _held_for_others(self, kind: InteractionKind, s: HumanState) -> str | None:
        """Why a bubble of ``kind`` must not start now because of another kind
        of bubble, or None. Categorical text first; the seconds left are for
        the diagnostics panel only (``suppressed`` is never logged)."""
        c = self.config
        if kind is not InteractionKind.SUGGEST_BREAK:
            ttl = c.greet_request_ttl if kind is InteractionKind.GREET else c.check_in_request_ttl
            if self._break_ahead(s, c.bubble_gap + ttl + ON_SCREEN + WORDS_LINGER):
                return "a break offer comes first"
        left = self._gap_left(kind, s.timestamp)
        if left > 0:
            return f"spacing after another bubble, {left:.0f} s left"
        return None

    def _yield_to_break(self, now: float) -> None:
        """A break offer is being issued: an undelivered check-in or greeting
        gives way to it (rule 3)."""
        for req in self.interactions.undelivered():
            if req.kind is not InteractionKind.SUGGEST_BREAK:
                self._close(req, _CANCELLED, now, "a break offer comes first")

    # -- Phase 5C.1: revalidation and feedback --------------------------------

    def revalidate(self, request_id: int, now: float) -> str | None:
        """Check a request once more right before it is shown. Returns None if
        it may be shown; otherwise why not, and the request is closed
        (CANCELLED, or EXPIRED when too late) so it is never shown later."""
        req = self.interactions.get(request_id)
        if req is None or not req.undelivered:
            return "not pending"
        why = self._invalid(req, now)
        if why is not None:
            outcome = InteractionOutcome.EXPIRED if why == "too late" else _CANCELLED
            self._close(req, outcome, now, f"revalidated: {why}")
            if why == _AWAY:
                self._release(req)
        return why

    def _invalid(self, req: InteractionRequest, now: float) -> str | None:  # noqa: PLR0911 (rule list)
        blocked = self._blocked(now)
        if blocked:
            return blocked
        if now >= req.expires_at:
            return "too late"
        s = self._last_state
        if s is None:
            return None
        presence = s.presence.state
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        if req.kind is InteractionKind.CHECK_IN:
            return self._check_in_invalid(req, s, presence, computer)
        if computer == ComputerState.LOCKED.value:
            return "screen locked"
        if presence != PresenceState.PRESENT.value:
            return "user not present"
        if req.kind is InteractionKind.SUGGEST_BREAK:
            if s.activity.state != ActivityState.ACTIVE.value:
                return "user no longer active"
            if self._break_reason(s)[1] != req.episode:
                return "break episode over"
        return None

    def reminders_left(self, request_id: int) -> int:
        """How many more "remind me later" re-offers this break episode allows."""
        req = self.interactions.get(request_id)
        if req is None or req.kind is not InteractionKind.SUGGEST_BREAK:
            return 0
        used = self._reminders_used
        count = used[1] if used is not None and used[0] == req.episode else 0
        return max(0, self.config.max_reminders - count)

    def accepts(self, request_id: int, reply: Reply) -> bool:
        """Whether ``feedback`` would take ``reply`` for this request now: it
        was shown, is not yet answered, and the reply fits its kind. Changes
        nothing, so the bubble can check before the character reacts."""
        req = self.interactions.get(request_id)
        if req is None or request_id in self._answered:
            return False
        if req.status not in (InteractionOutcome.DISPLAYED, InteractionOutcome.ANSWERED):
            return False
        return reply in REPLIES_FOR[req.kind]

    def feedback(self, request_id: int, reply: Reply, now: float) -> bool:
        """The user clicked ``reply`` on a request's bubble. Applies its
        session-only effect and passes it to the feedback sink. Returns False
        (and does nothing) unless ``accepts`` holds."""
        if not self.accepts(request_id, reply):
            return False
        req = self.interactions.get(request_id)
        assert req is not None
        self._answered.append(request_id)
        c = self.config
        if reply is Reply.DONT_DISTURB:
            self._dnd_until = now + c.do_not_disturb
            self._reminder = None
            for pending in self.interactions.undelivered():
                self._close(pending, _CANCELLED, now, "don't disturb")
        elif reply is Reply.REMIND_LATER:
            left = self.reminders_left(request_id)
            if left > 0:
                count = c.max_reminders - left + 1
                self._reminders_used = (req.episode, count)
                self._reminder = _Reminder(req.episode, now + c.remind_later, count)
        elif reply is Reply.SKIP:
            # "Not now", exactly like closing the offer: the same snooze, and
            # no preference change (only the session's own state is touched).
            self._reminder = None
            self.dismiss(now)
        elif reply is Reply.TAKE_BREAK:
            self._reminder = None
        self.feedback_sink.record(FeedbackRecord(now, req.id, req.kind, req.topic, reply))
        return True

    def _request(
        self,
        kind: DecisionKind,
        req: InteractionRequest,
        now: float,
        suppressed: list[str],
        trigger: GreetTrigger | None = None,
        *,
        detail: str = "",
    ) -> BehaviourDecision:
        reason = req.reason
        if req.attempts > 1:
            reason += f" (attempt {req.attempts} of {self.config.delivery_attempts})"
        return self._out(kind, reason, now, suppressed, trigger, req, detail=detail)

    def _out(  # noqa: PLR0917 (internal)
        self,
        kind: DecisionKind,
        reason: str,
        now: float,
        suppressed: list[str],
        trigger: GreetTrigger | None = None,
        req: InteractionRequest | None = None,
        *,
        detail: str = "",
    ) -> BehaviourDecision:
        return BehaviourDecision(
            kind,
            reason,
            now,
            tuple(suppressed),
            self.cooldowns(now),
            trigger,
            detail=detail,
            request_id=None if req is None else req.id,
            attempt=0 if req is None else req.attempts,
            topic=Topic(req.topic) if req is not None and req.topic else None,
        )
