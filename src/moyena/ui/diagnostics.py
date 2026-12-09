"""Developer diagnostics: live perception numbers in a small window.

Off by default: the menu offers it only when ``[perception] diagnostics = true``
or ``--diagnostics`` is given. The panel is created on first open. While it is
closed it has no bus subscriptions and no timer, and while it is hidden no
timer, so it costs nothing. Its timer refreshes only the tab that is showing.
It shows numbers only, never camera images.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QFont, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QFormLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import Presence
from moyena.perception.events import PerceptionObservation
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
    ("frames", "Frames captured / processed"),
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
    ) -> None:
        super().__init__(None)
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
        self._last: PerceptionObservation | None = None
        self._all: deque[float] = deque()
        self._valid: deque[float] = deque()
        self._inference: deque[float] = deque(maxlen=120)
        self._latency: deque[float] = deque(maxlen=120)

        self.setWindowTitle("Moyena: diagnostics")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        mono = QFont("Menlo")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.labels: dict[str, QLabel] = {}
        self.pages: dict[str, QWidget] = {}
        self.tabs = QTabWidget(self)
        outer = QVBoxLayout(self)
        outer.addWidget(self.tabs)
        pages: list[tuple[str, tuple[tuple[str, str], ...]]] = [("Perception", ROWS)]
        if state is not None:
            pages.append(("Human state", STATE_ROWS))
        for name, rows in pages:
            page = QWidget()
            layout = QFormLayout(page)
            for key, title in rows:
                label = QLabel(NA)
                label.setFont(mono)
                label.setWordWrap(True)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                layout.addRow(title, label)
                self.labels[key] = label
            if name == "Human state":
                self.reset_button = QPushButton("Forget personal baseline")
                self.reset_button.clicked.connect(self._reset_baseline)
                layout.addRow("", self.reset_button)
            self.tabs.addTab(page, name)
            self.pages[name] = page
        self.tabs.currentChanged.connect(lambda _index: self.refresh())
        # Wide enough for the longest values (camera description, three angles).
        self.setMinimumWidth(600)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

    @property
    def subscribed(self) -> bool:
        return self._unsubscribe is not None or self._state_unsubscribe is not None

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        if self._unsubscribe is None:  # never subscribe twice
            self._unsubscribe = self._bus.subscribe(PerceptionObservation, self._on_observation)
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
        self._last = None
        self._last_state = None
        for d in (self._all, self._valid, self._inference, self._latency):
            d.clear()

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
        if event.output.transitions:
            self._last_transition = " | ".join(event.output.transitions)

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
            self._set("frames", f"{stats.frames_captured} / {stats.frames_processed}")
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
        self._set("decision", f"{d.kind.value}: {d.reason}")
        self._set("suppressed", "; ".join(d.suppressed) or "nothing")
        self._set(
            "cooldowns", ", ".join(f"{k} {v:.0f} s" for k, v in d.cooldowns.items()) or "none"
        )
        self._set("quiet", "on" if sc.quiet else "off")
        ticks = sc.tick_seconds
        self._set("tick", f"{_ms(sum(ticks) / len(ticks))} / {_ms(max(ticks))}" if ticks else NA)
