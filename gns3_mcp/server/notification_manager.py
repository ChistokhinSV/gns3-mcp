"""GNS3 Notification Manager

Buffers the events of one GNS3 notification stream (controller or project) for on-demand
reading. The stream itself (login, re-login, reconnects, dead-connection timeout) is
gns3v3.notifications.NotificationStream; this module keeps the buffer and the read modes.

v0.54.0: Initial implementation
v0.63.4: stream from gns3v3 0.7.0 (GM-116)
"""

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List

from gns3v3 import NotificationStream

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client

logger = logging.getLogger(__name__)

# Maximum number of events to buffer before trimming oldest
MAX_BUFFER_SIZE = 5000
TRIM_TO_SIZE = 3000
# GNS3 sends a ping as soon as a stream opens; subscribe waits this long for it
CONNECT_WAIT = 3.0


class NotificationManager:
    """Manages one GNS3 notification stream subscription and its event buffer.

    Supports both controller-level (/v3/notifications) and
    project-level (/v3/projects/{id}/notifications) streams.
    """

    def __init__(self) -> None:
        self._events: List[Dict[str, Any]] = []
        self._read_index: int = 0  # Index up to which events have been read (for diff mode)
        self._task: asyncio.Task | None = None
        self._stream: NotificationStream | None = None
        self._scope: str | None = None  # "controller" or project_id
        self._error: str | None = None  # why the stream stopped for good
        self._subscribe_time: datetime | None = None
        self._event_count: int = 0  # Total events received (including trimmed)

    @property
    def is_subscribed(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def scope(self) -> str | None:
        return self._scope

    @property
    def connected(self) -> bool:
        return self._stream is not None and self._stream.connected

    async def subscribe(self, client: "AsyncGNS3Client", project_id: str | None = None) -> str:
        """Start buffering the controller's events, or one project's (project_id).

        Returns a status message; waits up to CONNECT_WAIT seconds for GNS3 to answer.
        """
        if self.is_subscribed:
            return (
                f"Already subscribed to notifications "
                f"(scope: {self._scope}, events buffered: {len(self._events)}); "
                f"unsubscribe first to change the scope"
            )

        self._events.clear()
        self._read_index = 0
        self._error = None
        self._event_count = 0
        self._scope = project_id or "controller"
        self._subscribe_time = datetime.now()
        self._stream = client.notifications(project_id)
        self._task = asyncio.create_task(
            self._collect(self._stream), name=f"notifications-{self._scope}"
        )

        loop = asyncio.get_running_loop()
        deadline = loop.time() + CONNECT_WAIT
        while not self._stream.connections and not self._task.done():
            if loop.time() >= deadline:
                break
            await asyncio.sleep(0.1)

        if self._task.done():
            return f"Subscription failed: {self._error or self._stream.error}"
        scope_desc = f"project {project_id}" if project_id else "controller"
        if not self._stream.connected:
            return (
                f"Subscribed to {scope_desc} notifications; not connected yet "
                f"({self._stream.error or 'GNS3 has not answered'}), retrying in background"
            )
        return f"Subscribed to {scope_desc} notifications"

    async def _collect(self, stream: NotificationStream) -> None:
        """Background task: buffer every event the stream yields until it stops"""
        try:
            async for event in stream:
                event["_received_at"] = datetime.now().strftime("%H:%M:%S %d.%m.%Y")
                self._events.append(event)
                self._event_count += 1
                if len(self._events) > MAX_BUFFER_SIZE:
                    trimmed = len(self._events) - TRIM_TO_SIZE
                    self._events = self._events[-TRIM_TO_SIZE:]
                    self._read_index = max(0, self._read_index - trimmed)
                    logger.debug(f"Trimmed notification buffer to {TRIM_TO_SIZE} events")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # GNS3 refused the stream (missing project, login failed): no reconnect
            self._error = str(e)
            logger.error(f"Notification stream stopped: {e}")

    async def unsubscribe(self) -> str:
        """Stop listening to notifications and clear buffer."""
        if self._task is None:
            return "Not currently subscribed"

        scope = self._scope
        event_count = self._event_count

        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass

        self._task = None
        self._stream = None
        self._scope = None
        self._error = None
        self._events.clear()
        self._read_index = 0

        return f"Unsubscribed from {scope} notifications ({event_count} total events received)"

    def read(
        self,
        mode: str = "diff",
        filter_action: str | None = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """Read buffered notification events.

        Args:
            mode: Reading mode
                - "diff": New events since last read (default, most efficient)
                - "all": All buffered events
                - "last": Last N events (uses limit parameter)
            filter_action: Filter by event action (e.g., "node.updated", "log.error")
            limit: Max events to return (default: 100)

        Returns:
            Dict with status, events, and metadata
        """
        result: Dict[str, Any] = {
            "subscribed": self.is_subscribed,
            "scope": self._scope,
            "connected": self.connected,
            "total_buffered": len(self._events),
            "total_received": self._event_count,
        }

        error = self._current_error()
        if error:
            result["error"] = error

        if not self._events:
            result["events"] = []
            result["count"] = 0
            return result

        # Select events based on mode
        if mode == "diff":
            events = self._events[self._read_index :]
            self._read_index = len(self._events)
        elif mode == "last":
            events = self._events[-limit:]
        else:  # "all"
            events = self._events[:]

        # Apply action filter
        if filter_action:
            events = [e for e in events if e.get("action", "").startswith(filter_action)]

        # Apply limit
        if len(events) > limit:
            events = events[-limit:]

        result["events"] = events
        result["count"] = len(events)
        result["mode"] = mode

        return result

    def _current_error(self) -> str | None:
        """Why the stream stopped for good, else why it is reconnecting (None when connected)"""
        if self._error:
            return self._error
        if self._stream is not None and not self._stream.connected:
            return self._stream.error
        return None

    def status(self) -> Dict[str, Any]:
        """Get subscription status."""
        stream = self._stream
        return {
            "subscribed": self.is_subscribed,
            "scope": self._scope,
            "connected": self.connected,
            "error": self._current_error(),
            "reconnects": max(0, stream.connections - 1) if stream else 0,
            "buffered_events": len(self._events),
            "total_received": self._event_count,
            "unread_events": len(self._events) - self._read_index,
            "subscribe_time": (
                self._subscribe_time.strftime("%H:%M:%S %d.%m.%Y") if self._subscribe_time else None
            ),
            # GNS3's latest ping: cpu/memory/disk usage of the server (pings are not buffered)
            "server_usage": stream.last_ping if stream else None,
        }

    async def close(self) -> None:
        """Clean shutdown - cancel stream task."""
        if self._task is not None:
            await self.unsubscribe()
