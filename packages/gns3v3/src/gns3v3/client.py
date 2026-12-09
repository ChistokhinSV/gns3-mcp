"""Async client for the GNS3 v3 REST API

Every call goes through `request()`: it logs in when there is no token, logs in again once
when GNS3 answers 401 (access tokens expire after 24 h by default and GNS3 3.0 has no refresh
endpoint), and turns error statuses into gns3v3.errors exceptions.
"""

from __future__ import annotations

import asyncio
import logging
import os
import urllib.parse
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx

from . import access as _access
from . import capture as _capture
from . import drawings as _drawings
from . import find as _find
from . import images as _images
from . import links as _links
from . import nodes as _nodes
from . import notifications as _notifications
from . import transfer as _transfer
from .errors import GNS3APIError, GNS3Error, GNS3NotFoundError, GNS3UnsupportedError, api_error
from .transfer import TRANSFER_TIMEOUT, ProgressCallback, UploadSource
from .version import ServerVersion, required_version

logger = logging.getLogger(__name__)

API_PREFIX = "/v3"
DEFAULT_TIMEOUT = 30.0

# Seconds to wait for whole-project node actions and node copies: GNS3 works through the nodes
# three at a time and answers when all are done
BULK_TIMEOUT = 600.0

# Dynamips Idle-PC calculations: GNS3 itself allows 240 s
IDLEPC_TIMEOUT = 300.0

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


def _quote_path(value: str) -> str:
    """A relative path in the URL ("dir/disk.qcow2"): '/' kept, the rest quoted (GNS3 unquotes)"""
    return urllib.parse.quote(value, safe="/")


def _flag(value: bool) -> str:
    """A query flag as FastAPI reads it"""
    return "true" if value else "false"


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
        content: str | bytes | Callable[[], AsyncIterator[bytes]] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | httpx.Timeout | None = USE_CLIENT_DEFAULT,
        auth: bool = True,
    ) -> httpx.Response:
        """Send one request to `path` (relative to /v3) and return the response

        Logs in when needed and once more after a 401. Raises GNS3APIError (by status:
        GNS3AuthError, GNS3NotFoundError, ...) for error statuses.

        Args:
            content: the body as text or bytes, or a function returning an async iterator of
                bytes for a streamed body; the function is called again for the retry after
                a 401, because a stream can be sent only once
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
                content=content() if callable(content) else content,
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

    async def upload(
        self,
        method: str,
        path: str,
        source: UploadSource,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
        progress: ProgressCallback | None = None,
    ) -> Any:
        """Send a file (path) or bytes as a streamed body; returns the JSON answer

        The file is read in chunks while it is sent, never whole (gns3v3.transfer).
        progress(bytes_done, bytes_total) is called after each chunk. After a 401 the body is
        sent again with the new token.
        """
        return await self.call(
            method,
            path,
            params=params,
            content=lambda: _transfer.iter_source(source, progress),
            headers={"Content-Type": "application/octet-stream"},
            timeout=timeout,
        )

    async def download(
        self,
        method: str,
        path: str,
        dest: str | os.PathLike[str],
        *,
        params: dict[str, Any] | None = None,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
        progress: ProgressCallback | None = None,
    ) -> int:
        """Save a streamed response body to the file `dest`; returns the bytes written

        Written to `<dest>.part` and renamed when complete. progress(bytes_done, bytes_total or
        None) is called after each chunk.
        """
        async with self.stream(method, path, params=params, timeout=timeout) as response:
            return await _transfer.save_response(response, dest, progress)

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

    # ---- controller ---------------------------------------------------------------------

    async def check_version(self, version: str) -> dict[str, Any]:
        """POST /v3/version - check that the server runs `version` ("3.0.6"); answers
        {"version": ...}, GNS3ConflictError when it runs another one"""
        result: dict[str, Any] = await self.call("POST", "/version", json={"version": version})
        return result

    async def get_statistics(self) -> list[dict[str, Any]]:
        """GET /v3/statistics - CPU, memory, swap and disk use of each compute, as
        [{"compute_id", "compute_name", "statistics": {...}}, ...] (computes GNS3 cannot
        reach are left out)"""
        result: list[dict[str, Any]] = await self.call("GET", "/statistics")
        return result

    async def get_iou_license(self) -> dict[str, Any]:
        """GET /v3/iou_license - {"iourc_content", "license_check"}; the content is a license
        key: do not log it"""
        result: dict[str, Any] = await self.call("GET", "/iou_license")
        return result

    async def update_iou_license(self, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/iou_license - change iourc_content and/or license_check

        GNS3 wants both fields; the one not in `changes` is sent as it is now.
        """
        body = {**await self.get_iou_license(), **changes}
        result: dict[str, Any] = await self.call("PUT", "/iou_license", json=body)
        return result

    async def reload_controller(self) -> None:
        """POST /v3/reload - GNS3 re-reads its settings, closes and forgets projects deleted
        from disk, and loads projects added on disk"""
        await self.call("POST", "/reload")

    async def shutdown_controller(self) -> None:
        """POST /v3/shutdown - close every project and stop the GNS3 server process

        Only a server started as local accepts it (403 "You can only stop a local server"
        otherwise). Nothing answers afterwards until someone starts GNS3 again.
        """
        await self.call("POST", "/shutdown")

    # ---- computes -------------------------------------------------------------------------

    async def get_computes(self) -> list[dict[str, Any]]:
        """GET /v3/computes - the computes (servers that run nodes) added to this controller

        The built-in "local" compute is not listed (GNS3 keeps it out of its database);
        compute_id "local" still works for the routes below that take one.
        """
        result: list[dict[str, Any]] = await self.call("GET", "/computes")
        return result

    async def get_compute(self, compute_id: str) -> dict[str, Any]:
        """GET /v3/computes/{id} - one added compute; its password reads "**********"

        Not for "local": GNS3 3.0 looks the id up as a UUID and answers 500.
        """
        result: dict[str, Any] = await self.call("GET", f"/computes/{_quote(compute_id)}")
        return result

    async def create_compute(
        self, compute: dict[str, Any], *, connect: bool = False
    ) -> dict[str, Any]:
        """POST /v3/computes - add a compute (another GNS3 server that runs nodes)

        compute: protocol ("http" or "https"), host, port, user, password; optional name and
        compute_id (an id in use answers 400). GNS3 3.0 needs a password: without one it
        answers 500 and stores nothing, so this raises GNS3UnsupportedError there.
        connect=True makes GNS3 connect at once (an unreachable host fails the call);
        otherwise it connects when the compute is first needed or on connect_compute().
        """
        if not compute.get("password"):
            await self.require("compute_without_password")
        result: dict[str, Any] = await self.call(
            "POST", "/computes", params={"connect": _flag(connect)}, json=compute
        )
        return result

    async def update_compute(self, compute_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/computes/{id} - change protocol, host, port, user, password or name"""
        result: dict[str, Any] = await self.call(
            "PUT", f"/computes/{_quote(compute_id)}", json=changes
        )
        return result

    async def delete_compute(self, compute_id: str) -> None:
        """DELETE /v3/computes/{id} - remove an added compute (404 if there is none)"""
        await self.call("DELETE", f"/computes/{_quote(compute_id)}")

    async def connect_compute(self, compute_id: str) -> None:
        """POST /v3/computes/{id}/connect - connect GNS3 to the compute now (nothing if it is
        connected; 409 with GNS3's reason when the host does not answer)"""
        await self.call("POST", f"/computes/{_quote(compute_id)}/connect")

    async def get_compute_docker_images(self, compute_id: str = "local") -> list[dict[str, Any]]:
        """GET /v3/computes/{id}/docker/images - the Docker images on that compute, as
        [{"image": "name:tag"}, ...] (409 when GNS3 cannot reach the compute)"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/computes/{_quote(compute_id)}/docker/images"
        )
        return result

    async def get_compute_virtualbox_vms(self, compute_id: str = "local") -> list[dict[str, Any]]:
        """GET /v3/computes/{id}/virtualbox/vms - [{"vmname", "ram"}, ...] (409 when
        VirtualBox is not installed there)"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/computes/{_quote(compute_id)}/virtualbox/vms"
        )
        return result

    async def get_compute_vmware_vms(self, compute_id: str = "local") -> list[dict[str, Any]]:
        """GET /v3/computes/{id}/vmware/vms - [{"vmname", "vmx_path"}, ...] (409 when VMware
        is not installed there)"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/computes/{_quote(compute_id)}/vmware/vms"
        )
        return result

    async def get_compute_auto_idlepc(
        self, platform: str, image: str, ram: int, compute_id: str = "local"
    ) -> str:
        """POST /v3/computes/{id}/dynamips/auto_idlepc - the Idle-PC value for an IOS image
        (platform such as "c7200", image file name, ram in MB) without a project of yours

        GNS3 makes a temporary project named "AUTOIDLEPC" with one router, measures, and
        deletes it. It first deletes every project with that name, so never give one of
        yours that name. Takes up to minutes.
        """
        result: dict[str, Any] = await self.call(
            "POST",
            f"/computes/{_quote(compute_id)}/dynamips/auto_idlepc",
            json={"platform": platform, "image": image, "ram": ram},
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, read=IDLEPC_TIMEOUT),
        )
        return str(result.get("idlepc", ""))

    # ---- notifications --------------------------------------------------------------------

    def notifications(
        self,
        project_id: str | None = None,
        *,
        pings: bool = False,
        reconnect: bool = True,
        read_timeout: float = _notifications.NOTIFICATION_READ_TIMEOUT,
        retry_delay: float = _notifications.RETRY_DELAY,
        max_retry_delay: float = _notifications.MAX_RETRY_DELAY,
    ) -> _notifications.NotificationStream:
        """The controller's notifications (no project_id: projects, computes, templates, some
        log messages) or one project's (nodes, links, drawings, snapshot restores, log
        messages), reconnecting after a dropped connection. Async only:

            async for event in gns3.notifications(project_id):
                print(event["action"], event["event"])

        See gns3v3.notifications.NotificationStream.
        """
        return _notifications.NotificationStream(
            self,
            project_id,
            pings=pings,
            reconnect=reconnect,
            read_timeout=read_timeout,
            retry_delay=retry_delay,
            max_retry_delay=max_retry_delay,
        )

    # ---- projects -------------------------------------------------------------------------

    async def get_projects(self) -> list[dict[str, Any]]:
        """GET /v3/projects - all projects"""
        result: list[dict[str, Any]] = await self.call("GET", "/projects")
        return result

    async def get_project(self, project_id: str) -> dict[str, Any]:
        """GET /v3/projects/{id} - one project, opened or closed"""
        result: dict[str, Any] = await self.call("GET", f"/projects/{project_id}")
        return result

    async def update_project(self, project_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/projects/{id} - change project settings; only the keys given change

        changes (GNS3's ProjectUpdate): name, auto_open, auto_close, auto_start, scene_width,
        scene_height, zoom, show_layers, snap_to_grid, show_grid, grid_size,
        drawing_grid_size, show_interface_labels, supplier, variables, path.

        A new name also renews the project's pool record on GNS3 3.0, which keeps the old
        name there (see gns3v3.access.renew_pool_record).
        """
        result: dict[str, Any] = await self.call("PUT", f"/projects/{project_id}", json=changes)
        if "name" in changes and not await self.supports("pool_records"):
            await _access.renew_pool_record(self, project_id, result.get("name"))
        return result

    async def load_project(self, path: str) -> dict[str, Any]:
        """POST /v3/projects/load - open a .gns3 file that is on the GNS3 server's disk

        path: the file's path on the server, not on this machine. GNS3 refuses it (403) unless
        the server runs with its `local` setting on. Returns the project, opened.
        """
        result: dict[str, Any] = await self.call("POST", "/projects/load", json={"path": path})
        return result

    async def duplicate_project(
        self,
        project_id: str,
        name: str,
        *,
        reset_mac_addresses: bool = False,
        options: dict[str, Any] | None = None,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/duplicate - copy a project under a new name

        GNS3 copies the files (an export and import inside the server), so big projects take a
        while. options: other ProjectDuplicate fields (path, auto_open, auto_close, ...).
        Returns the new project.
        """
        payload: dict[str, Any] = {**(options or {}), "name": name}
        if reset_mac_addresses:
            payload["reset_mac_addresses"] = True
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/duplicate", json=payload, timeout=timeout
        )
        return result

    async def export_project(
        self,
        project_id: str,
        dest: str | os.PathLike[str],
        *,
        include_snapshots: bool = False,
        include_images: bool = False,
        reset_mac_addresses: bool = False,
        keep_compute_ids: bool = False,
        compression: str | None = None,
        compression_level: int | None = None,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
        progress: ProgressCallback | None = None,
    ) -> int:
        """GET /v3/projects/{id}/export - save the project as a portable archive in `dest`

        The archive streams to the file (via `<dest>.part`); returns its size in bytes.
        compression: "zip", "zstd", "bzip2", "lzma" or "none"; None = GNS3's default ("zstd"
        on 3.0). compression_level: 0-9 for zip, 1-9 bzip2, 1-22 zstd, none for the others.
        include_images puts the disk images in the archive (can be many GB). GNS3 sends no
        size, so progress gets None as the total.
        """
        params: dict[str, Any] = {
            "include_snapshots": _flag(include_snapshots),
            "include_images": _flag(include_images),
            "reset_mac_addresses": _flag(reset_mac_addresses),
            "keep_compute_ids": _flag(keep_compute_ids),
        }
        if compression is not None:
            params["compression"] = compression
        if compression_level is not None:
            params["compression_level"] = compression_level
        return await self.download(
            "GET",
            f"/projects/{project_id}/export",
            dest,
            params=params,
            timeout=timeout,
            progress=progress,
        )

    async def import_project(
        self,
        source: UploadSource,
        *,
        name: str | None = None,
        project_id: str | None = None,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/import - create a project from a portable archive

        source: the archive's path (streamed, never read whole) or its bytes. name: the new
        project's name (default: the one in the archive). project_id: id for the new project
        (default: a new UUID; GNS3 refuses an id in use). GNS3 stores the whole archive before
        it extracts it, so the answer comes after the upload plus the extraction. Returns the
        new project, closed (open it to read its nodes and links).
        """
        new_id = project_id or str(uuid.uuid4())
        result: dict[str, Any] = await self.upload(
            "POST",
            f"/projects/{new_id}/import",
            source,
            params={"name": name} if name else None,
            timeout=timeout,
            progress=progress,
        )
        return result

    async def create_project(
        self, name: str, path: str | None = None, project_id: str | None = None
    ) -> dict[str, Any]:
        """POST /v3/projects - create a project (GNS3 opens it); project_id: a UUID of your
        choice, GNS3 picks one when not given"""
        payload: dict[str, Any] = {"name": name}
        if path:
            payload["path"] = path
        if project_id:
            payload["project_id"] = project_id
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
        """DELETE /v3/projects/{id} - delete a project and its files

        On GNS3 3.0 also removes the project's pool record, which keeps it listed in its
        pools and its name taken (see gns3v3.access.forget_pool_record).
        """
        await self.request("DELETE", f"/projects/{project_id}")
        if not await self.supports("pool_records"):
            await _access.forget_pool_record(self, project_id)

    async def get_snapshots(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/snapshots"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/snapshots")
        return result

    async def create_snapshot(
        self,
        project_id: str,
        name: str,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/snapshots - save the project's current state

        GNS3 writes an archive of the project (without images) into its snapshots folder, so
        big projects take a while. Returns the snapshot (snapshot_id, name, created_at).
        """
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/snapshots", json={"name": name}, timeout=timeout
        )
        return result

    async def delete_snapshot(self, project_id: str, snapshot_id: str) -> None:
        """DELETE /v3/projects/{id}/snapshots/{snapshot_id}"""
        await self.request("DELETE", f"/projects/{project_id}/snapshots/{snapshot_id}")

    async def restore_snapshot(
        self,
        project_id: str,
        snapshot_id: str,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/snapshots/{snapshot_id}/restore - go back to a snapshot

        Replaces the project's nodes, links and files with the snapshot's; changes made since
        are lost. GNS3 closes and re-opens the project. Returns the project, opened.
        The reload gives every snapshot of the project a new snapshot_id: find snapshots again
        by name (find_snapshot) afterwards.
        """
        result: dict[str, Any] = await self.call(
            "POST",
            f"/projects/{project_id}/snapshots/{snapshot_id}/restore",
            json={},
            timeout=timeout,
        )
        return result

    async def download_project_file(
        self,
        project_id: str,
        file_path: str,
        dest: str | os.PathLike[str],
        progress: ProgressCallback | None = None,
    ) -> int:
        """GET /v3/projects/{id}/files/{path} - save any file of the project folder to `dest`

        For binary or big files; get_project_file returns small text files as a string.
        Returns the bytes written.
        """
        return await self.download(
            "GET",
            f"/projects/{project_id}/files/{_quote_path(file_path)}",
            dest,
            progress=progress,
        )

    async def get_project_file(self, project_id: str, file_path: str) -> str:
        """GET /v3/projects/{id}/files/{path} - a text file in the project folder"""
        response = await self.request(
            "GET", f"/projects/{project_id}/files/{_quote_path(file_path)}"
        )
        return response.text

    async def write_project_file(
        self, project_id: str, file_path: str, content: str | bytes
    ) -> None:
        """POST /v3/projects/{id}/files/{path} - write a file in the project folder"""
        await self.request(
            "POST", f"/projects/{project_id}/files/{_quote_path(file_path)}", content=content
        )

    async def get_project_stats(self, project_id: str) -> dict[str, Any]:
        """GET /v3/projects/{id}/stats - {"nodes", "links", "drawings", "snapshots"} counts"""
        result: dict[str, Any] = await self.call("GET", f"/projects/{project_id}/stats")
        return result

    async def is_project_locked(self, project_id: str) -> bool:
        """GET /v3/projects/{id}/locked - True when every node and drawing is locked

        A project without nodes and drawings counts as locked.
        """
        return bool(await self.call("GET", f"/projects/{project_id}/locked"))

    async def lock_project(self, project_id: str) -> None:
        """POST /v3/projects/{id}/lock - lock every node and drawing (none can be moved or
        deleted until unlocked)"""
        await self.request("POST", f"/projects/{project_id}/lock", json={})

    async def unlock_project(self, project_id: str) -> None:
        """POST /v3/projects/{id}/unlock - unlock every node and drawing"""
        await self.request("POST", f"/projects/{project_id}/unlock", json={})

    # ---- nodes ----------------------------------------------------------------------------

    async def get_nodes(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/nodes"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/nodes")
        return result

    async def get_node(self, project_id: str, node_id: str) -> dict[str, Any]:
        """GET /v3/projects/{id}/nodes/{node_id} - one node"""
        result: dict[str, Any] = await self.call("GET", f"/projects/{project_id}/nodes/{node_id}")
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
            "GET", f"/projects/{project_id}/nodes/{node_id}/files/{_quote_path(file_path)}"
        )
        return response.text

    async def download_node_file(
        self,
        project_id: str,
        node_id: str,
        file_path: str,
        dest: str | os.PathLike[str],
        progress: ProgressCallback | None = None,
    ) -> int:
        """GET /v3/projects/{id}/nodes/{node_id}/files/{path} - save a file of the node to
        `dest` (binary-safe; get_node_file returns text). Returns the bytes written."""
        return await self.download(
            "GET",
            f"/projects/{project_id}/nodes/{node_id}/files/{_quote_path(file_path)}",
            dest,
            progress=progress,
        )

    async def write_node_file(
        self, project_id: str, node_id: str, file_path: str, content: str | bytes
    ) -> None:
        """POST /v3/projects/{id}/nodes/{node_id}/files/{path} - write a file inside the node

        Text is sent as text/plain, bytes as application/octet-stream.
        """
        content_type = "text/plain" if isinstance(content, str) else "application/octet-stream"
        await self.request(
            "POST",
            f"/projects/{project_id}/nodes/{node_id}/files/{_quote_path(file_path)}",
            content=content,
            headers={"Content-Type": content_type},
        )

    async def _all_nodes_action(self, project_id: str, action: str, timeout: float | None) -> None:
        await self.request(
            "POST",
            f"/projects/{project_id}/nodes/{action}",
            json={},
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, read=timeout),
        )

    async def start_all_nodes(self, project_id: str, timeout: float | None = BULK_TIMEOUT) -> None:
        """POST /v3/projects/{id}/nodes/start - start every node of the project

        GNS3 starts them three at a time and answers when all are done. If some fail it
        still tries the rest, then reports one of the failures only: read the nodes back to
        see which ones run. timeout: seconds to wait for the answer (None = no limit).
        """
        await self._all_nodes_action(project_id, "start", timeout)

    async def stop_all_nodes(self, project_id: str, timeout: float | None = BULK_TIMEOUT) -> None:
        """POST /v3/projects/{id}/nodes/stop - stop every node (three at a time, as start);
        switches and hubs keep running"""
        await self._all_nodes_action(project_id, "stop", timeout)

    async def suspend_all_nodes(
        self, project_id: str, timeout: float | None = BULK_TIMEOUT
    ) -> None:
        """POST /v3/projects/{id}/nodes/suspend - suspend every node that supports it

        The others (VPCS, switches) keep running without an error.
        """
        await self._all_nodes_action(project_id, "suspend", timeout)

    async def reload_all_nodes(self, project_id: str, timeout: float | None = BULK_TIMEOUT) -> None:
        """POST /v3/projects/{id}/nodes/reload - stop every node, then start every node

        Nodes that were stopped before are started too (GNS3 3.0.6).
        """
        await self._all_nodes_action(project_id, "reload", timeout)

    async def reset_all_consoles(self, project_id: str) -> None:
        """POST /v3/projects/{id}/nodes/console/reset - reset the console of every node"""
        await self.request("POST", f"/projects/{project_id}/nodes/console/reset", json={})

    async def reset_node_console(self, project_id: str, node_id: str) -> None:
        """POST /v3/projects/{id}/nodes/{node_id}/console/reset - drop the console's
        connections and start it again (a console nobody can connect to any more)"""
        await self.request("POST", f"/projects/{project_id}/nodes/{node_id}/console/reset", json={})

    async def duplicate_node(
        self,
        project_id: str,
        node_id: str,
        x: int,
        y: int,
        z: int = 0,
        name: str | None = None,
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/nodes/{node_id}/duplicate - a copy of the node at (x, y)

        The copy gets the node's settings, files and disks, a new console port and the next
        free name GNS3 derives from the original's (PC2 -> PC3); name: rename it right away
        (one more PUT). The node must be stopped (switches and hubs need not): GNS3 answers
        409 for a running node and for types it cannot copy. Returns the new node.
        """
        result: dict[str, Any] = await self.call(
            "POST",
            f"/projects/{project_id}/nodes/{node_id}/duplicate",
            json={"x": x, "y": y, "z": z},
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, read=BULK_TIMEOUT),
        )
        if name is not None and result.get("name") != name:
            result = await self.update_node(project_id, result["node_id"], {"name": name})
        return result

    async def get_node_links(self, project_id: str, node_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/nodes/{node_id}/links - the links connected to the node"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/projects/{project_id}/nodes/{node_id}/links"
        )
        return result

    async def isolate_node(self, project_id: str, node_id: str) -> None:
        """POST /v3/projects/{id}/nodes/{node_id}/isolate - suspend every link of the node

        The node keeps running; its links carry no traffic until unisolate_node (or
        resume_link on each).
        """
        await self.request("POST", f"/projects/{project_id}/nodes/{node_id}/isolate", json={})

    async def unisolate_node(self, project_id: str, node_id: str) -> list[dict[str, Any]]:
        """Resume every suspended link of the node; returns the node's links afterwards

        Links that were suspended before isolate_node are resumed too. On GNS3 3.0 a link
        without filters is created again to really resume it (new link_id): see
        gns3v3.links.unisolate_node.
        """
        return await _links.unisolate_node(self, project_id, node_id)

    async def create_node_disk_image(
        self,
        project_id: str,
        node_id: str,
        disk_name: str,
        format: str,
        size: int,
        options: dict[str, Any] | None = None,
    ) -> None:
        """POST /v3/projects/{id}/nodes/{node_id}/qemu/disk_image/{disk_name}

        A new empty disk image in the Qemu node's own folder; attach it with update_node
        (e.g. {"properties": {"hdb_disk_image": disk_name}}). format: "qcow2", "qcow", "vpc",
        "vdi" or "raw"; vmdk cannot be made (GNS3 3.0 and 3.1 accept only the spelling
        "vdmk", which qemu-img rejects). size: in megabytes. options as for
        create_qemu_image. GNS3 refuses a name that exists (409), and nodes that are not
        Qemu (400).
        """
        payload: dict[str, Any] = {**(options or {}), "format": format, "size": size}
        await self.request(
            "POST",
            f"/projects/{project_id}/nodes/{node_id}/qemu/disk_image/{_quote_path(disk_name)}",
            json=payload,
        )

    async def extend_node_disk_image(
        self, project_id: str, node_id: str, disk_name: str, extend: int
    ) -> None:
        """PUT /v3/projects/{id}/nodes/{node_id}/qemu/disk_image/{disk_name} - grow a disk
        image in the Qemu node's folder by `extend` megabytes (GNS3 cannot shrink one)"""
        await self.request(
            "PUT",
            f"/projects/{project_id}/nodes/{node_id}/qemu/disk_image/{_quote_path(disk_name)}",
            json={"extend": extend},
        )

    async def delete_node_disk_image(self, project_id: str, node_id: str, disk_name: str) -> None:
        """DELETE /v3/projects/{id}/nodes/{node_id}/qemu/disk_image/{disk_name} - delete a disk
        image from the Qemu node's folder"""
        await self.request(
            "DELETE",
            f"/projects/{project_id}/nodes/{node_id}/qemu/disk_image/{_quote_path(disk_name)}",
        )

    async def get_idlepc_proposals(self, project_id: str, node_id: str) -> list[str]:
        """GET /v3/projects/{id}/nodes/{node_id}/dynamips/idlepc_proposals

        Idle-PC values for a running Dynamips router, such as "0x60630d30 [69]" (GNS3 first
        resets its idle-pc to 0x0); set the hex part with update_node(..., {"properties":
        {"idlepc": "0x60630d30"}}). Takes seconds to minutes.
        """
        result: list[str] = await self.call(
            "GET",
            f"/projects/{project_id}/nodes/{node_id}/dynamips/idlepc_proposals",
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, read=IDLEPC_TIMEOUT),
        )
        return result

    async def get_auto_idlepc(self, project_id: str, node_id: str) -> str:
        """GET /v3/projects/{id}/nodes/{node_id}/dynamips/auto_idlepc - the Idle-PC value
        GNS3 finds best for a Dynamips router (it starts and stops the router to measure;
        takes up to minutes)"""
        result: dict[str, Any] = await self.call(
            "GET",
            f"/projects/{project_id}/nodes/{node_id}/dynamips/auto_idlepc",
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, read=IDLEPC_TIMEOUT),
        )
        return str(result.get("idlepc", ""))

    # ---- links ----------------------------------------------------------------------------

    async def get_links(self, project_id: str) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/links"""
        result: list[dict[str, Any]] = await self.call("GET", f"/projects/{project_id}/links")
        return result

    async def get_link(self, project_id: str, link_id: str) -> dict[str, Any]:
        """GET /v3/projects/{id}/links/{link_id} - one link"""
        result: dict[str, Any] = await self.call("GET", f"/projects/{project_id}/links/{link_id}")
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

    async def update_link(
        self, project_id: str, link_id: str, changes: dict[str, Any]
    ) -> dict[str, Any]:
        """PUT /v3/projects/{id}/links/{link_id} - change "filters", "suspend", "link_style"
        or "nodes" (label positions); returns the link

        Use set_link_filters and resume_link for filters and resuming: on GNS3 3.0 removing
        all filters, or resuming a link without filters, needs more than this PUT.
        """
        result: dict[str, Any] = await self.call(
            "PUT", f"/projects/{project_id}/links/{link_id}", json=changes
        )
        return result

    async def get_available_link_filters(
        self, project_id: str, link_id: str
    ) -> list[dict[str, Any]]:
        """GET /v3/projects/{id}/links/{link_id}/available_filters

        The filters the link can run: [{"type", "name", "description", "parameters": [{"name",
        "type", "minimum", "maximum", "unit"}]}]; [] when neither end can filter.
        """
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/projects/{project_id}/links/{link_id}/available_filters"
        )
        return result

    async def set_link_filters(
        self,
        project_id: str,
        link_id: str,
        filters: dict[str, _links.FilterValues],
        check: bool = True,
    ) -> dict[str, Any]:
        """Replace the link's filters ({} removes all); returns the link

        filters: {"delay": [latency_ms, jitter_ms], "packet_loss": [percent], "corrupt":
        [percent], "frequency_drop": [every_nth], "bpf": ["expression"]} (BPF drops the
        packets that match). check: compare with get_available_link_filters first; see
        gns3v3.links.check_link_filters. On GNS3 3.0, removing all filters creates the link
        again (new link_id): see gns3v3.links.set_link_filters.
        """
        return await _links.set_link_filters(self, project_id, link_id, filters, check=check)

    async def suspend_link(self, project_id: str, link_id: str) -> dict[str, Any]:
        """Suspend the link: it stays in the topology but carries no traffic"""
        return await self.update_link(project_id, link_id, {"suspend": True})

    async def resume_link(self, project_id: str, link_id: str) -> dict[str, Any]:
        """Resume a suspended link; returns it

        On GNS3 3.0 a link without filters is created again (new link_id), because GNS3's
        own resume leaves it dropping every packet there: see gns3v3.links.resume_link.
        """
        return await _links.resume_link(self, project_id, link_id)

    async def reset_link(self, project_id: str, link_id: str) -> dict[str, Any]:
        """POST /v3/projects/{id}/links/{link_id}/reset - delete and create the link again on
        the compute, with its filters and suspension; returns the link

        Avoid on GNS3 3.0.6 (3.1 has the same code): after a reset the controller no longer
        counts the link on its two ports and nodes until the project is closed and opened
        again. The ports look free, get_node_links and isolate_node skip the link, a node
        stop no longer ends its capture, and a capture running on it breaks while GNS3 still
        reports "capturing". gns3v3.links.recreate_link (delete + create, new link_id) has
        none of these problems.
        """
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/links/{link_id}/reset", json={}
        )
        return result

    async def get_link_iface(self, project_id: str, link_id: str) -> dict[str, Any]:
        """GET /v3/projects/{id}/links/{link_id}/iface - the host interface behind a link to a
        cloud or NAT node (409 for other links)"""
        result: dict[str, Any] = await self.call(
            "GET", f"/projects/{project_id}/links/{link_id}/iface"
        )
        return result

    async def start_capture(
        self,
        project_id: str,
        link_id: str,
        capture_file_name: str | None = None,
        data_link_type: str = "DLT_EN10MB",
    ) -> dict[str, Any]:
        """POST /v3/projects/{id}/links/{link_id}/capture/start - capture the link's packets

        Returns the link: "capturing", "capture_file_name" (GNS3 names it after the two ends
        when not given) and "capture_file_path" (on the GNS3 compute). data_link_type:
        DLT_EN10MB for Ethernet; serial links use DLT_PPP_SERIAL, DLT_C_HDLC or DLT_FRELAY,
        ATM DLT_ATM_RFC1483. Read the packets with download_capture.

        GNS3 needs a running node on the link (409 otherwise), and the capture ends when a
        node of the link stops or reloads (GNS3 3.0.6). The file is written from the first
        packet on: until then it is empty, even without the pcap header.
        """
        payload: dict[str, Any] = {"data_link_type": data_link_type}
        if capture_file_name is not None:
            payload["capture_file_name"] = capture_file_name
        result: dict[str, Any] = await self.call(
            "POST", f"/projects/{project_id}/links/{link_id}/capture/start", json=payload
        )
        return result

    async def stop_capture(self, project_id: str, link_id: str) -> None:
        """POST /v3/projects/{id}/links/{link_id}/capture/stop"""
        await self.request("POST", f"/projects/{project_id}/links/{link_id}/capture/stop", json={})

    async def download_capture(
        self,
        project_id: str,
        link_id: str,
        dest: str | os.PathLike[str],
        *,
        duration: float | None = None,
        idle: float | None = None,
        max_bytes: int | None = None,
        progress: ProgressCallback | None = None,
    ) -> _capture.SavedCapture:
        """GET /v3/projects/{id}/links/{link_id}/capture/stream - save a running capture

        GNS3 sends the capture from its start, then new packets until the capture stops.
        duration (seconds in all), idle (seconds without a new packet: everything captured so
        far has arrived) and max_bytes end it earlier; with none of them this waits for
        stop_capture. Only whole packets are written (see gns3v3.capture); a capture that has
        no packet yet gives an empty file. GNS3 answers 409 when the link is not capturing.
        """
        async with self.stream(
            "GET",
            f"/projects/{project_id}/links/{link_id}/capture/stream",
            timeout=_capture.CAPTURE_TIMEOUT,
        ) as response:
            return await _capture.save_capture(
                response,
                dest,
                duration=duration,
                idle=idle,
                max_bytes=max_bytes,
                progress=progress,
            )

    # ---- templates ------------------------------------------------------------------------

    async def get_templates(self) -> list[dict[str, Any]]:
        """GET /v3/templates"""
        result: list[dict[str, Any]] = await self.call("GET", "/templates")
        return result

    async def get_template(self, template_id: str) -> dict[str, Any]:
        """GET /v3/templates/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/templates/{template_id}")
        return result

    async def create_template(self, template: dict[str, Any]) -> dict[str, Any]:
        """POST /v3/templates - add a template

        template: name, template_type ("qemu", "vpcs", "docker", "ethernet_switch", ...),
        compute_id (usually "local") and the type's settings (qemu: ram, adapters,
        hda_disk_image, ...). Returns the template with GNS3's defaults filled in.
        """
        result: dict[str, Any] = await self.call("POST", "/templates", json=template)
        return result

    async def update_template(self, template_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/templates/{id} - change template settings; only the keys given change

        Nodes made from the template earlier keep their own settings.
        """
        result: dict[str, Any] = await self.call("PUT", f"/templates/{template_id}", json=changes)
        return result

    async def delete_template(self, template_id: str, prune_images: bool = False) -> None:
        """DELETE /v3/templates/{id}

        prune_images: also delete the template's disk images when no other template uses
        them. Nodes made from the template stay.
        """
        await self.request(
            "DELETE",
            f"/templates/{template_id}",
            params={"prune_images": _flag(prune_images)},
        )

    async def duplicate_template(self, template_id: str, name: str | None = None) -> dict[str, Any]:
        """POST /v3/templates/{id}/duplicate - a copy of the template; returns it

        The copy keeps the original's name (GNS3 3.0.6), so two templates share it until one
        is renamed; name: rename the copy right away (one more PUT).
        """
        result: dict[str, Any] = await self.call(
            "POST", f"/templates/{template_id}/duplicate", json={}
        )
        if name is not None and result.get("name") != name:
            result = await self.update_template(result["template_id"], {"name": name})
        return result

    # ---- images ---------------------------------------------------------------------------

    async def get_images(self, image_type: str | None = None) -> list[dict[str, Any]]:
        """GET /v3/images - disk images on the GNS3 server

        image_type: "qemu", "ios" or "iou"; None = all. Each image: filename, path,
        image_type, image_size (bytes), checksum, checksum_algorithm, created_at, updated_at.
        """
        params = {"image_type": image_type} if image_type else None
        result: list[dict[str, Any]] = await self.call("GET", "/images", params=params)
        return result

    async def get_image(self, image_path: str) -> dict[str, Any]:
        """GET /v3/images/{path} - one image's details (not its content; GNS3 3.0 has no
        image download). image_path: the file name or path as get_images lists it."""
        result: dict[str, Any] = await self.call("GET", f"/images/{_quote_path(image_path)}")
        return result

    async def upload_image(
        self,
        image_path: str,
        source: UploadSource,
        *,
        install_appliances: bool = False,
        timeout: float | httpx.Timeout | None = TRANSFER_TIMEOUT,
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        """POST /v3/images/upload/{path} - add a disk image to the GNS3 server

        image_path: the name to store it under, optionally in a folder ("vendor/disk.qcow2"),
        relative to GNS3's images directory; GNS3 tells the type from the content and refuses
        raw images unless its config allows them. source: a local file path (streamed, never
        read whole) or bytes. install_appliances: also create templates for known appliances
        whose checksum matches. GNS3 answers after writing and checksumming the image.
        Returns the image's details.
        """
        result: dict[str, Any] = await self.upload(
            "POST",
            f"/images/upload/{_quote_path(image_path)}",
            source,
            params={"install_appliances": _flag(install_appliances)},
            timeout=timeout,
            progress=progress,
        )
        return result

    async def create_qemu_image(
        self,
        image_path: str,
        format: str,
        size: int,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST /v3/images/qemu/{path} - a new empty Qemu disk image on the GNS3 server

        format: "qcow2" or "qcow"; "vpc", "vdi" and "raw" need GNS3 3.1 (FEATURES
        qemu_image_formats), else GNS3UnsupportedError: GNS3 3.0 lists only images with a
        qcow or vmdk header, so it would create the file, answer 500 and leave it out of
        get_images. vmdk cannot be made (GNS3Error): GNS3 asks qemu-img for "vdmk", which it
        rejects. A node's own disks have none of these limits (create_node_disk_image).
        size: in megabytes. options: preallocation, cluster_size, refcount_bits,
        lazy_refcounts, subformat, static, zeroed_grain, adapter_type. A bare file name goes
        to GNS3's Qemu images folder. Returns the image's details.

        GNS3 3.0 can answer 500 for an image it did create: its image folder watcher lists the
        new file first (seen with qcow). The image is read back then.
        """
        if format in ("vmdk", "vdmk"):
            raise GNS3Error(
                "GNS3 cannot create vmdk images: it asks qemu-img for the format 'vdmk', "
                "which qemu-img rejects"
            )
        if format not in ("qcow2", "qcow"):
            await self.require("qemu_image_formats")
        payload: dict[str, Any] = {**(options or {}), "format": format, "size": size}
        try:
            result: dict[str, Any] = await self.call(
                "POST", f"/images/qemu/{_quote_path(image_path)}", json=payload
            )
        except GNS3APIError as exc:
            if exc.status_code < 500:
                raise
            try:
                return await self.get_image(image_path)
            except GNS3NotFoundError:
                raise exc from None
        return result

    async def delete_image(self, image_path: str) -> None:
        """DELETE /v3/images/{path} - GNS3 refuses (error) while a template uses the image"""
        await self.request("DELETE", f"/images/{_quote_path(image_path)}")

    async def prune_images(self) -> None:
        """DELETE /v3/images/prune - delete every image that no template uses"""
        await self.request("DELETE", "/images/prune")

    async def install_images(self) -> None:
        """POST /v3/images/install - create templates for images whose checksum matches a
        known appliance"""
        await self.request("POST", "/images/install", json={})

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

    async def get_symbols(self) -> list[dict[str, Any]]:
        """GET /v3/symbols - every symbol as {"symbol_id", "filename", "theme", "builtin"};
        built-in ids start with ":/symbols/", uploaded ones are the file name"""
        result: list[dict[str, Any]] = await self.call("GET", "/symbols")
        return result

    async def get_default_symbols(self) -> dict[str, Any]:
        """GET /v3/symbols/default_symbols - the symbol of each node type, per theme
        ({"Classic": {...}, "Affinity-square-blue": {...}, ...})"""
        result: dict[str, Any] = await self.call("GET", "/symbols/default_symbols")
        return result

    async def get_symbol_dimensions(self, symbol_id: str) -> dict[str, Any]:
        """GET /v3/symbols/{symbol_id}/dimensions - {"width", "height"} in pixels

        GNS3 3.0.6 answers 60 x 60 for a symbol it does not have, not 404.
        """
        result: dict[str, Any] = await self.call("GET", f"/symbols/{_quote(symbol_id)}/dimensions")
        return result

    async def upload_symbol(
        self, name: str, data: bytes, *, overwrite: bool = False
    ) -> dict[str, Any]:
        """POST /v3/symbols/{name}/raw - add a symbol (SVG or PNG bytes) named `name`
        ("my-router.svg"); returns its entry from get_symbols()

        GNS3 keeps only the file name and replaces a symbol of that name without asking,
        so an existing name raises GNS3Error unless overwrite=True. GNS3 3.0 cannot delete
        symbols (DELETE /symbols/{id} is new in 3.1).
        """
        if not name or "/" in name or "\\" in name or name.startswith(":"):
            raise GNS3Error(f"a symbol name is a file name such as 'my-router.svg', not {name!r}")
        if not overwrite and any(s.get("symbol_id") == name for s in await self.get_symbols()):
            raise GNS3Error(
                f"symbol {name!r} exists and GNS3 would replace it without asking; "
                "pass overwrite=True to replace it"
            )
        await self.call(
            "POST",
            f"/symbols/{_quote(name)}/raw",
            content=data,
            headers={"Content-Type": "application/octet-stream"},
        )
        found = [s for s in await self.get_symbols() if s.get("symbol_id") == name]
        return found[0] if found else {"symbol_id": name, "filename": name, "builtin": False}

    # ---- appliances -----------------------------------------------------------------------

    async def get_appliances(
        self, *, update: bool = False, symbol_theme: str | None = None
    ) -> list[dict[str, Any]]:
        """GET /v3/appliances - the appliance files GNS3 knows (built-in and custom)

        update=True makes GNS3 download the latest appliance files from GitHub first (the
        server needs internet). symbol_theme picks the symbols ("Classic",
        "Affinity-square-blue", ...). GNS3 re-reads the files on every list, which drops
        versions added with add_appliance_version().
        """
        params: dict[str, Any] = {}
        if update:
            params["update"] = _flag(True)
        if symbol_theme:
            params["symbol_theme"] = symbol_theme
        result: list[dict[str, Any]] = await self.call(
            "GET",
            "/appliances",
            params=params or None,
            timeout=TRANSFER_TIMEOUT if update else USE_CLIENT_DEFAULT,
        )
        return result

    async def get_appliance(self, appliance_id: str) -> dict[str, Any]:
        """GET /v3/appliances/{id} - one appliance with its images and versions"""
        result: dict[str, Any] = await self.call("GET", f"/appliances/{_quote(appliance_id)}")
        return result

    async def add_appliance_version(
        self, appliance_id: str, version: dict[str, Any]
    ) -> dict[str, Any]:
        """POST /v3/appliances/{id}/version - add a version {"name", "images": {...},
        "idlepc"} to an appliance that has versions; returns the appliance

        GNS3 keeps it in memory only: the next get_appliances() drops it, so install it
        with install_appliance() first. A name already there answers 409; a version
        without images 400.
        """
        result: dict[str, Any] = await self.call(
            "POST", f"/appliances/{_quote(appliance_id)}/version", json=version
        )
        return result

    async def install_appliance(
        self, appliance_id: str, version: str | None = None
    ) -> dict[str, Any] | None:
        """POST /v3/appliances/{id}/install - make a template from an appliance; returns the
        new template (GNS3 answers 204 without it, so templates are compared before and
        after), or None if none appeared

        An appliance with versions needs `version` (400 without it, 404 for an unknown one)
        and the version's images on the server: 404 "Image '<file>' could not be found in
        the controller database", or 409 "Could not find '<file>'" for a built-in version.
        Installing twice makes a second template with the same name.
        """
        before = {t["template_id"] for t in await self.get_templates()}
        await self.call(
            "POST",
            f"/appliances/{_quote(appliance_id)}/install",
            params={"version": version} if version else None,
        )
        new = [t for t in await self.get_templates() if t["template_id"] not in before]
        return new[0] if new else None

    # ---- users ----------------------------------------------------------------------------

    async def get_users(self) -> list[dict[str, Any]]:
        """GET /v3/access/users - every user (passwords are never shown)"""
        result: list[dict[str, Any]] = await self.call("GET", "/access/users")
        return result

    async def get_user(self, user_id: str) -> dict[str, Any]:
        """GET /v3/access/users/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/access/users/{_quote(user_id)}")
        return result

    async def get_current_user(self) -> dict[str, Any]:
        """GET /v3/access/users/me - the user this client logged in as"""
        result: dict[str, Any] = await self.call("GET", "/access/users/me")
        return result

    async def update_current_user(self, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/access/users/me - change your own password, email or full_name (an email
        equal to your own is left out: GNS3 would answer 400)"""
        if changes.get("email") is not None:
            changes = _access.user_changes(await self.get_current_user(), changes)
        result: dict[str, Any] = await self.call("PUT", "/access/users/me", json=changes)
        return result

    async def create_user(self, user: dict[str, Any]) -> dict[str, Any]:
        """POST /v3/access/users - {"username", "password", "email", "full_name",
        "is_active"}

        username: 3+ of letters, digits, "_" and "-"; password: 8+ characters (422 otherwise).
        A username or email in use answers 400.
        """
        result: dict[str, Any] = await self.call("POST", "/access/users", json=user)
        return result

    async def update_user(self, user_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/access/users/{id} - change username, password, email, full_name or
        is_active; fields not given stay as they are

        A username or email equal to the user's own is left out (GNS3 answers 400 "already
        registered" for them); with nothing left the user is returned unchanged.
        """
        if any(changes.get(key) is not None for key in ("username", "email")):
            current = await self.get_user(user_id)
            changes = _access.user_changes(current, changes)
            if not changes:
                return current
        result: dict[str, Any] = await self.call(
            "PUT", f"/access/users/{_quote(user_id)}", json=changes
        )
        return result

    async def delete_user(self, user_id: str) -> None:
        """DELETE /v3/access/users/{id}, and the ACEs on "/access/users/<id>" that GNS3
        leaves behind (the user's own ACEs go with it). The super admin answers 403."""
        await self.call("DELETE", f"/access/users/{_quote(user_id)}")
        await _access.delete_aces_on(self, f"/access/users/{user_id}")

    async def get_user_groups(self, user_id: str) -> list[dict[str, Any]]:
        """GET /v3/access/users/{id}/groups - the groups the user is a member of"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/access/users/{_quote(user_id)}/groups"
        )
        return result

    # ---- user groups ----------------------------------------------------------------------

    async def get_groups(self) -> list[dict[str, Any]]:
        """GET /v3/access/groups - every user group (built-in: Administrators, Users)"""
        result: list[dict[str, Any]] = await self.call("GET", "/access/groups")
        return result

    async def get_group(self, group_id: str) -> dict[str, Any]:
        """GET /v3/access/groups/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/access/groups/{_quote(group_id)}")
        return result

    async def create_group(self, name: str) -> dict[str, Any]:
        """POST /v3/access/groups - a group named `name` (3+ of letters, digits, "_", "-";
        a name in use answers 400)"""
        result: dict[str, Any] = await self.call("POST", "/access/groups", json={"name": name})
        return result

    async def update_group(self, group_id: str, name: str) -> dict[str, Any]:
        """PUT /v3/access/groups/{id} - rename (built-in groups answer 403)"""
        result: dict[str, Any] = await self.call(
            "PUT", f"/access/groups/{_quote(group_id)}", json={"name": name}
        )
        return result

    async def delete_group(self, group_id: str) -> None:
        """DELETE /v3/access/groups/{id}, and the ACEs on "/access/groups/<id>" that GNS3
        leaves behind (the group's own ACEs go with it). Built-in groups answer 403."""
        await self.call("DELETE", f"/access/groups/{_quote(group_id)}")
        await _access.delete_aces_on(self, f"/access/groups/{group_id}")

    async def get_group_members(self, group_id: str) -> list[dict[str, Any]]:
        """GET /v3/access/groups/{id}/members - the users in the group"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/access/groups/{_quote(group_id)}/members"
        )
        return result

    async def add_group_member(self, group_id: str, user_id: str) -> None:
        """PUT /v3/access/groups/{id}/members/{user_id} (a member already answers 400; see
        gns3v3.access.set_group_members for "exactly these members")"""
        await self.call("PUT", f"/access/groups/{_quote(group_id)}/members/{_quote(user_id)}")

    async def remove_group_member(self, group_id: str, user_id: str) -> None:
        """DELETE /v3/access/groups/{id}/members/{user_id}

        GNS3 3.0.6 answers 500 for a user who is not a member, so the members are read
        first and GNS3Error is raised instead.
        """
        members = await self.get_group_members(group_id)
        if not any(u.get("user_id") == user_id for u in members):
            raise GNS3Error(f"user {user_id} is not a member of group {group_id}")
        await self.call("DELETE", f"/access/groups/{_quote(group_id)}/members/{_quote(user_id)}")

    # ---- roles and privileges -------------------------------------------------------------

    async def get_privileges(self) -> list[dict[str, Any]]:
        """GET /v3/access/privileges - every privilege ("Project.Audit", "Node.Console",
        ...); 45 on GNS3 3.0.6"""
        result: list[dict[str, Any]] = await self.call("GET", "/access/privileges")
        return result

    async def get_roles(self) -> list[dict[str, Any]]:
        """GET /v3/access/roles - every role with its privileges (built-in: Administrator,
        User, Auditor, Template manager, User manager, ACL manager, No Access)"""
        result: list[dict[str, Any]] = await self.call("GET", "/access/roles")
        return result

    async def get_role(self, role_id: str) -> dict[str, Any]:
        """GET /v3/access/roles/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/access/roles/{_quote(role_id)}")
        return result

    async def create_role(self, name: str, description: str | None = None) -> dict[str, Any]:
        """POST /v3/access/roles - a role without privileges (a name in use answers 400)"""
        body: dict[str, Any] = {"name": name}
        if description is not None:
            body["description"] = description
        result: dict[str, Any] = await self.call("POST", "/access/roles", json=body)
        return result

    async def update_role(self, role_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/access/roles/{id} - change name and/or description (built-in roles
        answer 403)"""
        result: dict[str, Any] = await self.call(
            "PUT", f"/access/roles/{_quote(role_id)}", json=changes
        )
        return result

    async def delete_role(self, role_id: str) -> None:
        """DELETE /v3/access/roles/{id}, and the ACEs on "/access/roles/<id>" that GNS3
        leaves behind (ACEs granting the role go with it). Built-in roles answer 403."""
        await self.call("DELETE", f"/access/roles/{_quote(role_id)}")
        await _access.delete_aces_on(self, f"/access/roles/{role_id}")

    async def get_role_privileges(self, role_id: str) -> list[dict[str, Any]]:
        """GET /v3/access/roles/{id}/privileges"""
        result: list[dict[str, Any]] = await self.call(
            "GET", f"/access/roles/{_quote(role_id)}/privileges"
        )
        return result

    async def add_role_privilege(self, role_id: str, privilege_id: str) -> None:
        """PUT /v3/access/roles/{id}/privileges/{privilege_id} (one the role has changes
        nothing; GNS3 accepts it for built-in roles too; see
        gns3v3.access.set_role_privileges for names and "exactly these")"""
        await self.call("PUT", f"/access/roles/{_quote(role_id)}/privileges/{_quote(privilege_id)}")

    async def remove_role_privilege(self, role_id: str, privilege_id: str) -> None:
        """DELETE /v3/access/roles/{id}/privileges/{privilege_id}

        GNS3 3.0.6 answers 500 for a privilege the role does not have, so the role's
        privileges are read first and GNS3Error is raised instead.
        """
        privileges = await self.get_role_privileges(role_id)
        if not any(p.get("privilege_id") == privilege_id for p in privileges):
            raise GNS3Error(f"role {role_id} does not have privilege {privilege_id}")
        await self.call(
            "DELETE", f"/access/roles/{_quote(role_id)}/privileges/{_quote(privilege_id)}"
        )

    # ---- ACL ------------------------------------------------------------------------------

    async def get_acl(self) -> list[dict[str, Any]]:
        """GET /v3/access/acl - every ACL entry (ACE)"""
        result: list[dict[str, Any]] = await self.call("GET", "/access/acl")
        return result

    async def get_ace(self, ace_id: str) -> dict[str, Any]:
        """GET /v3/access/acl/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/access/acl/{_quote(ace_id)}")
        return result

    async def get_acl_endpoints(self) -> list[dict[str, Any]]:
        """GET /v3/access/acl/endpoints - the paths an ACE can name, as {"endpoint", "name",
        "endpoint_type"}: "/", "/projects", each project, node, link, user, group, role,
        image, template and pool

        Users, groups and roles come as "/access/users/<id>" (GNS3 lists "/users/<id>",
        which it then refuses in an ACE; see gns3v3.access.acl_path).
        """
        endpoints: list[dict[str, Any]] = await self.call("GET", "/access/acl/endpoints")
        return [{**e, "endpoint": _access.acl_path(str(e.get("endpoint", "")))} for e in endpoints]

    async def create_ace(self, ace: dict[str, Any]) -> dict[str, Any]:
        """POST /v3/access/acl - grant a role to a user or group on a path

        ace: {"ace_type": "user" | "group", "user_id" or "group_id", "role_id", "path",
        "allowed" (default True), "propagate" (default True)}. Checked first with
        gns3v3.access.check_ace (GNS3 answers 500 for a missing id); a path GNS3 has no
        route for answers 400. GNS3 stores the same entry twice: use
        gns3v3.access.find_aces before creating.
        """
        result: dict[str, Any] = await self.call("POST", "/access/acl", json=_access.check_ace(ace))
        return result

    async def update_ace(self, ace_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """PUT /v3/access/acl/{id} - change some fields of an entry

        GNS3 wants the whole entry, so the current one is read and `changes` applied. GNS3
        does not check the path here: an unknown path is stored and matches nothing.
        """
        body = _access.ace_update(await self.get_ace(ace_id), changes)
        result: dict[str, Any] = await self.call("PUT", f"/access/acl/{_quote(ace_id)}", json=body)
        return result

    async def delete_ace(self, ace_id: str) -> None:
        """DELETE /v3/access/acl/{id}"""
        await self.call("DELETE", f"/access/acl/{_quote(ace_id)}")

    # ---- resource pools -------------------------------------------------------------------

    async def get_pools(self) -> list[dict[str, Any]]:
        """GET /v3/pools - every resource pool"""
        result: list[dict[str, Any]] = await self.call("GET", "/pools")
        return result

    async def get_pool(self, pool_id: str) -> dict[str, Any]:
        """GET /v3/pools/{id}"""
        result: dict[str, Any] = await self.call("GET", f"/pools/{_quote(pool_id)}")
        return result

    async def create_pool(self, name: str) -> dict[str, Any]:
        """POST /v3/pools - an empty pool (a name in use answers 400)"""
        result: dict[str, Any] = await self.call("POST", "/pools", json={"name": name})
        return result

    async def update_pool(self, pool_id: str, name: str) -> dict[str, Any]:
        """PUT /v3/pools/{id} - rename"""
        result: dict[str, Any] = await self.call(
            "PUT", f"/pools/{_quote(pool_id)}", json={"name": name}
        )
        return result

    async def delete_pool(self, pool_id: str) -> list[str]:
        """DELETE /v3/pools/{id} without leaving pool records, and the ACEs on
        "/pools/<id>"; returns the ids of the projects that were in it (the projects stay,
        and stay in their other pools; see gns3v3.access.delete_pool)"""
        return await _access.delete_pool(self, pool_id)

    async def get_pool_resources(self, pool_id: str) -> list[dict[str, Any]]:
        """GET /v3/pools/{id}/resources - the projects in the pool, as {"resource_id"
        (project id), "resource_type": "project", "name"}; a deleted project stays listed"""
        result: list[dict[str, Any]] = await self.call("GET", f"/pools/{_quote(pool_id)}/resources")
        return result

    async def add_pool_resource(self, pool_id: str, project_id: str) -> None:
        """PUT /v3/pools/{id}/resources/{project_id} - add a project (pools hold projects
        only: another id answers 404; a project already there answers 400)

        Repairs a pool record that keeps the project's name taken (GNS3 answers 500); see
        gns3v3.access.add_pool_resource.
        """
        await _access.add_pool_resource(self, pool_id, project_id)

    async def remove_pool_resource(self, pool_id: str, project_id: str) -> list[str]:
        """DELETE /v3/pools/{id}/resources/{project_id}; returns the other pools the project
        was put back into

        GNS3 takes the project out of every pool; see gns3v3.access.remove_pool_resource.
        A project the pool does not hold raises GNS3Error.
        """
        return await _access.remove_pool_resource(self, pool_id, project_id)

    async def get_pool_records(self) -> dict[str, dict[str, Any]]:
        """GNS3's pool record of every project in a pool, by project id: {"name", "pools"}
        (see gns3v3.access.get_pool_records)"""
        return await _access.get_pool_records(self)

    async def remove_pool_record(self, project_id: str) -> list[str]:
        """Remove GNS3's pool record of a project id, also one that no pool lists; returns
        the pools that listed it (see gns3v3.access.remove_pool_record)"""
        return await _access.remove_pool_record(self, project_id)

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

    async def find_snapshot(self, project_id: str, name: str) -> dict[str, Any] | None:
        """The project's snapshot with this exact name, or None (GNS3AmbiguousNameError if
        several). Snapshot ids change whenever GNS3 reloads the project (restore, close and
        open), so a name is the stable way to name a snapshot."""
        return await _find.find_snapshot(self, project_id, name)

    async def find_image(self, name: str) -> dict[str, Any] | None:
        """The image with this file name, relative path or server path, or None
        (GNS3AmbiguousNameError if several folders hold the file name); see gns3v3.images"""
        return await _images.find_image(self, name)

    async def find_templates_using_image(self, image: dict[str, Any]) -> list[dict[str, Any]]:
        """The templates whose image settings name this image (as get_images/find_image
        return it)"""
        return await _images.find_templates_using_image(self, image)

    async def find_compute(self, name: str) -> dict[str, Any] | None:
        """The added compute with this exact name, or None (never "local": GNS3 does not
        list it)"""
        return await _find.find_compute(self, name)

    async def find_user(self, username: str) -> dict[str, Any] | None:
        """The user with this username, or None"""
        return await _find.find_user(self, username)

    async def find_group(self, name: str) -> dict[str, Any] | None:
        """The user group with this name, or None"""
        return await _find.find_group(self, name)

    async def find_role(self, name: str) -> dict[str, Any] | None:
        """The role with this name, or None"""
        return await _find.find_role(self, name)

    async def find_privilege(self, name: str) -> dict[str, Any] | None:
        """The privilege with this name ("Project.Audit"), or None"""
        return await _find.find_privilege(self, name)

    async def find_pool(self, name: str) -> dict[str, Any] | None:
        """The resource pool with this name, or None"""
        return await _find.find_pool(self, name)

    async def find_appliance(self, name: str) -> dict[str, Any] | None:
        """The appliance with this name, or None (GNS3AmbiguousNameError if several)"""
        return await _find.find_appliance(self, name)

    async def find_aces(
        self,
        *,
        path: str | None = None,
        role_id: str | None = None,
        user_id: str | None = None,
        group_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """The ACEs with every value given (see gns3v3.access.find_aces)"""
        return await _access.find_aces(
            self, path=path, role_id=role_id, user_id=user_id, group_id=group_id
        )

    async def set_group_members(self, group_id: str, user_ids: list[str]) -> dict[str, list[str]]:
        """Make the group's members exactly `user_ids` (see gns3v3.access)"""
        return await _access.set_group_members(self, group_id, user_ids)

    async def set_role_privileges(
        self, role_id: str, privileges: list[str]
    ) -> dict[str, list[str]]:
        """Make the role's privileges exactly `privileges`, names or ids (see gns3v3.access)"""
        return await _access.set_role_privileges(self, role_id, privileges)

    async def set_pool_resources(
        self, pool_id: str, project_ids: list[str]
    ) -> dict[str, list[str]]:
        """Make the pool's projects exactly `project_ids` (see gns3v3.access)"""
        return await _access.set_pool_resources(self, pool_id, project_ids)

    async def find_unused_images(self, image_type: str | None = None) -> list[dict[str, Any]]:
        """The images no template names: what prune_images deletes (nodes may still use
        some of them)"""
        return await _images.find_unused_images(self, image_type)

    async def find_drawing(self, project_id: str, name: str) -> dict[str, Any] | None:
        """The project's drawing named `name` in its SVG, or None (GNS3AmbiguousNameError if
        several); see gns3v3.drawings"""
        return await _drawings.find_drawing(self, project_id, name)

    async def load_topology(self, project_id: str) -> _links.Topology:
        """Nodes, links and port usage of an opened project (see gns3v3.links.Topology)"""
        return await _links.Topology.load(self, project_id)

    async def recreate_link(self, project_id: str, link_id: str) -> dict[str, Any]:
        """Delete the link and create it again between the same ports, with its suspension,
        style and labels; returns the new link (new link_id). See gns3v3.links.recreate_link"""
        return await _links.recreate_link(
            self, project_id, await self.get_link(project_id, link_id)
        )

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
