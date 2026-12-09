"""GM-116 part 2: computes and the notification streams"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import (
    GNS3AmbiguousNameError,
    GNS3Client,
    GNS3NotFoundError,
    GNS3UnsupportedError,
    NotificationStream,
)
from gns3v3.notifications import iter_notifications, notifications_path, parse_notification

C = "/v3/computes"
COMPUTE = {"protocol": "http", "host": "10.0.0.5", "port": 3080, "user": "u", "password": "p"}


def answer(fake: FakeGNS3, method: str, path: str, status: int = 200, body: Any = None) -> None:
    fake.routes[(method, path)] = (status, body if body is not None or status == 204 else {})


def last(fake: FakeGNS3) -> httpx.Request:
    return fake.requests[-1]


def last_json(fake: FakeGNS3) -> Any:
    return json.loads(last(fake).content)


class TestComputes:
    async def test_crud_request_shapes(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", C, body=[{"compute_id": "c-1", "name": "far"}])
        answer(fake, "GET", f"{C}/c-1", body={"compute_id": "c-1"})
        answer(fake, "POST", C, 201, {"compute_id": "c-1", "password": "**********"})
        answer(fake, "PUT", f"{C}/c-1", body={"compute_id": "c-1", "name": "far2"})
        answer(fake, "DELETE", f"{C}/c-1", 204)
        answer(fake, "POST", f"{C}/c-1/connect", 204)
        async with fake.client() as gns3:
            assert await gns3.get_computes() == [{"compute_id": "c-1", "name": "far"}]
            assert await gns3.get_compute("c-1") == {"compute_id": "c-1"}
            await gns3.create_compute(COMPUTE)
            assert last(fake).url.params["connect"] == "false"
            assert last_json(fake) == COMPUTE
            await gns3.create_compute(COMPUTE, connect=True)
            assert last(fake).url.params["connect"] == "true"
            await gns3.update_compute("c-1", {"name": "far2"})
            assert last_json(fake) == {"name": "far2"}
            await gns3.delete_compute("c-1")
            assert last(fake).method == "DELETE"
            await gns3.connect_compute("c-1")
            assert last(fake).url.path == f"{C}/c-1/connect"

    async def test_no_password_needs_gns3_3_1(self) -> None:
        old = FakeGNS3("3.0.6")
        async with old.client() as gns3:
            with pytest.raises(GNS3UnsupportedError):
                await gns3.create_compute({**COMPUTE, "password": None})
        assert not [r for r in old.requests if r.url.path == C]

        new = FakeGNS3("3.1.0")
        answer(new, "POST", C, 201, {"compute_id": "c-2"})
        async with new.client() as gns3:
            assert await gns3.create_compute({"protocol": "http", "host": "h", "port": 1}) == {
                "compute_id": "c-2"
            }

    async def test_compute_lists_default_to_local(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", f"{C}/local/docker/images", body=[{"image": "alpine:3"}])
        answer(fake, "GET", f"{C}/local/virtualbox/vms", body=[])
        answer(fake, "GET", f"{C}/c-1/vmware/vms", body=[{"vmname": "v", "vmx_path": "/v.vmx"}])
        async with fake.client() as gns3:
            assert await gns3.get_compute_docker_images() == [{"image": "alpine:3"}]
            assert await gns3.get_compute_virtualbox_vms() == []
            assert await gns3.get_compute_vmware_vms("c-1") == [
                {"vmname": "v", "vmx_path": "/v.vmx"}
            ]

    async def test_auto_idlepc(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", f"{C}/local/dynamips/auto_idlepc", body={"idlepc": "0x60630d08"})
        async with fake.client() as gns3:
            assert await gns3.get_compute_auto_idlepc("c7200", "c7200.image", 512) == "0x60630d08"
            assert last_json(fake) == {"platform": "c7200", "image": "c7200.image", "ram": 512}
            assert last(fake).extensions["timeout"]["read"] == 300.0

    async def test_find_compute(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", C, body=[{"name": "a"}, {"name": "b"}, {"name": "b"}])
        async with fake.client() as gns3:
            assert await gns3.find_compute("a") == {"name": "a"}
            assert await gns3.find_compute("local") is None
            with pytest.raises(GNS3AmbiguousNameError):
                await gns3.find_compute("b")


def line(action: str, event: Any = None) -> bytes:
    return (json.dumps({"action": action, "event": event or {}}) + "\n").encode()


PING = line("ping", {"cpu_usage_percent": 5.0, "memory_usage_percent": 10.0})


def stream_route(connections: list[list[bytes]], then: str = "end", wait: float = 30) -> Any:
    """Each request takes the next list of lines; after the lines the stream ends
    ("end"), raises a read timeout ("timeout") or stays silent for `wait` s ("wait")."""
    queue = list(connections)

    def route(request: httpx.Request) -> httpx.Response:
        lines = queue.pop(0) if queue else []

        async def body() -> AsyncIterator[bytes]:
            for chunk in lines:
                yield chunk
            if then == "timeout":
                raise httpx.ReadTimeout("no data", request=request)
            if then == "wait":
                await asyncio.sleep(wait)

        return httpx.Response(200, content=body())

    return route


class TestNotifications:
    def test_paths_and_lines(self) -> None:
        assert notifications_path() == "/notifications"
        assert notifications_path("p-1") == "/projects/p-1/notifications"
        assert parse_notification("") is None
        assert parse_notification("not json") is None
        assert parse_notification('["a"]') is None
        assert parse_notification('{"event": {}}') is None
        assert parse_notification('{"action": "node.updated", "event": {"x": 1}}\n') == {
            "action": "node.updated",
            "event": {"x": 1},
        }

    async def test_one_connection_skips_pings(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/projects/p-1/notifications")] = stream_route(
            [[PING, b"\n", b"garbage\n", line("node.created", {"name": "PC1"}), PING]]
        )
        async with fake.client() as gns3:
            events = [e async for e in iter_notifications(gns3, "p-1")]
        assert events == [{"action": "node.created", "event": {"name": "PC1"}}]
        assert last(fake).extensions["timeout"]["read"] == 30.0

    async def test_reconnects_and_keeps_state(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/notifications")] = stream_route(
            [[PING, line("compute.created")], [PING, line("compute.deleted")]], then="timeout"
        )
        got: list[str] = []
        async with fake.client() as gns3:
            stream = gns3.notifications(retry_delay=0.01)
            async with contextlib.aclosing(stream.__aiter__()) as events:
                async for event in events:
                    got.append(event["action"])
                    assert stream.connected
                    if len(got) == 2:
                        break
        assert got == ["compute.created", "compute.deleted"]
        assert stream.connections == 2
        assert stream.last_ping == {"cpu_usage_percent": 5.0, "memory_usage_percent": 10.0}
        assert stream.last_event_at is not None
        assert not stream.connected

    async def test_no_reconnect_ends_and_says_why(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/notifications")] = stream_route([[PING, line("template.created")]])
        async with fake.client() as gns3:
            stream = NotificationStream(gns3, reconnect=False, pings=True)
            events = [e["action"] async for e in stream]
        assert events == ["ping", "template.created"]
        assert stream.error == "GNS3 ended the notification stream"
        assert stream.connections == 1

    async def test_read_timeout_is_a_dropped_connection(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/notifications")] = stream_route([[PING]], then="timeout")
        async with fake.client() as gns3:
            stream = NotificationStream(gns3, reconnect=False)
            assert [e async for e in stream] == []
        assert stream.error and "no data" in stream.error

    async def test_missing_project_ends_with_the_error(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", "/v3/projects/gone/notifications", 404, {"message": "no project"})
        async with fake.client() as gns3:
            stream = gns3.notifications("gone", retry_delay=0.01)
            with pytest.raises(GNS3NotFoundError):
                async for _ in stream:
                    pass
        assert stream.error and "no project" in stream.error
        assert stream.connections == 0

    async def test_logs_in_again_when_the_token_expired(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/notifications")] = stream_route(
            [[PING, line("log.info")]], then="wait", wait=5
        )
        async with fake.client() as gns3:
            await gns3.login()
            fake.expire_tokens()
            stream = gns3.notifications()
            async for event in stream:
                assert event["action"] == "log.info"
                break
        assert fake.logins == 2

    async def test_slow_reconnects_double_up_to_the_cap(
        self, fake: FakeGNS3, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def no_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        fake.routes[("GET", "/v3/notifications")] = stream_route(
            [[], [], [], [], [PING, line("log.warning")]]
        )
        monkeypatch.setattr("gns3v3.notifications.asyncio.sleep", no_sleep)
        async with fake.client() as gns3:
            stream = gns3.notifications(retry_delay=1, max_retry_delay=5)
            async for _ in stream:
                break
        assert sleeps == [1, 2, 4, 5]


def test_blocking_client_has_the_compute_methods() -> None:
    for name in (
        "get_compute",
        "create_compute",
        "update_compute",
        "delete_compute",
        "connect_compute",
        "get_compute_docker_images",
        "get_compute_auto_idlepc",
        "find_compute",
    ):
        assert callable(getattr(GNS3Client, name))
