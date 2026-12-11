"""Framing between the app and the isolated worker: round trips, and strict
rejection of anything malformed, oversized or unexpected, on both sides."""

from __future__ import annotations

import contextlib
import os
import struct
import time
from collections.abc import Iterator

import numpy as np
import pytest

from moyena.perception.isolation import protocol
from moyena.perception.isolation.protocol import (
    MAGIC,
    MessageReader,
    MessageType,
    PeerClosedError,
    ProtocolError,
    ProtocolTimeoutError,
)
from moyena.perception.isolation.selfcheck import (
    LISTENER_NAMES,
    PROBE_NAMES,
    Listener,
    Probe,
    Report,
)
from moyena.perception.schema import FaceDetection, LandmarkResult

ALL = set(MessageType)


@pytest.fixture
def pipe() -> Iterator[tuple[int, int]]:
    r, w = os.pipe()
    try:
        yield r, w
    finally:
        for fd in (r, w):
            with contextlib.suppress(OSError):
                os.close(fd)


def report() -> Report:
    return Report(
        probes=tuple(Probe(n, True, "ENETUNREACH") for n in PROBE_NAMES),
        listeners=tuple(Listener(n, 0, "EPERM") for n in LISTENER_NAMES),
        fds=(0, 1, 2),
        socket_fds=(),
        pipes_ok=True,
        proxy_env=(),
        os_sandbox=True,
    )


def face(transform: bool = True) -> FaceDetection:
    rng = np.random.default_rng(1)
    lm = rng.random((protocol.LANDMARK_COUNT, 3), dtype=np.float32)
    return FaceDetection(landmarks=lm, transform=np.eye(4, dtype=np.float32) if transform else None)


def raw(kind: int, payload: bytes, magic: bytes = MAGIC) -> bytes:
    return protocol.HEADER.pack(magic, kind, len(payload)) + payload


# -- round trips ---------------------------------------------------------------


def test_frame_round_trip_through_a_pipe(pipe: tuple[int, int]) -> None:
    r, w = pipe
    image = np.random.default_rng(0).integers(0, 255, (48, 64, 3), dtype=np.uint8)
    protocol.write_message(w, MessageType.FRAME, protocol.frame_parts(image, 1234))
    kind, payload = MessageReader(r).read({MessageType.FRAME}, time.monotonic() + 1)
    ts, decoded = protocol.decode_frame(payload)
    assert kind is MessageType.FRAME and ts == 1234
    assert np.array_equal(decoded, image)


def test_non_contiguous_frames_are_sent_correctly(pipe: tuple[int, int]) -> None:
    r, w = pipe
    image = np.random.default_rng(0).integers(0, 255, (40, 60, 3), dtype=np.uint8)[:, ::2]
    protocol.write_message(w, MessageType.FRAME, protocol.frame_parts(image, 0))
    _, payload = MessageReader(r).read({MessageType.FRAME}, time.monotonic() + 1)
    assert np.array_equal(protocol.decode_frame(payload)[1], image)


@pytest.mark.parametrize("faces", [(), (face(),), (face(), face(transform=False))])
def test_result_round_trip(faces: tuple[FaceDetection, ...]) -> None:
    result = LandmarkResult(faces=faces, frame_width=640, frame_height=480)
    decoded = protocol.decode_result(protocol.encode_result(result), 640, 480)
    assert len(decoded.faces) == len(faces)
    for got, want in zip(decoded.faces, faces, strict=True):
        assert got.landmarks.dtype == np.float32
        assert np.array_equal(got.landmarks, want.landmarks)
        if want.transform is None:
            assert got.transform is None
        else:
            assert got.transform is not None and np.array_equal(got.transform, want.transform)


def test_handshake_round_trip() -> None:
    hs = protocol.Handshake(protocol.PROTOCOL_VERSION, 4242, report())
    back = protocol.Handshake.from_payload(hs.to_payload())
    assert back == hs and back.report.isolated


def test_empty_messages_and_errors(pipe: tuple[int, int]) -> None:
    r, w = pipe
    protocol.write_message(w, MessageType.QUIT)
    protocol.write_message(w, MessageType.ERROR, [protocol.encode_error("é" * 2000)])
    reader = MessageReader(r)
    assert reader.read({MessageType.QUIT}) == (MessageType.QUIT, b"")
    _, payload = reader.read({MessageType.ERROR})
    assert len(payload) <= protocol.MAX_ERROR
    assert set(protocol.decode_error(payload)) == {"é"}


# -- malformed input -----------------------------------------------------------


def read_raw(pipe: tuple[int, int], data: bytes, allowed: set[MessageType] = ALL) -> None:
    r, w = pipe
    os.write(w, data)
    os.close(w)
    MessageReader(r).read(allowed, time.monotonic() + 1)


def test_bad_magic_is_rejected(pipe: tuple[int, int]) -> None:
    with pytest.raises(ProtocolError, match="magic"):
        read_raw(pipe, raw(MessageType.QUIT, b"", magic=b"HTTP"))


def test_unknown_type_is_rejected(pipe: tuple[int, int]) -> None:
    with pytest.raises(ProtocolError, match="unknown"):
        read_raw(pipe, raw(99, b""))


def test_unexpected_type_is_rejected(pipe: tuple[int, int]) -> None:
    with pytest.raises(ProtocolError, match="unexpected"):
        read_raw(pipe, raw(MessageType.FRAME, b""), {MessageType.RESULT})


@pytest.mark.parametrize(
    "kind", [MessageType.HANDSHAKE, MessageType.FRAME, MessageType.RESULT, MessageType.QUIT]
)
def test_oversized_lengths_are_rejected_before_reading(
    pipe: tuple[int, int], kind: MessageType
) -> None:
    header = protocol.HEADER.pack(MAGIC, kind, protocol.MAX_PAYLOAD[kind] + 1)
    with pytest.raises(ProtocolError, match="over the limit"):
        read_raw(pipe, header)  # no payload follows: it must not be waited for


def test_truncated_message_is_end_of_stream(pipe: tuple[int, int]) -> None:
    with pytest.raises(PeerClosedError):
        read_raw(pipe, raw(MessageType.ERROR, b"abcdef")[:-2])


def test_reading_is_bounded_by_the_deadline(pipe: tuple[int, int]) -> None:
    r, w = pipe
    os.write(w, raw(MessageType.ERROR, b"abc")[:5])
    start = time.monotonic()
    with pytest.raises(ProtocolTimeoutError):
        MessageReader(r).read(ALL, time.monotonic() + 0.2)
    assert time.monotonic() - start < 1.0


def test_writing_is_bounded_by_the_deadline(pipe: tuple[int, int]) -> None:
    _, w = pipe
    os.set_blocking(w, False)
    image = np.zeros((480, 640, 3), dtype=np.uint8)  # far more than a pipe holds
    start = time.monotonic()
    with pytest.raises(ProtocolTimeoutError):
        protocol.write_message(
            w, MessageType.FRAME, protocol.frame_parts(image, 0), time.monotonic() + 0.2
        )
    assert time.monotonic() - start < 1.0


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        protocol.FRAME_HEADER.pack(0, 2, 2) + b"\0" * 11,  # one byte short
        protocol.FRAME_HEADER.pack(0, 2, 2) + b"\0" * 13,  # one byte over
        protocol.FRAME_HEADER.pack(0, 0, 2),
        protocol.FRAME_HEADER.pack(0, 5000, 2) + b"\0" * 30000,
        protocol.FRAME_HEADER.pack(-1, 1, 1) + b"\0" * 3,
    ],
)
def test_malformed_frames_are_rejected(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        protocol.decode_frame(payload)


@pytest.mark.parametrize(
    "image",
    [
        np.zeros((4, 4), dtype=np.uint8),
        np.zeros((4, 4, 4), dtype=np.uint8),
        np.zeros((4, 4, 3), dtype=np.float32),
        np.zeros((0, 4, 3), dtype=np.uint8),
        np.zeros((4097, 1, 3), dtype=np.uint8),
    ],
)
def test_bad_images_are_refused_before_sending(image: np.ndarray) -> None:
    with pytest.raises(ProtocolError):
        protocol.frame_parts(image, 0)


def good_result(faces: int = 1) -> bytes:
    return protocol.encode_result(
        LandmarkResult(faces=(face(),) * faces, frame_width=640, frame_height=480)
    )


def test_result_checks() -> None:
    body = good_result()
    with pytest.raises(ProtocolError, match="different frame size"):
        protocol.decode_result(body, 320, 240)
    with pytest.raises(ProtocolError, match="trailing"):
        protocol.decode_result(body + b"\0", 640, 480)
    with pytest.raises(ProtocolError, match="truncated"):
        protocol.decode_result(body[:-4], 640, 480)
    with pytest.raises(ProtocolError, match="truncated"):
        protocol.decode_result(body[:3], 640, 480)


def test_too_many_faces_are_rejected_on_both_sides() -> None:
    three = (face(),) * 3
    with pytest.raises(ProtocolError, match="over the limit"):
        protocol.encode_result(LandmarkResult(faces=three, frame_width=640, frame_height=480))
    forged = (
        protocol.RESULT_HEADER.pack(640, 480, 3) + good_result(2)[protocol.RESULT_HEADER.size :]
    )
    with pytest.raises(ProtocolError, match="over the limit"):
        protocol.decode_result(forged, 640, 480)


def test_wrong_landmark_count_and_bad_values_are_rejected() -> None:
    body = bytearray(good_result())
    off = protocol.RESULT_HEADER.size
    struct.pack_into("<H", body, off, 468)
    with pytest.raises(ProtocolError, match="face header"):
        protocol.decode_result(bytes(body), 640, 480)
    body = bytearray(good_result())
    struct.pack_into("<f", body, off + protocol.FACE_HEADER.size, float("nan"))
    with pytest.raises(ProtocolError, match="non-finite"):
        protocol.decode_result(bytes(body), 640, 480)
    short = FaceDetection(landmarks=np.zeros((468, 3), dtype=np.float32))
    with pytest.raises(ProtocolError, match="shape"):
        protocol.encode_result(LandmarkResult(faces=(short,), frame_width=640, frame_height=480))


@pytest.mark.parametrize(
    "payload",
    [
        b"\xff\xfe",
        b"[]",
        b'{"version": 1, "pid": 5}',
        b'{"version": 1, "pid": 5, "report": {}, "extra": 1}',
        b'{"version": "1", "pid": 5, "report": {}}',
        b'{"version": 1, "pid": true, "report": {}}',
        b'{"version": 1, "pid": 0, "report": {}}',
        b"[" * 100_000,
    ],
)
def test_malformed_handshakes_are_rejected(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        protocol.Handshake.from_payload(payload)


def test_handshake_report_fields_are_strict() -> None:
    good = protocol.Handshake(1, 7, report()).to_payload().decode()
    for bad in (
        good.replace('"pipes_ok": true', '"pipes_ok": 1'),
        good.replace('"fds": [0, 1, 2]', '"fds": [0, 1, -2]'),
        good.replace('"ENETUNREACH"', "17", 1),
        good.replace('"proxy_env": []', '"proxy_env": {}'),
    ):
        assert bad != good
        with pytest.raises(ProtocolError):
            protocol.Handshake.from_payload(bad.encode())
