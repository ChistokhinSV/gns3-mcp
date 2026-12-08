"""Files on the machine that runs gns3-mcp: project archives and disk images (GM-124)

`project(action="export"|"import")` and `template(action="image_upload")` read and write files
here, not on the GNS3 server. A relative path is taken inside the transfer directory
(`GNS3_MCP_TRANSFER_DIR`, default `~/.gns3-mcp/transfers`). Over stdio the client already
works on this machine, so any absolute path is fine; over HTTP/SSE a remote client could
otherwise read or overwrite any file the service can, so paths must stay inside the transfer
directory there (`build_http_app` turns that on).
"""

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any

TRANSFER_DIR_ENV = "GNS3_MCP_TRANSFER_DIR"

# Set by build_http_app(): HTTP/SSE clients may use the transfer directory only
_confined = False


def confine_to_transfer_dir(confined: bool = True) -> None:
    """Allow only paths inside the transfer directory (network transports)"""
    global _confined
    _confined = confined


def transfer_dir() -> Path:
    """The transfer directory (not created here)"""
    configured = os.getenv(TRANSFER_DIR_ENV, "").strip()
    base = Path(configured).expanduser() if configured else Path.home() / ".gns3-mcp" / "transfers"
    return base.resolve()


class LocalPathError(ValueError):
    """A local path the tool refuses; the message says why"""


def resolve_local_path(path: str | None, default_name: str | None = None) -> Path:
    """The absolute local path for `path` (relative = inside the transfer directory)

    path None or empty takes `default_name` in the transfer directory. Raises LocalPathError
    for a path outside the transfer directory on a network transport.
    """
    raw = (path or "").strip()
    if not raw:
        if not default_name:
            raise LocalPathError("a file path is required")
        raw = default_name
    base = transfer_dir()
    candidate = Path(raw).expanduser()
    resolved = (candidate if candidate.is_absolute() else base / candidate).resolve()
    if _confined and not resolved.is_relative_to(base):
        raise LocalPathError(
            f"'{raw}' is outside the transfer directory {base}; over HTTP/SSE files must be "
            f"inside it (set {TRANSFER_DIR_ENV} to move it)"
        )
    return resolved


def safe_file_name(name: str) -> str:
    """`name` usable as a file name on Windows, macOS and Linux"""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
    return cleaned or "project"


class ProgressReporter:
    """Bridges gns3v3's progress(done, total) callbacks to MCP progress notifications

    The library calls back after every 1 MiB chunk; this sends a notification at most every
    `interval` seconds (and the last one), so a multi-GB transfer does not flood the client.
    """

    def __init__(self, ctx: Any, label: str, interval: float = 2.0) -> None:
        self.ctx = ctx
        self.label = label
        self.interval = interval
        self._last = 0.0
        self._tasks: set[asyncio.Task[Any]] = set()

    def __call__(self, done: int, total: int | None) -> None:
        if self.ctx is None:
            return
        now = time.monotonic()
        finished = total is not None and done >= total
        if not finished and now - self._last < self.interval:
            return
        self._last = now
        size = f"{done / 1_048_576:.1f}" + (f" / {total / 1_048_576:.1f}" if total else "")
        task = asyncio.get_running_loop().create_task(
            self.ctx.report_progress(
                progress=done, total=total, message=f"{self.label}: {size} MiB"
            )
        )
        # keep a reference until it finishes; a failed notification must not fail the transfer
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: "asyncio.Task[Any]") -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def flush(self) -> None:
        """Wait for the notifications already scheduled"""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
