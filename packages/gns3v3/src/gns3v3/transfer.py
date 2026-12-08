"""Streamed request and response bodies: files of any size, never held in memory whole

Project archives and disk images run to gigabytes. Uploads read the file in chunks while
httpx sends them; downloads write each received chunk to a temporary file next to the target
and rename it at the end, so an interrupted download never leaves a half file under the final
name.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import BinaryIO

import httpx

# Bytes per read/write: large enough to keep a fast link busy, small enough for steady progress
CHUNK_SIZE = 1024 * 1024

# Long transfers: no single chunk write should stall for 5 min, but GNS3 answers an upload
# only after it has written (and for images, checksummed) everything, and an archive import
# only after extracting it, which can take many minutes for big projects
TRANSFER_TIMEOUT = httpx.Timeout(30.0, read=3600.0, write=300.0)

# progress(bytes_done, bytes_total or None when the size is unknown)
ProgressCallback = Callable[[int, int | None], None]

# What an upload sends: a file path, or bytes already in memory
UploadSource = str | os.PathLike[str] | bytes


def source_size(source: UploadSource) -> int:
    """Size in bytes of an upload source"""
    if isinstance(source, bytes):
        return len(source)
    return os.path.getsize(source)


async def iter_source(
    source: UploadSource,
    progress: ProgressCallback | None = None,
    chunk_size: int = CHUNK_SIZE,
) -> AsyncIterator[bytes]:
    """The source in chunks; a file is read in a worker thread so the event loop keeps running"""
    total = source_size(source)
    done = 0
    if progress:
        progress(0, total)
    if isinstance(source, bytes):
        for start in range(0, len(source), chunk_size):
            chunk = source[start : start + chunk_size]
            done += len(chunk)
            yield chunk
            if progress:
                progress(done, total)
        return
    handle: BinaryIO = await asyncio.to_thread(open, source, "rb")
    try:
        while chunk := await asyncio.to_thread(handle.read, chunk_size):
            done += len(chunk)
            yield chunk
            if progress:
                progress(done, total)
    finally:
        await asyncio.to_thread(handle.close)


async def save_response(
    response: httpx.Response,
    dest: str | os.PathLike[str],
    progress: ProgressCallback | None = None,
    chunk_size: int = CHUNK_SIZE,
) -> int:
    """Write a streamed response body to `dest`; returns the number of bytes written

    The body goes to `<dest>.part` first and replaces `dest` only when complete. The total for
    `progress` comes from Content-Length (None when GNS3 streams without one, as for exports).
    """
    target = Path(dest)
    part = target.with_name(target.name + ".part")
    length = response.headers.get("Content-Length")
    total = int(length) if length and length.isdigit() else None
    done = 0
    if progress:
        progress(0, total)
    handle: BinaryIO = await asyncio.to_thread(open, part, "wb")
    try:
        async for chunk in response.aiter_bytes(chunk_size):
            await asyncio.to_thread(handle.write, chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    except BaseException:
        await asyncio.to_thread(handle.close)
        await asyncio.to_thread(part.unlink, True)
        raise
    await asyncio.to_thread(handle.close)
    await asyncio.to_thread(os.replace, part, target)
    return done
