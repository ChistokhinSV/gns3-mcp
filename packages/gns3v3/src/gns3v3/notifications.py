"""GNS3 notification streams: what changes on the controller or in a project, as it happens

GNS3 answers GET /v3/notifications (the controller: project.created/opened/updated/closed/
deleted, compute.*, template.*, some log.*) and GET /v3/projects/{id}/notifications (one
project: node.*, link.*, drawing.*, snapshot.restored, log.*) with a response that never
ends: one JSON object per line, {"action": "node.updated", "event": {...}}. Node, link and
drawing events come only on a project's stream.

The first line is a "ping", and GNS3 sends another after 5 s without events, carrying the
server's cpu/memory/disk usage. A read that waits much longer means the connection is dead,
so the streams here read with a timeout (NOTIFICATION_READ_TIMEOUT) instead of waiting forever.

Seen on GNS3 3.0.6: every compute event comes twice on the controller stream; a missing
project answers 404. With the project's auto_close on, GNS3 means to close a project 5 s
after its last stream ends, but for HTTP streams that wait is cancelled with the stream, so
only the web UI's WebSocket stream closes it; a GNS3 that fixes this would close the project
when the last stream here ends. GNS3 keeps no history: events sent while no stream is
connected are lost.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import urllib.parse
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

import httpx

from .errors import GNS3APIError

if TYPE_CHECKING:
    from .client import AsyncGNS3Client

logger = logging.getLogger(__name__)

PING = "ping"
# GNS3 pings every 5 s on a quiet stream; a longer silence is a dead connection
NOTIFICATION_READ_TIMEOUT = 30.0
CONNECT_TIMEOUT = 30.0
RETRY_DELAY = 5.0
MAX_RETRY_DELAY = 60.0


def notifications_path(project_id: str | None = None) -> str:
    """The stream's path below /v3: the controller's, or the project's"""
    if project_id:
        return f"/projects/{urllib.parse.quote(project_id, safe='')}/notifications"
    return "/notifications"


def parse_notification(line: str) -> dict[str, Any] | None:
    """One stream line as GNS3 sent it ("action", "event"), or None for a blank or broken
    line (logged and skipped: one bad line must not end the stream)"""
    line = line.strip()
    if not line:
        return None
    try:
        message = json.loads(line)
    except json.JSONDecodeError:
        logger.warning("Skipping a notification that is not JSON: %s", line[:100])
        return None
    if not isinstance(message, dict) or not isinstance(message.get("action"), str):
        logger.warning("Skipping a notification without an action: %s", line[:100])
        return None
    return message


async def iter_notifications(
    client: AsyncGNS3Client,
    project_id: str | None = None,
    *,
    pings: bool = False,
    read_timeout: float = NOTIFICATION_READ_TIMEOUT,
) -> AsyncGenerator[dict[str, Any], None]:
    """The events of one connection, until GNS3 ends the stream (a server restart)

    Raises GNS3APIError when GNS3 refuses the stream (404 missing project; 401 only if the
    one re-login of client.stream() fails too) and httpx.TransportError when the connection
    fails or stays silent for read_timeout seconds (httpx.ReadTimeout). NotificationStream
    wraps this with reconnects.
    """
    timeout = httpx.Timeout(CONNECT_TIMEOUT, read=read_timeout)
    async with client.stream("GET", notifications_path(project_id), timeout=timeout) as response:
        async for line in response.aiter_lines():
            message = parse_notification(line)
            if message is None or (message["action"] == PING and not pings):
                continue
            yield message


class NotificationStream:
    """A notification stream that reconnects; iterate it in async code

        stream = NotificationStream(client, project_id)   # or client.notifications(project_id)
        async for event in stream:
            ...

    Yields the controller's events (project_id None) or one project's, without GNS3's pings
    unless pings=True. When the connection drops, stays silent for read_timeout seconds or
    GNS3 ends it, it connects again after retry_delay seconds, doubling up to
    max_retry_delay and starting over once a connection works; events GNS3 sent in between
    are lost. With reconnect=False the iteration ends there instead. A refusal by GNS3
    (GNS3APIError: 404 missing project, 401/403 when the re-login fails too) ends the
    iteration with that error. Other errors (from a client subclass) pass through as well.

    State, for callers that report on a stream another task reads:
    connected (GNS3 answered and the connection is open), error (why the last connection
    ended, None while connected), connections (how many connections GNS3 answered),
    last_ping (the event of GNS3's latest ping: cpu/memory/disk usage of the server),
    last_event_at (time.time() of the latest event that was not a ping).

    Iterating again (after an error, or from another loop) starts a new connection; the
    state carries on. Leaving the loop with break closes the connection only when Python
    finalizes the iterator; cancel the reading task, or iterate inside
    `async with contextlib.aclosing(stream.__aiter__()) as events:` to close it at once.
    """

    def __init__(
        self,
        client: AsyncGNS3Client,
        project_id: str | None = None,
        *,
        pings: bool = False,
        reconnect: bool = True,
        read_timeout: float = NOTIFICATION_READ_TIMEOUT,
        retry_delay: float = RETRY_DELAY,
        max_retry_delay: float = MAX_RETRY_DELAY,
    ) -> None:
        self.client = client
        self.project_id = project_id
        self.pings = pings
        self.reconnect = reconnect
        self.read_timeout = read_timeout
        self.retry_delay = retry_delay
        self.max_retry_delay = max_retry_delay
        self.connected = False
        self.error: str | None = None
        self.connections = 0
        self.last_ping: dict[str, Any] | None = None
        self.last_event_at: float | None = None

    def __aiter__(self) -> AsyncGenerator[dict[str, Any], None]:
        return self._events()

    async def _events(self) -> AsyncGenerator[dict[str, Any], None]:
        delay = self.retry_delay
        while True:
            messages = iter_notifications(
                self.client, self.project_id, pings=True, read_timeout=self.read_timeout
            )
            try:
                async with contextlib.aclosing(messages):
                    async for message in messages:
                        if not self.connected:
                            self.connected = True
                            self.error = None
                            self.connections += 1
                            delay = self.retry_delay
                        if message["action"] == PING:
                            event = message.get("event")
                            self.last_ping = event if isinstance(event, dict) else None
                            if not self.pings:
                                continue
                        else:
                            self.last_event_at = time.time()
                        yield message
                self.error = "GNS3 ended the notification stream"
            except GNS3APIError as exc:
                self.error = str(exc)
                raise
            except httpx.TransportError as exc:
                self.error = str(exc) or type(exc).__name__
            finally:
                self.connected = False
            if not self.reconnect:
                return
            logger.info(
                "Notification stream %s: %s; connecting again in %.0f s",
                notifications_path(self.project_id),
                self.error,
                delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.max_retry_delay)
