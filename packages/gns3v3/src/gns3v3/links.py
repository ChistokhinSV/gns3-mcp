"""Links: port names and numbers, ports in use, checking link changes before making them

GNS3 addresses a link end by (node_id, adapter_number, port_number); people use port names
("eth0", "GigabitEthernet0/0", "Ethernet2"). Topology maps between the two for one project,
from one node list and one link list, so a whole batch of changes can be checked before any of
it is sent. Switches and hubs have all their ports on adapter 0; the port number picks one.
"""

from __future__ import annotations

from collections.abc import Iterable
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


class Topology:
    """Nodes, links and port usage of one project, for lookups and checks without API calls

    Attributes:
        nodes: {name: node}; node_ids: {node_id: node}
        links: the link list; link_ids: {link_id: link}
        port_usage: {node_id: {adapter: {port numbers in use}}}
        port_names: {node_name: {(adapter, port): port name}}
        ports_by_name: {node_name: {port name: (adapter, port)}}

    The object is a snapshot: it does not follow changes made after it was built.
    """

    def __init__(self, nodes: Iterable[dict[str, Any]], links: Iterable[dict[str, Any]]):
        node_list = list(nodes)
        self.nodes: dict[str, dict[str, Any]] = {n["name"]: n for n in node_list}
        self.node_ids: dict[str, dict[str, Any]] = {n["node_id"]: n for n in node_list}
        self.links: list[dict[str, Any]] = list(links)
        self.link_ids: dict[str, dict[str, Any]] = {link["link_id"]: link for link in self.links}
        self.port_usage: dict[str, dict[int, set[int]]] = {}
        for link in self.links:
            for end in link.get("nodes", []):
                node_id = end.get("node_id")
                port = end.get("port_number")
                if not node_id or port is None:
                    continue
                adapters = self.port_usage.setdefault(node_id, {})
                adapters.setdefault(end.get("adapter_number", 0), set()).add(port)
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
        """The link attached to a port, or None"""
        for link in self.links:
            for end in link.get("nodes", []):
                if (
                    end.get("node_id") == node_id
                    and end.get("adapter_number", 0) == adapter
                    and end.get("port_number") == port
                ):
                    return link
        return None

    # ---- checks -----------------------------------------------------------------------------

    def check_port_free(self, p: Port) -> None:
        """GNS3LinkError PORT_IN_USE (with the link_id in the way) if a link uses the port"""
        if self.port_in_use(p.node_id, p.adapter, p.port):
            link = self.link_on_port(p.node_id, p.adapter, p.port)
            link_id = link["link_id"] if link else "unknown"
            raise GNS3LinkError(
                GNS3LinkError.PORT_IN_USE,
                f"Port {p.node_name} adapter {p.adapter} port {p.port} is already connected "
                f"(link: {link_id})",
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
        """The link to remove; GNS3LinkError LINK_NOT_FOUND if the project has no such link"""
        link = self.link_ids.get(link_id)
        if link is None:
            raise GNS3LinkError(
                GNS3LinkError.LINK_NOT_FOUND,
                f"Link '{link_id}' not found in project",
                link_id=link_id,
            )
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
