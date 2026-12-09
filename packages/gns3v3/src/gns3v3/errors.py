"""Exceptions raised by gns3v3

HTTP error statuses from GNS3 become GNS3APIError (or a subclass by status). These are also
httpx.HTTPStatusError, so code that catches httpx errors and reads `e.response` keeps working.

Network problems are not wrapped: they stay httpx.TransportError subclasses (ConnectError,
ReadTimeout, ...). Timeouts carry a readable message instead of httpx's empty one.
"""

from __future__ import annotations

import json
from typing import Any

import httpx


class GNS3Error(Exception):
    """Base class of the errors gns3v3 raises itself"""


class GNS3APIError(GNS3Error, httpx.HTTPStatusError):
    """GNS3 answered with an HTTP error status

    Attributes:
        detail: GNS3's own error message (from the JSON body), or the start of the body
        status_code, method, path: of the failed request
    """

    def __init__(
        self, message: str, *, request: httpx.Request, response: httpx.Response, detail: str
    ) -> None:
        httpx.HTTPStatusError.__init__(self, message, request=request, response=response)
        self.detail = detail

    @property
    def status_code(self) -> int:
        return self.response.status_code

    @property
    def method(self) -> str:
        return self.request.method

    @property
    def path(self) -> str:
        return self.request.url.path


class GNS3AuthError(GNS3APIError):
    """401: wrong credentials, or the token is no longer accepted"""


class GNS3PermissionError(GNS3APIError):
    """403: the user lacks the privilege for this endpoint"""


class GNS3NotFoundError(GNS3APIError):
    """404: project, node, link, template or file does not exist"""


class GNS3ConflictError(GNS3APIError):
    """409: the object is in a state that forbids the change (e.g. node must be stopped)"""


class GNS3UnsupportedError(GNS3Error):
    """The GNS3 server is too old for the requested feature"""

    def __init__(self, feature: str, server_version: str, required: str) -> None:
        super().__init__(
            f"'{feature}' needs GNS3 {required} or newer; the server runs {server_version}"
        )
        self.feature = feature
        self.server_version = server_version
        self.required = required


class GNS3AmbiguousNameError(GNS3Error):
    """More than one object has the name that was looked up (GNS3 allows duplicate project names)"""

    def __init__(self, kind: str, name: str, matches: list[dict[str, Any]]) -> None:
        super().__init__(f"{len(matches)} {kind}s are named '{name}'")
        self.kind = kind
        self.name = name
        self.matches = matches


class GNS3LinkError(GNS3Error):
    """A link change that cannot work, found before anything was sent to GNS3

    `reason` is one of the class constants; the other attributes say where (None if they do
    not apply): node_name, adapter, port, identifier (the port name or value asked for),
    link_id (the link in the way, or the one not found), available_names (port names of the
    node), available_ports ({adapter: [port numbers]} of the node).
    """

    NODE_NOT_FOUND = "node_not_found"
    NO_PORT_INFO = "no_port_info"
    PORT_NAME_NOT_FOUND = "port_name_not_found"
    BAD_PORT_IDENTIFIER = "bad_port_identifier"
    NO_SUCH_PORT = "no_such_port"
    PORT_IN_USE = "port_in_use"
    LINK_NOT_FOUND = "link_not_found"
    # Link filters (gns3v3.links.check_link_filters): identifier = the filter type,
    # available_names = the filter types the link offers
    FILTERS_NOT_SUPPORTED = "filters_not_supported"
    UNKNOWN_FILTER = "unknown_filter"
    BAD_FILTER_VALUE = "bad_filter_value"

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        node_name: str | None = None,
        adapter: int | None = None,
        port: int | None = None,
        identifier: Any = None,
        link_id: str | None = None,
        available_names: list[str] | None = None,
        available_ports: dict[int, list[int]] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.node_name = node_name
        self.adapter = adapter
        self.port = port
        self.identifier = identifier
        self.link_id = link_id
        self.available_names = available_names or []
        self.available_ports = available_ports or {}


class GNS3NodeCreateTimeout(GNS3Error):
    """GNS3 did not answer the create request in time and no single new node turned up

    GNS3 is most likely still creating the node (the first use of a template with big disk
    images reads and checksums them for minutes); creating again would add a second node.

    Attributes:
        template_id, timeout: of the request; waited: seconds spent looking for the node after
        the timeout; new_nodes: nodes of that template that appeared meanwhile (2+ means it
        cannot tell which one is ours). The original exception is __cause__.
    """

    def __init__(
        self, template_id: str, timeout: float, waited: float, new_nodes: list[dict[str, Any]]
    ) -> None:
        if new_nodes:
            message = (
                f"Creating a node from template {template_id} timed out after {timeout:g}s and "
                f"{len(new_nodes)} new nodes of that template appeared"
            )
        else:
            message = (
                f"GNS3 has not finished creating a node from template {template_id} "
                f"({timeout:g}s, then {waited:g}s of waiting); do not create it again"
            )
        super().__init__(message)
        self.template_id = template_id
        self.timeout = timeout
        self.waited = waited
        self.new_nodes = new_nodes


class GNS3NodePartiallyCreated(GNS3Error):
    """The node exists, but a follow-up change after the create failed

    Attributes:
        node: the node as known before the failed step
        step: "name_position" or "properties"
        not_applied: the values that step tried to set
        late: the node was found by polling after the create request timed out
    The original exception is __cause__.
    """

    def __init__(
        self, node: dict[str, Any], step: str, not_applied: dict[str, Any], late: bool
    ) -> None:
        what = "name/position" if step == "name_position" else "properties"
        super().__init__(f"Node '{node.get('name')}' was created, but its {what} were not applied")
        self.node = node
        self.step = step
        self.not_applied = not_applied
        self.late = late


_BY_STATUS: dict[int, type[GNS3APIError]] = {
    401: GNS3AuthError,
    403: GNS3PermissionError,
    404: GNS3NotFoundError,
    409: GNS3ConflictError,
}


def error_detail(response: httpx.Response) -> str:
    """GNS3's error message from a response body

    GNS3 answers {"message": "..."}; FastAPI validation errors (422) answer
    {"detail": [{"loc": [...], "msg": "..."}]}. Anything else: the start of the body.
    """
    try:
        data: Any = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return response.text[:300].strip()
    if isinstance(data, dict):
        if data.get("message"):
            return str(data["message"])
        detail = data.get("detail")
        if isinstance(detail, list):
            parts = []
            for item in detail:
                if isinstance(item, dict):
                    where = ".".join(str(p) for p in item.get("loc", []) if p != "body")
                    parts.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
                else:
                    parts.append(str(item))
            return "; ".join(parts)
        if detail:
            return str(detail)
    return str(data)[:300]


def api_error(response: httpx.Response) -> GNS3APIError:
    """Build the exception for an HTTP error response (status >= 400)"""
    request = response.request
    detail = error_detail(response)
    message = (
        f"{response.status_code} {response.reason_phrase} for {request.method} {request.url.path}"
    )
    if detail:
        message = f"{message}: {detail}"
    cls = _BY_STATUS.get(response.status_code, GNS3APIError)
    return cls(message, request=request, response=response, detail=detail)
