"""Developer diagnostics: live perception numbers in a small window.

Off by default: the menu offers it only when ``[perception] diagnostics = true``
or ``--diagnostics`` is given. The panel is created on first open. While it is
closed it has no bus subscriptions and no timer, so it costs nothing. It shows
numbers only, never camera images.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QFont, QShowEvent
from PySide6.QtWidgets import QFormLayout, QLabel, QWidget

from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.interpretation.presence import Presence
from moyena.perception.events import PerceptionObservation
from moyena.ui.perception_controller import PerceptionController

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


def _ms(seconds: float | None) -> str:
    return NA if seconds is None else f"{seconds * 1000:.1f} ms"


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
        *,
        clock: Clock = time.monotonic,
    ) -> None:
        super().__init__(None)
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

        self.setWindowTitle("Moyena: perception diagnostics")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        layout = QFormLayout(self)
        mono = QFont("Menlo")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.labels: dict[str, QLabel] = {}
        for key, title in ROWS:
            label = QLabel(NA)
            label.setFont(mono)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addRow(title, label)
            self.labels[key] = label
        # Wide enough for the longest values (camera description, three angles).
        self.setMinimumWidth(600)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

    @property
    def subscribed(self) -> bool:
        return self._unsubscribe is not None

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        if self._unsubscribe is None:  # never subscribe twice
            self._unsubscribe = self._bus.subscribe(PerceptionObservation, self._on_observation)
        self._timer.start()
        self.refresh()
        super().showEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.detach()
        super().closeEvent(event)

    def detach(self) -> None:
        self._timer.stop()
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._last = None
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

    def _set(self, key: str, text: str) -> None:
        self.labels[key].setText(text)

    def refresh(self) -> None:
        now = self._clock()
        for d in (self._all, self._valid):
            while d and now - d[0] > 1.0:
                d.popleft()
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
