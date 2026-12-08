import json
from typing import Any

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3Client, GNS3NodeCreateTimeout, GNS3NodePartiallyCreated
from gns3v3.nodes import (
    add_node,
    find_unapplied_properties,
    is_node_pattern,
    match_node_pattern,
    node_update_payload,
    resolve_node_names,
    switch_ports_mapping,
    wait_for_node_status,
)

NODES = [{"name": n} for n in ("R1", "R2", "R10", "SW-Core", "PC1")]

P = "/v3/projects/p-1"


class TestNamePatterns:
    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("*", ["R1", "R2", "R10", "SW-Core", "PC1"]),
            ("R*", ["R1", "R2", "R10"]),
            ("*-core", ["SW-Core"]),  # patterns ignore case
            ("R[12]", ["R1", "R2"]),
            ('["R2", "nope", "PC1"]', ["R2", "PC1"]),  # JSON list: unknown names left out
            ("R1", ["R1"]),
            ("r1", []),  # exact names are case-sensitive
        ],
    )
    def test_resolve(self, spec: str, expected: list[str]) -> None:
        assert resolve_node_names(spec, NODES) == expected

    def test_json_array_is_not_a_pattern(self) -> None:
        assert is_node_pattern("R*")
        assert not is_node_pattern('["R[1]"]')
        assert not match_node_pattern("R1", "R10")


class TestNodeSettings:
    def test_payload_puts_type_settings_under_properties(self) -> None:
        payload = node_update_payload({"name": "ops1", "console_type": "vnc", "ram": 4096})
        assert payload == {"name": "ops1", "console_type": "vnc", "properties": {"ram": 4096}}

    def test_unapplied_reports_unknown_changed_and_top_level(self) -> None:
        node = {"node_type": "qemu", "console_type": "telnet", "properties": {"ram": 1024}}
        unapplied = find_unapplied_properties(
            {"console_type": "vnc"}, {"ram": 2048, "bogus": 1}, node
        )
        assert unapplied == {
            "ram": {"requested": 2048, "actual": 1024},
            "bogus": {"requested": 1, "actual": None, "reason": "not a property of qemu nodes"},
            "console_type": {"requested": "vnc", "actual": "telnet"},
        }

    def test_switch_ports_keep_existing_settings(self) -> None:
        vlan10 = {"name": "Uplink", "port_number": 0, "type": "dot1q", "vlan": 10}
        node = {"properties": {"ports_mapping": [vlan10]}}
        ports = switch_ports_mapping(node, 2)
        assert ports[0] is vlan10
        assert ports[1] == {"name": "Ethernet1", "port_number": 1, "type": "access", "vlan": 1}


def qemu_node(**overrides: Any) -> dict[str, Any]:
    node = {
        "node_id": "n-1",
        "name": "Template-1",
        "node_type": "qemu",
        "status": "stopped",
        "template_id": "t-1",
        "x": 0,
        "y": 0,
        "properties": {"ram": 1024, "adapters": 1},
    }
    node.update(overrides)
    return node


def echo_put(node: dict[str, Any], puts: list[dict[str, Any]]):
    """PUT handler that applies known properties and top-level fields, drops unknown ones"""

    def handle(request: httpx.Request) -> httpx.Response:
        puts.append(json.loads(request.content))
        body = json.loads(request.content)
        known = node["properties"]
        known.update({k: v for k, v in body.pop("properties", {}).items() if k in known})
        node.update(body)
        return httpx.Response(200, json=node)

    return handle


class TestUpdateNodeProperties:
    async def test_iou_adapters_renamed_and_unknown_reported(self, fake: FakeGNS3) -> None:
        node = qemu_node(node_type="iou", properties={"ethernet_adapters": 2})
        puts: list[dict[str, Any]] = []
        fake.routes[("PUT", f"{P}/nodes/n-1")] = echo_put(node, puts)
        async with fake.client() as gns3:
            update = await gns3.update_node_properties(
                "p-1", "n-1", {"adapters": 4, "bogus": 1}, node_type="iou"
            )
        assert puts == [{"properties": {"ethernet_adapters": 4, "bogus": 1}}]
        assert update.sent == {"ethernet_adapters": 4, "bogus": 1}
        assert list(update.unapplied) == ["bogus"]


class TestAddNode:
    async def test_names_places_and_applies_properties(self, fake: FakeGNS3) -> None:
        node = qemu_node()
        puts: list[dict[str, Any]] = []
        fake.routes[("GET", f"{P}/nodes")] = (200, [])
        fake.routes[("POST", f"{P}/templates/t-1")] = (201, node)
        fake.routes[("PUT", f"{P}/nodes/n-1")] = echo_put(node, puts)
        async with fake.client() as gns3:
            created = await gns3.add_node(
                "p-1", "t-1", x=100, y=50, name="ops1", properties={"ram": 4096, "bogus": 1}
            )
        create_body = json.loads(fake.requests[-3].content)
        assert create_body == {"x": 100, "y": 50, "compute_id": "local", "name": "ops1"}
        assert puts == [
            {"name": "ops1", "x": 100, "y": 50},  # the template endpoint ignored them
            {"properties": {"ram": 4096, "bogus": 1}},
        ]
        assert created.node["name"] == "ops1"
        assert list(created.unapplied) == ["bogus"]
        assert not created.late

    async def test_late_node_is_found_after_a_timeout(self, fake: FakeGNS3) -> None:
        node = qemu_node(x=None, y=None)
        lists = iter([[], [], [node]])  # before the create, first poll, second poll
        fake.routes[("GET", f"{P}/nodes")] = lambda r: httpx.Response(200, json=next(lists))

        def slow(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("", request=request)

        fake.routes[("POST", f"{P}/templates/t-1")] = slow
        fake.routes[("PUT", f"{P}/nodes/n-1")] = echo_put(node, [])
        async with fake.client() as gns3:
            created = await add_node(gns3, "p-1", "t-1", name="win1", poll_interval=0.01)
        assert created.late
        assert created.node["name"] == "win1"

    async def test_two_late_nodes_are_not_guessed(self, fake: FakeGNS3) -> None:
        nodes = [qemu_node(), qemu_node(node_id="n-2", name="Template-2")]
        lists = iter([[]])
        fake.routes[("GET", f"{P}/nodes")] = lambda r: httpx.Response(200, json=next(lists, nodes))

        def slow(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("", request=request)

        fake.routes[("POST", f"{P}/templates/t-1")] = slow
        async with fake.client() as gns3:
            with pytest.raises(GNS3NodeCreateTimeout) as info:
                await add_node(gns3, "p-1", "t-1", recovery_wait=0.05, poll_interval=0.01)
        assert [n["node_id"] for n in info.value.new_nodes] == ["n-1", "n-2"]
        assert isinstance(info.value.__cause__, httpx.ReadTimeout)

    async def test_failed_properties_keep_the_node(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", f"{P}/nodes")] = (200, [])
        fake.routes[("POST", f"{P}/templates/t-1")] = (201, qemu_node())
        fake.routes[("PUT", f"{P}/nodes/n-1")] = (409, {"message": "Image missing"})
        async with fake.client() as gns3:
            with pytest.raises(GNS3NodePartiallyCreated) as info:
                await gns3.add_node("p-1", "t-1", properties={"hda_disk_image": "x.qcow2"})
        assert info.value.step == "properties"
        assert info.value.node["node_id"] == "n-1"
        assert info.value.not_applied == {"hda_disk_image": "x.qcow2"}
        assert "Image missing" in str(info.value.__cause__)


class TestWaitForStatus:
    async def test_counts_checks_until_status(self, fake: FakeGNS3) -> None:
        states = iter(["stopped", "stopped", "started"])
        fake.routes[("GET", f"{P}/nodes")] = lambda r: httpx.Response(
            200, json=[qemu_node(status=next(states))]
        )
        polls: list[tuple[int, int]] = []

        async def on_poll(attempt: int, attempts: int) -> None:
            polls.append((attempt, attempts))

        async with fake.client() as gns3:
            checks = await wait_for_node_status(
                gns3, "p-1", "n-1", "started", attempts=5, interval=0, on_poll=on_poll
            )
        assert checks == 3
        assert polls == [(1, 5), (2, 5), (3, 5)]

    async def test_zero_when_status_never_comes(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", f"{P}/nodes")] = (200, [qemu_node()])
        async with fake.client() as gns3:
            assert await gns3.wait_for_node_status("p-1", "n-1", "started", 3, 0) == 0


def test_sync_client_has_the_checked_operations() -> None:
    for name in ("add_node", "update_node_properties", "wait_for_node_status", "find_node"):
        assert callable(getattr(GNS3Client, name))
