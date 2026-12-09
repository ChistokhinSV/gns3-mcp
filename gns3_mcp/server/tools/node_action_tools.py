"""Node actions beyond create/set/delete (GM-131)

duplicate, isolate / unisolate, console reset, disks in a Qemu node's own folder, Dynamips
idle-PC. The GNS3 calls and their work-arounds are in gns3v3 (unisolate re-creates links on
GNS3 3.0: new link_ids); these functions find the node by name and word the results.
"""

import json
import posixpath
from typing import TYPE_CHECKING, Any

from error_utils import node_not_found_error, project_not_found_error
from gns3v3 import GNS3AmbiguousNameError
from gns3v3.find import find_named
from gns3v3.nodes import resolve_node_names, update_node_properties
from models import ErrorCode
from tools.link_control_tools import _status, link_info
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client

# Formats GNS3 makes in a Qemu node's folder; vmdk is refused (GNS3 sends qemu-img "vdmk")
NODE_DISK_FORMATS = ("qcow2", "qcow", "vpc", "vdi", "raw")
QEMU_DISK_SLOTS = ("hda_disk_image", "hdb_disk_image", "hdc_disk_image", "hdd_disk_image")

# Where a copy goes when no x is given: right of the original
DUPLICATE_OFFSET = 100

# GNS3 3.0.6 creates the copy from the node's settings before it copies the node's files, so
# a disk slot naming a disk from disk_create (in the node's own folder) is "missing" then
_DUPLICATE_NODE_DISK = (
    "A disk slot names a disk in the node's own folder (disk_create), which GNS3 does not "
    'find while it creates the copy. Clear that slot (node(action="set", ..., '
    'hdb_disk_image="")), duplicate, then set it again on both nodes: the copy gets its own '
    "copy of the disk file"
)


def node_summary(node: dict[str, Any]) -> dict[str, Any]:
    return {
        key: node.get(key)
        for key in ("name", "node_id", "node_type", "status", "console", "x", "y")
    }


async def find_project_node(
    gns3: "AsyncGNS3Client", project_id: str | None, node_name: str | None
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    """The node with this exact name in the project: (node, all nodes, None) or an error"""
    if not project_id:
        return None, [], project_not_found_error()
    if not node_name:
        return None, [], _error("node_name is required", code=ErrorCode.MISSING_PARAMETER.value)
    try:
        nodes = await gns3.get_nodes(project_id)
        node = find_named(nodes, node_name, "node")
    except GNS3AmbiguousNameError as e:
        return None, [], _error(str(e), code=ErrorCode.INVALID_PARAMETER.value)
    except Exception as e:
        return None, [], _error("Failed to read the nodes", e, project_id=project_id)
    if node is None:
        return None, nodes, node_not_found_error(node_name, project_id, [n["name"] for n in nodes])
    return node, nodes, None


def _wrong_type(node: dict[str, Any], wanted: str, action: str) -> str:
    return _error(
        f"'{action}' works on {wanted} nodes; '{node['name']}' is {node.get('node_type')}",
        code=ErrorCode.INVALID_PARAMETER.value,
    )


async def duplicate_node_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    node_name: str | None,
    x: int | None,
    y: int | None,
    name: str | None,
) -> str:
    """A copy of a stopped node (settings, files, disks) at x/y, optionally renamed"""
    node, nodes, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    if name and any(n["name"] == name for n in nodes):
        return _error(f"Node '{name}' already exists", code=ErrorCode.INVALID_PARAMETER.value)
    new_x = x if x is not None else int(node.get("x") or 0) + DUPLICATE_OFFSET
    new_y = y if y is not None else int(node.get("y") or 0)
    try:
        copy = await gns3.duplicate_node(
            project_id or "", node["node_id"], new_x, new_y, z=int(node.get("z") or 0), name=name
        )
    except Exception as e:
        running = _status(e) == 409 and node.get("status") != "stopped"
        suggested = None
        if running:
            suggested = (
                f'Stop it first: node(action="set", node_name="{node["name"]}", '
                'state_action="stop")'
            )
        elif node.get("node_type") == "qemu" and "is missing" in (
            getattr(e, "detail", None) or str(e)
        ):
            suggested = _DUPLICATE_NODE_DISK
        return _error(
            f"Failed to duplicate '{node['name']}'",
            e,
            code=ErrorCode.NODE_RUNNING.value if running else ErrorCode.OPERATION_FAILED.value,
            suggested=suggested,
        )
    return json.dumps(
        {
            "message": f"Node '{node['name']}' copied to '{copy.get('name')}'",
            "node": node_summary(copy),
        },
        indent=2,
    )


async def _named_links(
    gns3: "AsyncGNS3Client", project_id: str, node_id: str
) -> list[dict[str, Any]]:
    topology = await gns3.load_topology(project_id)
    return [link_info(topology, link) for link in await gns3.get_node_links(project_id, node_id)]


async def isolate_node_impl(
    gns3: "AsyncGNS3Client", project_id: str | None, node_name: str | None
) -> str:
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    try:
        await gns3.isolate_node(project_id or "", node["node_id"])
        links = await _named_links(gns3, project_id or "", node["node_id"])
    except Exception as e:
        return _error(f"Failed to isolate '{node['name']}'", e)
    return json.dumps(
        {
            "message": f"{len(links)} link(s) of '{node['name']}' suspended; the node keeps "
            "running. unisolate resumes them",
            "links": links,
        },
        indent=2,
    )


def _ends(link: dict[str, Any]) -> frozenset[tuple[Any, Any, Any]]:
    return frozenset(
        (e.get("node_id"), e.get("adapter_number", 0), e.get("port_number"))
        for e in link.get("nodes", [])
    )


async def unisolate_node_impl(
    gns3: "AsyncGNS3Client", project_id: str | None, node_name: str | None
) -> str:
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    pid = project_id or ""
    try:
        before = await gns3.get_node_links(pid, node["node_id"])
        after = await gns3.unisolate_node(pid, node["node_id"])
        topology = await gns3.load_topology(pid)
    except Exception as e:
        return _error(f"Failed to unisolate '{node['name']}'", e)
    after_ids = {link.get("link_id") for link in after}
    new_by_ends = {_ends(link): link.get("link_id") for link in after}
    recreated = [
        {"previous_link_id": link.get("link_id"), "link_id": new_by_ends.get(_ends(link))}
        for link in before
        if link.get("link_id") not in after_ids
    ]
    result: dict[str, Any] = {
        "message": f"Links of '{node['name']}' resumed",
        "links": [link_info(topology, link) for link in after],
    }
    if recreated:
        result["recreated"] = recreated
        result["warnings"] = [
            "GNS3 3.0 leaves a resumed link without filters dead, so these links were created "
            "again between the same ports: they have new link_ids"
        ]
    return json.dumps(result, indent=2)


async def console_reset_impl(
    gns3: "AsyncGNS3Client", project_id: str | None, node_name: str | None
) -> str:
    """Reset the console of one node, of the nodes a pattern selects, or of every node (*)"""
    if not project_id:
        return project_not_found_error()
    if not node_name:
        return _error("node_name is required ('*' = every node)", code="MISSING_PARAMETER")
    note = "A gns3-mcp console session to it reconnects on its next operation"
    try:
        if node_name == "*":
            await gns3.reset_all_consoles(project_id)
            return json.dumps({"message": f"Every node's console was reset. {note}"}, indent=2)
        nodes = await gns3.get_nodes(project_id)
    except Exception as e:
        return _error("Failed to reset the consoles", e)
    names = resolve_node_names(node_name, nodes)
    if not names:
        return node_not_found_error(node_name, project_id, [n["name"] for n in nodes])
    by_name = {n["name"]: n for n in nodes}
    done: list[str] = []
    failed: dict[str, str] = {}
    for name in names:
        try:
            await gns3.reset_node_console(project_id, by_name[name]["node_id"])
            done.append(name)
        except Exception as e:
            failed[name] = str(e)
    result: dict[str, Any] = {"message": f"Console reset: {', '.join(done) or 'none'}. {note}"}
    if failed:
        result["failed"] = failed
    return json.dumps(result, indent=2)


def _disk_checks(node: dict[str, Any], disk: str | None, action: str) -> str | None:
    if node.get("node_type") != "qemu":
        return _wrong_type(node, "Qemu", action)
    if not disk:
        return _error(
            f"disk is required for '{action}': the disk file name in the node's folder",
            code=ErrorCode.MISSING_PARAMETER.value,
        )
    if "/" in disk or "\\" in disk:
        return _error(
            "disk is a file name in the node's own folder, without a path",
            code=ErrorCode.INVALID_PARAMETER.value,
        )
    return None


def _attached_slots(node: dict[str, Any], disk: str) -> list[str]:
    """The node's disk slots that name this disk (GNS3 may keep a full path)"""
    props = node.get("properties") or {}
    return [
        slot
        for slot in QEMU_DISK_SLOTS
        if props.get(slot) and posixpath.basename(str(props[slot]).replace("\\", "/")) == disk
    ]


async def disk_create_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    node_name: str | None,
    disk: str | None,
    size_mb: int | None,
    disk_format: str | None,
) -> str:
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    bad = _disk_checks(node, disk, "disk_create")
    if bad:
        return bad
    fmt = (disk_format or "qcow2").lower()
    if fmt not in NODE_DISK_FORMATS:
        return _error(
            f"Disk format '{fmt}' is not supported",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested=f"Use one of: {', '.join(NODE_DISK_FORMATS)} (GNS3 cannot make vmdk: it "
            "asks qemu-img for 'vdmk')",
        )
    if not size_mb or size_mb <= 0:
        return _error("size_mb is required: the disk size in MB", code="MISSING_PARAMETER")
    try:
        await gns3.create_node_disk_image(
            project_id or "", node["node_id"], disk or "", fmt, size_mb
        )
    except Exception as e:
        return _error(
            f"Failed to create disk '{disk}' for '{node['name']}'",
            e,
            suggested=(
                "A disk with that name may exist already (GNS3 answers 409)"
                if _status(e) == 409
                else None
            ),
        )
    return json.dumps(
        {
            "message": f"Disk '{disk}' ({size_mb} MB, {fmt}) created in the folder of "
            f"'{node['name']}'",
            "attach": f'node(action="set", node_name="{node["name"]}", '
            f'hdb_disk_image="{disk}")  # stopped node; GNS3 looks in the images folder '
            "first, so use a name no image has",
        },
        indent=2,
    )


async def disk_extend_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    node_name: str | None,
    disk: str | None,
    size_mb: int | None,
) -> str:
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    bad = _disk_checks(node, disk, "disk_extend")
    if bad:
        return bad
    if not size_mb or size_mb <= 0:
        return _error(
            "size_mb is required: how many MB to add (GNS3 cannot shrink a disk)",
            code=ErrorCode.MISSING_PARAMETER.value,
        )
    try:
        await gns3.extend_node_disk_image(project_id or "", node["node_id"], disk or "", size_mb)
    except Exception as e:
        return _error(f"Failed to extend disk '{disk}' of '{node['name']}'", e)
    return json.dumps(
        {
            "message": f"Disk '{disk}' of '{node['name']}' grown by {size_mb} MB",
            "note": "Grow the partition and file system inside the guest too",
        },
        indent=2,
    )


async def disk_delete_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    node_name: str | None,
    disk: str | None,
    confirm: bool,
) -> str:
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    bad = _disk_checks(node, disk, "disk_delete")
    if bad:
        return bad
    slots = _attached_slots(node, disk or "")
    if not confirm:
        preview: dict[str, Any] = {
            "dry_run": True,
            "message": f"Would delete disk '{disk}' from the folder of '{node['name']}' (cannot "
            "be undone). Repeat with confirm=True",
            "node": node_summary(node),
        }
        if slots:
            preview["warnings"] = [
                f"The node uses it as {', '.join(slots)}: clear the slot first or the node "
                "will not start"
            ]
        return json.dumps(preview, indent=2)
    try:
        await gns3.delete_node_disk_image(project_id or "", node["node_id"], disk or "")
    except Exception as e:
        return _error(f"Failed to delete disk '{disk}' of '{node['name']}'", e)
    result: dict[str, Any] = {"message": f"Disk '{disk}' of '{node['name']}' deleted"}
    if slots:
        result["warnings"] = [f"The node still names it in {', '.join(slots)}"]
    return json.dumps(result, indent=2)


async def idlepc_proposals_impl(
    gns3: "AsyncGNS3Client", project_id: str | None, node_name: str | None
) -> str:
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    if node.get("node_type") != "dynamips":
        return _wrong_type(node, "Dynamips", "idlepc")
    try:
        proposals = await gns3.get_idlepc_proposals(project_id or "", node["node_id"])
    except Exception as e:
        return _error(f"Failed to get Idle-PC values for '{node['name']}'", e)
    return json.dumps(
        {
            "message": f"Idle-PC values for '{node['name']}' (best first, [count] = hits)",
            "proposals": proposals,
            "note": "GNS3 set the running router's idle-pc to 0x0 to measure (a stopped router "
            'was started). Save one: node(action="set", node_name=..., '
            'properties={"idlepc": "0x..."}), or use idlepc_auto',
        },
        indent=2,
    )


async def idlepc_auto_impl(
    gns3: "AsyncGNS3Client", project_id: str | None, node_name: str | None
) -> str:
    """GNS3's best Idle-PC value, saved on the node (GNS3 itself only sets it on the
    running router, so it would be lost at the next start)"""
    node, _, error = await find_project_node(gns3, project_id, node_name)
    if error or node is None:
        return error or ""
    if node.get("node_type") != "dynamips":
        return _wrong_type(node, "Dynamips", "idlepc_auto")
    try:
        value = await gns3.get_auto_idlepc(project_id or "", node["node_id"])
    except Exception as e:
        return _error(
            f"GNS3 found no Idle-PC value for '{node['name']}'",
            e,
            suggested='Try node(action="idlepc", ...) and pick a value by hand',
        )
    try:
        update = await update_node_properties(
            gns3, project_id or "", node["node_id"], {"idlepc": value}, node.get("node_type")
        )
    except Exception as e:
        return _error(
            f"Idle-PC {value} found but not saved on '{node['name']}'",
            e,
            suggested=f'node(action="set", node_name="{node["name"]}", '
            f'properties={{"idlepc": "{value}"}})',
        )
    result: dict[str, Any] = {
        "message": f"Idle-PC {value} saved on '{node['name']}'",
        "idlepc": value,
    }
    if update.unapplied:
        result["warnings"] = [f"GNS3 did not keep it: {update.unapplied}"]
    return json.dumps(result, indent=2)
