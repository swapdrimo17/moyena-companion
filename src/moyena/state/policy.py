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
"""

from __future__ import annotations

from dataclasses import dataclass, replace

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


class BehaviourPolicy:
    def __init__(self, config: PolicyConfig | None = None) -> None:
        self.config = config or PolicyConfig()
        self.quiet = False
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
        self._suggested_episodes: set[tuple[str, float]] = set()
        self._session_start: float | None = None
        self._inactive_since: float | None = None
        self._last_state: HumanState | None = None
        self._paused = False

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

    def dismiss(self, now: float) -> None:
        """The user dismissed a suggestion: no break suggestions for a while."""
        self._snoozed_until = now + self.config.dismiss_snooze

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

    def decide(self, s: HumanState) -> BehaviourDecision:  # noqa: PLR0912 (flat rule list)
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
        blocked = "quiet mode" if self.quiet else ("app paused" if self._paused else None)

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
                self._greeted_absence = episode
                self._last_greet = now
                what = (
                    "away"
                    if trigger is GreetTrigger.VISUAL_RETURN
                    else "with the computer locked or asleep"
                )
                return self._out(
                    DecisionKind.GREET,
                    f"user back after {gap / 60:.1f} min {what}",
                    now,
                    suppressed,
                    trigger,
                )

        # 2. Quiet while idle or away.
        if presence == PresenceState.ABSENT.value or s.activity.state == ActivityState.IDLE.value:
            why = "user away" if presence == PresenceState.ABSENT.value else "user idle"
            return self._out(DecisionKind.STAY_QUIET, why, now, suppressed)

        # 3. Optional break suggestion on sustained evidence.
        reason, episode_key = self._break_reason(s)
        if reason is not None and episode_key is not None:
            if episode_key in self._suggested_episodes:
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
                self._suggested_episodes.add(episode_key)
                self._last_break = now
                return self._out(DecisionKind.SUGGEST_BREAK, reason, now, suppressed)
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

    def _break_reason(self, s: HumanState) -> tuple[str | None, tuple[str, float] | None]:
        c = self.config
        now = s.timestamp
        f = s.fatigue
        if f.state == FatigueEvidence.ELEVATED.value and now - f.since >= c.fatigue_min_duration:
            return (
                f"fatigue evidence elevated for {(now - f.since) / 60:.0f} min: "
                + "; ".join(f.evidence),
                ("fatigue", f.since),
            )
        session = self.session_seconds(now)
        if c.session_reminder and self._session_start is not None and session >= c.session_limit:
            return (
                f"active for {session / 60:.0f} min without a break",
                ("session", self._session_start),
            )
        return None, None

    def _out(
        self,
        kind: DecisionKind,
        reason: str,
        now: float,
        suppressed: list[str],
        trigger: GreetTrigger | None = None,
    ) -> BehaviourDecision:
        return BehaviourDecision(kind, reason, now, tuple(suppressed), self.cooldowns(now), trigger)
