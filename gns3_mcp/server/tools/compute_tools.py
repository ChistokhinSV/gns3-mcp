"""Computes: the GNS3 servers that run nodes (GM-131)

GNS3 3.0.6 facts behind the wording (found for gns3v3 0.7.0):
- the built-in "local" compute is not listed and `GET /computes/local` answers 500, yet
  compute_id "local" works for the Docker / VirtualBox / VMware lists;
- adding a compute without a password answers 500 and stores nothing (fixed in 3.1): the
  library refuses it before sending (GNS3UnsupportedError);
- passwords read back as "**********". Nothing here echoes the password that was sent.
"""

import json
from typing import TYPE_CHECKING, Any

from gns3v3 import GNS3AmbiguousNameError, GNS3UnsupportedError
from models import ErrorCode
from tools.link_control_tools import _status
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client

LOCAL = "local"
COMPUTE_FIELDS = ("protocol", "host", "port", "user", "password", "name", "compute_id")
_SUMMARY = (
    "name",
    "compute_id",
    "protocol",
    "host",
    "port",
    "user",
    "connected",
    "cpu_usage_percent",
    "memory_usage_percent",
    "disk_usage_percent",
    "last_error",
)
LOCAL_NOTE = (
    "The built-in 'local' compute (the GNS3 server itself) is not listed by GNS3; "
    "compute_id 'local' still works for docker_images, virtualbox_vms and vmware_vms"
)


def compute_summary(compute: dict[str, Any]) -> dict[str, Any]:
    summary = {key: compute.get(key) for key in _SUMMARY if key in compute}
    version = (compute.get("capabilities") or {}).get("version")
    if version:
        summary["version"] = version
    return summary


async def resolve_compute(
    gns3: "AsyncGNS3Client", name: str | None, compute_id: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """An added compute by compute_id, else by name: (compute, None) or (None, error)"""
    if compute_id == LOCAL or (not compute_id and name == LOCAL):
        return None, _error(
            "The built-in 'local' compute has no record in GNS3 (GNS3 3.0 answers 500 for it)",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Only computes added with compute(action="create") can be read, '
            "changed or deleted; 'local' works for the image and VM lists",
        )
    if not compute_id and not name:
        return None, _error(
            "Give the compute: name or compute_id",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='compute(action="list") shows them',
        )
    try:
        if compute_id:
            return await gns3.get_compute(compute_id), None
        compute = await gns3.find_compute(name or "")
    except GNS3AmbiguousNameError as e:
        return None, _error(
            str(e),
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Pass the compute_id",
            compute_ids=[c.get("compute_id") for c in e.matches],
        )
    except Exception as e:
        missing = _status(e) == 404
        return None, _error(
            f"Compute '{compute_id}' not found" if missing else "Failed to read the compute",
            e,
            code=ErrorCode.INVALID_PARAMETER.value if missing else ErrorCode.GNS3_API_ERROR.value,
            suggested='compute(action="list") shows them' if missing else None,
        )
    if compute is None:
        return None, _error(
            f"Compute '{name}' not found",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='compute(action="list") shows them',
        )
    return compute, None


def _bad_fields(properties: dict[str, Any]) -> str | None:
    unknown = sorted(set(properties) - set(COMPUTE_FIELDS))
    if unknown:
        return _error(
            f"Unknown compute settings: {', '.join(unknown)}",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Settings: " + ", ".join(COMPUTE_FIELDS),
        )
    return None


async def list_computes_impl(gns3: "AsyncGNS3Client", format: str = "table") -> str:
    try:
        computes = await gns3.get_computes()
    except Exception as e:
        return _error("Failed to list computes", e, ErrorCode.GNS3_API_ERROR.value)
    summaries = [compute_summary(c) for c in computes]
    if format == "json":
        return json.dumps({"computes": summaries, "note": LOCAL_NOTE}, indent=2)
    from tabulate import tabulate

    rows = [
        [
            s.get("name"),
            f"{s.get('protocol')}://{s.get('host')}:{s.get('port')}",
            s.get("connected"),
            s.get("cpu_usage_percent"),
            s.get("memory_usage_percent"),
            s.get("compute_id"),
        ]
        for s in summaries
    ]
    table = (
        tabulate(
            rows,
            headers=["Name", "Address", "Connected", "CPU %", "Memory %", "Compute ID"],
            tablefmt="simple",
        )
        if rows
        else "No computes added"
    )
    return f"{table}\n\n{LOCAL_NOTE}"


async def get_compute_impl(
    gns3: "AsyncGNS3Client", name: str | None, compute_id: str | None
) -> str:
    compute, error = await resolve_compute(gns3, name, compute_id)
    if error or compute is None:
        return error or ""
    shown = {k: v for k, v in compute.items() if k != "password"}
    return json.dumps(shown, indent=2)


async def create_compute_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    properties: dict[str, Any] | None,
    options: dict[str, Any] | None,
) -> str:
    settings = dict(properties or {})
    if name:
        settings["name"] = name
    bad = _bad_fields(settings)
    if bad:
        return bad
    missing = [key for key in ("host", "port") if not settings.get(key)]
    if missing:
        return _error(
            f"Missing compute settings: {', '.join(missing)}",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='properties={"protocol": "http", "host": "10.0.0.5", "port": 3080, '
            '"user": "gns3", "password": "..."}',
        )
    settings.setdefault("protocol", "http")
    if settings.get("name"):
        try:
            taken = await gns3.find_compute(settings["name"])
        except GNS3AmbiguousNameError:
            taken = {"compute_id": "several"}
        except Exception as e:
            return _error("Failed to list computes", e, ErrorCode.GNS3_API_ERROR.value)
        if taken:
            return _error(
                f"Compute '{settings['name']}' already exists",
                code=ErrorCode.INVALID_PARAMETER.value,
                suggested="Choose another name",
            )
    connect = bool((options or {}).get("connect", False))
    target = f"{settings['protocol']}://{settings['host']}:{settings['port']}"
    try:
        compute = await gns3.create_compute(settings, connect=connect)
    except GNS3UnsupportedError as e:
        return _error(
            "GNS3 3.0 cannot add a compute without a password (it answers 500 and stores "
            "nothing; fixed in GNS3 3.1)",
            code=ErrorCode.INVALID_PARAMETER.value,
            details=str(e),
            suggested="Give the compute's user and password in properties",
        )
    except Exception as e:
        return _error(
            f"Failed to add compute {target}",
            e,
            suggested=(
                'With options={"connect": true} GNS3 must reach the host at once'
                if connect and _status(e) == 409
                else None
            ),
        )
    return json.dumps(
        {"message": f"Compute {target} added", "compute": compute_summary(compute)}, indent=2
    )


async def update_compute_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    compute_id: str | None,
    properties: dict[str, Any] | None,
    new_name: str | None = None,
) -> str:
    changes = dict(properties or {})
    if new_name:
        changes["name"] = new_name
    changes.pop("compute_id", None)
    bad = _bad_fields(changes)
    if bad:
        return bad
    if not changes:
        return _error(
            "Nothing to change",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested="properties: protocol, host, port, user, password, name",
        )
    compute, error = await resolve_compute(gns3, name, compute_id)
    if error or compute is None:
        return error or ""
    try:
        updated = await gns3.update_compute(compute["compute_id"], changes)
    except Exception as e:
        return _error(
            f"Failed to update compute '{compute.get('name')}'",
            e,
            compute_id=compute["compute_id"],
        )
    unapplied = sorted(k for k, v in changes.items() if k != "password" and updated.get(k) != v)
    result: dict[str, Any] = {
        "message": f"Compute '{updated.get('name', compute.get('name'))}' updated",
        "compute": compute_summary(updated),
        "changed": sorted(k for k in changes if k not in unapplied),
    }
    if unapplied:
        result["unapplied_properties"] = unapplied
    return json.dumps(result, indent=2)


async def _nodes_on(gns3: "AsyncGNS3Client", compute_id: str) -> list[dict[str, Any]]:
    """Nodes of the opened projects that run on the compute (closed ones are not read)"""
    found: list[dict[str, Any]] = []
    for project in await gns3.get_projects():
        if project.get("status") != "opened":
            continue
        for node in await gns3.get_nodes(project["project_id"]):
            if node.get("compute_id") == compute_id:
                found.append({"project": project.get("name"), "node": node.get("name")})
    return found


async def delete_compute_impl(
    gns3: "AsyncGNS3Client", name: str | None, compute_id: str | None, confirm: bool
) -> str:
    compute, error = await resolve_compute(gns3, name, compute_id)
    if error or compute is None:
        return error or ""
    cid = compute["compute_id"]
    if not confirm:
        preview: dict[str, Any] = {
            "dry_run": True,
            "message": f"Would remove compute '{compute.get('name')}' from GNS3. Repeat with "
            "confirm=True",
            "compute": compute_summary(compute),
        }
        try:
            nodes = await _nodes_on(gns3, cid)
        except Exception as e:
            preview["nodes_error"] = str(e)
        else:
            preview["nodes_in_opened_projects"] = nodes
            preview["note"] = (
                "Nodes on it cannot start while it is removed; closed projects were not checked"
            )
        return json.dumps(preview, indent=2)
    try:
        await gns3.delete_compute(cid)
    except Exception as e:
        return _error(f"Failed to remove compute '{compute.get('name')}'", e, compute_id=cid)
    return json.dumps(
        {"message": f"Compute '{compute.get('name')}' removed", "compute_id": cid}, indent=2
    )


async def connect_compute_impl(
    gns3: "AsyncGNS3Client", name: str | None, compute_id: str | None
) -> str:
    compute, error = await resolve_compute(gns3, name, compute_id)
    if error or compute is None:
        return error or ""
    cid = compute["compute_id"]
    try:
        await gns3.connect_compute(cid)
        compute = await gns3.get_compute(cid)
    except Exception as e:
        return _error(
            f"GNS3 could not connect to compute '{compute.get('name')}'",
            e,
            suggested="Check that GNS3 server runs there and the address, user and password",
            compute_id=cid,
        )
    return json.dumps(
        {
            "message": (
                f"Compute '{compute.get('name')}' connected"
                if compute.get("connected")
                else f"Compute '{compute.get('name')}' is not connected yet"
            ),
            "compute": compute_summary(compute),
        },
        indent=2,
    )


_LISTS = {
    "docker_images": ("get_compute_docker_images", ["image"], "Docker images"),
    "virtualbox_vms": ("get_compute_virtualbox_vms", ["vmname", "ram"], "VirtualBox VMs"),
    "vmware_vms": ("get_compute_vmware_vms", ["vmname", "vmx_path"], "VMware VMs"),
}


async def compute_list_impl(
    gns3: "AsyncGNS3Client",
    what: str,
    name: str | None,
    compute_id: str | None,
    format: str = "table",
) -> str:
    """Docker images, VirtualBox or VMware VMs on a compute (default: the local one)"""
    method, columns, label = _LISTS[what]
    cid = compute_id
    if not cid and name and name != LOCAL:
        compute, error = await resolve_compute(gns3, name, None)
        if error or compute is None:
            return error or ""
        cid = compute["compute_id"]
    cid = cid or LOCAL
    try:
        items = await getattr(gns3, method)(cid)
    except Exception as e:
        reason = (
            "not installed there, or GNS3 cannot reach the compute" if _status(e) == 409 else None
        )
        return _error(
            f"Failed to list {label} on compute '{cid}'" + (f": {reason}" if reason else ""),
            e,
            compute_id=cid,
        )
    if format == "json":
        return json.dumps({"compute_id": cid, what: items}, indent=2)
    if not items:
        return f"No {label} on compute '{cid}'"
    from tabulate import tabulate

    return tabulate(
        [[item.get(c) for c in columns] for item in items], headers=columns, tablefmt="simple"
    )
