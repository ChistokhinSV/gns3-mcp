from typing import Any

import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3AmbiguousNameError, GNS3LinkError, Topology
from gns3v3.links import link_spec
from gns3v3.projects import delete_failure_hint

P = "/v3/projects/p-1"


def node(name: str, node_id: str, ports: list[tuple[int, int, str]] | None) -> dict[str, Any]:
    result: dict[str, Any] = {"name": name, "node_id": node_id}
    if ports is not None:
        result["ports"] = [{"adapter_number": a, "port_number": p, "name": n} for a, p, n in ports]
    return result


NODES = [
    node("R1", "id-r1", [(0, 0, "Gi0/0"), (1, 0, "Gi0/1")]),
    node("SW1", "id-sw", [(0, i, f"Ethernet{i}") for i in range(4)]),
    node("Cloud1", "id-cloud", None),
]
LINKS = [
    {
        "link_id": "L1",
        "nodes": [
            {"node_id": "id-r1", "adapter_number": 0, "port_number": 0},
            {"node_id": "id-sw", "adapter_number": 0, "port_number": 2},
        ],
    }
]


@pytest.fixture
def topology() -> Topology:
    return Topology(NODES, LINKS)


class TestPorts:
    def test_name_and_number_resolve_to_the_same_port(self, topology: Topology) -> None:
        by_name = topology.port("SW1", "Ethernet3")
        by_number = topology.port("SW1", 0, 3)
        assert by_name == by_number
        assert by_name.api() == {"node_id": "id-sw", "adapter_number": 0, "port_number": 3}

    def test_port_name_errors_carry_the_choices(self, topology: Topology) -> None:
        with pytest.raises(GNS3LinkError) as info:
            topology.port("R1", "gi0/0")
        assert info.value.reason == GNS3LinkError.PORT_NAME_NOT_FOUND
        assert info.value.available_names == ["Gi0/0", "Gi0/1"]

        with pytest.raises(GNS3LinkError) as info:
            topology.port("Cloud1", "eth0")
        assert info.value.reason == GNS3LinkError.NO_PORT_INFO

        with pytest.raises(GNS3LinkError) as info:
            topology.port("R9", 0)
        assert info.value.reason == GNS3LinkError.NODE_NOT_FOUND


class TestChecks:
    def test_port_in_use_names_the_link(self, topology: Topology) -> None:
        with pytest.raises(GNS3LinkError) as info:
            topology.check_connect(topology.port("R1", 1), topology.port("SW1", "Ethernet2"))
        assert info.value.reason == GNS3LinkError.PORT_IN_USE
        assert info.value.link_id == "L1"

    def test_missing_port_lists_what_exists(self, topology: Topology) -> None:
        with pytest.raises(GNS3LinkError) as info:
            topology.check_connect(topology.port("R1", 2, 0), topology.port("SW1", 0, 0))
        assert info.value.reason == GNS3LinkError.NO_SUCH_PORT
        assert info.value.available_ports == {0: [0], 1: [0]}

    def test_node_without_port_list_is_left_to_gns3(self, topology: Topology) -> None:
        topology.check_connect(topology.port("Cloud1", 0, 7), topology.port("SW1", 0, 0))

    def test_disconnect_unknown_link(self, topology: Topology) -> None:
        assert topology.check_disconnect("L1")["link_id"] == "L1"
        with pytest.raises(GNS3LinkError) as info:
            topology.check_disconnect("L9")
        assert info.value.reason == GNS3LinkError.LINK_NOT_FOUND

    def test_link_ports_name_both_ends(self, topology: Topology) -> None:
        assert topology.link_ports(LINKS[0]) == [
            topology.port("R1", "Gi0/0"),
            topology.port("SW1", "Ethernet2"),
        ]
        # no port list: GNS3's label, else numbers; an unknown node is left out
        link = {
            "nodes": [
                {
                    "node_id": "id-cloud",
                    "adapter_number": 0,
                    "port_number": 1,
                    "label": {"text": "eth1"},
                },
                {"node_id": "id-cloud", "adapter_number": 0, "port_number": 2},
                {"node_id": "id-gone", "adapter_number": 0, "port_number": 0},
            ]
        }
        assert [(p.node_name, p.name) for p in topology.link_ports(link)] == [
            ("Cloud1", "eth1"),
            ("Cloud1", "adapter0/port2"),
        ]

    def test_find_link_either_direction(self, topology: Topology) -> None:
        r1, sw2 = topology.port("R1", "Gi0/0"), topology.port("SW1", "Ethernet2")
        assert topology.find_link(sw2, r1) is LINKS[0]
        assert topology.find_link(r1, topology.port("SW1", "Ethernet1")) is None
        assert link_spec(r1, sw2)["nodes"][1]["port_number"] == 2

    def test_links_between_two_nodes_by_name(self) -> None:
        second = {
            "link_id": "L2",
            "nodes": [
                {"node_id": "id-sw", "adapter_number": 0, "port_number": 3},
                {"node_id": "id-r1", "adapter_number": 1, "port_number": 0},
            ],
        }
        to_cloud = {
            "link_id": "L3",
            "nodes": [
                {"node_id": "id-sw", "adapter_number": 0, "port_number": 0},
                {"node_id": "id-cloud", "adapter_number": 0, "port_number": 0},
            ],
        }
        topology = Topology(NODES, [*LINKS, second, to_cloud])
        assert [link["link_id"] for link in topology.links_between("SW1", "R1")] == ["L1", "L2"]
        assert topology.links_between("Cloud1", "R1") == []
        with pytest.raises(GNS3LinkError) as info:
            topology.links_between("R1", "R9")
        assert info.value.reason == GNS3LinkError.NODE_NOT_FOUND


class TestPlannedChanges:
    """apply_connect / apply_disconnect: a list of changes checked in order"""

    def test_disconnect_frees_the_port_for_a_later_connect(self, topology: Topology) -> None:
        sw2 = topology.port("SW1", "Ethernet2")
        with pytest.raises(GNS3LinkError):
            topology.check_connect(topology.port("R1", "Gi0/1"), sw2)

        removed = topology.apply_disconnect("L1")
        link = topology.apply_connect(topology.port("R1", "Gi0/1"), sw2)

        assert removed is LINKS[0] and topology.removed_links == {"L1": LINKS[0]}
        assert link["planned"] and topology.is_planned(link["link_id"])
        assert link["nodes"][1] == {"node_id": "id-sw", "adapter_number": 0, "port_number": 2}
        assert topology.link_on_port("id-sw", 0, 2) is link
        # R1 Gi0/0 lost its only link; the input list itself is untouched
        assert not topology.port_in_use("id-r1", 0, 0)
        assert LINKS[0]["link_id"] == "L1" and len(LINKS) == 1

    def test_second_connect_on_one_port_is_refused(self, topology: Topology) -> None:
        sw0 = topology.port("SW1", "Ethernet0")
        first = topology.apply_connect(topology.port("R1", "Gi0/1"), sw0)

        with pytest.raises(GNS3LinkError) as info:
            topology.apply_connect(topology.port("Cloud1", 0, 0), sw0)

        assert info.value.reason == GNS3LinkError.PORT_IN_USE
        assert info.value.link_id == first["link_id"] == "planned-1"
        assert "planned link" in str(info.value)
        # the refused connect recorded nothing
        assert [link["link_id"] for link in topology.links] == ["L1", "planned-1"]
        assert not topology.port_in_use("id-cloud", 0, 0)

    def test_link_cannot_be_removed_twice(self, topology: Topology) -> None:
        topology.apply_disconnect("L1")
        with pytest.raises(GNS3LinkError) as info:
            topology.apply_disconnect("L1")
        assert info.value.reason == GNS3LinkError.LINK_NOT_FOUND
        assert "already removed" in str(info.value)

    def test_port_stays_in_use_while_another_link_holds_it(self) -> None:
        # GNS3 never puts two links on one port, but a stale list can; free only the last one
        twin = {"link_id": "L2", "nodes": [dict(end) for end in LINKS[0]["nodes"]]}
        topology = Topology(NODES, [*LINKS, twin])
        topology.apply_disconnect("L1")
        assert topology.port_in_use("id-sw", 0, 2)
        topology.apply_disconnect("L2")
        assert not topology.port_in_use("id-sw", 0, 2)


class TestAsyncLookups:
    async def test_find_link_by_names_and_numbers(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", f"{P}/nodes")] = (200, NODES)
        fake.routes[("GET", f"{P}/links")] = (200, LINKS)
        async with fake.client() as gns3:
            link = await gns3.find_link("p-1", "SW1", (0, 2), "R1", "Gi0/0")
            topology = await gns3.load_topology("p-1")
        assert link is not None and link["link_id"] == "L1"
        assert topology.port_in_use("id-sw", 0, 2)

    async def test_find_project_refuses_to_guess(self, fake: FakeGNS3) -> None:
        fake.routes[("GET", "/v3/projects")] = (200, [{"name": "lab"}, {"name": "lab"}])
        fake.routes[("GET", "/v3/templates")] = (200, [{"name": "VPCS"}])
        async with fake.client() as gns3:
            with pytest.raises(GNS3AmbiguousNameError):
                await gns3.find_project("lab")
            assert await gns3.find_template("VPCS") == {"name": "VPCS"}
            assert await gns3.find_template("vpcs") is None


class TestDeleteFailureHint:
    def test_permission_denied_gets_the_fix_command(self) -> None:
        hint = delete_failure_hint("[Errno 13] Permission denied: 'x'", "/opt/gns3/projects/p 1")
        assert hint is not None
        quoted = "'/opt/gns3/projects/p 1'"
        assert hint.fix_command == (
            f"sudo chown -Rh --reference={quoted} {quoted} && sudo chmod -R u+rwX {quoted}"
        )
        assert hint.fix_command in hint.advice

    def test_other_errors_get_none(self) -> None:
        assert delete_failure_hint("Project is locked") is None
        hint = delete_failure_hint("Permission denied")
        assert hint is not None and "<project directory from details>" in hint.fix_command
