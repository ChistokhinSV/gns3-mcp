"""Project snapshots: list, create, delete, restore (GM-124)

Snapshots are named because GNS3 gives every snapshot of a project a new id whenever it loads
the project (restore, close and open). Delete and restore cannot be undone, so they only
describe what they would do unless confirm=True.
"""

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

from error_utils import snapshot_not_found_error
from gns3v3 import GNS3AmbiguousNameError
from models import ErrorCode
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client


def _when(created_at: Any) -> str | None:
    """GNS3 sends created_at as epoch seconds"""
    try:
        return datetime.fromtimestamp(float(created_at)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return None


def _snapshot_info(snapshot: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": snapshot.get("name"),
        "created": _when(snapshot.get("created_at")),
        "snapshot_id": snapshot.get("snapshot_id"),
    }


async def list_snapshots_impl(
    gns3: "AsyncGNS3Client", project: dict[str, Any], format: str = "table"
) -> str:
    try:
        snapshots = await gns3.get_snapshots(project["project_id"])
    except Exception as e:
        return _error("Failed to list snapshots", e, ErrorCode.GNS3_API_ERROR.value)
    infos = sorted((_snapshot_info(s) for s in snapshots), key=lambda s: s["created"] or "")
    if format == "json":
        return json.dumps({"project": project["name"], "snapshots": infos}, indent=2)
    if not infos:
        return f"Project '{project['name']}' has no snapshots"
    from tabulate import tabulate

    rows = [[s["name"], s["created"], s["snapshot_id"]] for s in infos]
    return tabulate(rows, headers=["Name", "Created", "Snapshot ID"], tablefmt="simple")


async def _find(
    gns3: "AsyncGNS3Client", project: dict[str, Any], snapshot: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """The project's snapshot with this name: (snapshot, None) or (None, error JSON)"""
    if not snapshot:
        return None, _error(
            "snapshot (the snapshot's name) is required",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='List them with project(action="snapshot_list")',
        )
    try:
        found = await gns3.find_snapshot(project["project_id"], snapshot)
    except GNS3AmbiguousNameError as e:
        return None, _error(
            str(e),
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Delete or rename the extra snapshots in the GNS3 GUI",
        )
    except Exception as e:
        return None, _error("Failed to read snapshots", e, ErrorCode.GNS3_API_ERROR.value)
    if found is None:
        try:
            names = [s["name"] for s in await gns3.get_snapshots(project["project_id"])]
        except Exception:
            names = []
        return None, snapshot_not_found_error(snapshot, project["project_id"], names)
    return found, None


async def create_snapshot_impl(
    gns3: "AsyncGNS3Client", project: dict[str, Any], snapshot: str | None
) -> str:
    if not snapshot:
        return _error(
            "snapshot (a name for the new snapshot) is required",
            code=ErrorCode.MISSING_PARAMETER.value,
        )
    try:
        if await gns3.find_snapshot(project["project_id"], snapshot):
            return _error(
                f"Snapshot '{snapshot}' already exists",
                code=ErrorCode.INVALID_PARAMETER.value,
                suggested="Choose another name, or delete the old snapshot first",
            )
    except GNS3AmbiguousNameError:
        return _error(f"Snapshots named '{snapshot}' already exist", code="INVALID_PARAMETER")
    except Exception as e:
        return _error("Failed to read snapshots", e, ErrorCode.GNS3_API_ERROR.value)
    try:
        created = await gns3.create_snapshot(project["project_id"], snapshot)
    except Exception as e:
        return _error(
            f"Failed to create snapshot '{snapshot}'",
            e,
            suggested="GNS3 snapshots only an opened project; open it first",
            project=project["name"],
        )
    return json.dumps(
        {
            "message": f"Snapshot '{snapshot}' of '{project['name']}' created",
            "snapshot": _snapshot_info(created),
        },
        indent=2,
    )


async def delete_snapshot_impl(
    gns3: "AsyncGNS3Client", project: dict[str, Any], snapshot: str | None, confirm: bool
) -> str:
    found, error = await _find(gns3, project, snapshot)
    if error or found is None:
        return error or ""
    if not confirm:
        return json.dumps(
            {
                "dry_run": True,
                "project": project["name"],
                "snapshot": _snapshot_info(found),
                "message": f"Snapshot '{snapshot}' would be deleted; nothing deleted. "
                "Repeat with confirm=True to delete it.",
            },
            indent=2,
        )
    try:
        await gns3.delete_snapshot(project["project_id"], found["snapshot_id"])
    except Exception as e:
        return _error(f"Failed to delete snapshot '{snapshot}'", e, project=project["name"])
    return json.dumps(
        {"message": f"Snapshot '{snapshot}' of '{project['name']}' deleted"}, indent=2
    )


async def restore_snapshot_impl(
    gns3: "AsyncGNS3Client", project: dict[str, Any], snapshot: str | None, confirm: bool
) -> str:
    found, error = await _find(gns3, project, snapshot)
    if error or found is None:
        return error or ""
    if not confirm:
        return json.dumps(
            {
                "dry_run": True,
                "project": project["name"],
                "snapshot": _snapshot_info(found),
                "message": f"'{project['name']}' would go back to snapshot '{snapshot}': its "
                "nodes, links, drawings and node disks are replaced and every change since "
                "is lost; nothing changed. Repeat with confirm=True to restore it.",
            },
            indent=2,
        )
    try:
        restored = await gns3.restore_snapshot(project["project_id"], found["snapshot_id"])
    except Exception as e:
        return _error(f"Failed to restore snapshot '{snapshot}'", e, project=project["name"])
    return json.dumps(
        {
            "message": f"'{project['name']}' restored to snapshot '{snapshot}'",
            "project_status": restored.get("status"),
            "note": "GNS3 closed and re-opened the project: nodes are stopped, start them "
            "again. Snapshot ids changed; snapshots keep their names.",
        },
        indent=2,
    )
