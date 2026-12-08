"""Nodes: name patterns, where node settings go, creating and waiting for nodes

GNS3 drops node settings it does not know without an error, and the template endpoint drops
everything except name and position. The functions here put each setting where GNS3 reads it,
read the node back and report what did not stick.

The async functions take the client as first argument; AsyncGNS3Client (and the blocking
GNS3Client) also offer them as methods: add_node, update_node_properties,
wait_for_node_status.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from .errors import GNS3NodeCreateTimeout, GNS3NodePartiallyCreated

if TYPE_CHECKING:
    from .client import AsyncGNS3Client

logger = logging.getLogger(__name__)

# Top-level fields of the GNS3 v3 NodeUpdate schema. Anything else is a setting of the node
# type and must go nested under "properties"; sent top-level, GNS3 ignores it.
NODE_UPDATE_TOP_LEVEL_FIELDS = frozenset(
    {
        "aux",
        "aux_type",
        "console",
        "console_auto_start",
        "console_type",
        "custom_adapters",
        "first_port_name",
        "label",
        "locked",
        "name",
        "port_name_format",
        "port_segment_size",
        "symbol",
        "x",
        "y",
        "z",
    }
)

# Built-in devices without a running OS: GNS3 renames them without a stop/start
STATELESS_NODE_TYPES = frozenset(
    {"ethernet_switch", "ethernet_hub", "atm_switch", "frame_relay_switch", "cloud", "nat"}
)

DEFAULT_CREATE_TIMEOUT = 180.0
DEFAULT_RECOVERY_WAIT = 60.0
DEFAULT_POLL_INTERVAL = 5.0


# ---- names and patterns ---------------------------------------------------------------------


def match_node_pattern(pattern: str, node_name: str) -> bool:
    """True if node_name matches a shell-style pattern, ignoring case

    "*" matches everything, "R*" / "*-Core" / "*Router*" match parts, "R[123]" a character
    class. A pattern without wildcards must match the whole name.
    """
    if pattern == "*":
        return True
    # Escape regex characters except * and [], then turn * into .*
    regex = re.escape(pattern).replace(r"\*", ".*").replace(r"\[", "[").replace(r"\]", "]")
    return bool(re.match(f"^{regex}$", node_name, re.IGNORECASE))


def parse_name_list(spec: str) -> list[Any] | None:
    """The names of a JSON array spec ('["R1","R2"]'), or None if spec is not one"""
    try:
        parsed = json.loads(spec)
    except (json.JSONDecodeError, TypeError):
        return None
    return parsed if isinstance(parsed, list) else None


def is_node_pattern(spec: str) -> bool:
    """True for a wildcard / character-class spec ('*', 'R*', 'R[123]'), not a JSON array"""
    return parse_name_list(spec) is None and ("*" in spec or "[" in spec)


def resolve_node_names(spec: str, nodes: list[dict[str, Any]]) -> list[str]:
    """Names of the nodes a spec selects, in node-list order for patterns

    spec: one exact name (case-sensitive), a pattern (see match_node_pattern) or a JSON
    array of names; names in the array that are not in `nodes` are left out.
    Returns [] when nothing matches.
    """
    names = parse_name_list(spec)
    if names is not None:
        existing = {n["name"] for n in nodes}
        return [name for name in names if name in existing]
    if "*" in spec or "[" in spec:
        return [n["name"] for n in nodes if match_node_pattern(spec, n["name"])]
    if any(n["name"] == spec for n in nodes):
        return [spec]
    return []


# ---- where node settings go -----------------------------------------------------------------


def split_node_properties(props: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split raw node settings into (top-level NodeUpdate fields, nested "properties")"""
    top = {k: v for k, v in props.items() if k in NODE_UPDATE_TOP_LEVEL_FIELDS}
    nested = {k: v for k, v in props.items() if k not in NODE_UPDATE_TOP_LEVEL_FIELDS}
    return top, nested


def node_type_properties(props: Mapping[str, Any], node_type: str | None) -> dict[str, Any]:
    """Rename generic settings to what the node type calls them (IOU: adapters -> ethernet_adapters)"""
    result = dict(props)
    if node_type == "iou" and "adapters" in result:
        result["ethernet_adapters"] = result.pop("adapters")
    return result


def node_update_payload(props: Mapping[str, Any]) -> dict[str, Any]:
    """PUT /nodes/{id} body for raw node settings: NodeUpdate fields top-level, the rest nested"""
    top, nested = split_node_properties(props)
    payload: dict[str, Any] = dict(top)
    if nested:
        payload["properties"] = nested
    return payload


def find_unapplied_properties(
    requested_top: Mapping[str, Any],
    requested_nested: Mapping[str, Any],
    node: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Requested values that the node (as GNS3 returned it after the change) does not have

    GNS3 drops keys a node type does not know without an error, so reading the node back is
    the only way to notice a value that did not stick. Returns {key: {"requested", "actual"
    [, "reason"]}}; empty when everything was applied.
    """
    unapplied: dict[str, dict[str, Any]] = {}
    actual_props = node.get("properties") or {}
    for key, wanted in requested_nested.items():
        if key not in actual_props:
            unapplied[key] = {
                "requested": wanted,
                "actual": None,
                "reason": f"not a property of {node.get('node_type', 'this')} nodes",
            }
        elif actual_props[key] != wanted:
            unapplied[key] = {"requested": wanted, "actual": actual_props[key]}
    for key, wanted in requested_top.items():
        if node.get(key) != wanted:
            unapplied[key] = {"requested": wanted, "actual": node.get(key)}
    return unapplied


_MISSING = object()


def node_property(node: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """A node setting read where GNS3 keeps it: top-level or under "properties"

    `key` is the raw setting name as update_node_properties takes it (IOU "adapters" is
    read as "ethernet_adapters").
    """
    (key,) = node_type_properties({key: None}, node.get("node_type"))
    if key in NODE_UPDATE_TOP_LEVEL_FIELDS:
        return node.get(key, default)
    return (node.get("properties") or {}).get(key, default)


def changed_properties(node: Mapping[str, Any], properties: Mapping[str, Any]) -> dict[str, Any]:
    """The settings of `properties` whose value on `node` differs: what an idempotent update
    must send (empty when the node already has them all)

    A setting the node does not have counts as different; update_node_properties then
    reports it as unapplied when GNS3 does not know it for this node type.
    """
    return {
        key: wanted
        for key, wanted in properties.items()
        if node_property(node, key, _MISSING) != wanted
    }


def switch_ports_mapping(node: Mapping[str, Any], count: int) -> list[dict[str, Any]]:
    """ports_mapping for an Ethernet switch with `count` ports

    Existing ports keep their settings (VLAN, type, name); new ones are access ports in
    VLAN 1. Send it nested: {"properties": {"ports_mapping": ...}}. GNS3 refuses the change
    while links are attached to the switch.
    """
    current = {
        p["port_number"]: p for p in (node.get("properties") or {}).get("ports_mapping") or []
    }
    return [
        current.get(i, {"name": f"Ethernet{i}", "port_number": i, "type": "access", "vlan": 1})
        for i in range(count)
    ]


@dataclass
class NodeUpdate:
    """Result of update_node_properties

    node: the node as GNS3 returned it; unapplied: values that did not stick (see
    find_unapplied_properties); sent: the settings as sent, after renaming for the node type.
    """

    node: dict[str, Any]
    unapplied: dict[str, dict[str, Any]] = field(default_factory=dict)
    sent: dict[str, Any] = field(default_factory=dict)


async def update_node_properties(
    client: AsyncGNS3Client,
    project_id: str,
    node_id: str,
    properties: Mapping[str, Any],
    node_type: str | None = None,
) -> NodeUpdate:
    """Change node settings and report the ones GNS3 did not apply

    properties: raw settings in GNS3's names (name, x, console_type, ram, adapters,
    hda_disk_image, cdrom_image, options, mac_address, ...); each goes top-level or under
    "properties" as GNS3 expects. node_type renames generic settings for that type. Most
    settings of QEMU/IOU/Docker nodes need the node stopped (GNS3 answers 409 otherwise).
    """
    sent = node_type_properties(properties, node_type)
    top, nested = split_node_properties(sent)
    node = await client.update_node(project_id, node_id, node_update_payload(sent))
    node = node if isinstance(node, dict) else {}
    return NodeUpdate(node=node, unapplied=find_unapplied_properties(top, nested, node), sent=sent)


# ---- waiting for a status -------------------------------------------------------------------


async def wait_for_node_status(
    client: AsyncGNS3Client,
    project_id: str,
    node_id: str,
    status: str,
    attempts: int = 12,
    interval: float = DEFAULT_POLL_INTERVAL,
    on_poll: Callable[[int, int], Awaitable[None]] | None = None,
) -> int:
    """Poll the node list until the node reports `status` ("started", "stopped", "suspended")

    Checks at once, then every `interval` seconds, `attempts` times at most. on_poll(attempt,
    attempts) runs before each check (attempt counts from 1), e.g. for progress reports.
    Returns the number of checks it took, or 0 if the status did not come. "started" means
    the emulator runs; the device OS may need longer before its console or SSH answers.
    """
    for attempt in range(1, attempts + 1):
        if on_poll is not None:
            await on_poll(attempt, attempts)
        nodes = await client.get_nodes(project_id)
        node = next((n for n in nodes if n.get("node_id") == node_id), None)
        if node is not None and node.get("status") == status:
            return attempt
        if attempt < attempts:
            await asyncio.sleep(interval)
    return 0


# ---- creating from a template ---------------------------------------------------------------


@dataclass
class CreatedNode:
    """Result of add_node

    node: the node after all follow-up changes; unapplied: properties GNS3 did not apply;
    late: GNS3 did not answer the create in time and the node was found by polling.
    """

    node: dict[str, Any]
    unapplied: dict[str, dict[str, Any]] = field(default_factory=dict)
    late: bool = False


def create_may_still_finish(exc: BaseException) -> bool:
    """True if a failed create request may still complete on the GNS3 server

    A read timeout means the request was sent and GNS3 may still be working (the first use
    of a template with big disk images can take minutes); so does a 502/504 from a proxy in
    front of GNS3. Connect and pool timeouts mean the request never left.
    """
    if isinstance(exc, httpx.ConnectTimeout | httpx.PoolTimeout):
        return False
    if isinstance(exc, httpx.TimeoutException):
        return True
    response = getattr(exc, "response", None)
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and response is not None
        and response.status_code in (502, 504)
    )


async def find_new_nodes(
    client: AsyncGNS3Client,
    project_id: str,
    template_id: str,
    known_ids: set[str],
    wait: float,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> list[dict[str, Any]]:
    """Poll for nodes of this template that are not in known_ids, for up to `wait` seconds

    Returns as soon as at least one appears; [] when none did. Failed node lists (server
    still busy) count as "not yet".
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        try:
            nodes = await client.get_nodes(project_id)
        except Exception as e:  # the server is still busy with the create
            logger.debug("Waiting for the new node; node list failed: %s", e)
        else:
            new = [
                n
                for n in nodes
                if n.get("node_id") not in known_ids and n.get("template_id") in (template_id, None)
            ]
            if new:
                return new
        remaining = deadline - loop.time()
        if remaining <= 0:
            return []
        await asyncio.sleep(min(poll_interval, remaining))


async def apply_name_and_position(
    client: AsyncGNS3Client, project_id: str, node: dict[str, Any], fix: dict[str, Any]
) -> dict[str, Any]:
    """PUT name/x/y on a node; a running node that needs a stop to be renamed is restarted

    Returns the node with the changes merged in (label text follows the name).
    """
    node_id = node["node_id"]
    status = node.get("status", "stopped")
    needs_stop = (
        "name" in fix
        and node.get("node_type", "") not in STATELESS_NODE_TYPES
        and status != "stopped"
    )
    if needs_stop:
        await client.stop_node(project_id, node_id)
        await wait_for_node_status(client, project_id, node_id, "stopped", attempts=6, interval=1.0)

    await client.update_node(project_id, node_id, fix)

    if needs_stop:
        await client.start_node(project_id, node_id)
        status = "started"

    node = {**node, **fix, "status": status}
    if "name" in fix and isinstance(node.get("label"), dict):
        node["label"] = {**node["label"], "text": fix["name"]}
    return node


async def add_node(
    client: AsyncGNS3Client,
    project_id: str,
    template_id: str,
    x: int = 0,
    y: int = 0,
    name: str | None = None,
    compute_id: str = "local",
    properties: Mapping[str, Any] | None = None,
    timeout: float = DEFAULT_CREATE_TIMEOUT,
    recovery_wait: float = DEFAULT_RECOVERY_WAIT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> CreatedNode:
    """Create a node from a template with its name, position and settings applied

    The template endpoint takes only name, x, y and compute_id, and may ignore the name. This
    creates the node, renames and moves it when GNS3 did not, then applies `properties` with
    update_node_properties and reads them back.

    The first use of a template with big disk images can keep GNS3 busy for minutes: the
    request waits `timeout` seconds, then the node list is polled for up to `recovery_wait`
    seconds; exactly one new node of the template is taken as ours (CreatedNode.late).

    Raises:
        GNS3NodeCreateTimeout: no single new node appeared (do not create again)
        GNS3NodePartiallyCreated: the node exists, but name/position or properties failed
        GNS3APIError / httpx errors: the create request itself failed
    """
    requested_name = name.strip() if name else None
    payload: dict[str, Any] = {"x": x, "y": y, "compute_id": compute_id}
    if requested_name:
        payload["name"] = requested_name

    # A node of this template that is not in this list after a timed-out create is ours
    known_ids = {n["node_id"] for n in await client.get_nodes(project_id)}
    late = False
    try:
        node = await client.create_node_from_template(
            project_id, template_id, payload, timeout=timeout
        )
    except Exception as e:
        if not create_may_still_finish(e):
            raise
        logger.warning(
            "Create from template %s got no answer within %gs; waiting up to %gs for the node",
            template_id,
            timeout,
            recovery_wait,
        )
        new = await find_new_nodes(
            client, project_id, template_id, known_ids, recovery_wait, poll_interval
        )
        if len(new) != 1:
            raise GNS3NodeCreateTimeout(template_id, timeout, recovery_wait, new) from e
        node, late = new[0], True

    # The template endpoint ignores 'name'; x/y can be missing or off on a late node
    fix: dict[str, Any] = {}
    if requested_name and node.get("name") != requested_name:
        fix["name"] = requested_name
    if "x" in node and (node.get("x"), node.get("y")) != (x, y):
        fix.update(x=x, y=y)
    if fix:
        try:
            node = await apply_name_and_position(client, project_id, node, fix)
        except Exception as e:
            raise GNS3NodePartiallyCreated(node, "name_position", fix, late) from e

    unapplied: dict[str, dict[str, Any]] = {}
    if properties:
        sent = node_type_properties(properties, node.get("node_type"))
        try:
            update = await update_node_properties(client, project_id, node["node_id"], sent)
        except Exception as e:
            raise GNS3NodePartiallyCreated(node, "properties", sent, late) from e
        node, unapplied = update.node, update.unapplied

    return CreatedNode(node=node, unapplied=unapplied, late=late)
