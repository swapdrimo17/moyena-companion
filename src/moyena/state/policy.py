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
  greeting per episode; cooldown between greetings.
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
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from moyena.character.interactions import (
    CHARACTER_OUTCOMES,
    InteractionKind,
    InteractionLedger,
    InteractionOutcome,
    InteractionRequest,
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
)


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
    dismiss_snooze: float = 3600.0
    # Delivery of proactive requests (Phase 4): see the module docstring.
    greet_request_ttl: float = 60.0  # a greeting later than this is no longer a welcome
    break_request_ttl: float = 600.0
    delivery_attempts: int = 3  # first try included
    retry_interval: float = 15.0  # at least this long between attempts


_NAMES = {InteractionKind.GREET: "greet", InteractionKind.SUGGEST_BREAK: "break"}


class BehaviourPolicy:
    def __init__(self, config: PolicyConfig | None = None) -> None:
        self.config = config or PolicyConfig()
        self.quiet = False
        self.interactions = InteractionLedger()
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
        # Break episodes already spoken for, one entry per episode kind
        # ("fatigue", "session"): the start time of the latest one offered.
        # An episode key is (kind, start) and starts only move forward, so an
        # episode that started at or before the stored time is either that
        # episode or one that has already ended; neither is offered again.
        # Two entries at most, however long the app runs.
        self._offered_until: dict[str, float] = {}
        self._session_start: float | None = None
        self._inactive_since: float | None = None
        self._last_state: HumanState | None = None
        self._paused = False
        self._hidden = False
        self._greet_trigger: GreetTrigger | None = None  # of the pending greet request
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
        """The user dismissed a suggestion: no break suggestions for a while."""
        self._snoozed_until = now + self.config.dismiss_snooze

    def _blocked(self) -> str | None:
        if self.quiet:
            return "quiet mode"
        if self._paused:
            return "app paused"
        if self._hidden:
            return "app hidden"
        return None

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
        if outcome is InteractionOutcome.DISPLAYED:
            # Delivered: the cooldown starts now, at presentation.
            if req.kind is InteractionKind.GREET:
                self._last_greet = now
            else:
                self._last_break = now
        elif outcome is InteractionOutcome.DISMISSED:
            self.dismiss(now)
        elif outcome is InteractionOutcome.REJECTED:
            if req.attempts >= self.config.delivery_attempts:
                self.interactions.record(
                    request_id, InteractionOutcome.EXPIRED, now, "retry budget used up"
                )
            elif now >= req.expires_at:
                self.interactions.record(request_id, InteractionOutcome.EXPIRED, now, "too late")
        return True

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
        self.interactions.record(req.id, outcome, now, why)
        if req.kind is InteractionKind.GREET:
            self._greet_trigger = None

    def _maintain_requests(self, s: HumanState, presence: str, computer: str) -> None:
        """Expire or cancel undelivered requests whose moment has passed."""
        now = s.timestamp
        for req in self.interactions.undelivered():
            if now >= req.expires_at:
                self._close(req, InteractionOutcome.EXPIRED, now, "not shown in time")
            elif self.quiet:
                self._close(req, InteractionOutcome.CANCELLED, now, "quiet mode")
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
        self, kind: InteractionKind, now: float, blocked: str | None, suppressed: list[str]
    ) -> InteractionRequest | None:
        """Issue a pending, rejected request again if the rules allow it now."""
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
        ):
            if last is not None and now - last < length:
                out[name] = round(length - (now - last), 1)
        if self._snoozed_until is not None and now < self._snoozed_until:
            out["dismissed"] = round(self._snoozed_until - now, 1)
        return out

    def _track_session(self, s: HumanState) -> None:
        now = s.timestamp
        engaged = (
            s.activity.state == ActivityState.ACTIVE.value
            and s.presence.state != PresenceState.ABSENT.value
        )
        if engaged:
            if self._inactive_since is not None:
                if now - self._inactive_since >= self.config.break_resets_session:
                    self._session_start = None  # that pause was a real break
                self._inactive_since = None
            if self._session_start is None:
                self._session_start = now
        elif self._inactive_since is None:
            self._inactive_since = now

    # -- decision ----------------------------------------------------------

    def decide(self, s: HumanState) -> BehaviourDecision:  # noqa: PLR0912, PLR0915 (flat rule list)
        now = s.timestamp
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
        blocked = self._blocked()
        self._maintain_requests(s, presence, computer)

        # 1. Greeting after a confirmed return. An UNKNOWN stretch in between
        #    does not end an episode; the user must be PRESENT again, and for a
        #    resumed session the computer must be available again.
        greet = self._greeting(s, presence, computer, suppressed)
        if greet is not None:
            trigger, gap, episode = greet
            if self._greeted_absence == episode:
                suppressed.append("greet: already greeted for this return")
            elif blocked:
                suppressed.append(f"greet: {blocked}")
            elif "greet" in cooldowns:
                suppressed.append(f"greet: cooldown {cooldowns['greet']:.0f} s")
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
                req = self.interactions.issue(
                    InteractionKind.GREET,
                    f"user back after being {what}",
                    ("greet", episode),
                    now,
                    self.config.greet_request_ttl,
                )
                self._greet_trigger = trigger
                return self._request(
                    DecisionKind.GREET,
                    req,
                    now,
                    suppressed,
                    trigger,
                    detail=f"gone for {gap / 60:.1f} min",
                )
        retry = self._retry(InteractionKind.GREET, now, blocked, suppressed)
        if retry is not None:
            return self._request(DecisionKind.GREET, retry, now, suppressed, self._greet_trigger)

        # 2. Quiet while idle or away.
        if presence == PresenceState.ABSENT.value or s.activity.state == ActivityState.IDLE.value:
            why = "user away" if presence == PresenceState.ABSENT.value else "user idle"
            return self._out(DecisionKind.STAY_QUIET, why, now, suppressed)

        # 3. Optional break suggestion on sustained evidence.
        reason, episode_key = self._break_reason(s)
        if reason is not None and episode_key is not None:
            if self._pending(InteractionKind.SUGGEST_BREAK) is not None:
                retry = self._retry(InteractionKind.SUGGEST_BREAK, now, blocked, suppressed)
                if retry is not None:
                    detail = self._break_detail(s)
                    return self._request(
                        DecisionKind.SUGGEST_BREAK, retry, now, suppressed, detail=detail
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
            else:
                self._offered_until[episode_key[0]] = episode_key[1]  # spoken for
                req = self.interactions.issue(
                    InteractionKind.SUGGEST_BREAK,
                    reason,
                    episode_key,
                    now,
                    self.config.break_request_ttl,
                )
                detail = self._break_detail(s)
                return self._request(
                    DecisionKind.SUGGEST_BREAK, req, now, suppressed, detail=detail
                )
        if s.fatigue.state == FatigueEvidence.INSUFFICIENT.value:
            why = "nothing to do (fatigue evidence insufficient)"
        else:
            why = "nothing to do"
        return self._out(DecisionKind.NONE, why, now, suppressed)

    def _greeting(
        self, s: HumanState, presence: str, computer: str, suppressed: list[str]
    ) -> tuple[GreetTrigger, float, float] | None:
        """Ends any episode the user has just returned from. Returns the trigger,
        gap and episode key if a greeting is warranted (before cooldowns)."""
        c = self.config
        if presence != PresenceState.PRESENT.value:
            return None
        candidates: list[tuple[GreetTrigger, float, float]] = []
        if self._absent_since is not None:
            gap = max(0.0, s.presence.since - self._absent_since) + self._absence_credit
            candidates.append((GreetTrigger.VISUAL_RETURN, gap, self._absent_since))
            if gap < c.min_absence:
                suppressed.append(f"greet: away only {gap:.0f} s")
            self._absent_since, self._absence_credit = None, 0.0
        if self._unavailable_since is not None and computer != ComputerState.LOCKED.value:
            back = s.computer.since if s.computer is not None else s.timestamp
            gap = max(0.0, back - self._unavailable_since) + self._unavailable_credit
            candidates.append((GreetTrigger.SESSION_RESUMED, gap, self._unavailable_since))
            if gap < c.min_session_gap:
                suppressed.append(f"greet: computer unavailable only {gap:.0f} s")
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
        )
