"""Length-prefixed binary messages between the app and the isolated worker.

They travel over the worker's stdin (app -> worker) and stdout (worker ->
app): anonymous pipes, no sockets. Every message is a 9-byte header and a
payload::

    magic   4 bytes  b"MYP1"
    type    1 byte   MessageType
    length  4 bytes  payload length

Payloads; every integer and float is little-endian:

    HANDSHAKE worker->app  UTF-8 JSON, at most 64 KiB: version, pid, self-check report
    START     app->worker  the model file's bytes: the app verified the handshake
    READY     worker->app  empty: the model is loaded
    FRAME     app->worker  int64 timestamp_ms, uint32 height, uint32 width,
                           then height*width*3 BGR bytes
    RESULT    worker->app  uint32 width, uint32 height, uint8 face count; per face
                           uint16 landmark count, uint8 has_transform, count*3
                           float32 landmarks, then 16 float32 if has_transform
    ERROR     worker->app  UTF-8 text, at most 1 KiB; the worker exits after it
    QUIT      app->worker  empty

Each side reads the header, checks the magic, that the type is one it expects
at that point, and the length against that type's limit, before it reads the
payload; then every payload field is checked. Anything else raises
ProtocolError, and the session ends: the stream cannot be trusted after it.
"""

from __future__ import annotations

import json
import math
import os
import select
import struct
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import IntEnum

import numpy as np

from moyena.perception.isolation.selfcheck import Report
from moyena.perception.schema import FaceDetection, Frame, LandmarkResult

PROTOCOL_VERSION = 1
MAGIC = b"MYP1"
HEADER = struct.Struct("<4sBI")
FRAME_HEADER = struct.Struct("<qII")
RESULT_HEADER = struct.Struct("<IIB")
FACE_HEADER = struct.Struct("<HB")

MAX_DIMENSION = 4096
MAX_PIXELS = 3840 * 2160
MAX_FACES = 2
LANDMARK_COUNT = 478  # MediaPipe Face Landmarker with iris points
MAX_COORDINATE = 1.0e4  # landmarks are normalised; anything this large is garbage
MAX_HANDSHAKE = 64 * 1024
MAX_ERROR = 1024
MAX_MODEL = 64 * 1024 * 1024
MAX_TIMESTAMP = 2**62
_CHUNK = 1 << 20


class MessageType(IntEnum):
    HANDSHAKE = 1
    START = 2
    READY = 3
    FRAME = 4
    RESULT = 5
    ERROR = 6
    QUIT = 7


_FACE_BYTES = FACE_HEADER.size + LANDMARK_COUNT * 3 * 4 + 16 * 4
MAX_PAYLOAD = {
    MessageType.HANDSHAKE: MAX_HANDSHAKE,
    MessageType.START: MAX_MODEL,
    MessageType.READY: 0,
    MessageType.FRAME: FRAME_HEADER.size + MAX_PIXELS * 3,
    MessageType.RESULT: RESULT_HEADER.size + MAX_FACES * _FACE_BYTES,
    MessageType.ERROR: MAX_ERROR,
    MessageType.QUIT: 0,
}


class ProtocolError(Exception):
    """Malformed, unexpected or oversized input. The session must end."""


class ProtocolTimeoutError(ProtocolError):
    """The other side did not answer before the deadline."""


class PeerClosedError(ProtocolError):
    """End of file: the other side closed its end or exited."""


# -- transport -------------------------------------------------------------------


class MessageReader:
    """Reads whole messages from a pipe descriptor. With a deadline the
    descriptor may be non-blocking; every wait is bounded by the deadline."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def read(
        self, allowed: Collection[MessageType], deadline: float | None = None
    ) -> tuple[MessageType, bytes]:
        header = self._read_exact(HEADER.size, deadline)
        magic, raw_type, length = HEADER.unpack(header)
        if magic != MAGIC:
            raise ProtocolError("bad magic")
        try:
            kind = MessageType(raw_type)
        except ValueError:
            raise ProtocolError(f"unknown message type {raw_type}") from None
        if kind not in allowed:
            raise ProtocolError(f"unexpected {kind.name}")
        if length > MAX_PAYLOAD[kind]:
            raise ProtocolError(f"{kind.name} of {length} bytes is over the limit")
        return kind, self._read_exact(length, deadline)

    def _read_exact(self, size: int, deadline: float | None) -> bytes:
        buf = bytearray(size)
        got = 0
        while got < size:
            if deadline is not None:
                _wait(self._fd, deadline, write=False)
            try:
                chunk = os.read(self._fd, min(size - got, _CHUNK))
            except BlockingIOError:
                continue
            if not chunk:
                raise PeerClosedError("end of stream")
            buf[got : got + len(chunk)] = chunk
            got += len(chunk)
        return bytes(buf)


def _wait(fd: int, deadline: float, *, write: bool) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProtocolTimeoutError("deadline passed")
    fds = [fd]
    ready = (
        select.select([], fds, [], remaining)[1]
        if write
        else select.select(fds, [], [], remaining)[0]
    )
    if not ready:
        raise ProtocolTimeoutError("deadline passed")


def write_message(
    fd: int,
    kind: MessageType,
    parts: Sequence[bytes | memoryview] = (),
    deadline: float | None = None,
) -> None:
    """Write one message. With a deadline, ``fd`` must be non-blocking."""
    length = sum(len(memoryview(p).cast("B")) for p in parts)
    if length > MAX_PAYLOAD[kind]:
        raise ProtocolError(f"{kind.name} of {length} bytes is over the limit")
    for part in (HEADER.pack(MAGIC, kind, length), *parts):
        view = memoryview(part).cast("B")
        while view:
            if deadline is not None:
                _wait(fd, deadline, write=True)
            try:
                written = os.write(fd, view)
            except BlockingIOError:
                continue
            view = view[written:]


# -- payloads --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Handshake:
    version: int
    pid: int
    report: Report

    def to_payload(self) -> bytes:
        body = {"version": self.version, "pid": self.pid, "report": self.report.to_dict()}
        data = json.dumps(body, sort_keys=True).encode("ascii")
        if len(data) > MAX_HANDSHAKE:
            raise ProtocolError("handshake too large")
        return data

    @classmethod
    def from_payload(cls, payload: bytes) -> Handshake:
        try:
            body = json.loads(payload.decode("utf-8"))
            if not isinstance(body, dict) or set(body) != {"version", "pid", "report"}:
                raise ValueError("handshake fields")
            version, pid = body["version"], body["pid"]
            if type(version) is not int or type(pid) is not int or pid <= 0:
                raise ValueError("handshake version or pid")
            return cls(version, pid, Report.from_dict(body["report"]))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise ProtocolError(f"malformed handshake: {exc}") from None


def _check_dimensions(height: int, width: int) -> None:
    if not (0 < height <= MAX_DIMENSION and 0 < width <= MAX_DIMENSION):
        raise ProtocolError(f"frame size {width}x{height} out of range")
    if height * width > MAX_PIXELS:
        raise ProtocolError(f"frame of {width}x{height} pixels is too large")


def frame_parts(image: Frame, timestamp_ms: int) -> list[bytes | memoryview]:
    """Header and pixel buffer of a FRAME message, without copying the pixels
    when the image is already contiguous."""
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8:
        raise ProtocolError("frame must be a uint8 array")
    if image.ndim != 3 or image.shape[2] != 3:
        raise ProtocolError(f"frame must be height x width x 3, not {image.shape}")
    height, width = int(image.shape[0]), int(image.shape[1])
    _check_dimensions(height, width)
    if not 0 <= timestamp_ms < MAX_TIMESTAMP:
        raise ProtocolError("timestamp out of range")
    pixels = np.ascontiguousarray(image)
    return [FRAME_HEADER.pack(timestamp_ms, height, width), pixels.data.cast("B")]


def decode_frame(payload: bytes) -> tuple[int, Frame]:
    if len(payload) < FRAME_HEADER.size:
        raise ProtocolError("frame header truncated")
    timestamp_ms, height, width = FRAME_HEADER.unpack_from(payload)
    _check_dimensions(height, width)
    if not 0 <= timestamp_ms < MAX_TIMESTAMP:
        raise ProtocolError("timestamp out of range")
    if len(payload) != FRAME_HEADER.size + height * width * 3:
        raise ProtocolError("frame length does not match its size")
    image = np.frombuffer(payload, dtype=np.uint8, offset=FRAME_HEADER.size)
    return timestamp_ms, image.reshape(height, width, 3)


def _floats(values: np.ndarray, shape: tuple[int, ...], what: str) -> bytes:
    array = np.asarray(values, dtype="<f4")
    if array.shape != shape:
        raise ProtocolError(f"{what} has shape {array.shape}, expected {shape}")
    if not np.all(np.isfinite(array)) or np.any(np.abs(array) > MAX_COORDINATE):
        raise ProtocolError(f"{what} has non-finite or out-of-range values")
    return array.tobytes()


def encode_result(result: LandmarkResult) -> bytes:
    if len(result.faces) > MAX_FACES:
        raise ProtocolError(f"{len(result.faces)} faces is over the limit")
    _check_dimensions(result.frame_height, result.frame_width)
    out = [RESULT_HEADER.pack(result.frame_width, result.frame_height, len(result.faces))]
    for face in result.faces:
        out.append(FACE_HEADER.pack(LANDMARK_COUNT, face.transform is not None))
        out.append(_floats(face.landmarks, (LANDMARK_COUNT, 3), "landmarks"))
        if face.transform is not None:
            out.append(_floats(face.transform, (4, 4), "transform"))
    return b"".join(out)


def _read_floats(payload: bytes, offset: int, shape: tuple[int, ...], what: str) -> np.ndarray:
    count = math.prod(shape)
    end = offset + count * 4
    if end > len(payload):
        raise ProtocolError(f"{what} truncated")
    array = np.frombuffer(payload, dtype="<f4", count=count, offset=offset).reshape(shape)
    if not np.all(np.isfinite(array)) or np.any(np.abs(array) > MAX_COORDINATE):
        raise ProtocolError(f"{what} has non-finite or out-of-range values")
    return array.astype(np.float32)  # a native-order copy that owns its memory


def decode_result(payload: bytes, width: int, height: int) -> LandmarkResult:
    """Check a RESULT against the frame it answers and convert it."""
    if len(payload) < RESULT_HEADER.size:
        raise ProtocolError("result header truncated")
    got_width, got_height, count = RESULT_HEADER.unpack_from(payload)
    if (got_width, got_height) != (width, height):
        raise ProtocolError("result is for a different frame size")
    if count > MAX_FACES:
        raise ProtocolError(f"{count} faces is over the limit")
    offset = RESULT_HEADER.size
    faces = []
    for _ in range(count):
        if offset + FACE_HEADER.size > len(payload):
            raise ProtocolError("face header truncated")
        landmark_count, has_transform = FACE_HEADER.unpack_from(payload, offset)
        offset += FACE_HEADER.size
        if landmark_count != LANDMARK_COUNT or has_transform not in (0, 1):
            raise ProtocolError("bad face header")
        landmarks = _read_floats(payload, offset, (LANDMARK_COUNT, 3), "landmarks")
        offset += LANDMARK_COUNT * 3 * 4
        transform = None
        if has_transform:
            transform = _read_floats(payload, offset, (4, 4), "transform")
            offset += 16 * 4
        faces.append(FaceDetection(landmarks=landmarks, transform=transform))
    if offset != len(payload):
        raise ProtocolError("trailing bytes after result")
    return LandmarkResult(faces=tuple(faces), frame_width=width, frame_height=height)


def encode_error(text: str) -> bytes:
    return text.encode("utf-8")[:MAX_ERROR].decode("utf-8", "ignore").encode("utf-8")


def decode_error(payload: bytes) -> str:
    text = payload.decode("utf-8", "replace")
    return "".join(c if c.isprintable() else "?" for c in text)
