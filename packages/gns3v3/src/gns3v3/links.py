"""Links: port names and numbers, ports in use, checking link changes before making them

GNS3 addresses a link end by (node_id, adapter_number, port_number); people use port names
("eth0", "GigabitEthernet0/0", "Ethernet2"). Topology maps between the two for one project,
from one node list and one link list, so a whole batch of changes can be checked before any of
it is sent: apply_connect / apply_disconnect check one change against the state the changes
before it leave, then record it. Switches and hubs have all their ports on adapter 0; the port
number picks one.

Link filters (delay, packet loss, corruption, frequency drop, BPF) run on one end of a link
that GNS3 can filter on (VPCS, Qemu, Docker, IOU, Dynamips, VMware, VirtualBox, cloud, NAT).
GNS3 lists them per link (GET .../available_filters, empty when neither end can filter); a
link's filters are {type: [values]}, the values in the order of the filter's parameters.
check_link_filters checks a filter set against that list, normalize_link_filters gives the
form GNS3 stores (so a link's "filters" can be compared with a wanted set). The BPF filter
drops the packets that match its expression; a capture on the link sees what is left.

GNS3 3.0 computes ignore an empty filter set, and GNS3 resumes a suspended link by sending
its filters; its link reset loses the link's place on its ports. So on 3.0, removing the last
filter (set_link_filters) and resuming a link without filters (resume_link, unisolate_node)
delete the link and create it again between the same ports (recreate_link, new link_id).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .errors import GNS3LinkError

if TYPE_CHECKING:
    from .client import AsyncGNS3Client

# A port as callers name it: its name ("eth0") or (adapter_number, port_number)
PortSpec = str | tuple[int, int]


@dataclass(frozen=True)
class Port:
    """One end of a (possible) link"""

    node_name: str
    node_id: str
    adapter: int
    port: int
    name: str

    def api(self) -> dict[str, Any]:
        """This end as GNS3's link body wants it"""
        return {"node_id": self.node_id, "adapter_number": self.adapter, "port_number": self.port}


def port_names(node: dict[str, Any]) -> dict[tuple[int, int], str]:
    """{(adapter, port): name} of a node; {} when GNS3 gives no port list (cloud, NAT, ...)"""
    names: dict[tuple[int, int], str] = {}
    for p in node.get("ports") or []:
        port_number = p.get("port_number", 0)
        names[(p.get("adapter_number", 0), port_number)] = p.get("name", f"port{port_number}")
    return names


def check_port_on_node(node: dict[str, Any], adapter: int, port: int) -> None:
    """GNS3LinkError NO_SUCH_PORT if the node lists its ports and (adapter, port) is not one

    Nodes without a port list (cloud, NAT, ...) pass: GNS3 itself decides there.
    """
    names = port_names(node)
    if not names or (adapter, port) in names:
        return
    available: dict[int, list[int]] = {}
    for a, p in names:
        available.setdefault(a, []).append(p)
    available = {a: sorted(ports) for a, ports in sorted(available.items())}
    listing = ", ".join(f"adapter {a}: ports {ports}" for a, ports in available.items())
    node_name = node.get("name")
    raise GNS3LinkError(
        GNS3LinkError.NO_SUCH_PORT,
        f"Node {node_name} has no port at adapter {adapter} port {port}. Available: {listing}",
        node_name=node_name,
        adapter=adapter,
        port=port,
        available_ports=available,
    )


def link_spec(a: Port, b: Port) -> dict[str, Any]:
    """POST /links body connecting two ports"""
    return {"nodes": [a.api(), b.api()]}


def _link_ends(link: dict[str, Any]) -> Iterator[tuple[str, int, int]]:
    """(node_id, adapter, port) of each complete end of a link"""
    for end in link.get("nodes", []):
        node_id = end.get("node_id")
        port = end.get("port_number")
        if node_id and port is not None:
            yield node_id, end.get("adapter_number", 0), port


class Topology:
    """Nodes, links and port usage of one project, for lookups and checks without API calls

    Attributes:
        nodes: {name: node}; node_ids: {node_id: node}
        links: the link list; link_ids: {link_id: link}
        port_usage: {node_id: {adapter: {port numbers in use}}}
        port_names: {node_name: {(adapter, port): port name}}
        ports_by_name: {node_name: {port name: (adapter, port)}}
        removed_links: {link_id: link} taken out by apply_disconnect

    link_ports(link) names both ends of a link (node, adapter/port numbers, port name).

    The object does not follow changes made in GNS3 after it was built. To check a list of
    changes in order, call apply_connect / apply_disconnect for each: every call is checked
    against the links and ports the calls before it left, so a disconnect frees its ports for
    a later connect and two connects cannot take the same port. A link recorded by
    apply_connect has a placeholder id ("planned-1", ...) and "planned": True.
    """

    def __init__(self, nodes: Iterable[dict[str, Any]], links: Iterable[dict[str, Any]]):
        node_list = list(nodes)
        self.nodes: dict[str, dict[str, Any]] = {n["name"]: n for n in node_list}
        self.node_ids: dict[str, dict[str, Any]] = {n["node_id"]: n for n in node_list}
        self.links: list[dict[str, Any]] = list(links)
        self.link_ids: dict[str, dict[str, Any]] = {link["link_id"]: link for link in self.links}
        self.removed_links: dict[str, dict[str, Any]] = {}
        self._planned_count = 0
        self.port_usage: dict[str, dict[int, set[int]]] = {}
        for link in self.links:
            for node_id, adapter, port in _link_ends(link):
                self.port_usage.setdefault(node_id, {}).setdefault(adapter, set()).add(port)
        self.port_names: dict[str, dict[tuple[int, int], str]] = {}
        self.ports_by_name: dict[str, dict[str, tuple[int, int]]] = {}
        for name, node in self.nodes.items():
            names = port_names(node)
            if names:
                self.port_names[name] = names
                self.ports_by_name[name] = {pname: ap for ap, pname in names.items()}

    @classmethod
    async def load(cls, client: AsyncGNS3Client, project_id: str) -> Topology:
        """Read the nodes and links of an opened project"""
        return cls(await client.get_nodes(project_id), await client.get_links(project_id))

    # ---- ports ------------------------------------------------------------------------------

    def node(self, node_name: str) -> dict[str, Any]:
        """The node with this name; GNS3LinkError NODE_NOT_FOUND if there is none"""
        node = self.nodes.get(node_name)
        if node is None:
            raise GNS3LinkError(
                GNS3LinkError.NODE_NOT_FOUND,
                f"Node '{node_name}' not found in project",
                node_name=node_name,
            )
        return node

    def port(self, node_name: str, adapter: int | str = 0, port: int = 0) -> Port:
        """Resolve a port given by name, or by adapter and port number

        adapter: a port name ("eth0", "Ethernet2"; case-sensitive, `port` is then ignored) or
        an adapter number combined with `port`. Numbers are not checked against the node's
        ports here; check_connect does that.

        Raises GNS3LinkError: NODE_NOT_FOUND, NO_PORT_INFO (a name given for a node without
        a port list), PORT_NAME_NOT_FOUND (available_names lists the node's ports),
        BAD_PORT_IDENTIFIER.
        """
        node = self.node(node_name)
        if isinstance(adapter, int):
            name = self.port_names.get(node_name, {}).get(
                (adapter, port), f"adapter{adapter}/port{port}"
            )
            return Port(node_name, node["node_id"], adapter, port, name)
        if isinstance(adapter, str):
            by_name = self.ports_by_name.get(node_name)
            if by_name is None:
                raise GNS3LinkError(
                    GNS3LinkError.NO_PORT_INFO,
                    f"Node '{node_name}' has no port information",
                    node_name=node_name,
                    identifier=adapter,
                )
            if adapter not in by_name:
                raise GNS3LinkError(
                    GNS3LinkError.PORT_NAME_NOT_FOUND,
                    f"Port '{adapter}' not found on {node_name} (port names are case-sensitive)",
                    node_name=node_name,
                    identifier=adapter,
                    available_names=list(by_name),
                )
            adapter_number, port_number = by_name[adapter]
            return Port(node_name, node["node_id"], adapter_number, port_number, adapter)
        raise GNS3LinkError(
            GNS3LinkError.BAD_PORT_IDENTIFIER,
            f"Invalid adapter identifier type: {type(adapter)}",
            node_name=node_name,
            identifier=adapter,
        )

    def port_by_spec(self, node_name: str, spec: PortSpec) -> Port:
        """port() for a PortSpec: a name, or an (adapter, port) pair"""
        if isinstance(spec, tuple):
            return self.port(node_name, spec[0], spec[1])
        return self.port(node_name, spec)

    def ports(self, node_name: str) -> list[Port]:
        """All ports of a node in GNS3's order; [] when GNS3 gives no port list"""
        node = self.node(node_name)
        return [
            Port(node_name, node["node_id"], adapter, port, name)
            for (adapter, port), name in self.port_names.get(node_name, {}).items()
        ]

    def available_ports(self, node_name: str) -> dict[int, list[int]]:
        """{adapter: [port numbers]} of a node; {} when GNS3 gives no port list"""
        result: dict[int, list[int]] = {}
        for adapter, port in self.port_names.get(node_name, {}):
            result.setdefault(adapter, []).append(port)
        return {a: sorted(ports) for a, ports in sorted(result.items())}

    def port_in_use(self, node_id: str, adapter: int, port: int) -> bool:
        return port in self.port_usage.get(node_id, {}).get(adapter, set())

    def link_on_port(self, node_id: str, adapter: int, port: int) -> dict[str, Any] | None:
        """The link attached to a port (a planned one too), or None"""
        wanted = (node_id, adapter, port)
        for link in self.links:
            if any(end == wanted for end in _link_ends(link)):
                return link
        return None

    def link_ports(self, link: dict[str, Any]) -> list[Port]:
        """The ends of a link as Ports, in GNS3's order

        The port name comes from the node's port list, else GNS3's label on that end, else
        "adapter<a>/port<p>". An end whose node is not in the node list is left out.
        """
        ports: list[Port] = []
        for end in link.get("nodes", []):
            node = self.node_ids.get(end.get("node_id", ""))
            port = end.get("port_number")
            if node is None or port is None:
                continue
            adapter = end.get("adapter_number", 0)
            label = (end.get("label") or {}).get("text")
            name = (
                self.port_names.get(node["name"], {}).get((adapter, port))
                or label
                or f"adapter{adapter}/port{port}"
            )
            ports.append(Port(node["name"], node["node_id"], adapter, port, name))
        return ports

    def is_planned(self, link_id: str) -> bool:
        """True for a link recorded by apply_connect (not in GNS3 yet)"""
        return bool(self.link_ids.get(link_id, {}).get("planned"))

    # ---- checks -----------------------------------------------------------------------------

    def check_port_free(self, p: Port) -> None:
        """GNS3LinkError PORT_IN_USE (with the link_id in the way) if a link uses the port

        The link in the way can be a planned one (is_planned(link_id)): an earlier
        apply_connect took the port.
        """
        if self.port_in_use(p.node_id, p.adapter, p.port):
            link = self.link_on_port(p.node_id, p.adapter, p.port)
            link_id = link["link_id"] if link else "unknown"
            by = "a planned link" if link and link.get("planned") else "link"
            raise GNS3LinkError(
                GNS3LinkError.PORT_IN_USE,
                f"Port {p.node_name} adapter {p.adapter} port {p.port} is already connected "
                f"({by}: {link_id})",
                node_name=p.node_name,
                adapter=p.adapter,
                port=p.port,
                link_id=link_id,
            )

    def check_port_exists(self, p: Port) -> None:
        """GNS3LinkError NO_SUCH_PORT if the node lists its ports and this is not one of them

        Nodes without a port list (cloud, NAT, ...) pass: GNS3 itself decides there.
        """
        check_port_on_node(self.node(p.node_name), p.adapter, p.port)

    def check_connect(self, a: Port, b: Port) -> None:
        """Raise GNS3LinkError unless both ports exist and are free"""
        self.check_port_free(a)
        self.check_port_free(b)
        self.check_port_exists(a)
        self.check_port_exists(b)

    def check_disconnect(self, link_id: str) -> dict[str, Any]:
        """The link to remove; GNS3LinkError LINK_NOT_FOUND if the project has no such link

        A link an earlier apply_disconnect removed is not found either (it is in
        removed_links).
        """
        link = self.link_ids.get(link_id)
        if link is None:
            removed = link_id in self.removed_links
            raise GNS3LinkError(
                GNS3LinkError.LINK_NOT_FOUND,
                f"Link '{link_id}' not found in project"
                + (" (already removed by a planned disconnect)" if removed else ""),
                link_id=link_id,
            )
        return link

    # ---- planned changes --------------------------------------------------------------------

    def apply_connect(self, a: Port, b: Port) -> dict[str, Any]:
        """check_connect, then record a planned link between the two ports

        Later checks see both ports in use. Returns the planned link: link_id "planned-<n>",
        "nodes" as GNS3 lists link ends, "planned": True. Nothing is sent to GNS3.
        """
        self.check_connect(a, b)
        self._planned_count += 1
        link: dict[str, Any] = {
            "link_id": f"planned-{self._planned_count}",
            "nodes": [a.api(), b.api()],
            "planned": True,
        }
        self.links.append(link)
        self.link_ids[link["link_id"]] = link
        for end in (a, b):
            self.port_usage.setdefault(end.node_id, {}).setdefault(end.adapter, set()).add(end.port)
        return link

    def apply_disconnect(self, link_id: str) -> dict[str, Any]:
        """check_disconnect, then record that the link is gone and its ports are free

        Returns the removed link (also kept in removed_links). Nothing is sent to GNS3.
        """
        link = self.check_disconnect(link_id)
        self.links[:] = [other for other in self.links if other is not link]
        del self.link_ids[link_id]
        self.removed_links[link_id] = link
        for node_id, adapter, port in _link_ends(link):
            if self.link_on_port(node_id, adapter, port) is None:
                self.port_usage.get(node_id, {}).get(adapter, set()).discard(port)
        return link

    # ---- lookups ----------------------------------------------------------------------------

    def find_link(self, a: Port, b: Port) -> dict[str, Any] | None:
        """The link between exactly these two ports (either direction), or None"""
        wanted = {(a.node_id, a.adapter, a.port), (b.node_id, b.adapter, b.port)}
        for link in self.links:
            ends = {
                (e.get("node_id"), e.get("adapter_number", 0), e.get("port_number"))
                for e in link.get("nodes", [])
            }
            if ends == wanted:
                return link
        return None

    def links_between(self, node_a: str, node_b: str) -> list[dict[str, Any]]:
        """Every link between two nodes given by name, either direction, on any ports

        Raises GNS3LinkError NODE_NOT_FOUND for a name the project does not have. Use it to
        address a link by its two nodes; more than one result means the caller must pick
        one by link_id (or by ports with find_link).
        """
        wanted = {self.node(node_a)["node_id"], self.node(node_b)["node_id"]}
        return [
            link
            for link in self.links
            if len(link.get("nodes", [])) == 2
            and {e.get("node_id") for e in link["nodes"]} == wanted
        ]


async def find_link(
    client: AsyncGNS3Client,
    project_id: str,
    node_a: str,
    port_a: PortSpec,
    node_b: str,
    port_b: PortSpec,
) -> dict[str, Any] | None:
    """The link between two ports, or None

    port_a / port_b: a port name ("eth0") or an (adapter, port) pair. Raises GNS3LinkError
    when a node or port name does not exist.
    """
    topology = await Topology.load(client, project_id)
    return topology.find_link(
        topology.port_by_spec(node_a, port_a), topology.port_by_spec(node_b, port_b)
    )


# ---- filters ---------------------------------------------------------------------------------

# A filter's values: [values] in the order of its parameters, or a single value
FilterValues = list[Any] | int | str


def _filter_values(values: FilterValues) -> list[Any]:
    return list(values) if isinstance(values, (list, tuple)) else [values]


def normalize_link_filters(filters: dict[str, FilterValues]) -> dict[str, list[Any]]:
    """The filters as GNS3 stores them (Link.update_filters in GNS3 3.0.6)

    Text values lose surrounding spaces and newlines, numbers become int, and a filter whose
    first value is 0 or "" is dropped (GNS3 treats it as off). Compare the result with a
    link's "filters" to see whether a change is needed.
    """
    result: dict[str, list[Any]] = {}
    for filter_type, values in filters.items():
        cleaned = [
            value.strip("\n ") if isinstance(value, str) else int(value)
            for value in _filter_values(values)
        ]
        if cleaned and cleaned[0] != 0 and cleaned[0] != "":
            result[filter_type] = cleaned
    return result


def _is_off(values: list[Any]) -> bool:
    """GNS3 drops a filter whose first value is 0 or empty text"""
    first = values[0] if values else 0
    return first == 0 or (isinstance(first, str) and not first.strip("\n "))


def _typed_value(filter_type: str, parameter: dict[str, Any], value: Any) -> Any:
    """`value` as the parameter's type; GNS3LinkError BAD_FILTER_VALUE if it does not fit"""
    name = parameter.get("name", "value")
    if parameter.get("type") == "text":
        if isinstance(value, str):
            return value.strip("\n ")
        raise _bad_filter(filter_type, f"{filter_type} {name} must be text, got {value!r}")
    try:
        if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
            raise ValueError
        number = int(value)
    except (TypeError, ValueError):
        raise _bad_filter(
            filter_type, f"{filter_type} {name} must be a whole number, got {value!r}"
        ) from None
    low, high = parameter.get("minimum"), parameter.get("maximum")
    if (low is not None and number < low) or (high is not None and number > high):
        unit = f" {parameter['unit']}" if parameter.get("unit") else ""
        raise _bad_filter(
            filter_type, f"{filter_type} {name} must be {low}..{high}{unit}, got {number}"
        )
    return number


def _bad_filter(filter_type: str, message: str) -> GNS3LinkError:
    return GNS3LinkError(GNS3LinkError.BAD_FILTER_VALUE, message, identifier=filter_type)


def check_link_filters(
    filters: dict[str, FilterValues],
    available: list[dict[str, Any]],
    link_id: str | None = None,
) -> dict[str, list[Any]]:
    """Check a filter set against the link's available filters; returns what to send

    available: GET .../links/{id}/available_filters. Values become the parameter's type
    ("100" -> 100 for a number); filters that are off (first value 0 or "") are left out.
    A filter may have fewer values than parameters (delay without jitter). Raises
    GNS3LinkError: FILTERS_NOT_SUPPORTED when the link offers no filters but some are asked
    for (GNS3 would store them and never apply them), UNKNOWN_FILTER for a type the link does
    not offer, BAD_FILTER_VALUE for too many values, a value of the wrong kind or out of the
    filter's range. An empty set (remove all filters) always passes.
    """
    by_type = {f["type"]: f for f in available if "type" in f}
    wanted: dict[str, list[Any]] = {}
    for filter_type, raw in filters.items():
        values = _filter_values(raw)
        if _is_off(values):
            continue
        if not by_type:
            raise GNS3LinkError(
                GNS3LinkError.FILTERS_NOT_SUPPORTED,
                "Neither end of this link can run filters (GNS3 filters on VPCS, Qemu, Docker, "
                "IOU, Dynamips, VMware, VirtualBox, cloud and NAT nodes)",
                identifier=filter_type,
                link_id=link_id,
            )
        spec = by_type.get(filter_type)
        if spec is None:
            raise GNS3LinkError(
                GNS3LinkError.UNKNOWN_FILTER,
                f"Unknown link filter '{filter_type}'. Available: {', '.join(sorted(by_type))}",
                identifier=filter_type,
                link_id=link_id,
                available_names=sorted(by_type),
            )
        parameters = spec.get("parameters", [])
        try:
            if len(values) > len(parameters):
                names = ", ".join(p.get("name", "?") for p in parameters)
                raise _bad_filter(
                    filter_type,
                    f"{filter_type} takes {len(parameters)} value(s) ({names}), got {len(values)}",
                )
            wanted[filter_type] = [
                _typed_value(filter_type, parameter, value)
                for parameter, value in zip(parameters, values, strict=False)
            ]
        except GNS3LinkError as exc:
            exc.link_id = link_id
            exc.available_names = sorted(by_type)
            raise
    return wanted


async def recreate_link(
    client: AsyncGNS3Client, project_id: str, link: dict[str, Any]
) -> dict[str, Any]:
    """Delete the link and create it again between the same ports; returns the new link

    Keeps its suspension, style and label positions; filters and a capture are not carried
    over. The new link has a new link_id.
    """
    spec: dict[str, Any] = {
        "nodes": [
            {
                key: end[key]
                for key in ("node_id", "adapter_number", "port_number", "label")
                if key in end
            }
            for end in link.get("nodes", [])
        ]
    }
    if link.get("suspend"):
        spec["suspend"] = True
    if link.get("link_style"):
        spec["link_style"] = link["link_style"]
    if link.get("capturing"):
        await client.stop_capture(project_id, link["link_id"])
    await client.delete_link(project_id, link["link_id"])
    return await client.create_link(project_id, spec)


async def set_link_filters(
    client: AsyncGNS3Client,
    project_id: str,
    link_id: str,
    filters: dict[str, FilterValues],
    check: bool = True,
) -> dict[str, Any]:
    """Replace the link's filters with `filters` ({} removes them all); returns the link

    check: compare with the link's available filters first (one more GET) and raise
    GNS3LinkError instead of sending a set GNS3 would store but not apply.

    GNS3 3.0 computes ignore an empty filter set: the controller shows none, but the old
    filters keep running, also after the nodes restart (fixed in 3.1). Its link reset does
    not help either (see AsyncGNS3Client.reset_link). So on 3.0, removing all filters of a
    link that has some deletes the link and creates it again between the same ports
    (recreate_link): the returned link has a new link_id, and a capture on it ends.
    """
    if check:
        available = await client.get_available_link_filters(project_id, link_id)
        wanted = check_link_filters(filters, available, link_id)
    else:
        wanted = normalize_link_filters(filters)
    if wanted:
        return await client.update_link(project_id, link_id, {"filters": wanted})
    link = await client.get_link(project_id, link_id)
    if not link.get("filters") or await client.supports("link_filters_clear"):
        return await client.update_link(project_id, link_id, {"filters": {}})
    return await recreate_link(client, project_id, link)


async def resume_link(client: AsyncGNS3Client, project_id: str, link_id: str) -> dict[str, Any]:
    """Resume a suspended link; returns the link

    GNS3 suspends a link by giving its compute a drop-everything filter, and resumes it by
    sending the link's own filters. On GNS3 3.0 the compute ignores an empty set, so a link
    without filters stays dead while GNS3 reports it resumed, also after the nodes restart
    (fixed in 3.1). On 3.0 such a link is therefore created again (recreate_link: new
    link_id).
    """
    link = await client.get_link(project_id, link_id)
    if link.get("filters") or await client.supports("link_filters_clear"):
        return await client.update_link(project_id, link_id, {"suspend": False})
    if not link.get("suspend"):
        return link
    return await recreate_link(client, project_id, {**link, "suspend": False})


async def unisolate_node(
    client: AsyncGNS3Client, project_id: str, node_id: str
) -> list[dict[str, Any]]:
    """Resume every suspended link of the node; returns the node's links afterwards

    On GNS3 3.1 this is GNS3's own unisolate; on 3.0 each suspended link goes through
    resume_link, because GNS3's unisolate leaves links without filters dead there.
    """
    if await client.supports("link_filters_clear"):
        await client.request("POST", f"/projects/{project_id}/nodes/{node_id}/unisolate", json={})
    else:
        for link in await client.get_node_links(project_id, node_id):
            if link.get("suspend"):
                await resume_link(client, project_id, link["link_id"])
    return await client.get_node_links(project_id, node_id)
