"""Project management tools for GNS3 MCP Server

List, open, create, close, delete; get, update, duplicate, export, import, load (GM-124).
"""

import json
from typing import TYPE_CHECKING, Any

from error_utils import create_error_response, project_not_found_error
from gns3v3 import GNS3AmbiguousNameError
from gns3v3.projects import delete_failure_hint
from models import ErrorCode, ProjectInfo
from tools.local_files import (
    LocalPathError,
    ProgressReporter,
    resolve_local_path,
    safe_file_name,
)
from tools.node_tools import _http_error_detail

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client
    from interfaces import IGns3Client


async def list_projects_impl(gns3: "IGns3Client", format: str = "table") -> str:
    """List all GNS3 projects with their status

    Args:
        gns3: GNS3 API client
        format: Output format ('table' or 'json')

    Returns:
        JSON array of ProjectInfo objects or formatted table
    """
    try:
        # Get projects directly from API
        projects = await gns3.get_projects()

        # Convert to ProjectInfo models
        project_models = [
            ProjectInfo(
                project_id=p["project_id"],
                name=p["name"],
                status=p["status"],
                path=p.get("path"),
                filename=p.get("filename"),
                auto_start=p.get("auto_start", False),
                auto_close=p.get("auto_close", True),
                auto_open=p.get("auto_open", False),
            )
            for p in projects
        ]

        if format == "json":
            return json.dumps([p.model_dump() for p in project_models], indent=2)
        else:
            # Table format
            from tabulate import tabulate

            headers = ["Name", "Status", "Project ID"]
            rows = [[p.name, p.status, p.project_id] for p in project_models]
            table = tabulate(rows, headers=headers, tablefmt="simple")
            return table

    except Exception as e:
        return create_error_response(
            error="Failed to list projects",
            error_code=ErrorCode.GNS3_API_ERROR.value,
            details=str(e),
            suggested_action="Check that GNS3 server is running and accessible",
            context={"exception": str(e)},
        )


async def open_project_impl(gns3: "IGns3Client", project_name: str) -> tuple[str, str]:
    """Open a GNS3 project by name

    Args:
        gns3: GNS3 API client
        project_name: Name of the project to open

    Returns:
        Tuple of (JSON with ProjectInfo for opened project, new project_id)
    """
    try:
        # Find project by name
        projects = await gns3.get_projects()

        project = next((p for p in projects if p["name"] == project_name), None)

        if not project:
            error_response = project_not_found_error(project_name)
            # Return error response with empty project_id since we failed
            return (error_response, "")

        # Open it
        result = await gns3.open_project(project["project_id"])
        new_project_id = project["project_id"]

        # Return ProjectInfo
        project_info = ProjectInfo(
            project_id=result["project_id"],
            name=result["name"],
            status=result["status"],
            path=result.get("path"),
            filename=result.get("filename"),
        )

        return (json.dumps(project_info.model_dump(), indent=2), new_project_id)

    except Exception as e:
        error_response = create_error_response(
            error=f"Failed to open project '{project_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=str(e),
            suggested_action="Verify project exists in GNS3 and is not corrupted",
            context={"project_name": project_name, "exception": str(e)},
        )
        return (error_response, "")


async def create_project_impl(
    gns3: "IGns3Client", name: str, path: str | None = None
) -> tuple[str, str]:
    """Create a new GNS3 project and auto-open it

    Args:
        gns3: GNS3 API client
        name: Project name
        path: Optional project directory path

    Returns:
        Tuple of (JSON with ProjectInfo for created project, new project_id)
    """
    try:
        # Check if project with same name already exists
        projects = await gns3.get_projects()
        existing = next((p for p in projects if p["name"] == name), None)

        if existing:
            error_response = create_error_response(
                error=f"Project '{name}' already exists",
                error_code=ErrorCode.INVALID_PARAMETER.value,
                details=f"Project with ID {existing['project_id']} already has this name",
                suggested_action='Use project(action="open", name=...) to open the existing project, or choose a different name',
                context={"project_name": name, "existing_project_id": existing["project_id"]},
            )
            return (error_response, "")

        # Create project
        result = await gns3.create_project(name, path)

        # Auto-open the project
        await gns3.open_project(result["project_id"])
        new_project_id = result["project_id"]

        # Return ProjectInfo
        project_info = ProjectInfo(
            project_id=result["project_id"],
            name=result["name"],
            status="opened",
            path=result.get("path"),
            filename=result.get("filename"),
        )

        return (json.dumps(project_info.model_dump(), indent=2), new_project_id)

    except Exception as e:
        error_response = create_error_response(
            error=f"Failed to create project '{name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=str(e),
            suggested_action="Verify GNS3 server is running and you have write permissions",
            context={"project_name": name, "path": path, "exception": str(e)},
        )
        return (error_response, "")


async def close_project_impl(
    gns3: "IGns3Client", current_project_id: str | None
) -> tuple[str, None]:
    """Close the currently opened project

    Args:
        gns3: GNS3 API client
        current_project_id: Current project ID to close

    Returns:
        Tuple of (JSON with success message, None to clear project_id)
    """
    try:
        if not current_project_id:
            error_response = project_not_found_error()
            return (error_response, None)

        # Get project name before closing
        projects = await gns3.get_projects()
        project = next((p for p in projects if p["project_id"] == current_project_id), None)
        project_name = project["name"] if project else current_project_id

        # Close project
        await gns3.close_project(current_project_id)

        # Return success with None to signal clearing current_project_id
        result = json.dumps(
            {
                "message": "Project closed successfully",
                "project_id": current_project_id,
                "project_name": project_name,
            },
            indent=2,
        )
        return (result, None)

    except Exception as e:
        error_response = create_error_response(
            error="Failed to close project",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=str(e),
            suggested_action="Verify project is still accessible in GNS3",
            context={"project_id": current_project_id, "exception": str(e)},
        )
        return (error_response, None)


async def delete_project_impl(
    gns3: "IGns3Client", name: str, confirm: bool = False
) -> tuple[str, str | None]:
    """Delete a project by exact name (GM-101)

    GNS3 removes the project directory with every node disk, and nothing can bring it back,
    so without confirm=True this is a dry run that only describes the project. Patterns are
    not supported on purpose: one call deletes at most one named project.

    Returns:
        Tuple of (JSON dry run / confirmation / error, project_id if it was deleted else None)
    """
    try:
        projects = await gns3.get_projects()
    except Exception as e:
        return _delete_error(name, e, ErrorCode.GNS3_API_ERROR.value), None

    matches = [p for p in projects if p["name"] == name]
    if not matches:
        return project_not_found_error(name), None
    if len(matches) > 1:
        return (
            create_error_response(
                error=f"{len(matches)} projects are named '{name}'",
                error_code=ErrorCode.INVALID_PARAMETER.value,
                details="Project IDs: " + ", ".join(p["project_id"] for p in matches),
                suggested_action="Rename or delete the extra projects in the GNS3 GUI first",
                context={"project_name": name},
            ),
            None,
        )
    project = matches[0]
    project_id = project["project_id"]

    if not confirm:
        preview = {
            "dry_run": True,
            "project_name": name,
            "project_id": project_id,
            "status": project.get("status"),
            "path": project.get("path"),
            "message": (
                f"Project '{name}' would be deleted with all its nodes, disks and files; "
                "nothing deleted. Repeat with confirm=True to delete it."
            ),
        }
        # GNS3 only knows the nodes of an opened project; a closed one would list none
        if project.get("status") == "opened":
            try:
                preview["node_count"] = len(await gns3.get_nodes(project_id))
            except Exception:  # the preview stays useful without the count
                pass
        return json.dumps(preview, indent=2), None

    try:
        await gns3.delete_project(project_id)
    except Exception as e:
        error = _delete_error(
            name, e, ErrorCode.OPERATION_FAILED.value, project_id, project.get("path")
        )
        return error, None

    result = {
        "message": f"Project '{name}' deleted",
        "project_id": project_id,
        "project_name": name,
    }
    return json.dumps(result, indent=2), project_id


def _delete_error(
    name: str,
    e: Exception,
    error_code: str,
    project_id: str | None = None,
    project_path: str | None = None,
) -> str:
    details = _http_error_detail(e)
    context: dict[str, str | None] = {"project_name": name, "project_id": project_id}
    suggested = "Check that GNS3 is reachable and see its server log"
    # GM-104: "Permission denied" from GNS3 3.0.x / 2.2.x bugs; gns3v3 knows the fix command
    hint = delete_failure_hint(details, project_path)
    if hint:
        context["fix_command"] = hint.fix_command
        suggested = hint.advice
    return create_error_response(
        error=f"Failed to delete project '{name}'",
        error_code=error_code,
        details=details,
        suggested_action=suggested,
        context=context,
    )


# ---- get, update, duplicate, export, import, load (GM-124) -------------------------------

# Options export_project takes; "overwrite" is ours (replace an existing local file)
EXPORT_OPTIONS = {
    "include_snapshots",
    "include_images",
    "reset_mac_addresses",
    "keep_compute_ids",
    "compression",
    "compression_level",
    "overwrite",
}

# Project fields worth showing after a change; `get` returns everything GNS3 sends
_SUMMARY_FIELDS = (
    "project_id",
    "name",
    "status",
    "path",
    "filename",
    "auto_open",
    "auto_close",
    "auto_start",
)


def _summary(project: dict[str, Any]) -> dict[str, Any]:
    return {key: project.get(key) for key in _SUMMARY_FIELDS}


def _error(
    error: str,
    e: Exception | None = None,
    code: str = ErrorCode.OPERATION_FAILED.value,
    suggested: str | None = None,
    details: str | None = None,
    **context: Any,
) -> str:
    """An error response; details: GNS3's reason from `e`, else the text given"""
    return create_error_response(
        error=error,
        error_code=code,
        details=_http_error_detail(e) if e is not None else details,
        suggested_action=suggested,
        context=context or None,
    )


async def resolve_project(
    gns3: "AsyncGNS3Client", name: str | None, current_project_id: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """The project named `name`, else the current project: (project, None) or (None, error)"""
    try:
        if name:
            project = await gns3.find_project(name)
            if project is None:
                return None, project_not_found_error(name)
            return project, None
        if not current_project_id:
            return None, project_not_found_error()
        return await gns3.get_project(current_project_id), None
    except GNS3AmbiguousNameError as e:
        return None, _error(
            str(e),
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Rename the extra projects in the GNS3 GUI first",
            project_ids=[p.get("project_id") for p in e.matches],
        )
    except Exception as e:
        return None, _error(
            "Failed to read the project", e, ErrorCode.GNS3_API_ERROR.value, project_name=name
        )


async def get_project_details_impl(
    gns3: "AsyncGNS3Client", name: str | None, current_project_id: str | None
) -> str:
    """Every setting GNS3 keeps for the project (name or current)"""
    project, error = await resolve_project(gns3, name, current_project_id)
    if error:
        return error
    return json.dumps(project, indent=2)


async def update_project_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    current_project_id: str | None,
    properties: dict[str, Any] | None,
    new_name: str | None = None,
) -> str:
    """Change project settings (GNS3's ProjectUpdate keys); reports what GNS3 did not apply"""
    changes = dict(properties or {})
    if new_name:
        changes["name"] = new_name
    if not changes:
        return _error(
            "Nothing to change",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='Pass properties={"auto_close": false, ...} or new_name',
        )
    project, error = await resolve_project(gns3, name, current_project_id)
    if error or project is None:
        return error or project_not_found_error(name)
    if "name" in changes and changes["name"] != project["name"]:
        try:
            clash = await gns3.find_project(changes["name"])
        except GNS3AmbiguousNameError:
            clash = {"project_id": "several"}
        if clash:
            return _error(
                f"Project '{changes['name']}' already exists",
                code=ErrorCode.INVALID_PARAMETER.value,
                suggested="Choose another name",
            )
    try:
        updated = await gns3.update_project(project["project_id"], changes)
    except Exception as e:
        return _error(
            f"Failed to update project '{project['name']}'",
            e,
            suggested="Check the keys: name, auto_open, auto_close, auto_start, scene_width, "
            "scene_height, zoom, show_layers, snap_to_grid, show_grid, grid_size, "
            "drawing_grid_size, show_interface_labels, supplier, variables",
            project_id=project["project_id"],
        )
    unapplied = {k: v for k, v in changes.items() if updated.get(k) != v}
    result: dict[str, Any] = {
        "message": f"Project '{updated.get('name', project['name'])}' updated",
        "project": _summary(updated),
        "changed": sorted(k for k in changes if k not in unapplied),
    }
    if unapplied:
        result["unapplied_properties"] = unapplied
    return json.dumps(result, indent=2)


async def duplicate_project_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    current_project_id: str | None,
    new_name: str | None,
    options: dict[str, Any] | None = None,
) -> str:
    """Copy a project (name or current) under new_name; the copy is not opened"""
    if not new_name:
        return _error(
            "new_name is required for 'duplicate'",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='project(action="duplicate", name="Lab", new_name="Lab copy")',
        )
    project, error = await resolve_project(gns3, name, current_project_id)
    if error or project is None:
        return error or project_not_found_error(name)
    try:
        if await gns3.find_project(new_name):
            return _error(
                f"Project '{new_name}' already exists",
                code=ErrorCode.INVALID_PARAMETER.value,
                suggested="Choose another new_name",
            )
    except GNS3AmbiguousNameError:
        return _error(f"Projects named '{new_name}' already exist", code="INVALID_PARAMETER")
    extra = dict(options or {})
    reset_macs = bool(extra.pop("reset_mac_addresses", False))
    try:
        copy = await gns3.duplicate_project(
            project["project_id"], new_name, reset_mac_addresses=reset_macs, options=extra
        )
    except Exception as e:
        return _error(
            f"Failed to duplicate project '{project['name']}'",
            e,
            suggested="See the GNS3 server log; a full disk or a node file in use can stop it",
            project_id=project["project_id"],
        )
    return json.dumps(
        {
            "message": f"Project '{project['name']}' copied to '{new_name}'",
            "source_project_id": project["project_id"],
            "project": _summary(copy),
        },
        indent=2,
    )


async def export_project_impl(
    gns3: "AsyncGNS3Client",
    name: str | None,
    current_project_id: str | None,
    file: str | None,
    options: dict[str, Any] | None = None,
    ctx: Any = None,
) -> str:
    """Save a project as a portable archive in a file on the gns3-mcp machine"""
    opts = dict(options or {})
    unknown = sorted(set(opts) - EXPORT_OPTIONS)
    if unknown:
        return _error(
            f"Unknown export options: {', '.join(unknown)}",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Options: " + ", ".join(sorted(EXPORT_OPTIONS)),
        )
    project, error = await resolve_project(gns3, name, current_project_id)
    if error or project is None:
        return error or project_not_found_error(name)
    try:
        dest = resolve_local_path(file, safe_file_name(project["name"]) + ".gns3project")
    except LocalPathError as e:
        return _error(str(e), code=ErrorCode.INVALID_PARAMETER.value)
    overwrite = bool(opts.pop("overwrite", False))
    if dest.exists() and not overwrite:
        return _error(
            f"{dest} already exists",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Pass another file, or options={"overwrite": true} to replace it',
        )
    reporter = ProgressReporter(ctx, f"Exporting {project['name']}")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = await gns3.export_project(project["project_id"], dest, progress=reporter, **opts)
    except Exception as e:
        return _error(
            f"Failed to export project '{project['name']}'",
            e,
            suggested="Check the options and the free space on both machines",
            project_id=project["project_id"],
            file=str(dest),
        )
    finally:
        await reporter.flush()
    return json.dumps(
        {
            "message": f"Project '{project['name']}' exported",
            "file": str(dest),
            "size_bytes": size,
            "project_id": project["project_id"],
            "options": opts,
        },
        indent=2,
    )


async def import_project_impl(
    gns3: "AsyncGNS3Client",
    file: str | None,
    new_name: str | None = None,
    ctx: Any = None,
) -> tuple[str, str]:
    """Create a project from an archive on the gns3-mcp machine and open it

    Returns (JSON, new project_id or "" on error).
    """
    try:
        source = resolve_local_path(file)
    except LocalPathError as e:
        return _error(str(e), code=ErrorCode.INVALID_PARAMETER.value), ""
    if not source.is_file():
        return (
            _error(
                f"{source} is not a file",
                code=ErrorCode.INVALID_PARAMETER.value,
                suggested="Give the path of a .gns3project archive on the gns3-mcp machine",
            ),
            "",
        )
    if new_name:
        try:
            if await gns3.find_project(new_name):
                return (
                    _error(
                        f"Project '{new_name}' already exists",
                        code=ErrorCode.INVALID_PARAMETER.value,
                        suggested="Choose another new_name",
                    ),
                    "",
                )
        except GNS3AmbiguousNameError:
            return (
                _error(f"Projects named '{new_name}' already exist", code="INVALID_PARAMETER"),
                "",
            )
    reporter = ProgressReporter(ctx, f"Importing {source.name}")
    try:
        imported = await gns3.import_project(source, name=new_name, progress=reporter)
    except Exception as e:
        return (
            _error(
                f"Failed to import {source.name}",
                e,
                suggested="Check that the file is a GNS3 portable project archive",
                file=str(source),
            ),
            "",
        )
    finally:
        await reporter.flush()
    project_id = imported["project_id"]
    try:
        opened = await gns3.open_project(project_id)
    except Exception as e:
        return (
            _error(
                f"Imported as '{imported.get('name')}' but failed to open it",
                e,
                suggested='Open it with project(action="open", name=...)',
                project_id=project_id,
            ),
            "",
        )
    return (
        json.dumps(
            {
                "message": f"Imported {source.name} as '{opened.get('name')}' and opened it",
                "file": str(source),
                "project": _summary(opened or imported),
            },
            indent=2,
        ),
        project_id,
    )


async def load_project_impl(gns3: "AsyncGNS3Client", file: str | None) -> tuple[str, str]:
    """Open a .gns3 file on the GNS3 server's disk; returns (JSON, project_id or "")"""
    if not file:
        return (
            _error(
                "file is required for 'load': the .gns3 path on the GNS3 server",
                code=ErrorCode.MISSING_PARAMETER.value,
            ),
            "",
        )
    try:
        project = await gns3.load_project(file)
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        suggested = (
            "GNS3 loads a file by path only when its server runs with local = true in "
            "gns3_server.conf; otherwise export the project and import the archive"
            if status == 403
            else "Check the path: it is on the GNS3 server, not on this machine"
        )
        return _error(f"Failed to load {file}", e, suggested=suggested, file=file), ""
    return (
        json.dumps(
            {"message": f"Loaded '{project.get('name')}'", "project": _summary(project)},
            indent=2,
        ),
        project["project_id"],
    )
