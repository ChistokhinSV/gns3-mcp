"""Actions on one link: get, filters, suspend / resume, packet captures (GM-131)

A link is given by its link_id, or by the names of its two nodes (the one link between them).
The GNS3 3.0 work-arounds live in gns3v3.links: removing every filter of a link, and resuming
a link without filters, create the link again between the same ports, so it gets a new
link_id. The results say so, and name the new id.

Captures: GNS3 writes the pcap on its compute and streams it only while the capture runs, so
`capture_save` must come before `capture_stop`.
"""

import json
from typing import TYPE_CHECKING, Any

from gns3v3 import GNS3LinkError, Topology
from gns3v3.capture import CAPTURE_STOPPED, DURATION, IDLE, MAX_BYTES
from models import ErrorCode
from tools.local_files import LocalPathError, ProgressReporter, resolve_local_path, safe_file_name
from tools.project_tools import _error

if TYPE_CHECKING:
    from gns3v3 import AsyncGNS3Client

# capture_save without duration or idle saves what is captured so far: it stops once no new
# packet came for this many seconds (the backlog arrives at once)
DEFAULT_CAPTURE_IDLE = 2.0

CAPTURE_SAVE_OPTIONS = {"duration", "idle", "max_bytes", "overwrite"}
CAPTURE_START_OPTIONS = {"capture_file_name", "data_link_type"}

_ENDED = {
    CAPTURE_STOPPED: "the capture stopped (capture_stop, or a node of the link stopped)",
    DURATION: "duration reached",
    IDLE: "no new packet for the idle time: everything captured so far is saved",
    MAX_BYTES: "max_bytes reached",
}

_RECREATED = (
    "GNS3 3.0 does not pass an empty filter set to the node, so the link was deleted and "
    "created again between the same ports to make the change work: it has a new link_id"
)


def _status(e: BaseException) -> int | None:
    return getattr(e, "status_code", None) or getattr(
        getattr(e, "response", None), "status_code", None
    )


def link_info(topology: Topology, link: dict[str, Any]) -> dict[str, Any]:
    """A link with both ends named, its filters, suspension and capture"""
    info: dict[str, Any] = {
        "link_id": link.get("link_id"),
        "ends": [
            {"node": p.node_name, "port": p.name, "adapter": p.adapter, "port_number": p.port}
            for p in topology.link_ports(link)
        ],
        "filters": link.get("filters") or {},
        "suspended": bool(link.get("suspend")),
        "capturing": bool(link.get("capturing")),
    }
    if link.get("capturing") or link.get("capture_file_name"):
        info["capture_file_name"] = link.get("capture_file_name")
        info["capture_file_path"] = link.get("capture_file_path")
    return info


async def resolve_link(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
) -> tuple[dict[str, Any] | None, Topology | None, str | None]:
    """The link (by id, else the one between two nodes): (link, topology, None) or an error"""
    if not project_id:
        return (
            None,
            None,
            _error(
                "No project is open",
                code=ErrorCode.PROJECT_NOT_FOUND.value,
                suggested='Open one with project(action="open", name=...)',
            ),
        )
    if not link_id and not (node_a and node_b):
        return (
            None,
            None,
            _error(
                "Give the link: link_id, or node_a and node_b",
                code=ErrorCode.MISSING_PARAMETER.value,
                suggested='link(action="list", project_id=...) shows every link_id with its ends',
            ),
        )
    try:
        topology = await gns3.load_topology(project_id)
    except Exception as e:
        return None, None, _error("Failed to read the project's links", e, project_id=project_id)
    if link_id:
        link = topology.link_ids.get(link_id)
        if link is None:
            return (
                None,
                None,
                _error(
                    f"Link '{link_id}' not found in the current project",
                    code=ErrorCode.LINK_NOT_FOUND.value,
                    suggested="A link that was created again has a new link_id: list the links",
                    link_ids=sorted(topology.link_ids),
                ),
            )
        return link, topology, None
    assert node_a and node_b
    try:
        links = topology.links_between(node_a, node_b)
    except GNS3LinkError as e:
        return (
            None,
            None,
            _error(
                str(e),
                code=ErrorCode.NODE_NOT_FOUND.value,
                available_nodes=sorted(topology.nodes),
            ),
        )
    if not links:
        return (
            None,
            None,
            _error(
                f"No link between '{node_a}' and '{node_b}'",
                code=ErrorCode.LINK_NOT_FOUND.value,
                suggested='Connect them with link(action="batch", connections=[...])',
            ),
        )
    if len(links) > 1:
        return (
            None,
            None,
            _error(
                f"{len(links)} links between '{node_a}' and '{node_b}': pass the link_id of one",
                code=ErrorCode.INVALID_PARAMETER.value,
                links=[link_info(topology, link) for link in links],
            ),
        )
    return links[0], topology, None


def _changed_link(
    topology: Topology, before: dict[str, Any], after: dict[str, Any], message: str
) -> dict[str, Any]:
    """The result of a change that may have created the link again (new link_id)"""
    result: dict[str, Any] = {"message": message, "link": link_info(topology, after)}
    if after.get("link_id") != before.get("link_id"):
        result["recreated"] = True
        result["previous_link_id"] = before.get("link_id")
        warnings = [_RECREATED]
        if before.get("capturing"):
            warnings.append("The capture that ran on the old link was stopped")
        result["warnings"] = warnings
    return result


async def get_link_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
) -> str:
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    info = link_info(topology, link)
    try:
        available = await gns3.get_available_link_filters(project_id or "", link["link_id"])
    except Exception as e:
        info["available_filters_error"] = str(e)
    else:
        info["available_filters"] = {
            f["type"]: [
                {
                    k: p.get(k)
                    for k in ("name", "minimum", "maximum", "unit")
                    if p.get(k) is not None
                }
                for p in f.get("parameters", [])
            ]
            for f in available
            if "type" in f
        }
        if not available:
            info["note"] = "Neither end of this link can run filters"
    return json.dumps(info, indent=2)


async def set_link_filters_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
    filters: dict[str, Any] | None,
) -> str:
    """Replace the link's filters; {} removes them all"""
    if filters is None or not isinstance(filters, dict):
        return _error(
            "filters is required: the full set the link should have ({} removes all)",
            code=ErrorCode.MISSING_PARAMETER.value,
            suggested='filters={"delay": [100, 10], "packet_loss": [5]}; '
            'link(action="get", ...) shows what the link offers',
        )
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    try:
        updated = await gns3.set_link_filters(project_id or "", link["link_id"], filters)
    except GNS3LinkError as e:
        return _error(
            str(e),
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='link(action="get", ...) lists the filters and value ranges it offers',
            link_id=link["link_id"],
            available_filters=e.available_names,
        )
    except Exception as e:
        return _error("Failed to set the link filters", e, link_id=link["link_id"])
    message = "Filters removed" if not filters else "Filters set"
    return json.dumps(_changed_link(topology, link, updated, message), indent=2)


async def suspend_link_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
) -> str:
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    if link.get("suspend"):
        return json.dumps(
            {"message": "Link is already suspended", "link": link_info(topology, link)}, indent=2
        )
    try:
        updated = await gns3.suspend_link(project_id or "", link["link_id"])
    except Exception as e:
        return _error("Failed to suspend the link", e, link_id=link["link_id"])
    return json.dumps(
        {
            "message": "Link suspended: it stays in the topology but carries no traffic",
            "link": link_info(topology, updated),
        },
        indent=2,
    )


async def resume_link_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
) -> str:
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    if not link.get("suspend"):
        return json.dumps(
            {"message": "Link is not suspended", "link": link_info(topology, link)}, indent=2
        )
    try:
        updated = await gns3.resume_link(project_id or "", link["link_id"])
    except Exception as e:
        return _error("Failed to resume the link", e, link_id=link["link_id"])
    return json.dumps(_changed_link(topology, link, updated, "Link resumed"), indent=2)


async def capture_start_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
    options: dict[str, Any] | None,
) -> str:
    opts = dict(options or {})
    unknown = sorted(set(opts) - CAPTURE_START_OPTIONS)
    if unknown:
        return _error(
            f"Unknown capture_start options: {', '.join(unknown)}",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Options: " + ", ".join(sorted(CAPTURE_START_OPTIONS)),
        )
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    if link.get("capturing"):
        return json.dumps(
            {"message": "Link is already capturing", "link": link_info(topology, link)}, indent=2
        )
    try:
        updated = await gns3.start_capture(
            project_id or "",
            link["link_id"],
            capture_file_name=opts.get("capture_file_name"),
            data_link_type=opts.get("data_link_type", "DLT_EN10MB"),
        )
    except Exception as e:
        suggested = (
            "GNS3 captures only while a node on the link runs: start one first"
            if _status(e) == 409
            else None
        )
        return _error(
            "Failed to start the capture", e, suggested=suggested, link_id=link["link_id"]
        )
    return json.dumps(
        {
            "message": "Capture started. Save it with capture_save before capture_stop (GNS3 "
            "streams a capture only while it runs); it ends when a node of the link stops",
            "link": link_info(topology, updated),
        },
        indent=2,
    )


async def capture_stop_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
) -> str:
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    if not link.get("capturing"):
        return json.dumps(
            {"message": "Link is not capturing", "link": link_info(topology, link)}, indent=2
        )
    try:
        await gns3.stop_capture(project_id or "", link["link_id"])
    except Exception as e:
        return _error("Failed to stop the capture", e, link_id=link["link_id"])
    stopped = {**link, "capturing": False}
    return json.dumps(
        {
            "message": "Capture stopped; the pcap stays on the GNS3 server at capture_file_path",
            "link": link_info(topology, stopped),
        },
        indent=2,
    )


def _capture_limits(opts: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """duration / idle / max_bytes for download_capture: (limits, None) or (_, error)"""
    limits: dict[str, Any] = {}
    for key, kind in (("duration", float), ("idle", float), ("max_bytes", int)):
        value = opts.get(key)
        if value is None:
            continue
        try:
            number = kind(value)
        except (TypeError, ValueError):
            return {}, f"{key} must be a number, got {value!r}"
        if number <= 0:
            return {}, f"{key} must be above 0, got {value!r}"
        limits[key] = number
    if "duration" not in limits and "idle" not in limits:
        limits["idle"] = DEFAULT_CAPTURE_IDLE
    return limits, None


async def capture_save_impl(
    gns3: "AsyncGNS3Client",
    project_id: str | None,
    link_id: str | None,
    node_a: str | None,
    node_b: str | None,
    file: str | None,
    options: dict[str, Any] | None,
    ctx: Any = None,
) -> str:
    """Save a running capture to a pcap file on the machine running gns3-mcp"""
    opts = dict(options or {})
    unknown = sorted(set(opts) - CAPTURE_SAVE_OPTIONS)
    if unknown:
        return _error(
            f"Unknown capture_save options: {', '.join(unknown)}",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="Options: " + ", ".join(sorted(CAPTURE_SAVE_OPTIONS)),
        )
    limits, bad = _capture_limits(opts)
    if bad:
        return _error(bad, code=ErrorCode.INVALID_PARAMETER.value)
    link, topology, error = await resolve_link(gns3, project_id, link_id, node_a, node_b)
    if error or link is None or topology is None:
        return error or ""
    if not link.get("capturing"):
        return _error(
            "The link is not capturing",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested="GNS3 streams a capture only while it runs: capture_start, let traffic "
            "pass, then capture_save (a capture also ends when a node of the link stops)",
            link_id=link["link_id"],
        )
    default_name = safe_file_name(link.get("capture_file_name") or f"{link['link_id']}.pcap")
    if not default_name.lower().endswith((".pcap", ".pcapng")):
        default_name += ".pcap"
    try:
        dest = resolve_local_path(file, default_name)
    except LocalPathError as e:
        return _error(str(e), code=ErrorCode.INVALID_PARAMETER.value)
    if dest.exists() and not opts.get("overwrite"):
        return _error(
            f"{dest} already exists",
            code=ErrorCode.INVALID_PARAMETER.value,
            suggested='Pass another file, or options={"overwrite": true} to replace it',
        )
    reporter = ProgressReporter(ctx, f"Saving capture {link['link_id']}")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        saved = await gns3.download_capture(
            project_id or "", link["link_id"], dest, progress=reporter, **limits
        )
    except Exception as e:
        suggested = (
            "The capture stopped before it could be read: start it again and save it while it runs"
            if _status(e) == 409
            else None
        )
        return _error("Failed to save the capture", e, suggested=suggested, link_id=link["link_id"])
    finally:
        await reporter.flush()
    result: dict[str, Any] = {
        "message": "Capture saved",
        "file": str(saved.path),
        "size_bytes": saved.bytes,
        "packets": saved.packets,
        "ended": saved.ended,
        "ended_because": _ENDED.get(saved.ended, saved.ended),
        "limits": limits,
        "link": link_info(topology, link),
    }
    if saved.packets == 0:
        result["warnings"] = [
            "No packet yet: the file is empty (GNS3 writes the capture from the first packet)"
        ]
    elif saved.packets is None:
        result["warnings"] = ["The stream was not pcap; it was saved unchanged"]
    return json.dumps(result, indent=2)
