"""Project-wide actions: counts, lock / unlock, start / stop / suspend / reload every node
(GM-131)

The node actions use GNS3's own "all nodes" calls (three nodes at a time on the server, one
error at the end if some failed), then read the nodes back so the result says which ones run.
stop, suspend and reload interrupt running devices (configuration not saved inside them is
lost), so they only list the nodes they would touch unless confirm=True; start acts at once.
"""

import json
from collections import Counter
from typing import TYPE_CHECKING, Any

from gns3v3.nodes import STATELESS_NODE_TYPES
from models import ErrorCode
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client

BULK_ACTIONS = ("start", "stop", "suspend", "reload")
# Actions that act without confirm=True
NO_CONFIRM_ACTIONS = ("start",)

# The status each action leaves a node in; switches, hubs, clouds and NAT always run
_EXPECTED = {"start": "started", "stop": "stopped", "suspend": "suspended", "reload": "started"}

_NOTES = {
    "start": "GNS3 starts three nodes at a time and waits until all are up",
    "stop": "Switches, hubs, clouds and NAT nodes keep running",
    "suspend": "Nodes that cannot be suspended (VPCS, switches, ...) keep running without an error",
    "reload": "Stops every node, then starts every node: stopped nodes are started too",
}


def _node_row(node: dict[str, Any]) -> dict[str, Any]:
    return {"name": node.get("name"), "type": node.get("node_type"), "status": node.get("status")}


def _would_touch(action: str, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The nodes whose state the action changes"""
    if action == "reload":
        return list(nodes)
    if action == "stop":
        return [
            n
            for n in nodes
            if n.get("status") != "stopped" and n.get("node_type") not in STATELESS_NODE_TYPES
        ]
    if action == "suspend":
        return [n for n in nodes if n.get("status") == "started"]
    return [n for n in nodes if n.get("status") != "started"]


async def project_stats_impl(gns3: "AsyncGNS3Client", project: dict[str, Any]) -> str:
    pid = project["project_id"]
    try:
        stats = await gns3.get_project_stats(pid)
        locked = await gns3.is_project_locked(pid)
        nodes = await gns3.get_nodes(pid)
    except Exception as e:
        return _error("Failed to read the project counts", e, project_id=pid)
    result: dict[str, Any] = {
        "project": project.get("name"),
        "project_id": pid,
        "status": project.get("status"),
        "counts": stats,
        "node_status": dict(Counter(str(n.get("status")) for n in nodes)),
        "locked": locked,
    }
    if project.get("status") != "opened":
        result["note"] = "The project is closed: GNS3 counts only what an opened project holds"
    elif locked and not stats.get("nodes") and not stats.get("drawings"):
        result["note"] = "GNS3 reports an empty project as locked"
    return json.dumps(result, indent=2)


async def project_lock_impl(gns3: "AsyncGNS3Client", project: dict[str, Any], lock: bool) -> str:
    pid = project["project_id"]
    try:
        if lock:
            await gns3.lock_project(pid)
        else:
            await gns3.unlock_project(pid)
        locked = await gns3.is_project_locked(pid)
    except Exception as e:
        return _error(f"Failed to {'lock' if lock else 'unlock'} the project", e, project_id=pid)
    what = "locked: they cannot be moved or deleted until unlock" if lock else "unlocked"
    return json.dumps(
        {
            "message": f"Every node and drawing of '{project.get('name')}' is {what}",
            "locked": locked,
        },
        indent=2,
    )


async def project_nodes_impl(
    gns3: "AsyncGNS3Client", project: dict[str, Any], action: str, confirm: bool
) -> str:
    """start / stop / suspend / reload every node of the project"""
    pid = project["project_id"]
    if action not in BULK_ACTIONS:
        return _error(f"Unknown node action '{action}'", code=ErrorCode.INVALID_PARAMETER.value)
    try:
        nodes = await gns3.get_nodes(pid)
    except Exception as e:
        return _error("Failed to read the nodes", e, project_id=pid)
    if not nodes:
        return json.dumps({"message": f"Project '{project.get('name')}' has no nodes"}, indent=2)
    touched = _would_touch(action, nodes)
    if action not in NO_CONFIRM_ACTIONS and not confirm:
        return json.dumps(
            {
                "dry_run": True,
                "message": f"Would {action} every node of '{project.get('name')}': "
                f"{len(touched)} would change. Repeat with confirm=True",
                "nodes": [_node_row(n) for n in touched],
                "note": _NOTES[action],
            },
            indent=2,
        )
    call = {
        "start": gns3.start_all_nodes,
        "stop": gns3.stop_all_nodes,
        "suspend": gns3.suspend_all_nodes,
        "reload": gns3.reload_all_nodes,
    }[action]
    gns3_error: str | None = None
    try:
        await call(pid)
    except Exception as e:
        # GNS3 tries every node and reports one failure at the end: read them back anyway
        gns3_error = str(e)
    try:
        after = await gns3.get_nodes(pid)
    except Exception as e:
        return _error(
            f"'{action}' sent, but the nodes could not be read back",
            e,
            details=gns3_error,
            project_id=pid,
        )
    expected = _EXPECTED[action]
    others = [
        n
        for n in after
        if n.get("status") != expected and n.get("node_type") not in STATELESS_NODE_TYPES
    ]
    if action == "suspend":
        # nodes that cannot be suspended stay started without an error, stopped ones stay
        # stopped: neither is a failure
        others = []
    result: dict[str, Any] = {
        "message": f"{action} sent for every node of '{project.get('name')}'",
        "node_status": dict(Counter(str(n.get("status")) for n in after)),
        "nodes": [_node_row(n) for n in after],
        "note": _NOTES[action],
    }
    if others:
        result[f"not_{expected}"] = [n.get("name") for n in others]
    if gns3_error:
        result["error"] = gns3_error
        result["message"] += " (GNS3 reported a failure; see the node statuses)"
    return json.dumps(result, indent=2)
