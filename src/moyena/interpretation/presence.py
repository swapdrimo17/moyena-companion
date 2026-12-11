"""Debounced "is someone at the desk?" from the perception stream.

Faces must be seen continuously for ``present_after`` seconds before the user
counts as present, and must be missing for ``absent_after`` seconds before the
user counts as away. Observations that carry no evidence either way (missing or
stale frames) leave the current answer alone for a short time, then turn it into
UNKNOWN. No Qt imports; time comes from observation timestamps, so there is no
timer here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from moyena.core.event_bus import EventBus
from moyena.core.events import Event
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState, ObservationStatus


class Presence(Enum):
    DISABLED = "disabled"  # camera switched off: no opinion at all
    UNAVAILABLE = "unavailable"  # camera on but not working
    OBSTRUCTED = "obstructed"  # camera view blocked: no opinion about the user
    UNKNOWN = "unknown"  # camera working, not enough evidence yet
    PRESENT = "present"
    ABSENT = "absent"


@dataclass(frozen=True, slots=True)
class PresenceChanged(Event):
    previous: Presence
    current: Presence


# A face of any quality means someone is there, even if we cannot measure it.
_FACE_SEEN = {
    ObservationStatus.VALID,
    ObservationStatus.POOR_TRACKING,
    ObservationStatus.MULTIPLE_FACES,
}


class PresenceTracker:
    def __init__(
        self,
        bus: EventBus,
        *,
        present_after: float = 0.5,
        absent_after: float = 3.0,
        unknown_after: float = 2.0,
    ) -> None:
        self._bus = bus
        self.present_after = present_after
        self.absent_after = absent_after
        self.unknown_after = unknown_after
        self._state = Presence.DISABLED
        self._seen_since: float | None = None
        self._unseen_since: float | None = None
        self._last_evidence: float | None = None
        self._unsubscribe: list[Callable[[], None]] = []

    @property
    def state(self) -> Presence:
        return self._state

    @property
    def absence_confirmed(self) -> bool:
        """ABSENT, and the latest evidence still says so: no face for
        ``absent_after`` seconds in a row. A face ends this at once, while
        ``state`` stays ABSENT until it has been seen for ``present_after``."""
        return (
            self._state is Presence.ABSENT
            and self._last_evidence is not None
            and self._unseen_since is not None
            and self._last_evidence - self._unseen_since >= self.absent_after
        )

    def attach(self) -> None:
        """Subscribe to perception events. Safe to call more than once."""
        if self._unsubscribe:
            return
        self._unsubscribe = [
            self._bus.subscribe(PerceptionObservation, self.on_observation),
            self._bus.subscribe(CameraStateChanged, self.on_camera_state),
        ]

    def detach(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []

    def _set(self, new: Presence) -> None:
        if new is self._state:
            return
        old, self._state = self._state, new
        self._bus.publish(PresenceChanged(old, new))

    def _forget(self) -> None:
        self._seen_since = self._unseen_since = self._last_evidence = None

    def on_camera_state(self, event: CameraStateChanged) -> None:
        self._forget()
        if event.current is CameraState.DISABLED:
            self._set(Presence.DISABLED)
        elif event.current in (CameraState.ACTIVE, CameraState.STARTING, CameraState.STOPPING):
            # STOPPING: the camera may still be on, so the badge must stay visible.
            self._set(Presence.UNKNOWN)
        else:
            self._set(Presence.UNAVAILABLE)

    def on_observation(self, obs: PerceptionObservation) -> None:
        t = obs.timestamp
        if obs.status is ObservationStatus.CAMERA_DISABLED:
            self._forget()
            self._set(Presence.DISABLED)
            return
        if obs.status is ObservationStatus.CAMERA_UNAVAILABLE:
            self._forget()
            self._set(Presence.UNAVAILABLE)
            return
        if obs.status is ObservationStatus.CAMERA_OBSTRUCTED:
            # A covered lens says nothing about the user, so never ABSENT.
            self._forget()
            self._set(Presence.OBSTRUCTED)
            return
        if obs.status in _FACE_SEEN:
            self._last_evidence = t
            self._unseen_since = None
            if self._seen_since is None:
                self._seen_since = t
            if t - self._seen_since >= self.present_after:
                self._set(Presence.PRESENT)
        elif obs.status is ObservationStatus.NO_FACE:
            self._last_evidence = t
            self._seen_since = None
            if self._unseen_since is None:
                self._unseen_since = t
            if t - self._unseen_since >= self.absent_after:
                self._set(Presence.ABSENT)
        else:  # missing, stale, unusable or too dark: no evidence either way
            self._seen_since = self._unseen_since = None
            if self._state is Presence.OBSTRUCTED:
                return  # stays until the view clears and real evidence arrives
            if self._last_evidence is None or t - self._last_evidence >= self.unknown_after:
                self._set(Presence.UNKNOWN)
