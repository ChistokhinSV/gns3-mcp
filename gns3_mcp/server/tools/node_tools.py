"""Node management tools for GNS3 MCP Server

Provides tools for listing, creating, modifying, and deleting GNS3 nodes.
"""

import asyncio
import json
import logging
import os
import time
from typing import TYPE_CHECKING, Any, Dict, List

from error_utils import (
    create_error_response,
    node_not_found_error,
    project_not_found_error,
    template_not_found_error,
    validation_error,
)
from fastmcp import Context
from gns3v3 import GNS3NodeCreateTimeout, GNS3NodePartiallyCreated
from gns3v3.nodes import (
    STATELESS_NODE_TYPES,
    add_node,
    find_unapplied_properties,
    is_node_pattern,
    parse_name_list,
    resolve_node_names,
    split_node_properties,
    switch_ports_mapping,
    wait_for_node_status,
)
from models import ErrorCode, NodeInfo, NodeSummary
from proxy_http import proxy_client

if TYPE_CHECKING:
    from interfaces import IAppContext, IGns3Client

logger = logging.getLogger(__name__)

# SSH Proxy API URL (defaults to GNS3 host IP)
_gns3_host = os.getenv("GNS3_HOST", "localhost")
SSH_PROXY_URL = os.getenv("SSH_PROXY_URL", f"http://{_gns3_host}:8022")


# v0.40.0: Wildcard and bulk operations support


class BatchOperationResult:
    """Track results of batch operations with per-item success/failure/skip tracking.

    Used for bulk node operations to provide detailed feedback on each item.
    """

    def __init__(self, operation_name: str):
        self.operation_name = operation_name
        self.succeeded: List[Dict[str, Any]] = []
        self.failed: List[Dict[str, Any]] = []
        self.skipped: List[Dict[str, Any]] = []
        self.warnings: List[str] = []
        self.start_time = time.time()

    def add_success(self, item: str, details: Dict | None = None):
        """Record successful operation on item."""
        self.succeeded.append({"item": item, "details": details or {}})

    def add_failure(self, item: str, error: str, suggestion: str | None = None):
        """Record failed operation on item."""
        self.failed.append(
            {
                "item": item,
                "error": error,
                "suggestion": suggestion or "Check item configuration and try again",
            }
        )

    def add_skip(self, item: str, reason: str):
        """Record skipped item."""
        self.skipped.append({"item": item, "reason": reason})

    def add_warning(self, warning: str):
        """Add warning message."""
        self.warnings.append(warning)

    def to_json(self) -> str:
        """Convert to JSON string with summary and details."""
        elapsed = time.time() - self.start_time
        total = len(self.succeeded) + len(self.failed) + len(self.skipped)

        # Determine overall status
        if not self.failed and not self.skipped:
            status = "success"
        elif self.succeeded and self.failed:
            status = "partial_success"
        elif not self.succeeded and self.failed:
            status = "failure"
        else:
            status = "success"  # Only skipped items

        return json.dumps(
            {
                "operation": self.operation_name,
                "status": status,
                "summary": {
                    "total_items": total,
                    "succeeded": len(self.succeeded),
                    "failed": len(self.failed),
                    "skipped": len(self.skipped),
                    "elapsed_seconds": round(elapsed, 2),
                },
                "succeeded_items": self.succeeded,
                "failed_items": self.failed,
                "skipped_items": self.skipped,
                "warnings": self.warnings,
            },
            indent=2,
        )


async def list_nodes_impl(app: "IAppContext") -> str:
    """List all nodes in the current project with basic info (lightweight)

    Returns only essential node information to avoid large outputs.
    Use get_node_details() to retrieve full information for specific nodes.

    Returns:
        JSON array of NodeSummary objects
    """
    try:
        # Get nodes directly from API
        nodes = await app.gns3.get_nodes(app.current_project_id)

        # Convert to NodeSummary models (lightweight)
        node_summaries = []
        for n in nodes:
            node_summaries.append(
                NodeSummary(
                    node_id=n["node_id"],
                    name=n["name"],
                    node_type=n["node_type"],
                    status=n["status"],
                    console_type=n["console_type"],
                    console=n.get("console"),
                )
            )

        return json.dumps([n.model_dump() for n in node_summaries], indent=2)

    except Exception as e:
        return create_error_response(
            error="Failed to list nodes",
            error_code=ErrorCode.GNS3_API_ERROR.value,
            details=str(e),
            suggested_action="Check that GNS3 server is running and a project is currently open",
            context={"project_id": app.current_project_id, "exception": str(e)},
        )


async def get_node_details_impl(app: "IAppContext", node_name: str) -> str:
    """Get detailed information about a specific node

    Args:
        node_name: Name of the node

    Returns:
        JSON with NodeInfo object
    """
    try:
        # Get nodes directly from API
        nodes = await app.gns3.get_nodes(app.current_project_id)

        node = next((n for n in nodes if n["name"] == node_name), None)

        if not node:
            available_nodes = [n["name"] for n in nodes]
            return node_not_found_error(
                node_name=node_name,
                project_id=app.current_project_id,
                available_nodes=available_nodes,
            )

        # Extract hardware properties from nested 'properties' object
        props = node.get("properties", {})

        # Convert to NodeInfo model
        node_info = NodeInfo(
            node_id=node["node_id"],
            name=node["name"],
            node_type=node["node_type"],
            status=node["status"],
            console_type=node["console_type"],
            console=node.get("console"),
            console_host=node.get("console_host"),
            compute_id=node.get("compute_id", "local"),
            x=node.get("x", 0),
            y=node.get("y", 0),
            z=node.get("z", 0),
            locked=node.get("locked", False),
            ports=node.get("ports"),
            label=node.get("label"),
            symbol=node.get("symbol"),
            # Hardware properties
            ram=props.get("ram"),
            cpus=props.get("cpus"),
            adapters=props.get("adapters"),
            hdd_disk_image=props.get("hdd_disk_image"),
            hda_disk_image=props.get("hda_disk_image"),
            hdb_disk_image=props.get("hdb_disk_image"),
            cdrom_image=props.get("cdrom_image"),
            options=props.get("options"),
        )

        return json.dumps(node_info.model_dump(), indent=2)

    except Exception as e:
        return create_error_response(
            error=f"Failed to get details for node '{node_name}'",
            error_code=ErrorCode.GNS3_API_ERROR.value,
            details=str(e),
            suggested_action="Verify the node exists and GNS3 server is accessible",
            context={
                "node_name": node_name,
                "project_id": app.current_project_id,
                "exception": str(e),
            },
        )


def _http_error_detail(e: BaseException) -> str:
    """Return the GNS3 API error message from an HTTP error, else str(e)"""
    response = getattr(e, "response", None)
    if response is not None:
        try:
            data = response.json()
            if isinstance(data, dict) and data.get("message"):
                return str(data["message"])
        except Exception:
            pass
    return str(e) or type(e).__name__


async def _set_single_node_impl(
    gns3: "IGns3Client",
    current_project_id: str,
    node: Dict[str, Any],
    action: str | None = None,
    x: int | None = None,
    y: int | None = None,
    z: int | None = None,
    locked: bool | None = None,
    ports: int | None = None,
    name: str | None = None,
    ram: int | None = None,
    cpus: int | None = None,
    hdd_disk_image: str | None = None,
    adapters: int | None = None,
    console_type: str | None = None,
    ctx: Context | None = None,
    properties: Dict[str, Any] | None = None,
) -> List[str]:
    """Perform set_node operation on a single node.

    Internal helper function extracted from set_node_impl to support bulk operations.

    Args:
        properties: Raw GNS3 node properties (e.g. hda_disk_image, cdrom_image, options).
            NodeUpdate top-level fields are sent top-level, the rest nested under
            "properties". Explicit params win on conflict. Values are read back and
            any that did not stick are reported as a warning.

    Returns:
        List of result messages (not JSON)

    Raises:
        Exception on failures (caught by caller)
    """
    node_name = node["name"]
    node_id = node["node_id"]
    node_status = node.get("status", "unknown")
    node_type = node.get("node_type", "")
    results = []

    # Validate stopped state for properties that require it
    requires_stopped = []
    if name is not None:
        # Stateless devices don't need to be stopped for renaming
        if node_type not in STATELESS_NODE_TYPES:
            requires_stopped.append("name")

    if requires_stopped and node_status != "stopped":
        raise ValueError(f"Node must be stopped to change: {', '.join(requires_stopped)}")

    # Handle property updates
    raw_top, raw_nested = split_node_properties(properties or {})
    update_payload: Dict[str, Any] = dict(raw_top)
    hardware_props: Dict[str, Any] = {}

    # Top-level properties
    if x is not None:
        update_payload["x"] = x
    if y is not None:
        update_payload["y"] = y
    if z is not None:
        update_payload["z"] = z
    if locked is not None:
        update_payload["locked"] = locked
    if name is not None:
        update_payload["name"] = name

    # Node types that use nested 'properties' object in the GNS3 API
    PROPERTIES_NESTED_TYPES = {"qemu", "iou", "docker", "dynamips"}

    # Hardware properties
    if ram is not None:
        hardware_props["ram"] = ram
    if cpus is not None:
        hardware_props["cpus"] = cpus
    if hdd_disk_image is not None:
        hardware_props["hdd_disk_image"] = hdd_disk_image
    if adapters is not None:
        # IOU uses ethernet_adapters/serial_adapters instead of generic adapters
        if node_type == "iou":
            hardware_props["ethernet_adapters"] = adapters
        else:
            hardware_props["adapters"] = adapters
    if console_type is not None:
        # Top-level NodeUpdate field for every node type; nested it was silently dropped
        update_payload["console_type"] = console_type

    # Special handling for ethernet switches
    ports_mapping = None
    if ports is not None:
        if node["node_type"] == "ethernet_switch":
            # Keep settings of existing ports (VLAN, type, name); only add/remove ports
            ports_mapping = switch_ports_mapping(node, ports)
        else:
            results.append("Warning: Port configuration only supported for ethernet switches")

    # Wrap hardware properties in 'properties' for node types that use nested structure
    nested_props = dict(raw_nested)
    if hardware_props and node_type in PROPERTIES_NESTED_TYPES:
        nested_props.update(hardware_props)
    elif hardware_props:
        update_payload.update(hardware_props)
    if ports_mapping is not None:
        # ports_mapping is a switch property; sent top-level it was silently dropped
        nested_props["ports_mapping"] = ports_mapping
    if nested_props:
        update_payload["properties"] = nested_props

    if update_payload:
        updated_node = await gns3.update_node(current_project_id, node_id, update_payload)

        # Verify what goes through 'properties', console_type and the raw passthrough;
        # flattened legacy fields (non-nested node types) are not echoed back the same way
        updated_node = updated_node if isinstance(updated_node, dict) else {}
        verify_top = {k: update_payload[k] for k in raw_top}
        if console_type is not None:
            verify_top["console_type"] = console_type
        unapplied = find_unapplied_properties(
            verify_top,
            {k: v for k, v in nested_props.items() if k != "ports_mapping"},
            updated_node,
        )
        if ports_mapping is not None:
            # GNS3 may add defaults (e.g. ethertype) to entries, so compare the count only
            actual = (updated_node.get("properties") or {}).get("ports_mapping") or []
            if len(actual) != ports:
                unapplied["ports"] = {"requested": ports, "actual": len(actual)}

        # Build change summary
        changes = []
        if name is not None:
            changes.append(f"name={name}")
        if x is not None or y is not None or z is not None:
            pos_parts = []
            if x is not None:
                pos_parts.append(f"x={x}")
            if y is not None:
                pos_parts.append(f"y={y}")
            if z is not None:
                pos_parts.append(f"z={z}")
            changes.append(", ".join(pos_parts))
        if locked is not None:
            changes.append(f"locked={locked}")
        if console_type is not None:
            changes.append(f"console_type={console_type}")
        for k, v in {**raw_top, **raw_nested, **hardware_props}.items():
            if k != "ports_mapping":
                changes.append(f"{k}={v}")
        if ports_mapping is not None:
            changes.append(f"ports={ports}")

        results.append(f"Updated: {', '.join(changes)}")
        if unapplied:
            results.append(f"Warning: not applied by GNS3: {json.dumps(unapplied, default=str)}")

    # Handle action
    if action:
        action_lower = action.lower()

        if action_lower == "start":
            await gns3.start_node(current_project_id, node_id)

            # Poll for startup completion with progress notifications (v0.39.0)
            async def report(attempt: int, attempts: int) -> None:
                if ctx:
                    await ctx.report_progress(
                        progress=attempt - 1,
                        total=attempts,
                        message=f"Starting {node_name}... (step {attempt}/{attempts})",
                    )

            max_steps = 12
            checks = await wait_for_node_status(
                gns3,
                current_project_id,
                node_id,
                "started",
                attempts=max_steps,
                interval=5,
                on_poll=report,
            )
            if checks:
                if ctx:
                    await ctx.report_progress(
                        progress=max_steps,
                        total=max_steps,
                        message=f"{node_name} started successfully",
                    )
                results.append(f"Started (ready after {checks * 5}s)")
            else:
                results.append("Started (startup in progress)")

        elif action_lower == "stop":
            await gns3.stop_node(current_project_id, node_id)
            results.append("Stopped")

        elif action_lower == "suspend":
            await gns3.suspend_node(current_project_id, node_id)
            results.append("Suspended")

        elif action_lower == "reload":
            await gns3.reload_node(current_project_id, node_id)
            results.append("Reloaded")

        elif action_lower == "restart":
            await gns3.stop_node(current_project_id, node_id)
            results.append("Stopped")

            # Wait for stop confirmation (checks at 0, 5, 10 and 15 s)
            stopped = await wait_for_node_status(
                gns3, current_project_id, node_id, "stopped", attempts=4, interval=5
            )
            if not stopped:
                results.append("Warning: Node may not have stopped completely")

            await gns3.start_node(current_project_id, node_id)
            results.append("Started")

        else:
            raise ValueError(
                f"Invalid action '{action}'. Valid: start, stop, suspend, reload, restart"
            )

    return results


async def set_node_impl(
    gns3: "IGns3Client",
    current_project_id: str,
    node_name: str,
    action: str | None = None,
    x: int | None = None,
    y: int | None = None,
    z: int | None = None,
    locked: bool | None = None,
    ports: int | None = None,
    name: str | None = None,
    ram: int | None = None,
    cpus: int | None = None,
    hdd_disk_image: str | None = None,
    adapters: int | None = None,
    console_type: str | None = None,
    ctx: Context | None = None,
    parallel: bool = True,
    properties: Dict[str, Any] | None = None,
) -> str:
    """Configure node properties and/or control node state.

    v0.40.0: Enhanced with wildcard and bulk operation support.

    Wildcard Patterns:
    - Single node: "Router1"
    - All nodes: "*"
    - Prefix match: "Router*" (matches Router1, Router2, RouterCore)
    - Suffix match: "*-Core" (matches Router-Core, Switch-Core)
    - Character class: "R[123]" (matches R1, R2, R3)
    - JSON array: '["Router1", "Router2", "Switch1"]'

    Validation Rules:
    - name parameter requires node to be stopped (except for stateless devices)
    - Stateless devices can be renamed while running: ethernet_switch, ethernet_hub,
      atm_switch, frame_relay_switch, cloud, nat
    - Hardware properties (ram, cpus, hdd_disk_image, adapters) apply to QEMU/IOU/Docker/Dynamips nodes
    - Other properties (hda/hdb disk, cdrom_image, options, ...) go through `properties`
    - For IOU nodes, 'adapters' maps to 'ethernet_adapters' automatically
    - ports parameter applies to ethernet_switch nodes only
    - action values: start, stop, suspend, reload, restart
    - restart action: stops node (with retry logic), waits for confirmed stop, then starts

    Args:
        node_name: Node name, wildcard pattern, or JSON array of names
        action: Action to perform (start/stop/suspend/reload/restart)
        x: X coordinate (top-left corner of node icon)
        y: Y coordinate (top-left corner of node icon)
        z: Z-order (layer) for overlapping nodes
        locked: Lock node position (prevents accidental moves in GUI)
        ports: Number of ports (ethernet_switch nodes only)
        name: New name for the node (requires stop for QEMU/Docker)
        ram: RAM in MB (QEMU/IOU nodes)
        cpus: Number of CPUs (QEMU nodes)
        hdd_disk_image: FOURTH disk image, QEMU 'hdd' slot (boot disk is hda_disk_image)
        adapters: Network adapters count (QEMU: adapters, IOU: ethernet_adapters)
        console_type: Console type - telnet, vnc, spice, etc.
        parallel: Execute operations concurrently (default: True for start/stop actions)
        properties: Raw GNS3 node properties (v0.55.0), e.g. hda_disk_image, cdrom_image,
            options, adapter_type, mac_address. Unapplied keys are reported as a warning.

    Returns:
        For single node: Status message (backward compatible)
        For multiple nodes: BatchOperationResult JSON with per-node results
    """
    if not current_project_id:
        return project_not_found_error()

    # Get all nodes
    nodes = await gns3.get_nodes(current_project_id)

    # Resolve node names
    resolved_names = resolve_node_names(node_name, nodes)

    # Handle no matches
    if not resolved_names:
        available_nodes = [n["name"] for n in nodes]
        return node_not_found_error(
            node_name=node_name, project_id=current_project_id, available_nodes=available_nodes
        )

    # Single node - backward compatible response
    if len(resolved_names) == 1 and not ("*" in node_name or "[" in node_name):
        node = next((n for n in nodes if n["name"] == resolved_names[0]), None)
        if not node:
            return node_not_found_error(
                node_name=resolved_names[0],
                project_id=current_project_id,
                available_nodes=[n["name"] for n in nodes],
            )

        try:
            results = await _set_single_node_impl(
                gns3,
                current_project_id,
                node,
                action,
                x,
                y,
                z,
                locked,
                ports,
                name,
                ram,
                cpus,
                hdd_disk_image,
                adapters,
                console_type,
                ctx,
                properties=properties,
            )

            if not results:
                return json.dumps({"message": f"No changes made to {resolved_names[0]}"}, indent=2)

            return json.dumps(
                {"message": "Node updated successfully", "changes": results}, indent=2
            )

        except ValueError as e:
            return validation_error(message=str(e), parameter="node_state")
        except Exception as e:
            return create_error_response(
                error=f"Failed to update node '{resolved_names[0]}'",
                error_code=ErrorCode.OPERATION_FAILED.value,
                details=_http_error_detail(e),
                suggested_action="Check node state and GNS3 server logs",
                context={"node_name": resolved_names[0], "exception": str(e)},
            )

    # Multiple nodes - bulk operation with BatchOperationResult
    result = BatchOperationResult(f"set_node_properties ({action or 'update'})")

    # Filter nodes to process
    nodes_to_process = [n for n in nodes if n["name"] in resolved_names]

    # Determine if parallel execution makes sense
    use_parallel = parallel and action and action.lower() in ["start", "stop", "suspend"]

    if use_parallel:
        # Parallel execution
        tasks = []
        for node in nodes_to_process:
            tasks.append(
                _set_single_node_impl(
                    gns3,
                    current_project_id,
                    node,
                    action,
                    x,
                    y,
                    z,
                    locked,
                    ports,
                    name,
                    ram,
                    cpus,
                    hdd_disk_image,
                    adapters,
                    console_type,
                    None,  # No ctx for parallel
                    properties=properties,
                )
            )

        results_list = await asyncio.gather(*tasks, return_exceptions=True)

        for node, res in zip(nodes_to_process, results_list, strict=True):
            if isinstance(res, Exception):
                result.add_failure(
                    node["name"],
                    _http_error_detail(res),
                    suggestion="Check node state and permissions",
                )
            else:
                result.add_success(node["name"], {"changes": res})
    else:
        # Sequential execution
        for node in nodes_to_process:
            try:
                node_results = await _set_single_node_impl(
                    gns3,
                    current_project_id,
                    node,
                    action,
                    x,
                    y,
                    z,
                    locked,
                    ports,
                    name,
                    ram,
                    cpus,
                    hdd_disk_image,
                    adapters,
                    console_type,
                    ctx,
                    properties=properties,
                )
                result.add_success(node["name"], {"changes": node_results})
            except ValueError as e:
                result.add_failure(node["name"], str(e), suggestion="Check validation requirements")
            except Exception as e:
                result.add_failure(
                    node["name"], _http_error_detail(e), suggestion="Check GNS3 server logs"
                )

    return result.to_json()


# GM-98: the first time a template is used GNS3 reads (and checksums) its disk images; with
# multi-GB images the create request takes minutes and blocks the server meanwhile.
DEFAULT_NODE_CREATE_TIMEOUT = 180.0  # env GNS3_NODE_CREATE_TIMEOUT
DEFAULT_NODE_CREATE_RECOVERY_WAIT = 60.0  # env GNS3_NODE_CREATE_RECOVERY_WAIT
_LATE_NODE_POLL_INTERVAL = 5.0


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def _late_create_error(
    e: BaseException,
    template_name: str,
    node_name: str | None,
    x: int,
    y: int,
    late: List[Dict[str, Any]],
    waited: float,
) -> str:
    """Create timed out and no single new node turned up"""
    set_args = f"name='{node_name}', x={x}, y={y}" if node_name else f"x={x}, y={y}"
    if late:
        error = (
            f"Creating a node from '{template_name}' timed out and {len(late)} new nodes "
            "from that template appeared; cannot tell which one belongs to this request"
        )
        action = (
            "Check node(action='list'), delete extra nodes, then name and place the one you keep "
            f"with node(action='set', node_name='<node>', {set_args})"
        )
    else:
        error = f"GNS3 has not finished creating the node from '{template_name}'"
        action = (
            "Do not call create again: GNS3 is most likely still working (reading large disk "
            "images on first use) and a second create adds a second node. Wait a few minutes, "
            "check node(action='list'), then name and place the new node with "
            f"node(action='set', node_name='<new node>', {set_args})"
        )
    return create_error_response(
        error=error,
        error_code=ErrorCode.TIMEOUT.value,
        details=_http_error_detail(e),
        suggested_action=action,
        context={
            "template_name": template_name,
            "node_name": node_name,
            "x": x,
            "y": y,
            "waited_after_timeout_seconds": waited,
            "new_nodes": [n.get("name") for n in late],
        },
    )


def _late_warnings(late: bool, create_timeout: float) -> List[str]:
    """Warning for a node that GNS3 created after the create request timed out"""
    if not late:
        return []
    return [
        f"GNS3 took longer than {create_timeout:g}s to create the node (busy, e.g. "
        "reading large disk images on first use of the template); the node appeared "
        "afterwards and was named and placed as requested"
    ]


async def create_node_impl(
    gns3: "IGns3Client",
    current_project_id: str,
    template_name: str,
    x: int,
    y: int,
    node_name: str | None = None,
    compute_id: str = "local",
    properties: Dict[str, Any] | None = None,
) -> str:
    """Create a new node from a template

    Args:
        template_name: Name of the template to use
        x: X coordinate position (top-left corner of node icon)
        y: Y coordinate position (top-left corner of node icon)
        node_name: Optional custom name for the node
        compute_id: Compute ID (default: "local")
        properties: Optional dict to override template properties. The template
            endpoint ignores overrides, so they are applied with a follow-up
            PUT /nodes/{id} and read back; keys that did not stick are listed in
            'unapplied_properties' (GM-86).

    Note: Coordinates represent the top-left corner of the node icon.
    Icon sizes are PNG: 78×78, SVG/internal: 58×58.

    Returns:
        JSON with created NodeInfo
    """
    try:
        templates = await gns3.get_templates()
        template = next((t for t in templates if t["name"] == template_name), None)

        if not template:
            available_templates = [t["name"] for t in templates]
            return template_not_found_error(
                template_name=template_name, available_templates=available_templates
            )

        # gns3v3.nodes.add_node: create, then name/place the node and apply properties with
        # follow-up PUTs (the template endpoint ignores them, GM-86), and find the node by
        # polling when GNS3 is too busy to answer the create in time (GM-98)
        create_timeout = _env_seconds("GNS3_NODE_CREATE_TIMEOUT", DEFAULT_NODE_CREATE_TIMEOUT)
        wait = _env_seconds("GNS3_NODE_CREATE_RECOVERY_WAIT", DEFAULT_NODE_CREATE_RECOVERY_WAIT)
        try:
            created = await add_node(
                gns3,
                current_project_id,
                template["template_id"],
                x=x,
                y=y,
                name=node_name,
                compute_id=compute_id,
                properties=properties,
                timeout=create_timeout,
                recovery_wait=wait,
                poll_interval=_LATE_NODE_POLL_INTERVAL,
            )
        except GNS3NodeCreateTimeout as e:
            return _late_create_error(
                e.__cause__ or e, template_name, node_name, x, y, e.new_nodes, e.waited
            )
        except GNS3NodePartiallyCreated as e:
            node = e.node
            if e.step == "name_position":
                return create_error_response(
                    error=f"Node '{node.get('name')}' created, but name/position were not applied",
                    error_code=ErrorCode.OPERATION_FAILED.value,
                    details=_http_error_detail(e.__cause__ or e),
                    suggested_action=(
                        f"Retry with node(action='set', node_name='{node.get('name')}', ...)"
                    ),
                    context={
                        "node_id": node.get("node_id"),
                        "node_name": node.get("name"),
                        "not_applied": e.not_applied,
                        "warnings": _late_warnings(e.late, create_timeout),
                    },
                )
            return create_error_response(
                error=f"Node '{node.get('name')}' created, but properties were not applied",
                error_code=ErrorCode.OPERATION_FAILED.value,
                details=_http_error_detail(e.__cause__ or e),
                suggested_action=(
                    "Fix the values and retry with node(action='set', properties=...), "
                    "or delete the node"
                ),
                context={
                    "node_id": node.get("node_id"),
                    "node_name": node.get("name"),
                    "properties": e.not_applied,
                },
            )
        result, unapplied = created.node, created.unapplied
        warnings = _late_warnings(created.late, create_timeout)

        # Convert to NodeSummary for clean output
        node_summary = NodeSummary(
            project_id=current_project_id,
            node_id=result["node_id"],
            name=result["name"],
            node_type=result["node_type"],
            status=result.get("status", "stopped"),
            console_type=result.get("console_type"),
            console=result.get("console"),
        )

        response: Dict[str, Any] = {
            "message": "Node created successfully",
            "node": node_summary.model_dump(),
        }
        if properties:
            response["applied_properties"] = [k for k in properties if k not in unapplied]
        if warnings:
            response["warnings"] = warnings
        if unapplied:
            response["message"] = "Node created, but some properties were not applied"
            response["unapplied_properties"] = unapplied
            response["warning"] = (
                "GNS3 ignored or changed these values; check names against the node type "
                "(query_resource nodes://{project_id}/{node_id})"
            )
        return json.dumps(response, indent=2, default=str)

    except Exception as e:
        return create_error_response(
            error=f"Failed to create node from template '{template_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=_http_error_detail(e),
            suggested_action="Verify template exists, GNS3 server is accessible, and position coordinates are valid",
            context={
                "template_name": template_name,
                "x": x,
                "y": y,
                "node_name": node_name,
                "exception": type(e).__name__,
            },
        )


async def _cleanup_ssh_sessions_for_node(ssh_proxy_mapping: Dict[str, str], node_name: str) -> None:
    """Clean up SSH sessions for a node on all registered proxies (v0.34.0)

    Called automatically when a node is deleted. Attempts to disconnect SSH sessions
    on all proxies (host + lab proxies) and cleans up proxy mappings.

    Args:
        ssh_proxy_mapping: SSH proxy node mapping
        node_name: Name of the deleted node

    Note:
        Errors are logged but not raised - session cleanup should not block node deletion.
    """
    async with proxy_client(timeout=10.0) as client:
        try:
            # Get all registered proxies
            all_proxies = []

            # Always add host proxy
            all_proxies.append({"proxy_id": "host", "url": SSH_PROXY_URL})

            # Try to get lab proxies from registry
            try:
                response = await client.get(f"{SSH_PROXY_URL}/proxy/registry")
                if response.status_code == 200:
                    data = response.json()
                    lab_proxies = data.get("proxies", [])
                    all_proxies.extend(lab_proxies)
            except Exception as e:
                logger.debug(f"Could not fetch lab proxies: {e}")

            # Try to delete SSH session on each proxy
            for proxy in all_proxies:
                proxy_url = proxy.get("url")
                if not proxy_url:
                    continue

                try:
                    response = await client.delete(
                        f"{proxy_url}/ssh/session/{node_name}", timeout=5.0
                    )
                    if response.status_code in (200, 404):
                        logger.debug(
                            f"Cleaned up SSH session for {node_name} on proxy {proxy.get('proxy_id')}"
                        )
                except Exception as e:
                    # Log but don't fail - session cleanup is best-effort
                    logger.debug(
                        f"Could not clean up SSH session for {node_name} on proxy {proxy.get('proxy_id')}: {e}"
                    )

            # Clean up proxy mapping
            ssh_proxy_mapping.pop(node_name, None)

        except Exception as e:
            # Log but don't raise - session cleanup should not block node deletion
            logger.warning(f"SSH session cleanup failed for node {node_name}: {e}")


async def delete_node_impl(
    gns3: "IGns3Client",
    current_project_id: str,
    ssh_proxy_mapping: Dict[str, str],
    node_name: str,
    confirm: bool = False,
) -> str:
    """Delete one or more nodes from the current project

    node_name is resolved like in set_node_impl: exact name, wildcard pattern or JSON array.
    A pattern can match more than the caller expects (GM-100), so pattern deletes only list
    the matches unless confirm=True. Exact names and JSON arrays name every node explicitly
    and delete at once. Also cleans up SSH sessions on all registered proxies.

    Returns:
        Exact name: JSON confirmation message
        Pattern without confirm: JSON preview with matched_nodes, nothing deleted
        Pattern with confirm / JSON array: BatchOperationResult JSON
    """
    try:
        nodes = await gns3.get_nodes(current_project_id)
    except Exception as e:
        return create_error_response(
            error=f"Failed to delete node '{node_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=_http_error_detail(e),
            suggested_action="Check GNS3 server is accessible",
            context={"node_name": node_name, "project_id": current_project_id},
        )

    requested = parse_name_list(node_name)
    is_pattern = is_node_pattern(node_name)
    # dict.fromkeys: drop duplicates ('["R1","R1"]' would fail on the second delete)
    resolved = list(dict.fromkeys(resolve_node_names(node_name, nodes)))

    if not resolved:
        return node_not_found_error(
            node_name=node_name,
            project_id=current_project_id,
            available_nodes=[n["name"] for n in nodes],
        )

    if requested is None and not is_pattern:
        return await _delete_single_node(
            gns3, current_project_id, ssh_proxy_mapping, nodes, node_name
        )

    if is_pattern and not confirm:
        return json.dumps(
            {
                "dry_run": True,
                "pattern": node_name,
                "matched_nodes": resolved,
                "message": (
                    f"Pattern '{node_name}' matches {len(resolved)} node(s); nothing deleted. "
                    "Repeat with confirm=True to delete them all, or pass the names to delete "
                    "as a JSON array."
                ),
            },
            indent=2,
        )

    result = BatchOperationResult("delete_node")
    by_name = {n["name"]: n for n in nodes}

    if requested is not None:
        for name in dict.fromkeys(str(r) for r in requested):
            if name not in by_name:
                result.add_skip(name, "not found in project")

    for name in resolved:
        try:
            await gns3.delete_node(current_project_id, by_name[name]["node_id"])
        except Exception as e:
            result.add_failure(name, _http_error_detail(e), suggestion="Check GNS3 server logs")
            continue
        await _cleanup_ssh_sessions_for_node(ssh_proxy_mapping, name)
        result.add_success(name)

    return result.to_json()


async def _delete_single_node(
    gns3: "IGns3Client",
    current_project_id: str,
    ssh_proxy_mapping: Dict[str, str],
    nodes: List[Dict[str, Any]],
    node_name: str,
) -> str:
    node = next(n for n in nodes if n["name"] == node_name)
    try:
        await gns3.delete_node(current_project_id, node["node_id"])
    except Exception as e:
        return create_error_response(
            error=f"Failed to delete node '{node_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=_http_error_detail(e),
            suggested_action="Check the node state and GNS3 server logs",
            context={"node_name": node_name, "project_id": current_project_id},
        )

    # Clean up SSH sessions on all registered proxies (v0.34.0)
    await _cleanup_ssh_sessions_for_node(ssh_proxy_mapping, node_name)

    return json.dumps({"message": f"Node '{node_name}' deleted successfully"}, indent=2)


async def get_node_file_impl(
    gns3: "IGns3Client", current_project_id: str, node_name: str, file_path: str
) -> str:
    """Read file from Docker node filesystem

    Args:
        gns3: GNS3 API client
        current_project_id: Current project ID
        node_name: Name of the node
        file_path: Path relative to container root (e.g., 'etc/network/interfaces')

    Returns:
        JSON with file contents
    """
    if not current_project_id:
        return project_not_found_error()

    try:
        nodes = await gns3.get_nodes(current_project_id)
        node = next((n for n in nodes if n["name"] == node_name), None)

        if not node:
            available_nodes = [n["name"] for n in nodes]
            return node_not_found_error(
                node_name=node_name,
                project_id=current_project_id,
                available_nodes=available_nodes,
            )

        # Validate node type
        if node["node_type"] not in ("docker", "vpcs"):
            return create_error_response(
                error="File operations only supported for Docker and VPCS nodes",
                error_code=ErrorCode.OPERATION_FAILED.value,
                details=f"Node '{node_name}' is type '{node['node_type']}', expected 'docker' or 'vpcs'",
                suggested_action="Only Docker and VPCS nodes support file read/write operations",
                context={
                    "node_name": node_name,
                    "node_type": node["node_type"],
                    "supported_types": ["docker", "vpcs"],
                },
            )

        content = await gns3.get_node_file(current_project_id, node["node_id"], file_path)

        return json.dumps(
            {"node_name": node_name, "file_path": file_path, "content": content}, indent=2
        )

    except Exception as e:
        return create_error_response(
            error=f"Failed to read file '{file_path}' from node '{node_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=str(e),
            suggested_action="Check that the file path is correct and the node is a Docker container",
            context={"node_name": node_name, "file_path": file_path, "exception": str(e)},
        )


async def write_node_file_impl(
    gns3: "IGns3Client",
    current_project_id: str,
    node_name: str,
    file_path: str,
    content: str,
) -> str:
    """Write file to Docker node filesystem

    Note: File changes do NOT automatically restart the node or apply configuration.
    For network configuration, use configure_node_network() which handles the full workflow.

    Args:
        node_name: Name of the node
        file_path: Path relative to container root (e.g., 'etc/network/interfaces')
        content: File contents to write

    Returns:
        JSON confirmation message
    """
    if not current_project_id:
        return project_not_found_error()

    try:
        nodes = await gns3.get_nodes(current_project_id)
        node = next((n for n in nodes if n["name"] == node_name), None)

        if not node:
            available_nodes = [n["name"] for n in nodes]
            return node_not_found_error(
                node_name=node_name,
                project_id=current_project_id,
                available_nodes=available_nodes,
            )

        # Validate node type
        if node["node_type"] not in ("docker", "vpcs"):
            return create_error_response(
                error="File operations only supported for Docker and VPCS nodes",
                error_code=ErrorCode.OPERATION_FAILED.value,
                details=f"Node '{node_name}' is type '{node['node_type']}', expected 'docker' or 'vpcs'",
                suggested_action="Only Docker and VPCS nodes support file read/write operations",
                context={
                    "node_name": node_name,
                    "node_type": node["node_type"],
                    "supported_types": ["docker", "vpcs"],
                },
            )

        await gns3.write_node_file(current_project_id, node["node_id"], file_path, content)

        return json.dumps(
            {
                "message": f"File '{file_path}' written successfully to node '{node_name}'",
                "node_name": node_name,
                "file_path": file_path,
                "note": "Node restart may be required for changes to take effect",
            },
            indent=2,
        )

    except Exception as e:
        return create_error_response(
            error=f"Failed to write file '{file_path}' to node '{node_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=str(e),
            suggested_action="Check that the file path is valid and the node is a Docker container",
            context={"node_name": node_name, "file_path": file_path, "exception": str(e)},
        )


async def configure_node_network_impl(
    gns3: "IGns3Client",
    current_project_id: str,
    node_name: str,
    interfaces: list[Dict[str, Any]],
) -> str:
    """Configure network interfaces on Docker node

    Generates /etc/network/interfaces file and restarts the node to apply configuration.
    Supports both static IP and DHCP configuration for multiple interfaces.

    Args:
        node_name: Name of the node
        interfaces: List of interface configurations, each with:
            - name: Interface name (eth0, eth1, etc.)
            - mode: "static" or "dhcp"
            - address: IP address (static mode only)
            - netmask: Network mask (static mode only)
            - gateway: Default gateway (static mode, optional)
            - dns: DNS server IP (optional, default: 8.8.8.8)

    Returns:
        JSON confirmation with configured interfaces
    """
    if not current_project_id:
        return project_not_found_error()

    try:
        from models import NetworkConfig, NetworkInterfaceDHCP, NetworkInterfaceStatic

        # Validate and parse interfaces
        parsed_interfaces = []
        for iface_dict in interfaces:
            if iface_dict.get("mode") == "static":
                parsed_interfaces.append(NetworkInterfaceStatic(**iface_dict))
            elif iface_dict.get("mode") == "dhcp":
                parsed_interfaces.append(NetworkInterfaceDHCP(**iface_dict))
            else:
                return validation_error(
                    field="interfaces[].mode",
                    message=f"Invalid mode '{iface_dict.get('mode')}', must be 'static' or 'dhcp'",
                )

        config = NetworkConfig(interfaces=parsed_interfaces)

        # Generate interfaces file content
        interfaces_content = config.to_debian_interfaces()

        # Get node
        nodes = await gns3.get_nodes(current_project_id)
        node = next((n for n in nodes if n["name"] == node_name), None)

        if not node:
            available_nodes = [n["name"] for n in nodes]
            return node_not_found_error(
                node_name=node_name,
                project_id=current_project_id,
                available_nodes=available_nodes,
            )

        # Validate node type
        if node["node_type"] not in ("docker", "vpcs"):
            return create_error_response(
                error=f"Network configuration only supported for Docker and VPCS nodes (not {node['node_type']})",
                error_code=ErrorCode.OPERATION_FAILED.value,
                details=f"Node '{node_name}' is type '{node['node_type']}', expected 'docker' or 'vpcs'. QEMU nodes don't support this tool - configure manually via console/SSH.",
                suggested_action="Use console tools or SSH to manually configure network on QEMU/other node types",
                context={
                    "node_name": node_name,
                    "node_type": node["node_type"],
                    "supported_types": ["docker", "vpcs"],
                },
            )

        # Write interfaces file
        await gns3.write_node_file(
            current_project_id, node["node_id"], "etc/network/interfaces", interfaces_content
        )

        # Restart node to apply configuration
        # Note: Using restart action which stops with retry logic then starts
        await gns3.stop_node(current_project_id, node["node_id"])

        # Wait for confirmed stop
        for _ in range(10):  # Try up to 10 times
            await asyncio.sleep(1)
            nodes = await gns3.get_nodes(current_project_id)
            node = next((n for n in nodes if n["node_id"] == node["node_id"]), None)
            if node and node["status"] == "stopped":
                break

        # Start node
        await gns3.start_node(current_project_id, node["node_id"])

        return json.dumps(
            {
                "message": f"Network configuration applied to node '{node_name}'",
                "node_name": node_name,
                "interfaces": [iface.model_dump() for iface in config.interfaces],
                "status": "Node restarted to apply configuration",
                "note": "Allow 10-15 seconds for node to complete startup and network configuration",
            },
            indent=2,
        )

    except Exception as e:
        return create_error_response(
            error=f"Failed to configure network on node '{node_name}'",
            error_code=ErrorCode.OPERATION_FAILED.value,
            details=str(e),
            suggested_action="Check interface configuration parameters and verify node is accessible",
            context={"node_name": node_name, "interfaces": interfaces, "exception": str(e)},
        )
