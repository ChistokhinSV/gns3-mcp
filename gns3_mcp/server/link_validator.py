"""Link Operation Validator

Two-phase validation for network topology changes:
1. Validate all operations in order (check nodes exist, ports free, etc.); plan_connect /
   plan_disconnect record each valid operation, so a later one is checked against the links
   the earlier ones leave (a disconnect frees its ports, a connect takes them)
2. Execute operations (only if all valid)

This prevents partial topology changes that leave the network in an inconsistent state.

The port maps and checks are gns3v3.links.Topology (GM-114); this class only words the
results for MCP clients (tuples and messages with tool hints).
"""

import logging
from typing import Any, Dict, Tuple

from gns3v3 import GNS3LinkError, Topology
from gns3v3.links import check_port_on_node

logger = logging.getLogger(__name__)

_LIST_HINT = 'Tip: Use link(action="list") to see current connections'


class LinkValidator(Topology):
    """Validates link operations before execution"""

    @property
    def adapter_names(self) -> Dict[str, Dict[Tuple[int, int], str]]:
        """{node_name: {(adapter_num, port_num): port_name}}"""
        return self.port_names

    @property
    def adapter_name_to_num(self) -> Dict[str, Dict[str, Tuple[int, int]]]:
        """{node_name: {port_name: (adapter_num, port_num)}}"""
        return self.ports_by_name

    def resolve_adapter_identifier(
        self, node_name: str, identifier: Any, port: int = 0
    ) -> Tuple[int, int, str, str | None]:
        """Resolve adapter identifier (name or number) to (adapter_num, port_num, name, error)

        Args:
            node_name: Node name
            identifier: Either:
                - int: adapter number, combined with `port`
                - str: port name like "eth0", "GigabitEthernet0/0", "Ethernet0";
                  the name fully identifies (adapter, port), so `port` is ignored
            port: Port number on the adapter (used with numeric identifiers only).
                  Switches/hubs expose all ports on adapter 0, so the port number
                  is what selects e.g. Ethernet2.

        Returns:
            Tuple of (adapter_number, port_number, port_name, error_message)
            If error_message is not None, resolution failed
        """
        try:
            resolved = self.port(node_name, identifier, port)
        except GNS3LinkError as e:
            return (0, 0, "", _resolve_message(e))
        return (resolved.adapter, resolved.port, resolved.name, None)

    def validate_connect(
        self,
        node_a_name: str,
        node_b_name: str,
        port_a: int,
        port_b: int,
        adapter_a: int = 0,
        adapter_b: int = 0,
    ) -> str | None:
        """Validate a connect operation

        Returns:
            Error message if invalid, None if valid
        """
        for name in (node_a_name, node_b_name):
            if name not in self.nodes:
                return f"Node '{name}' not found in project"

        ends = [
            (self.nodes[node_a_name], node_a_name, adapter_a, port_a),
            (self.nodes[node_b_name], node_b_name, adapter_b, port_b),
        ]
        for node, name, adapter, port in ends:
            error = self._check_port_available(node["node_id"], name, adapter, port)
            if error:
                return error
        for node, name, adapter, port in ends:
            error = self._validate_port_exists(node, adapter, port, name)
            if error:
                return error
        return None

    def validate_disconnect(self, link_id: str) -> str | None:
        """Error message if the link does not exist, None if valid"""
        try:
            self.check_disconnect(link_id)
        except GNS3LinkError as e:
            if link_id in self.removed_links:
                return (
                    f"Link '{link_id}' not found in project: an earlier disconnect in this "
                    "batch already removes it"
                )
            return str(e)
        return None

    def plan_connect(
        self,
        node_a_name: str,
        node_b_name: str,
        port_a: int,
        port_b: int,
        adapter_a: int = 0,
        adapter_b: int = 0,
    ) -> str | None:
        """validate_connect, then record the link so later operations see both ports in use

        Returns the error message (nothing recorded) or None.
        """
        error = self.validate_connect(
            node_a_name, node_b_name, port_a, port_b, adapter_a, adapter_b
        )
        if error is None:
            self.apply_connect(
                self.port(node_a_name, adapter_a, port_a), self.port(node_b_name, adapter_b, port_b)
            )
        return error

    def plan_disconnect(self, link_id: str) -> str | None:
        """validate_disconnect, then record the removal so later operations can use its ports

        Returns the error message (nothing recorded) or None.
        """
        error = self.validate_disconnect(link_id)
        if error is None:
            self.apply_disconnect(link_id)
        return error

    def _check_port_available(
        self, node_id: str, node_name: str, adapter: int, port: int
    ) -> str | None:
        """Error message if a link uses the port, None if it is free"""
        if not self.port_in_use(node_id, adapter, port):
            return None
        link_id = self._find_link_using_port(node_id, adapter, port)
        if link_id is not None and self.is_planned(link_id):
            return (
                f"Port {node_name} adapter {adapter} port {port} is already connected by an "
                "earlier connect in this batch. Each port takes one link; disconnect first or "
                "use another port"
            )
        return (
            f"Port {node_name} adapter {adapter} port {port} is already connected "
            f"(link: {link_id}). Use link(action='list') to see current topology, then disconnect "
            f"with link(action='batch', connections=[{{'action': 'disconnect', 'link_id': '{link_id}'}}])"
        )

    def _find_link_using_port(self, node_id: str, adapter: int, port: int) -> str | None:
        """Link ID that uses the port, or "unknown" """
        link = self.link_on_port(node_id, adapter, port)
        return link["link_id"] if link else "unknown"

    def _validate_port_exists(
        self, node: Dict, adapter: int, port: int, node_name: str
    ) -> str | None:
        """Error message if the node lists its ports and this is not one, else None

        Nodes without port details (Cloud, NAT) are not checked.
        """
        try:
            check_port_on_node({**node, "name": node_name}, adapter, port)
        except GNS3LinkError as e:
            return str(e)
        return None

    def get_port_info(self, node_name: str) -> str | None:
        """Human-readable port list of a node (with in use / free), None if node not found"""
        if node_name not in self.nodes:
            return None
        ports = self.ports(node_name)
        if not ports:
            return f"Node {node_name} has no port information available"

        by_adapter: Dict[int, list] = {}
        for p in ports:
            status = "in use" if self.port_in_use(p.node_id, p.adapter, p.port) else "free"
            by_adapter.setdefault(p.adapter, []).append(f"  {p.port}: {p.name} ({status})")

        lines = [f"Ports on {node_name}:"]
        for adapter in sorted(by_adapter):
            lines.append(f"Adapter {adapter}:")
            lines.extend(by_adapter[adapter])
        return "\n".join(lines)

    def _is_port_used(self, node_id: str, adapter: int, port: int) -> bool:
        return self.port_in_use(node_id, adapter, port)


def _resolve_message(e: GNS3LinkError) -> str:
    """The wording resolve_adapter_identifier always used"""
    if e.reason == GNS3LinkError.NODE_NOT_FOUND:
        return f"Node '{e.node_name}' not found"
    if e.reason == GNS3LinkError.PORT_NAME_NOT_FOUND:
        available = e.available_names
        if len(available) <= 15:
            avail_str = ", ".join(available)
        else:
            avail_str = ", ".join(available[:15]) + f"... ({len(available)} total)"
        return (
            f"Port '{e.identifier}' not found on {e.node_name} (case-sensitive). "
            f"Available ports: {avail_str}. {_LIST_HINT}"
        )
    return str(e)
