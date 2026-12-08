"""A one-slot, latest-wins hand-off between the capture and inference threads.

The capture thread never waits for inference: a new frame replaces any frame
that has not been taken yet, and the replaced frame is counted as dropped. This
keeps latency bounded at one frame instead of letting a queue grow.

An interruption (camera lost) is a sticky flag rather than a slot item, so a
frame arriving right after it cannot overwrite it before the consumer sees it.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from moyena.perception.schema import CapturedFrame


@dataclass(frozen=True, slots=True)
class MissingFrame:
    """The camera failed to deliver a frame at ``timestamp``."""

    timestamp: float


BufferItem = CapturedFrame | MissingFrame


@dataclass(frozen=True, slots=True)
class Taken:
    item: BufferItem | None
    interrupted_at: float | None  # set if the camera was lost since the last take


class LatestFrameBuffer:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._item: BufferItem | None = None
        self._interrupted_at: float | None = None
        self._closed = False
        self.dropped = 0
        self.delivered = 0

    def put(self, item: BufferItem) -> None:
        with self._cond:
            if self._closed:
                return
            if isinstance(self._item, CapturedFrame):
                self.dropped += 1
            self._item = item
            self._cond.notify()

    def interrupt(self, timestamp: float) -> None:
        with self._cond:
            if self._closed:
                return
            if isinstance(self._item, CapturedFrame):
                self.dropped += 1
            self._item = None  # frames from before the loss are meaningless now
            self._interrupted_at = timestamp
            self._cond.notify()

    def take(self, timeout: float | None = None) -> Taken | None:
        """Wait for an item or interruption. Returns None on timeout or close."""
        with self._cond:
            if not self._cond.wait_for(
                lambda: self._closed or self._item is not None or self._interrupted_at is not None,
                timeout,
            ):
                return None
            if self._closed:
                return None
            taken = Taken(self._item, self._interrupted_at)
            self._item = None
            self._interrupted_at = None
            if isinstance(taken.item, CapturedFrame):
                self.delivered += 1
            return taken

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._item = None
            self._cond.notify_all()

    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closed
