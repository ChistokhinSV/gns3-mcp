"""Link, node, project-wide and compute actions (GM-131)

A small in-memory GNS3 stands in for the client. The GNS3 3.0 work-arounds (filters cleared
and links resumed by creating them again, unisolate link by link) and the name lookups run
the real gns3v3 code on its data, with `supports()` answering as GNS3 3.0.6 does.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from gns3v3 import GNS3UnsupportedError, Topology
from gns3v3 import find as gfind
from gns3v3 import links as glinks
from gns3v3.capture import IDLE, SavedCapture
from tools import local_files
from tools.compute_tools import (
    compute_list_impl,
    create_compute_impl,
    delete_compute_impl,
    get_compute_impl,
    list_computes_impl,
    update_compute_impl,
)
from tools.link_control_tools import (
    DEFAULT_CAPTURE_IDLE,
    capture_save_impl,
    get_link_impl,
    resolve_link,
    resume_link_impl,
    set_link_filters_impl,
)
from tools.node_action_tools import (
    console_reset_impl,
    disk_create_impl,
    disk_delete_impl,
    duplicate_node_impl,
    idlepc_auto_impl,
    unisolate_node_impl,
)
from tools.project_state_tools import project_nodes_impl, project_stats_impl

PID = "p-1"
SECRET = "s3cret-pass"


class Conflict(Exception):
    status_code = 409


def _ports(count: int, prefix: str) -> list[dict[str, Any]]:
    return [{"adapter_number": a, "port_number": 0, "name": f"{prefix}{a}"} for a in range(count)]


def _end(node_id: str, adapter: int, port: int = 0) -> dict[str, Any]:
    return {"node_id": node_id, "adapter_number": adapter, "port_number": port}


class FakeGNS3:
    """What the actions call, with state; records every change in `calls`"""

    def __init__(self) -> None:
        self.nodes = [
            {"node_id": "n-r1", "name": "R1", "node_type": "qemu", "status": "stopped",
             "x": 10, "y": 20, "z": 1, "ports": _ports(3, "e"),
             "properties": {"hda_disk_image": "vios.qcow2",
                            "hdb_disk_image": "/opt/gns3/projects/p-1/r1/data.qcow2"}},
            {"node_id": "n-r2", "name": "R2", "node_type": "qemu", "status": "started",
             "x": 200, "y": 20, "ports": _ports(2, "e")},
            {"node_id": "n-sw", "name": "SW1", "node_type": "ethernet_switch",
             "status": "started", "x": 100, "y": 200,
             "ports": [{"adapter_number": 0, "port_number": p, "name": f"Ethernet{p}"}
                       for p in range(8)]},
            {"node_id": "n-d1", "name": "D1", "node_type": "dynamips", "status": "started",
             "x": 0, "y": 300, "ports": [], "properties": {"idlepc": ""}},
        ]  # fmt: skip
        self.links = [
            {"link_id": "L1", "nodes": [_end("n-r1", 0), _end("n-r2", 0)],
             "filters": {"delay": [100, 10]}, "suspend": False, "capturing": False},
            {"link_id": "L2", "nodes": [_end("n-r1", 1), _end("n-sw", 0, 1)],
             "filters": {}, "suspend": False, "capturing": True,
             "capture_file_name": "R1_e1-SW1_Ethernet1.pcap"},
            {"link_id": "L3", "nodes": [_end("n-r1", 2), _end("n-sw", 0, 2)],
             "filters": {}, "suspend": True, "capturing": False},
            {"link_id": "L4", "nodes": [_end("n-r2", 1), _end("n-sw", 0, 3)],
             "filters": {}, "suspend": True, "capturing": False},
        ]  # fmt: skip
        self.computes = [
            {"compute_id": "c-1", "name": "Remote", "protocol": "http", "host": "10.0.0.5",
             "port": 3080, "user": "gns3", "password": "**********", "connected": False},
        ]  # fmt: skip
        self.calls: list[tuple[Any, ...]] = []
        self._new = 0

    # ---- lookups ----------------------------------------------------------------------------
    async def supports(self, feature):
        return False  # GNS3 3.0.6

    async def get_nodes(self, project_id):
        return [dict(n) for n in self.nodes]

    async def get_links(self, project_id):
        return [dict(link) for link in self.links]

    async def load_topology(self, project_id):
        return await Topology.load(self, project_id)

    async def get_link(self, project_id, link_id):
        return dict(next(link for link in self.links if link["link_id"] == link_id))

    async def get_node_links(self, project_id, node_id):
        return [
            dict(link) for link in self.links if any(e["node_id"] == node_id for e in link["nodes"])
        ]

    async def get_available_link_filters(self, project_id, link_id):
        return [
            {"type": "delay", "parameters": [
                {"name": "Latency", "minimum": 0, "maximum": 32767, "unit": "milliseconds",
                 "type": "int"},
                {"name": "Jitter", "minimum": 0, "maximum": 32767, "unit": "milliseconds",
                 "type": "int"}]},
            {"type": "packet_loss", "parameters": [
                {"name": "Chance", "minimum": 0, "maximum": 100, "unit": "%", "type": "int"}]},
        ]  # fmt: skip

    async def get_computes(self):
        return [dict(c) for c in self.computes]

    async def get_compute(self, compute_id):
        return dict(next(c for c in self.computes if c["compute_id"] == compute_id))

    async def find_compute(self, name):
        return await gfind.find_compute(self, name)

    async def get_projects(self):
        return [{"project_id": PID, "name": "Lab", "status": "opened"}]

    # ---- links: the library's own work-arounds over these endpoints -------------------------
    async def update_link(self, project_id, link_id, changes):
        self.calls.append(("update_link", link_id, changes))
        link = next(link for link in self.links if link["link_id"] == link_id)
        link.update(changes)
        return dict(link)

    async def delete_link(self, project_id, link_id):
        self.calls.append(("delete_link", link_id))
        self.links = [link for link in self.links if link["link_id"] != link_id]

    async def create_link(self, project_id, spec):
        self._new += 1
        link = {"link_id": f"L-new-{self._new}", "filters": {}, "suspend": False,
                "capturing": False, **spec}  # fmt: skip
        self.calls.append(("create_link", link["link_id"]))
        self.links.append(link)
        return dict(link)

    async def stop_capture(self, project_id, link_id):
        self.calls.append(("stop_capture", link_id))
        await self.update_link(project_id, link_id, {"capturing": False})

    async def set_link_filters(self, project_id, link_id, filters):
        return await glinks.set_link_filters(self, project_id, link_id, filters)

    async def resume_link(self, project_id, link_id):
        return await glinks.resume_link(self, project_id, link_id)

    async def unisolate_node(self, project_id, node_id):
        return await glinks.unisolate_node(self, project_id, node_id)

    async def download_capture(self, project_id, link_id, dest, progress=None, **limits):
        self.calls.append(("download_capture", link_id, limits))
        Path(dest).write_bytes(b"\xd4\xc3\xb2\xa1" + b"\0" * 20)
        return SavedCapture(Path(dest), 24, 0, IDLE)

    # ---- nodes ------------------------------------------------------------------------------
    async def duplicate_node(self, project_id, node_id, x, y, z=0, name=None):
        node = next(n for n in self.nodes if n["node_id"] == node_id)
        if node["status"] != "stopped":
            raise Conflict("Cannot duplicate node data while the node is running")
        self.calls.append(("duplicate_node", node_id, x, y, z, name))
        return {**node, "node_id": "n-copy", "name": name or f"{node['name']}-1", "x": x, "y": y}

    async def reset_all_consoles(self, project_id):
        self.calls.append(("reset_all_consoles",))

    async def reset_node_console(self, project_id, node_id):
        self.calls.append(("reset_node_console", node_id))

    async def create_node_disk_image(self, project_id, node_id, disk, fmt, size):
        self.calls.append(("create_node_disk_image", node_id, disk, fmt, size))

    async def delete_node_disk_image(self, project_id, node_id, disk):
        self.calls.append(("delete_node_disk_image", node_id, disk))

    async def get_auto_idlepc(self, project_id, node_id):
        return "0x60bec828"

    async def update_node(self, project_id, node_id, payload):
        self.calls.append(("update_node", node_id, payload))
        node = next(n for n in self.nodes if n["node_id"] == node_id)
        node.setdefault("properties", {}).update(payload.get("properties", {}))
        return dict(node)

    # ---- project ----------------------------------------------------------------------------
    async def get_project_stats(self, project_id):
        return {"nodes": len(self.nodes), "links": len(self.links), "drawings": 0,
                "snapshots": 0}  # fmt: skip

    async def is_project_locked(self, project_id):
        return False

    async def stop_all_nodes(self, project_id):
        self.calls.append(("stop_all_nodes",))
        for node in self.nodes:
            if node["node_type"] != "ethernet_switch":
                node["status"] = "stopped"

    async def start_all_nodes(self, project_id):
        self.calls.append(("start_all_nodes",))
        for node in self.nodes:
            node["status"] = "stopped" if node["name"] == "R2" else "started"  # R2 fails
        raise Conflict("Failed to start node R2")

    async def suspend_all_nodes(self, project_id):
        self.calls.append(("suspend_all_nodes",))

    async def reload_all_nodes(self, project_id):
        self.calls.append(("reload_all_nodes",))

    # ---- computes ---------------------------------------------------------------------------
    async def create_compute(self, compute, connect=False):
        if not compute.get("password"):
            raise GNS3UnsupportedError("compute_without_password", "3.0.6", "3.1")
        self.calls.append(("create_compute", connect))
        stored = {**compute, "compute_id": "c-9", "password": "**********", "connected": False}
        self.computes.append(stored)
        return dict(stored)

    async def update_compute(self, compute_id, changes):
        self.calls.append(("update_compute", compute_id))
        compute = next(c for c in self.computes if c["compute_id"] == compute_id)
        compute.update({k: v for k, v in changes.items() if k not in ("password", "user")})
        return dict(compute)

    async def delete_compute(self, compute_id):
        self.calls.append(("delete_compute", compute_id))

    async def get_compute_docker_images(self, compute_id):
        self.calls.append(("get_compute_docker_images", compute_id))
        return [{"image": "alpine:latest"}]


def changes(gns3: FakeGNS3) -> list[str]:
    return [call[0] for call in gns3.calls]


@pytest.fixture
def gns3() -> FakeGNS3:
    return FakeGNS3()


@pytest.fixture
def transfers(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv(local_files.TRANSFER_DIR_ENV, str(tmp_path / "transfers"))
    local_files.confine_to_transfer_dir(False)
    yield (tmp_path / "transfers").resolve()
    local_files.confine_to_transfer_dir(False)


# ---- links --------------------------------------------------------------------------------


async def test_link_by_node_pair_one_several_or_none(gns3):
    link, _, error = await resolve_link(gns3, PID, None, "R2", "R1")
    assert error is None and link["link_id"] == "L1"

    _, _, error = await resolve_link(gns3, PID, None, "R1", "SW1")
    data = json.loads(error)
    assert data["error_code"] == "INVALID_PARAMETER"
    assert sorted(lk["link_id"] for lk in data["context"]["links"]) == ["L2", "L3"]

    _, _, error = await resolve_link(gns3, PID, None, "R1", "R9")
    assert json.loads(error)["error_code"] == "NODE_NOT_FOUND"
    _, _, error = await resolve_link(gns3, PID, None, "D1", "R1")
    assert json.loads(error)["error_code"] == "LINK_NOT_FOUND"
    _, _, error = await resolve_link(gns3, PID, "L-gone", None, None)
    assert json.loads(error)["context"]["link_ids"] == ["L1", "L2", "L3", "L4"]


async def test_get_link_names_the_ends_and_the_filters_on_offer(gns3):
    data = json.loads(await get_link_impl(gns3, PID, "L2", None, None))
    assert [(e["node"], e["port"]) for e in data["ends"]] == [("R1", "e1"), ("SW1", "Ethernet1")]
    assert data["capturing"] and data["capture_file_name"] == "R1_e1-SW1_Ethernet1.pcap"
    assert [p["name"] for p in data["available_filters"]["delay"]] == ["Latency", "Jitter"]


async def test_filters_checked_set_and_cleared_by_recreating_the_link(gns3):
    bad = json.loads(await set_link_filters_impl(gns3, PID, "L1", None, None, {"bandwidth": [5]}))
    assert bad["error_code"] == "INVALID_PARAMETER"
    assert bad["context"]["available_filters"] == ["delay", "packet_loss"]
    assert changes(gns3) == []

    data = json.loads(
        await set_link_filters_impl(gns3, PID, None, "R1", "R2", {"packet_loss": ["5"]})
    )
    assert data["link"]["filters"] == {"packet_loss": [5]} and "recreated" not in data

    # GNS3 3.0 never passes an empty set on: the link is created again (new link_id)
    data = json.loads(await set_link_filters_impl(gns3, PID, "L1", None, None, {}))
    assert data["recreated"] and data["previous_link_id"] == "L1"
    assert data["link"]["link_id"] == "L-new-1" and data["link"]["filters"] == {}
    assert changes(gns3)[-2:] == ["delete_link", "create_link"]


async def test_resume_without_filters_recreates_the_link(gns3):
    data = json.loads(await resume_link_impl(gns3, PID, "L3", None, None))
    assert data["recreated"] and data["previous_link_id"] == "L3"
    assert data["link"]["suspended"] is False
    data = json.loads(await resume_link_impl(gns3, PID, "L1", None, None))
    assert data["message"] == "Link is not suspended"


async def test_capture_save_defaults_limits_and_refusals(gns3, transfers):
    not_running = json.loads(await capture_save_impl(gns3, PID, "L1", None, None, None, None))
    assert not_running["error"] == "The link is not capturing"

    data = json.loads(await capture_save_impl(gns3, PID, "L2", None, None, None, None))
    assert Path(data["file"]) == transfers / "R1_e1-SW1_Ethernet1.pcap"
    assert gns3.calls[-1] == ("download_capture", "L2", {"idle": DEFAULT_CAPTURE_IDLE})
    assert data["packets"] == 0 and "No packet yet" in data["warnings"][0]

    again = json.loads(await capture_save_impl(gns3, PID, "L2", None, None, None, None))
    assert "already exists" in again["error"]
    data = json.loads(
        await capture_save_impl(
            gns3, PID, "L2", None, None, "c.pcap", {"duration": 30, "max_bytes": 1000}
        )
    )
    assert gns3.calls[-1][2] == {"duration": 30.0, "max_bytes": 1000}
    bad = json.loads(await capture_save_impl(gns3, PID, "L2", None, None, None, {"idle": 0}))
    assert bad["error_code"] == "INVALID_PARAMETER"


# ---- nodes --------------------------------------------------------------------------------


async def test_duplicate_running_node_says_stop_it(gns3):
    data = json.loads(await duplicate_node_impl(gns3, PID, "R2", None, None, None))
    assert data["error_code"] == "NODE_RUNNING" and "state_action" in data["suggested_action"]

    taken = json.loads(await duplicate_node_impl(gns3, PID, "R1", None, None, "R2"))
    assert "already exists" in taken["error"]

    data = json.loads(await duplicate_node_impl(gns3, PID, "R1", None, None, "R1-copy"))
    assert gns3.calls[-1] == ("duplicate_node", "n-r1", 110, 20, 1, "R1-copy")
    assert data["node"]["name"] == "R1-copy"


async def test_duplicate_explains_a_disk_from_the_node_folder(gns3):
    # GNS3 3.0.6 creates the copy before copying the files: a disk_create disk is "missing"
    async def missing(*args, **kwargs):
        raise Exception("The image 'data.qcow2' is missing")

    gns3.duplicate_node = missing
    data = json.loads(await duplicate_node_impl(gns3, PID, "R1", None, None, "R1-copy"))
    assert "Clear that slot" in data["suggested_action"]


async def test_unisolate_names_the_recreated_links(gns3):
    data = json.loads(await unisolate_node_impl(gns3, PID, "SW1"))
    assert {(r["previous_link_id"], r["link_id"]) for r in data["recreated"]} == {
        ("L3", "L-new-1"),
        ("L4", "L-new-2"),
    }
    assert not any(link["suspended"] for link in data["links"])


async def test_console_reset_by_pattern(gns3):
    data = json.loads(await console_reset_impl(gns3, PID, "R*"))
    assert gns3.calls == [("reset_node_console", "n-r1"), ("reset_node_console", "n-r2")]
    assert "R1, R2" in data["message"]
    missing = json.loads(await console_reset_impl(gns3, PID, "X*"))
    assert missing["error_code"] == "NODE_NOT_FOUND"


async def test_disk_actions_check_the_node_and_delete_is_a_dry_run(gns3):
    wrong = json.loads(await disk_create_impl(gns3, PID, "SW1", "d.qcow2", 100, None))
    assert "Qemu" in wrong["error"]
    vmdk = json.loads(await disk_create_impl(gns3, PID, "R1", "d.vmdk", 100, "vmdk"))
    assert "vdmk" in vmdk["suggested_action"]
    path = json.loads(await disk_create_impl(gns3, PID, "R1", "../d.qcow2", 100, None))
    assert path["error_code"] == "INVALID_PARAMETER"
    assert changes(gns3) == []

    data = json.loads(await disk_create_impl(gns3, PID, "R1", "d.qcow2", 1024, None))
    assert gns3.calls[-1] == ("create_node_disk_image", "n-r1", "d.qcow2", "qcow2", 1024)
    assert 'hdb_disk_image="d.qcow2"' in data["attach"]

    preview = json.loads(await disk_delete_impl(gns3, PID, "R1", "data.qcow2", False))
    assert preview["dry_run"] and "hdb_disk_image" in preview["warnings"][0]
    assert changes(gns3) == ["create_node_disk_image"]
    await disk_delete_impl(gns3, PID, "R1", "data.qcow2", True)
    assert gns3.calls[-1] == ("delete_node_disk_image", "n-r1", "data.qcow2")


async def test_idlepc_auto_saves_the_value_on_the_node(gns3):
    data = json.loads(await idlepc_auto_impl(gns3, PID, "D1"))
    assert data["idlepc"] == "0x60bec828" and "warnings" not in data
    assert gns3.calls == [("update_node", "n-d1", {"properties": {"idlepc": "0x60bec828"}})]
    wrong = json.loads(await idlepc_auto_impl(gns3, PID, "R1"))
    assert "Dynamips" in wrong["error"]


# ---- project-wide -------------------------------------------------------------------------

LAB = {"project_id": PID, "name": "Lab", "status": "opened"}


async def test_stop_nodes_dry_run_then_read_back(gns3):
    preview = json.loads(await project_nodes_impl(gns3, LAB, "stop", False))
    assert preview["dry_run"] and changes(gns3) == []
    assert [n["name"] for n in preview["nodes"]] == ["R2", "D1"]  # switches keep running

    data = json.loads(await project_nodes_impl(gns3, LAB, "stop", True))
    assert data["node_status"] == {"stopped": 3, "started": 1} and "not_stopped" not in data


async def test_start_nodes_acts_at_once_and_names_the_failures(gns3):
    data = json.loads(await project_nodes_impl(gns3, LAB, "start", False))
    assert changes(gns3) == ["start_all_nodes"]
    assert data["not_started"] == ["R2"] and "Failed to start node R2" in data["error"]


async def test_stats_count_the_node_statuses(gns3):
    data = json.loads(await project_stats_impl(gns3, LAB))
    assert data["counts"]["nodes"] == 4 and data["node_status"] == {"stopped": 1, "started": 3}


# ---- computes -----------------------------------------------------------------------------


async def test_local_compute_is_refused_but_lists_default_to_it(gns3):
    data = json.loads(await get_compute_impl(gns3, "local", None))
    assert "built-in 'local'" in data["error"]
    table = await compute_list_impl(gns3, "docker_images", None, None)
    assert "alpine:latest" in table and gns3.calls[-1] == ("get_compute_docker_images", "local")
    await compute_list_impl(gns3, "docker_images", "Remote", None)
    assert gns3.calls[-1] == ("get_compute_docker_images", "c-1")
    assert "not listed by GNS3" in await list_computes_impl(gns3)


async def test_create_compute_wording_and_no_password_echo(gns3):
    no_pass = json.loads(
        await create_compute_impl(gns3, "New", {"host": "10.0.0.6", "port": 3080}, None)
    )
    assert "without a password" in no_pass["error"]
    taken = json.loads(
        await create_compute_impl(gns3, "Remote", {"host": "h", "port": 1, "password": "x"}, None)
    )
    assert "already exists" in taken["error"]

    result = await create_compute_impl(
        gns3, "New", {"host": "10.0.0.6", "port": 3080, "user": "u", "password": SECRET}, None
    )
    assert json.loads(result)["compute"]["compute_id"] == "c-9"
    assert SECRET not in result and "password" not in json.loads(result)["compute"]
    assert "password" not in json.loads(await get_compute_impl(gns3, "New", None))


async def test_update_compute_reports_what_gns3_did_not_keep(gns3):
    data = json.loads(
        await update_compute_impl(gns3, "Remote", None, {"user": "admin", "password": SECRET})
    )
    assert data["unapplied_properties"] == ["user"] and SECRET not in json.dumps(data)


async def test_delete_compute_is_a_dry_run_listing_nodes_on_it(gns3):
    gns3.nodes[1]["compute_id"] = "c-1"
    preview = json.loads(await delete_compute_impl(gns3, "Remote", None, False))
    assert preview["dry_run"] and preview["nodes_in_opened_projects"] == [
        {"project": "Lab", "node": "R2"}
    ]
    assert changes(gns3) == []
    await delete_compute_impl(gns3, "Remote", None, True)
    assert gns3.calls == [("delete_compute", "c-1")]
