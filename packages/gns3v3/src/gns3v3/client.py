"""Async client for the GNS3 v3 REST API

Every call goes through `request()`: it logs in when there is no token, logs in again once
when GNS3 answers 401 (access tokens expire after 24 h by default and GNS3 3.0 has no refresh
endpoint), and turns error statuses into gns3v3.errors exceptions.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.parse
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from . import find as _find
from . import links as _links
from . import nodes as _nodes
from .errors import GNS3UnsupportedError, api_error
from .version import ServerVersion, required_version

logger = logging.getLogger(__name__)

API_PREFIX = "/v3"
DEFAULT_TIMEOUT = 30.0

# httpx's "not given" marker, so timeout=None can still mean "no timeout"
USE_CLIENT_DEFAULT: Any = httpx.USE_CLIENT_DEFAULT


def timeout_message(exc: httpx.TimeoutException, request: httpx.Request) -> str:
    """Readable text for an httpx timeout (they carry an empty message)"""
    limits = request.extensions.get("timeout") or {}

    def seconds(kind: str) -> str:
        value = limits.get(kind)
        return f"{value:g}s" if isinstance(value, int | float) else "the timeout"

    call = f"{request.method} {request.url.path}"
    if isinstance(exc, httpx.ConnectTimeout):
        return (
            f"GNS3 server did not accept a connection within {seconds('connect')} ({call}); "
            "check that it is running and reachable"
        )
    if isinstance(exc, httpx.PoolTimeout):
        return (
            f"No free connection to the GNS3 server within {seconds('pool')} ({call}); "
            "earlier requests are still waiting for the server"
        )
    return (
        f"GNS3 server did not answer within {seconds('read')} ({call}). It is probably busy, "
        "e.g. reading or checksumming large disk images the first time a template is used; "
        "retry in a few minutes"
    )


class ExplainTimeouts(httpx.AsyncBaseTransport):
    """Re-raise httpx timeouts with a message

    httpx raises ReadTimeout('') and callers usually report str(e), which then says nothing
    while GNS3 is busy. Same exception type, so `except httpx.TimeoutException` still works.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return await self._inner.handle_async_request(request)
        except httpx.TimeoutException as e:
            raise type(e)(timeout_message(e, request), request=request) from e

    async def aclose(self) -> None:
        await self._inner.aclose()


def _quote(value: str) -> str:
    """One URL path segment (ids are safe already; symbol ids contain ':' and '/')"""
    return urllib.parse.quote(value, safe="")


def _parse(response: httpx.Response) -> Any:
    """JSON body, or {} for 204 / an empty body"""
    if response.status_code == 204 or not response.content:
        return {}
    return response.json()


class AsyncGNS3Client:
    """Async client for one GNS3 v3 controller

    Use it as an async context manager, or call `close()` when done:

        async with AsyncGNS3Client("192.0.2.10", 80, "admin", "secret") as gns3:
            projects = await gns3.get_projects()

    Methods return GNS3's JSON as plain dicts and lists. Endpoints without a method here can
    be called with `call("GET", "/computes")` (path relative to /v3).
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 80,
        username: str = "admin",
        password: str = "",
        *,
        use_https: bool = False,
        verify_ssl: bool = True,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        token: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        """
        Args:
            host, port: GNS3 controller address
            username, password: GNS3 user, used to log in (and again when the token expires)
            use_https: talk HTTPS instead of HTTP
            verify_ssl: check the server certificate (False for self-signed ones)
            timeout: seconds, or an httpx.Timeout, for every request unless a call overrides it
            token: an access token obtained elsewhere; used until GNS3 rejects it
            transport: custom httpx transport (tests use httpx.MockTransport)
        """
        scheme = "https" if use_https else "http"
        self.base_url = f"{scheme}://{host}:{port}"
        self.username = username
        self.password = password
        self.token: str | None = token
        self._login_lock = asyncio.Lock()
        self._server_version: ServerVersion | None = None
        inner = transport or httpx.AsyncHTTPTransport(verify=verify_ssl)
        self.client = httpx.AsyncClient(
            timeout=timeout, verify=verify_ssl, transport=ExplainTimeouts(inner)
        )

    @property
    def api_url(self) -> str:
        return self.base_url + API_PREFIX

    def _url(self, path: str) -> str:
        return self.api_url + (path if path.startswith("/") else "/" + path)

    async def close(self) -> None:
        """Close the HTTP connections"""
        await self.client.aclose()

    async def __aenter__(self) -> AsyncGNS3Client:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # ---- authentication -------------------------------------------------------------------

    async def login(self) -> str:
        """POST /v3/access/users/authenticate - log in, store and return the access token

        Raises GNS3AuthError for wrong credentials, httpx.TransportError when the server
        cannot be reached.
        """
        response = await self.client.post(
            self._url("/access/users/authenticate"),
            json={"username": self.username, "password": self.password},
        )
        if response.is_error:
            raise api_error(response)
        self.token = response.json()["access_token"]
        logger.info("Logged in to GNS3 at %s as %s", self.base_url, self.username)
        return self.token

    async def _ensure_token(self) -> str:
        """The current token, logging in first if there is none

        Concurrent callers share one login. Subclasses may override this to report a
        failed login differently (gns3-mcp turns it into its "server unavailable" message).
        """
        if not self.token:
            async with self._login_lock:
                if not self.token:  # someone else may have logged in while we waited
                    await self.login()
        assert self.token is not None
        return self.token

    async def _relogin(self, rejected_token: str | None) -> None:
        """Log in again after GNS3 rejected `rejected_token`, unless another call already did"""
        async with self._login_lock:
            if self.token == rejected_token:
                logger.info("GNS3 rejected the access token; logging in again")
                self.token = None
                await self.login()

    def _auth_headers(self, token: str | None, headers: dict[str, str] | None) -> dict[str, str]:
        merged = dict(headers or {})
        if token:
            merged["Authorization"] = f"Bearer {token}"
        return merged

    # ---- generic requests -----------------------------------------------------------------

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        content: str | bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | httpx.Timeout | None = USE_CLIENT_DEFAULT,
        auth: bool = True,
    ) -> httpx.Response:
        """Send one request to `path` (relative to /v3) and return the response

        Logs in when needed and once more after a 401. Raises GNS3APIError (by status:
        GNS3AuthError, GNS3NotFoundError, ...) for error statuses.

        Args:
            timeout: seconds or httpx.Timeout for this call; None = no timeout
            auth: False for the few public endpoints (GET /version)
        """
        url = self._url(path)
        for attempt in (1, 2):
            token = await self._ensure_token() if auth else None
            response = await self.client.request(
                method,
                url,
                params=params,
                json=json,
                content=content,
                headers=self._auth_headers(token, headers),
                timeout=timeout,
            )
            if response.status_code == 401 and auth and attempt == 1:
                await self._relogin(token)
                continue
            if response.is_error:
                raise api_error(response)
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    async def call(self, method: str, path: str, **kwargs: Any) -> Any:
        """`request()` and return the JSON body ({} for 204 / an empty body)"""
        return _parse(await self.request(method, path, **kwargs))

    @asynccontextmanager
    async def stream(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: float | httpx.Timeout | None = USE_CLIENT_DEFAULT,
        auth: bool = True,
    ) -> AsyncIterator[httpx.Response]:
        """Streamed response (notifications, pcap, project export), same auth rules as request()

        async with gns3.stream("GET", "/notifications", timeout=None) as response:
            async for line in response.aiter_lines():
                ...
        """
        url = self._url(path)
        for attempt in (1, 2):
            token = await self._ensure_token() if auth else None
            retry = False
            async with self.client.stream(
                method,
                url,
                params=params,
                json=json,
                headers=self._auth_headers(token, None),
                timeout=timeout,
            ) as response:
                if response.status_code == 401 and auth and attempt == 1:
                    retry = True
                elif response.is_error:
                    await response.aread()
                    raise api_error(response)
                else:
                    yield response
                    return
            if retry:
                await self._relogin(token)

    # ---- server version and features ------------------------------------------------------

    async def get_version(self) -> dict[str, Any]:
        """GET /v3/version - server version (no login needed)"""
        result: dict[str, Any] = await self.call("GET", "/version", auth=False)
        return result

    async def server_version(self, refresh: bool = False) -> ServerVersion:
        """The server's version, read once and cached"""
        if self._server_version is None or refresh:
            data = await self.get_version()
            self._server_version = ServerVersion.parse(str(data.get("version", "")))
        return self._server_version

    async def supports(self, feature: str) -> bool:
        """True if the server has `feature` (a name from gns3v3.FEATURES)"""
        major, minor = required_version(feature)
        return (await self.server_version()).at_least(major, minor)

    async def require(self, feature: str) -> None:
        """Raise GNS3UnsupportedError if the server lacks `feature`"""
        if not await self.supports(feature):
            major, minor = required_version(feature)
            raise GNS3UnsupportedError(
                feature, str(await self.server_version()), f"{major}.{minor}"
            )

    # ---- projects -------------------------------------------------------------------------

    async def get_projects(self) -> list[dict[str, Any]]:
        """GET /v3/projects - all projects"""
        result: list[dict[str, Any]] = await self.call("GET", "/projects")
        return result

    async def create_project(self, name: str, path: str | None = None) -> dict[str, Any]:
        """POST /v3/projects - create a project (GNS3 opens it)"""
        payload: dict[str, Any] = {"name": name}
        if path:
            payload["path"] = path
        result: dict[str, Any] = await self.call("POST", "/projects", json=payload)
        return result

    async def open_project(self, project_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/open"""
        result: dict[str, Any] = await self.call("POST", f"/projects/{project_id}/open", json={})
        return result

    async def close_project(self, project_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/close ({} - GNS3 answers 204)"""
        result: dict[str, Any] = await self.call("POST", f"/projects/{project_id}/close", json={})
        return result

    async def delete_project(self, project_id: str) -> None:
        """DELETE /v3/projects/{id} - delete a project and its files"""
        await self.request("DELETE", f"/projects/{project_id}")

    async def get_snapshots(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/snapshots"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/snapshots")
        return result

    async def get_project_file(self, project_id: str, file_path: str) -> str:
        """GET /v3/projects/{id}/files/{path} - a text file in the project folder"""
        response = await self.request("GET", f"/projects/{project_id}/files/{file_path}")
        return response.text

    async def write_project_file(
        self, project_id: str, file_path: str, content: str | bytes
    ) -> None:
        """POST /v3/projects/{id}/files/{path} - write a file in the project folder"""
        await self.request("POST", f"/projects/{project_id}/files/{file_path}", content=content)

    # ---- nodes ----------------------------------------------------------------------------

    async def get_nodes(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/nodes"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/nodes")
        return result

    async def _node_action(self, project_id: str, node_id: str, action: str) -> dict[str, Any]:
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/nodes/{node_id}/{action}", json={}
        )
        return result

    async def start_node(self, project_id: str, node_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/nodes/{node_id}/start"""
        return await self._node_action(project_id, node_id, "start")

    async def stop_node(self, project_id: str, node_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/nodes/{node_id}/stop"""
        return await self._node_action(project_id, node_id, "stop")

    async def suspend_node(self, project_id: str, node_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/nodes/{node_id}/suspend"""
        return await self._node_action(project_id, node_id, "suspend")

    async def reload_node(self, project_id: str, node_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/nodes/{node_id}/reload"""
        return await self._node_action(project_id, node_id, "reload")

    async def update_node(
        self, project_id: str, node_id: str, properties: dict[str, Any]
    ) -> dict[str, Any]:
        """PUT /v3/projects/{id}/nodes/{node_id}

        GNS3 ignores keys it does not know for the node type without an error: top-level
        NodeUpdate fields (name, x, y, console_type, ...) go at the top, type-specific ones
        (ram, adapters, hda_disk_image, ...) under "properties".
        """
        result: dict[str, Any] = await self.call(
            "PUT", f"/projects/{project_id}/nodes/{node_id}", json=properties
        )
        return result

    async def delete_node(self, project_id: str, node_id: str) -> None:
        """DELETE /v3/projects/{id}/nodes/{node_id}"""
        await self.request("DELETE", f"/projects/{project_id}/nodes/{node_id}")

    async def create_node_from_template(
        self,
        project_id: str,
        template_id: str,
        payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/templates/{template_id} - add a node from a template

        payload: x, y, name, compute_id. GNS3 ignores other node settings here; apply them
        with update_node afterwards. The first use of a template with big disk images can
        take minutes; pass a longer `timeout` (seconds) for that.
        """
        result: dict[str, Any] = await self.call(
            "POST",
            f"/projects/{project_id}/templates/{template_id}",
            json=payload,
            timeout=USE_CLIENT_DEFAULT if timeout is None else timeout,
        )
        return result

    async def get_node_file(self, project_id: str, node_id: str, file_path: str) -> str:
        """GET /v3/projects/{id}/nodes/{node_id}/files/{path} - a file inside the node

        file_path is relative to the node's root, e.g. 'etc/network/interfaces' (Docker).
        """
        response = await self.request(
            "GET", f"/projects/{project_id}/nodes/{node_id}/files/{file_path}"
        )
        return response.text

    async def write_node_file(
        self, project_id: str, node_id: str, file_path: str, content: str
    ) -> None:
        """POST /v3/projects/{id}/nodes/{node_id}/files/{path} - write a file inside the node"""
        await self.request(
            "POST",
            f"/projects/{project_id}/nodes/{node_id}/files/{file_path}",
            content=content,
            headers={"Content-Type": "text/plain"},
        )

    # ---- links ----------------------------------------------------------------------------

    async def get_links(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/links"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/links")
        return result

    async def create_link(
        self, project_id: str, link_spec: dict[str, Any], timeout: float = 10.0
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/links

        link_spec: {"nodes": [{"node_id", "adapter_number", "port_number"}, {...}]}
        """
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/links", json=link_spec, timeout=timeout
        )
        return result

    async def delete_link(self, project_id: str, link_id: str, timeout: float = 10.0) -> None:
        """DELETE /v3/projects/{id}/links/{link_id}"""
        await self.request("DELETE", f"/projects/{project_id}/links/{link_id}", timeout=timeout)

    # ---- templates ------------------------------------------------------------------------

    async def get_templates(self) -> list[dict[str, Any]]:
        """GET /v3/templates"""
        result: list[dict[str, Any]] = await self.call("GET", "/templates")
        return result

    async def get_template(self, template_id: str) -> dict[str, Any]:
        """GET /v3/templates/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/templates/{template_id}")
        return result

    # ---- drawings -------------------------------------------------------------------------

    async def get_drawings(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/drawings"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/drawings")
        return result

    async def create_drawing(self, project_id: str, drawing_data: dict[str, Any]) -> dict[str, Any]:
        """POST /v3/projects/{id}/drawings - drawing_data: svg, x, y, z, locked, rotation"""
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/drawings", json=drawing_data
        )
        return result

    async def update_drawing(
        self, project_id: str, drawing_id: str, drawing_data: dict[str, Any]
    ) -> dict[str, Any]:
        """PUT /v3/projects/{id}/drawings/{drawing_id}"""
        result: dict[str, Any] = await self.call(
            "PUT", f"/projects/{project_id}/drawings/{drawing_id}", json=drawing_data
        )
        return result

    async def delete_drawing(self, project_id: str, drawing_id: str) -> None:
        """DELETE /v3/projects/{id}/drawings/{drawing_id}"""
        await self.request("DELETE", f"/projects/{project_id}/drawings/{drawing_id}")

    # ---- symbols --------------------------------------------------------------------------

    async def get_symbol_raw(self, symbol_id: str) -> bytes:
        """GET /v3/symbols/{symbol_id}/raw - symbol image bytes (PNG/SVG)

        symbol_id as GNS3 gives it on nodes, e.g. ':/symbols/classic/router.svg'.
        """
        response = await self.request("GET", f"/symbols/{_quote(symbol_id)}/raw")
        return response.content

    # ---- lookups and checked operations (gns3v3.find, .nodes, .links) ---------------------

    async def find_project(self, name: str) -> dict[str, Any] | None:
        """The project with this exact name, or None (GNS3AmbiguousNameError if several)"""
        return await _find.find_project(self, name)

    async def find_node(self, project_id: str, name: str) -> dict[str, Any] | None:
        """The node with this exact name in an opened project, or None"""
        return await _find.find_node(self, project_id, name)

    async def find_template(self, name: str) -> dict[str, Any] | None:
        """The template with this exact name, or None"""
        return await _find.find_template(self, name)

    async def load_topology(self, project_id: str) -> _links.Topology:
        """Nodes, links and port usage of an opened project (see gns3v3.links.Topology)"""
        return await _links.Topology.load(self, project_id)

    async def find_link(
        self,
        project_id: str,
        node_a: str,
        port_a: _links.PortSpec,
        node_b: str,
        port_b: _links.PortSpec,
    ) -> dict[str, Any] | None:
        """The link between two ports (name or (adapter, port) each), or None"""
        return await _links.find_link(self, project_id, node_a, port_a, node_b, port_b)

    async def add_node(
        self,
        project_id: str,
        template_id: str,
        x: int = 0,
        y: int = 0,
        name: str | None = None,
        compute_id: str = "local",
        properties: dict[str, Any] | None = None,
        timeout: float = _nodes.DEFAULT_CREATE_TIMEOUT,
        recovery_wait: float = _nodes.DEFAULT_RECOVERY_WAIT,
    ) -> _nodes.CreatedNode:
        """Create a node from a template with name, position and properties applied

        See gns3v3.nodes.add_node: survives a slow first use of big templates, reports
        properties GNS3 ignored (CreatedNode.unapplied).
        """
        return await _nodes.add_node(
            self,
            project_id,
            template_id,
            x=x,
            y=y,
            name=name,
            compute_id=compute_id,
            properties=properties,
            timeout=timeout,
            recovery_wait=recovery_wait,
        )

    async def update_node_properties(
        self,
        project_id: str,
        node_id: str,
        properties: dict[str, Any],
        node_type: str | None = None,
    ) -> _nodes.NodeUpdate:
        """Change node settings (GNS3 names), each where GNS3 reads it; reports what did not stick"""
        return await _nodes.update_node_properties(self, project_id, node_id, properties, node_type)

    async def wait_for_node_status(
        self,
        project_id: str,
        node_id: str,
        status: str,
        attempts: int = 12,
        interval: float = _nodes.DEFAULT_POLL_INTERVAL,
    ) -> int:
        """Poll until the node reports `status`; number of checks it took, 0 if it did not come"""
        return await _nodes.wait_for_node_status(
            self, project_id, node_id, status, attempts=attempts, interval=interval
        )
