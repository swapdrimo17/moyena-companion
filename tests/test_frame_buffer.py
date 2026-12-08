from __future__ import annotations

import threading

from moyena.perception.frame_buffer import LatestFrameBuffer, MissingFrame
from moyena.perception.schema import CapturedFrame
from tests.synthetic import frame


def cf(n: int) -> CapturedFrame:
    return CapturedFrame(frame(n), float(n), n)


def test_newest_frame_wins_and_older_ones_count_as_dropped() -> None:
    buf = LatestFrameBuffer()
    for n in range(5):
        buf.put(cf(n))
    taken = buf.take(0)
    assert taken is not None and isinstance(taken.item, CapturedFrame)
    assert taken.item.sequence == 4
    assert buf.dropped == 4
    assert buf.delivered == 1
    assert buf.take(0) is None  # nothing left: no frame is processed twice


def test_interrupt_is_sticky_and_discards_old_frame() -> None:
    buf = LatestFrameBuffer()
    buf.put(cf(1))
    buf.interrupt(7.0)
    buf.put(cf(2))  # a frame right after the loss must not hide it
    taken = buf.take(0)
    assert taken is not None
    assert taken.interrupted_at == 7.0
    assert isinstance(taken.item, CapturedFrame) and taken.item.sequence == 2


def test_missing_frame_marker_is_delivered() -> None:
    buf = LatestFrameBuffer()
    buf.put(MissingFrame(3.0))
    taken = buf.take(0)
    assert taken is not None and taken.item == MissingFrame(3.0)
    assert buf.dropped == 0


def test_close_wakes_a_waiting_consumer() -> None:
    buf = LatestFrameBuffer()
    out: list[object] = []
    t = threading.Thread(target=lambda: out.append(buf.take(10)))
    t.start()
    buf.close()
    t.join(2)
    assert not t.is_alive()
    assert out == [None]
    buf.put(cf(1))  # ignored after close
    assert buf.take(0) is None


def test_take_times_out() -> None:
    assert LatestFrameBuffer().take(0.01) is None
