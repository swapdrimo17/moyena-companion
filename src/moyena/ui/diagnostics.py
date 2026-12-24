"""Developer diagnostics: live perception numbers in a small window.

Off by default: the menu offers it only when ``[perception] diagnostics = true``
or ``--diagnostics`` is given. The panel is created on first open. While it is
closed it has no bus subscriptions and no timer, and while it is hidden no
timer, so it costs nothing. Its timer refreshes only the tab that is showing.
It shows numbers only, never camera images.

The Character tab shows why the character does what it does (mode, ambient
behaviour, utility candidates and exclusions, personality, cooldowns, the
random seed) and how the policy's interaction requests were delivered. Its
developer preview plays one ambient animation on demand; it simulates no
human-state event and never touches the behaviour policy, the human state or
the camera.

The Engagement tab (Milestone 1.1) shows the policy's session counters:
opportunities detected, conversations she started, opportunities suppressed
and why, and the time between her conversations. Kinds, reason kinds and
numbers only: never an app, a line or a reply. They are read from the policy
on each refresh of that tab; nothing is collected for it otherwise.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QFont, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from moyena.character.ambient import AmbientSnapshot
from moyena.character.interactions import InteractionLedger, LedgerSnapshot
from moyena.character.personality import TRAITS
from moyena.character.state import CharacterModel, CharacterSnapshot
from moyena.character.utility import Selection
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.interpretation.presence import Presence
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.state.engagement import EngagementSummary, minutes
from moyena.state.engine import EngineOutput
from moyena.state.events import HumanStateUpdated
from moyena.state.schema import Estimate
from moyena.ui.perception_controller import PerceptionController
from moyena.ui.state_controller import StateController

Clock = Callable[[], float]
NA = "n/a"

ROWS = (
    ("camera", "Camera state"),
    ("init", "Camera start-up"),
    ("status", "Observation"),
    ("frame", "Frame brightness / contrast / detail"),
    ("faces", "Faces"),
    ("eyes", "Eye opening L / R (EAR)"),
    ("baseline", "Open-eye baseline"),
    ("closure", "Eye state"),
    ("blinks", "Closures: blink / slow / long / unknown"),
    ("blink_rate", "Blink rate"),
    ("last_blink", "Last blink"),
    ("mouth", "Mouth opening"),
    ("mouth_time", "Mouth open for"),
    ("pose", "Head yaw / pitch / roll"),
    ("quality", "Tracking quality"),
    ("age", "Observation age"),
    ("fps", "Updates/s (all / valid)"),
    ("latency", "Inference mean / p95"),
    ("e2e", "Capture→result mean / p95"),
    ("frames", "Frames captured / processed / skipped"),
    ("dropped", "Dropped frames"),
    ("failures", "Read failures / reconnects"),
    ("presence", "Presence"),
    ("character", "Character"),
)

STATE_ROWS = (
    ("sensors", "Sensors: camera / activity / lock"),
    ("camera_off", "Camera-off operation"),
    ("idle", "Seconds since input"),
    ("session", "Active session"),
    ("coverage", "Coverage 15 s / 60 s / 5 min (face)"),
    ("eye_cov", "Eye-measurable s 15 s / 60 s / 5 min"),
    ("activity_cov", "Input-active share 15 s / 60 s / 5 min"),
    ("blink_win", "Blink rate 60 s / 5 min"),
    ("closures_win", "5 min: slow / >1 s / unknown closures"),
    ("mouth_win", "5 min: long mouth openings"),
    ("pose_win", "5 min: mean pitch / looking down"),
    ("baseline_status", "Personal baseline"),
    ("baseline_values", "Baseline EAR / blinks / pitch"),
    ("presence_est", "Presence estimate"),
    ("activity_est", "Activity estimate"),
    ("fatigue_est", "Fatigue evidence"),
    ("transition", "Last transition"),
    ("decision", "Behaviour decision"),
    ("suppressed", "Held back"),
    ("cooldowns", "Cooldowns"),
    ("quiet", "Quiet mode"),
    ("tick", "Engine tick mean / max"),
)

ENGAGEMENT_ROWS = (
    ("en_opportunities", "Opportunities detected"),
    ("en_started", "Conversations she started"),
    ("en_suppressed", "Opportunities suppressed"),
    ("en_reasons", "Reasons for suppression"),
    ("en_held", "Held back, decisions by reason"),
    ("en_gaps", "Time between her conversations"),
)

CHARACTER_ROWS = (
    ("ch_mode", "Mode (priority)"),
    ("ch_state", "Character state"),
    ("ch_behaviour", "Ambient behaviour"),
    ("ch_history", "Recent behaviours (newest first)"),
    ("ch_flourishes", "Recent flourishes (newest first)"),
    ("ch_selection", "Last selection"),
    ("ch_eligible", "Last selection: eligible, score (share)"),
    ("ch_excluded", "Last selection: excluded, why"),
    ("ch_timing", "Next flourish in / settled for"),
    ("ch_context", "Context"),
    ("ch_personality", "Personality"),
    ("ch_cooldowns", "Cooldowns"),
    ("ch_latency", "Selection time last / mean / max"),
    ("ch_seed", "Random seed (developer)"),
    ("ch_interrupt", "Last interruption: character"),
    ("ch_clip_interrupt", "Last interruption: ambient clip"),
    ("ch_pending", "Pending interaction requests"),
    ("ch_delivery", "Delivery status"),
    ("ch_delivery_interrupt", "Last interruption: delivery"),
    ("ch_finished", "Recent finished requests"),
    ("ch_outcomes", "Recent outcomes (newest first)"),
    ("ch_totals", "Outcome totals / ignored acks"),
)
AMBIENT_ROWS = (
    "ch_behaviour",
    "ch_history",
    "ch_flourishes",
    "ch_selection",
    "ch_eligible",
    "ch_excluded",
    "ch_timing",
    "ch_context",
    "ch_personality",
    "ch_cooldowns",
    "ch_latency",
    "ch_seed",
    "ch_clip_interrupt",
)
LEDGER_ROWS = (
    "ch_pending",
    "ch_delivery",
    "ch_delivery_interrupt",
    "ch_finished",
    "ch_outcomes",
    "ch_totals",
)
PREVIEW_NOTE = (
    "Plays one ambient animation now, only while the character is in Ambient. "
    "It simulates no human-state event and never touches the behaviour policy, "
    "the human state or the camera."
)
HISTORY_SHOWN = 12
NO_AMBIENT = "ambient behaviour off"


def _on(flag: bool) -> str:
    return "on" if flag else "off"


def _counts(counts: tuple[tuple[str, int], ...]) -> str:
    return "\n".join(f"{kind} {n}" for kind, n in counts)


def _total(n: int, counts: tuple[tuple[str, int], ...]) -> str:
    return f"{n}\n{_counts(counts)}" if counts else "0"


def engagement_text(s: EngagementSummary) -> dict[str, str]:
    """Label text for the Engagement tab: totals, then counts by kind or by
    reason kind, most common first."""
    if s.gap_min is None or s.gap_median is None or s.gap_max is None or s.last_gap is None:
        gaps = "none measured yet"
    else:
        gaps = (
            f"{s.gaps} measured: min {minutes(s.gap_min)}, median {minutes(s.gap_median)}, "
            f"max {minutes(s.gap_max)}; last {minutes(s.last_gap)}"
        )
    return {
        "en_opportunities": _total(s.detected, s.opportunities),
        "en_started": _total(s.initiated, s.started),
        "en_suppressed": _total(s.suppressed, s.missed_kinds),
        "en_reasons": _counts(s.missed) or "none",
        "en_held": _counts(s.held) or "nothing",
        "en_gaps": gaps,
    }


def character_text(snap: CharacterSnapshot) -> dict[str, str]:
    """Label text for the character rows of the Character tab."""
    deadline = NA if snap.deadline_in is None else f"{snap.deadline_in:.1f} s"
    paused = ", paused" if snap.paused else ""
    out = {
        "ch_mode": f"{snap.mode.value} ({snap.priority})",
        "ch_state": (
            f"{snap.state.value}{paused}; awareness {snap.awareness.value}; "
            f"revision {snap.revision}; next update in {deadline}"
        ),
        "ch_interrupt": snap.last_interruption or "none",
    }
    a = snap.ambient
    if a is None:
        out.update(dict.fromkeys(AMBIENT_ROWS, NO_AMBIENT))
    else:
        out.update(ambient_text(a))
    return out


def selection_text(sel: Selection | None) -> dict[str, str]:
    """The last utility selection: winner, eligible scores, exclusion reasons."""
    if sel is None:
        return dict.fromkeys(("ch_selection", "ch_eligible", "ch_excluded"), "no selection yet")
    fallback = "; FALLBACK: nothing optional was eligible" if sel.fallback else ""
    due = "due" if sel.flourish_due else "not due"
    eligible = sorted((c for c in sel.candidates if c.excluded is None), key=lambda c: -c.score)
    total = sum(c.score for c in eligible)
    if eligible:
        scores = "\n".join(f"{c.id} {c.score:.2f} ({c.score / total:.0%})" for c in eligible)
    elif sel.source == "preview":
        scores = "not scored: developer preview"
    else:
        scores = "none"
    excluded = [c for c in sel.candidates if c.excluded is not None]
    return {
        "ch_selection": (
            f"{sel.chosen} via {sel.source}{fallback}; flourish {due}; "
            f"draw #{sel.draw}, roll {sel.roll:.3f}"
        ),
        "ch_eligible": scores,
        "ch_excluded": "\n".join(f"{c.id}: {c.excluded}" for c in excluded) or "none",
    }


def ambient_text(a: AmbientSnapshot) -> dict[str, str]:
    out: dict[str, str] = {}
    if a.behaviour is not None:
        out["ch_behaviour"] = f"{a.behaviour} {a.progress:.0%} (source: {a.source})"
    else:
        out["ch_behaviour"] = "none: not in Ambient, or hidden"
    out["ch_history"] = _recent(a.history)
    out["ch_flourishes"] = _recent(a.recent_flourishes)
    out.update(selection_text(a.selection))
    nxt = a.next_flourish_in
    if nxt is None:
        due_text = NA
    elif nxt < 0:
        due_text = f"overdue by {-nxt:.0f} s (none eligible yet)"
    else:
        due_text = f"{nxt:.1f} s"
    out["ch_timing"] = f"{due_text} / {a.settled_for:.0f} s"
    c = a.context
    out["ch_context"] = (
        f"activity {c.activity.value}, computer {c.computer.value}, "
        f"quiet {_on(c.quiet)}, calm {_on(c.calm)}"
    )
    p = a.personality
    traits = ", ".join(f"{t} {getattr(p, t):.2f}" for t in TRAITS)
    out["ch_personality"] = f"{traits}; gap scale {p.gap_scale():.2f}"
    out["ch_cooldowns"] = (
        ", ".join(f"{bid} {left:.0f} s" for bid, left in sorted(a.cooldowns.items())) or "none"
    )
    lat = a.latency
    out["ch_latency"] = (
        f"{lat.last_us:.0f} / {lat.mean_us:.0f} / {lat.max_us:.0f} µs ({lat.count} selections)"
        if lat.count
        else "no selections yet"
    )
    out["ch_seed"] = f"{a.seed} (same seed + same events = same clips)"
    out["ch_clip_interrupt"] = a.last_interruption or "none"
    return out


def ledger_text(ledger: LedgerSnapshot | None, now: float) -> dict[str, str]:
    """Label text for the interaction-delivery rows of the Character tab."""
    if ledger is None:
        return dict.fromkeys(LEDGER_ROWS, "not available (no behaviour policy)")
    pending = []
    for r in ledger.open:
        detail = f": {r.detail}" if r.detail else ""
        pending.append(
            f"#{r.id} {r.kind.value} {r.status.value}{detail} (attempt {r.attempts}, "
            f"expires in {r.expires_at - now:.0f} s); {r.reason}"
        )
    finished = [
        f"#{r.id} {r.kind.value} {r.status.value}, "
        f"{'delivered' if r.delivered else 'not delivered'}"
        for r in ledger.recent[:4]
    ]
    outcomes = [
        f"#{e.request_id} {e.outcome.value}" + (f": {e.detail}" if e.detail else "")
        for e in ledger.log[:6]
    ]
    totals = ", ".join(f"{k} {v}" for k, v in sorted(ledger.totals.items())) or "none"
    return {
        "ch_pending": "\n".join(pending) or "none",
        "ch_delivery": ledger.delivery,
        "ch_delivery_interrupt": ledger.last_interruption or "none",
        "ch_finished": "\n".join(finished) or "none",
        "ch_outcomes": "\n".join(outcomes) or "none",
        "ch_totals": f"{totals} / {ledger.ignored}",
    }


def _recent(ids: tuple[str, ...]) -> str:
    if not ids:
        return "none yet"
    shown = ", ".join(reversed(ids[-HISTORY_SHOWN:]))
    more = len(ids) - HISTORY_SHOWN
    return f"{shown} (+{more} older)" if more > 0 else shown


def _ms(seconds: float | None) -> str:
    return NA if seconds is None else f"{seconds * 1000:.1f} ms"


def _num(value: float | None, spec: str) -> str:
    return NA if value is None else format(value, spec)


def _estimate(e: Estimate) -> str:
    """State, reliability label, coverage, then evidence or abstention reason."""
    why = e.abstain_reason or "; ".join(e.evidence)
    return f"{e.state} [{e.reliability.value}, coverage {e.coverage:.0%}]: {why}"


def _mean_p95(values: deque[float]) -> str:
    if not values:
        return NA
    arr = np.fromiter(values, dtype=np.float64)
    return f"{_ms(float(arr.mean()))} / {_ms(float(np.percentile(arr, 95)))}"


class DiagnosticsPanel(QWidget):
    def __init__(
        self,
        bus: EventBus,
        controller: PerceptionController,
        model: CharacterModel,
        presence: Callable[[], Presence],
        state: StateController | None = None,
        *,
        clock: Clock = time.monotonic,
        ledger: InteractionLedger | None = None,
    ) -> None:
        """``ledger`` overrides the interaction ledger, which otherwise is the
        behaviour policy's (``state.engine.policy.interactions``)."""
        super().__init__(None)
        self._ledger = ledger
        # Runs after a developer preview started a clip, so the overlay can
        # re-sync its deadline timer to the new clip.
        self.on_preview: Callable[[], None] | None = None
        self._state = state
        self._state_unsubscribe: Callable[[], None] | None = None
        self._last_state: EngineOutput | None = None
        self._last_transition = NA
        self._bus = bus
        self._controller = controller
        self._model = model
        self._presence = presence
        self._clock = clock
        self._unsubscribe: Callable[[], None] | None = None
        self._camera_unsubscribe: Callable[[], None] | None = None
        self._last: PerceptionObservation | None = None
        self._all: deque[float] = deque()
        self._valid: deque[float] = deque()
        self._inference: deque[float] = deque(maxlen=120)
        self._latency: deque[float] = deque(maxlen=120)

        self.setWindowTitle("Moyena: diagnostics")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.labels: dict[str, QLabel] = {}
        self.pages: dict[str, QWidget] = {}
        self.tabs = QTabWidget(self)
        outer = QVBoxLayout(self)
        outer.addWidget(self.tabs)
        self._add_page("Perception", ROWS)
        if state is not None:
            layout = self._add_page("Human state", STATE_ROWS)
            self.reset_button = QPushButton("Forget personal baseline")
            self.reset_button.clicked.connect(self._reset_baseline)
            layout.addRow("", self.reset_button)
            self._add_page("Engagement", ENGAGEMENT_ROWS, scroll=True)
        self._add_page("Character", CHARACTER_ROWS, scroll=True, top=self._preview_box())
        self.tabs.currentChanged.connect(lambda _index: self.refresh())
        # Wide enough for the longest values (camera description, three angles).
        self.setMinimumWidth(600)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

    def _add_page(
        self,
        name: str,
        rows: tuple[tuple[str, str], ...],
        *,
        scroll: bool = False,
        top: QWidget | None = None,
    ) -> QFormLayout:
        mono = QFont("Menlo")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        page = QWidget()
        layout = QFormLayout(page)
        for key, title in rows:
            label = QLabel(NA)
            label.setFont(mono)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addRow(title, label)
            self.labels[key] = label
        tab: QWidget = page
        if scroll:  # a tall page scrolls rather than growing the window
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(page)
            tab = area
        if top is not None:  # fixed above the (scrolling) rows
            box = QWidget()
            column = QVBoxLayout(box)
            column.setContentsMargins(0, 0, 0, 0)
            column.addWidget(top)
            column.addWidget(tab)
            tab = box
        self.tabs.addTab(tab, name)
        self.pages[name] = tab
        return layout

    def _preview_box(self) -> QGroupBox:
        box = QGroupBox("Developer preview (developer mode only)")
        column = QVBoxLayout(box)
        note = QLabel(PREVIEW_NOTE)
        note.setWordWrap(True)
        column.addWidget(note)
        row = QHBoxLayout()
        self.preview_choice = QComboBox()
        self.preview_choice.addItems(self._model.behaviours)
        self.preview_button = QPushButton("Play")
        self.preview_button.clicked.connect(self._play_selected)
        self.preview_result = QLabel("nothing played yet")
        self.preview_result.setWordWrap(True)
        row.addWidget(self.preview_choice)
        row.addWidget(self.preview_button)
        row.addWidget(self.preview_result, 1)
        column.addLayout(row)
        return box

    def _play_selected(self) -> None:
        self.play_preview()

    def play_preview(self, behaviour_id: str | None = None) -> bool:
        """DEVELOPER ONLY. Ask the model to play ``behaviour_id`` (default: the
        one chosen in the box) and show whether it was accepted, and if not, why.
        Only the character model is touched."""
        bid = self.preview_choice.currentText() if behaviour_id is None else behaviour_id
        accepted = self._model.preview(bid)
        if accepted:
            self.preview_result.setText(f"accepted: playing {bid}")
            if self.on_preview is not None:
                self.on_preview()
        else:
            self.preview_result.setText(f"refused: {self._refusal(bid)}")
        self.refresh()
        return accepted

    def _refusal(self, behaviour_id: str) -> str:
        m = self._model
        if m.personality is None:
            return "ambient behaviour is off"
        if behaviour_id not in m.behaviours:
            return f"unknown behaviour id {behaviour_id!r}"
        if m.state is not CharacterState.IDLE:
            return f"not in Ambient (character is {m.state.value}, mode {m.mode.value})"
        return "ambient is suspended (character hidden or covered)"

    @property
    def subscribed(self) -> bool:
        return (
            self._unsubscribe is not None
            or self._state_unsubscribe is not None
            or self._camera_unsubscribe is not None
        )

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        if self._unsubscribe is None:  # never subscribe twice
            self._unsubscribe = self._bus.subscribe(PerceptionObservation, self._on_observation)
        if self._camera_unsubscribe is None:
            self._camera_unsubscribe = self._bus.subscribe(CameraStateChanged, self._on_camera)
        if self._state is not None and self._state_unsubscribe is None:
            self._state_unsubscribe = self._bus.subscribe(HumanStateUpdated, self._on_state)
        self._timer.start()
        self.refresh()
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802
        self._timer.stop()  # nothing refreshes while nobody can see the panel
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.detach()
        super().closeEvent(event)

    @property
    def refreshing(self) -> bool:
        """True while the periodic refresh timer runs."""
        return self._timer.isActive()

    def _showing(self, name: str) -> bool:
        return self.isVisible() and self.tabs.currentWidget() is self.pages.get(name)

    def detach(self) -> None:
        self._timer.stop()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._state_unsubscribe is not None:
            self._state_unsubscribe()
            self._state_unsubscribe = None
        if self._camera_unsubscribe is not None:
            self._camera_unsubscribe()
            self._camera_unsubscribe = None
        self._last_state = None
        self._forget_camera()

    def _forget_camera(self) -> None:
        """Drop what the camera contributed: the last observation, its timings,
        the last transition's facts, and every value already on a label."""
        self._last = None
        self._last_transition = NA
        for d in (self._all, self._valid, self._inference, self._latency):
            d.clear()
        for label in self.labels.values():
            label.setText(NA)

    def _on_camera(self, event: CameraStateChanged) -> None:
        """The camera stopped delivering (off, failed, reconnecting): nothing
        it measured stays here. The state controller has already republished
        the human state without camera data."""
        if event.current is not CameraState.ACTIVE:
            self._forget_camera()
            self.refresh()

    def _on_observation(self, obs: PerceptionObservation) -> None:
        self._last = obs
        now = self._clock()
        self._all.append(now)
        if obs.is_valid:
            self._valid.append(now)
        if obs.inference_time is not None:
            self._inference.append(obs.inference_time)
        if obs.latency is not None:
            self._latency.append(obs.latency)

    def _on_state(self, event: HumanStateUpdated) -> None:
        self._last_state = event.output
        out = event.output
        if out.transitions:
            self._last_transition = " | ".join(out.transition_details or out.transitions)

    def _reset_baseline(self) -> None:
        if self._state is not None:
            self._state.reset_baseline()

    def _set(self, key: str, text: str) -> None:
        self.labels[key].setText(text)

    def refresh(self) -> None:
        """Refresh the tab that is showing; nothing while the panel is hidden."""
        now = self._clock()
        for d in (self._all, self._valid):
            while d and now - d[0] > 1.0:
                d.popleft()
        if self._showing("Perception"):
            self._refresh_perception(now)
        elif self._showing("Human state"):
            self._refresh_state()
        elif self._showing("Engagement"):
            self._refresh_engagement()
        elif self._showing("Character"):
            self._refresh_character(now)

    def _interactions(self) -> InteractionLedger | None:
        if self._ledger is not None:
            return self._ledger
        return None if self._state is None else self._state.engine.policy.interactions

    def _refresh_character(self, now: float) -> None:
        """Built from snapshots taken on request; nothing is collected while the
        tab is not showing."""
        shown = tuple(self.preview_choice.itemText(i) for i in range(self.preview_choice.count()))
        if shown != self._model.behaviours:  # another character is on screen
            self.preview_choice.clear()
            self.preview_choice.addItems(self._model.behaviours)
        ledger = self._interactions()
        rows = character_text(self._model.snapshot())
        rows.update(ledger_text(None if ledger is None else ledger.snapshot(), now))
        for key, text in rows.items():
            self._set(key, text)

    def _refresh_engagement(self) -> None:
        """Read from the policy's counters on request (a few short sorted
        lists); nothing is collected while the tab is not showing."""
        if self._state is None:
            return
        for key, text in engagement_text(self._state.engagement.summary()).items():
            self._set(key, text)

    def _refresh_perception(self, now: float) -> None:
        c = self._controller
        detail = f" ({c.camera_detail})" if c.camera_detail else ""
        self._set("camera", f"{c.camera_state.value}{detail}")
        self._set("init", _ms(c.last_init_seconds))
        obs = self._last
        f = obs.features if obs else None
        tm = obs.temporal if obs else None
        self._set("status", obs.status.value if obs else NA)
        fs = obs.frame_stats if obs else None
        self._set(
            "frame", f"{fs.brightness:.0f} / {fs.contrast:.1f} / {fs.detail:.1f}" if fs else NA
        )
        self._set("faces", str(obs.face_count) if obs else NA)
        self._set("eyes", f"{f.left_eye_openness:.3f} / {f.right_eye_openness:.3f}" if f else NA)
        self._set("baseline", f"{tm.eye_baseline:.3f}" if tm else NA)
        if tm:
            if tm.eye_state_reason is not None:
                eye = f"unknown: {tm.eye_state_reason}"
            else:
                eye = f"{tm.eye_state.value}, {tm.eye_closure_duration:.2f} s"
            self._set("closure", eye)
            self._set(
                "blinks",
                f"{tm.blink_count} / {tm.slow_closure_count} / "
                f"{tm.prolonged_closure_count} / {tm.unknown_closure_count}",
            )
            rate = tm.blinks_per_minute
            self._set("blink_rate", "collecting" if rate is None else f"{rate:.1f} /min")
            self._set("last_blink", _ms(tm.last_blink_duration))
            self._set("mouth_time", f"{tm.mouth_open_duration:.2f} s")
        else:
            for key in ("closure", "blinks", "blink_rate", "last_blink", "mouth_time"):
                self._set(key, "unknown")
        self._set("mouth", f"{f.mouth_openness:.3f}" if f else NA)
        pose = f.head_pose if f else None
        self._set(
            "pose", f"{pose.yaw:+.1f}° / {pose.pitch:+.1f}° / {pose.roll:+.1f}°" if pose else NA
        )
        self._set("quality", f"{obs.quality:.2f}" if obs and obs.quality is not None else NA)
        self._set("age", _ms(now - obs.timestamp) if obs else NA)
        self._set("fps", f"{len(self._all)} / {len(self._valid)}")
        self._set("latency", _mean_p95(self._inference))
        self._set("e2e", _mean_p95(self._latency))
        stats = c.stats()
        if stats:
            self._set(
                "frames",
                f"{stats.frames_captured} / {stats.frames_processed} / {stats.frames_skipped}",
            )
            self._set("dropped", str(stats.frames_dropped))
            self._set("failures", f"{stats.read_failures} / {stats.reconnects}")
        else:
            for key in ("frames", "dropped", "failures"):
                self._set(key, NA)
        self._set("presence", self._presence().value)
        m = self._model
        self._set("character", f"{m.state.value}, awareness {m.awareness.value}")

    def _refresh_state(self) -> None:
        out, sc = self._last_state, self._state
        if out is None or sc is None:
            return
        st, ev, b = out.state, out.evidence, out.baseline
        sen = st.sensors
        self._set("sensors", f"{sen.camera.value} / {sen.activity.value} / {sen.lock_state.value}")
        cam_off = sen.camera.value != "available"
        self._set(
            "camera_off",
            "yes: presence and activity from input only" if cam_off else "no (camera in use)",
        )
        self._set(
            "idle", NA if ev.seconds_since_input is None else f"{ev.seconds_since_input:.0f} s"
        )
        self._set("session", f"{out.session_seconds / 60:.1f} min")
        w = ev.windows
        self._set("coverage", " / ".join(f"{w[k].visual_coverage:.0%}" for k in (15, 60, 300)))
        self._set("eye_cov", " / ".join(f"{w[k].eye_known_seconds:.0f}" for k in (15, 60, 300)))
        self._set(
            "activity_cov",
            " / ".join(
                NA if w[k].input_active_share is None else f"{w[k].input_active_share:.0%}"
                for k in (15, 60, 300)
            ),
        )
        self._set(
            "blink_win",
            " / ".join(
                "collecting" if w[k].blink_rate is None else f"{w[k].blink_rate:.1f}/min"
                for k in (60, 300)
            ),
        )
        w5 = w[300]
        self._set(
            "closures_win",
            f"{w5.slow_closures} / {w5.prolonged_closures} / {w5.unknown_closures}",
        )
        self._set("mouth_win", str(w5.long_mouth_openings))
        pitch = NA if w5.mean_pitch is None else f"{w5.mean_pitch:+.1f}°"
        down = NA if w5.looking_down_share is None else f"{w5.looking_down_share:.0%}"
        self._set("pose_win", f"{pitch} / {down}")
        frozen = f", paused: {b.frozen_reason}" if b.frozen_reason else ""
        self._set(
            "baseline_status",
            f"{b.status.value} ({b.open_ear_samples} eye samples, "
            f"{b.blink_minutes} blink minutes){frozen}; in memory only",
        )
        self._set(
            "baseline_values",
            f"{_num(b.open_ear, '.3f')} / {_num(b.blink_rate, '.1f')}/min / "
            f"{_num(b.pitch, '+.1f')}°",
        )
        self._set("presence_est", _estimate(st.presence))
        self._set("activity_est", _estimate(st.activity))
        self._set("fatigue_est", _estimate(st.fatigue))
        self._set("transition", self._last_transition)
        d = out.decision
        self._set("decision", f"{d.kind.value}: {d.detail or d.reason}")
        self._set("suppressed", "; ".join(d.suppressed) or "nothing")
        self._set(
            "cooldowns", ", ".join(f"{k} {v:.0f} s" for k, v in d.cooldowns.items()) or "none"
        )
        self._set("quiet", "on" if sc.quiet else "off")
        ticks = sc.tick_seconds
        self._set("tick", f"{_ms(sum(ticks) / len(ticks))} / {_ms(max(ticks))}" if ticks else NA)
