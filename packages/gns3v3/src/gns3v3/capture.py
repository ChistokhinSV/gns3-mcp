"""Packet capture: a link's live pcap stream saved to a file, cut at whole packets

GNS3 streams a link's capture file (GET .../links/{id}/capture/stream) from its first byte
and keeps sending new packets for as long as the capture runs: the stream ends only when the
capture stops. save_capture ends it earlier after a time (`duration`), when no new packet has
come for a while (`idle`: everything captured so far has arrived) or at a size (`max_bytes`),
and writes only whole pcap records, so the file always opens in Wireshark or tcpdump.
"""

from __future__ import annotations

import asyncio
import os
import struct
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, cast

import httpx

from .transfer import ProgressCallback

# No read limit on the stream: a quiet link sends nothing for minutes; save_capture's own
# duration / idle limits end the wait
CAPTURE_TIMEOUT = httpx.Timeout(30.0, read=None)

# pcap magic numbers (microsecond and nanosecond timestamps) -> struct byte order
_PCAP_MAGIC = {
    b"\xd4\xc3\xb2\xa1": "<",
    b"\xa1\xb2\xc3\xd4": ">",
    b"\x4d\x3c\xb2\xa1": "<",
    b"\xa1\xb2\x3c\x4d": ">",
}
_GLOBAL_HEADER = 24
_RECORD_HEADER = 16
# A record longer than this is not a record: the stream is not the pcap it seemed
_MAX_RECORD = 256 * 1024

# Why save_capture stopped
CAPTURE_STOPPED = "capture_stopped"  # GNS3 ended the stream: the capture was stopped
DURATION = "duration"
IDLE = "idle"
MAX_BYTES = "max_bytes"


class PcapCutter:
    """Splits a pcap byte stream into whole pieces: the file header, then one per packet

    feed(chunk) returns the pieces the chunk completed; an unfinished packet waits for the
    next chunk. A stream that does not start like pcap (pcapng, anything else) is passed on
    in the chunks it came in.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._order: str | None = None  # struct byte order once the header is read
        self._raw = False
        self.packets = 0

    @property
    def raw(self) -> bool:
        """True when the stream is not pcap and is passed on unchanged"""
        return self._raw

    def _pass_through(self) -> list[bytes]:
        self._raw = True
        data = bytes(self._buffer)
        self._buffer.clear()
        return [data] if data else []

    def feed(self, chunk: bytes) -> list[bytes]:
        if self._raw:
            return [chunk] if chunk else []
        self._buffer += chunk
        pieces: list[bytes] = []
        if self._order is None:
            if len(self._buffer) >= 4 and bytes(self._buffer[:4]) not in _PCAP_MAGIC:
                return self._pass_through()
            if len(self._buffer) < _GLOBAL_HEADER:
                return pieces
            self._order = _PCAP_MAGIC[bytes(self._buffer[:4])]
            pieces.append(bytes(self._buffer[:_GLOBAL_HEADER]))
            del self._buffer[:_GLOBAL_HEADER]
        record_length = struct.Struct(self._order + "I")
        position = 0
        while len(self._buffer) - position >= _RECORD_HEADER:
            (length,) = record_length.unpack_from(self._buffer, position + 8)
            if length > _MAX_RECORD:
                del self._buffer[:position]
                return pieces + self._pass_through()
            end = position + _RECORD_HEADER + length
            if end > len(self._buffer):
                break
            pieces.append(bytes(self._buffer[position:end]))
            self.packets += 1
            position = end
        del self._buffer[:position]
        return pieces

    @property
    def pending(self) -> int:
        """Bytes of an unfinished packet held back"""
        return len(self._buffer)


@dataclass(frozen=True)
class SavedCapture:
    """What save_capture wrote

    ended: why it stopped (CAPTURE_STOPPED, DURATION, IDLE or MAX_BYTES). packets is None
    when the stream was not pcap and was saved unchanged.
    """

    path: Path
    bytes: int
    packets: int | None
    ended: str


async def save_capture(
    response: httpx.Response,
    dest: str | os.PathLike[str],
    *,
    duration: float | None = None,
    idle: float | None = None,
    max_bytes: int | None = None,
    progress: ProgressCallback | None = None,
) -> SavedCapture:
    """Write a capture stream to `dest` until it ends or a limit is reached

    duration: seconds in all; idle: seconds without new data; max_bytes: the file never
    grows past it (the file header is always written). With no limit this waits until the
    capture is stopped. The file is written to `<dest>.part` and renamed at the end.
    progress(bytes_written, None) is called after each write.
    """
    target = Path(dest)
    part = target.with_name(target.name + ".part")
    cutter = PcapCutter()
    loop = asyncio.get_running_loop()
    deadline = None if duration is None else loop.time() + duration
    chunks = cast(AsyncGenerator[bytes, None], response.aiter_bytes())
    written = 0
    packets = 0
    ended = CAPTURE_STOPPED
    if progress:
        progress(0, None)
    handle: BinaryIO = await asyncio.to_thread(open, part, "wb")
    try:
        while True:
            wait = idle
            if deadline is not None:
                left = deadline - loop.time()
                if left <= 0:
                    ended = DURATION
                    break
                wait = left if wait is None else min(wait, left)
            try:
                chunk = await asyncio.wait_for(anext(chunks), wait)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                ended = DURATION if deadline is not None and loop.time() >= deadline else IDLE
                break
            keep: list[bytes] = []
            for piece in cutter.feed(chunk):
                room = None if max_bytes is None else max_bytes - written
                # The pcap file header always goes in; a packet that does not fit ends the
                # file before it, a stream that is not pcap is cut at max_bytes
                if room is not None and len(piece) > room and (written or cutter.raw):
                    if cutter.raw and room > 0:
                        keep.append(piece[:room])
                        written += room
                    ended = MAX_BYTES
                    break
                if written and not cutter.raw:  # the first piece is the file header
                    packets += 1
                keep.append(piece)
                written += len(piece)
                if max_bytes is not None and written >= max_bytes:
                    ended = MAX_BYTES
                    break
            if keep:
                await asyncio.to_thread(handle.write, b"".join(keep))
                if progress:
                    progress(written, None)
            if ended == MAX_BYTES:
                break
    except BaseException:
        await asyncio.to_thread(handle.close)
        await asyncio.to_thread(part.unlink, True)
        raise
    finally:
        await chunks.aclose()
    await asyncio.to_thread(handle.close)
    await asyncio.to_thread(os.replace, part, target)
    return SavedCapture(
        path=target,
        bytes=written,
        packets=None if cutter.raw else packets,
        ended=ended,
    )
