"""notification tool buffer on the gns3v3 stream (GM-116 part 2)

A mock transport plays GNS3: logins, a project stream that pings and sends events, a
missing project. The stream itself (re-login, reconnects) is tested in packages/gns3v3.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import notification_manager
from gns3v3 import AsyncGNS3Client
from notification_manager import NotificationManager

PING = {"action": "ping", "event": {"cpu_usage_percent": 4.2, "memory_usage_percent": 15.0}}


def make_client(events: list[dict[str, Any]], keep_open: float = 30) -> AsyncGNS3Client:
    """A client whose GNS3 streams `events` for project p-1, then stays silent"""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v3/access/users/authenticate":
            return httpx.Response(200, json={"access_token": "t", "token_type": "bearer"})
        if path == "/v3/projects/p-1/notifications":

            async def body() -> AsyncIterator[bytes]:
                for event in [PING, *events]:
                    yield (json.dumps(event) + "\n").encode()
                await asyncio.sleep(keep_open)

            return httpx.Response(200, content=body())
        return httpx.Response(404, json={"message": f"Project ID {path.split('/')[3]} missing"})

    return AsyncGNS3Client("gns3.test", 80, "admin", "pw", transport=httpx.MockTransport(handler))


async def test_buffers_project_events_without_pings() -> None:
    events = [{"action": "node.created", "event": {"name": f"PC{i}"}} for i in range(3)]
    manager = NotificationManager()
    async with make_client(events) as gns3:
        result = await manager.subscribe(gns3, "p-1")
        assert result == "Subscribed to project p-1 notifications"
        for _ in range(50):
            if manager.status()["total_received"] == 3:
                break
            await asyncio.sleep(0.01)
        status = manager.status()
        assert status["connected"] and status["error"] is None
        assert status["server_usage"] == PING["event"]
        read = manager.read()
        assert [e["event"]["name"] for e in read["events"]] == ["PC0", "PC1", "PC2"]
        assert all("_received_at" in e for e in read["events"])
        assert manager.read()["count"] == 0
        assert "Already subscribed" in await manager.subscribe(gns3, "p-1")
        assert "3 total events" in await manager.unsubscribe()
        assert not manager.is_subscribed


async def test_missing_project_fails_at_once() -> None:
    manager = NotificationManager()
    async with make_client([]) as gns3:
        result = await manager.subscribe(gns3, "gone")
        assert result.startswith("Subscription failed: ") and "gone missing" in result
        assert not manager.is_subscribed
        assert "gone missing" in manager.status()["error"]
        assert manager.read()["error"]
        await manager.unsubscribe()
        assert manager.status()["scope"] is None


async def test_trim_keeps_unread_events(monkeypatch: Any) -> None:
    monkeypatch.setattr(notification_manager, "MAX_BUFFER_SIZE", 5)
    monkeypatch.setattr(notification_manager, "TRIM_TO_SIZE", 3)
    events = [{"action": "link.updated", "event": {"n": i}} for i in range(8)]
    manager = NotificationManager()
    async with make_client(events) as gns3:
        await manager.subscribe(gns3, "p-1")
        for _ in range(50):
            if manager.status()["total_received"] == 8:
                break
            await asyncio.sleep(0.01)
        read = manager.read()
        assert [e["event"]["n"] for e in read["events"]] == [3, 4, 5, 6, 7]
        await manager.close()
