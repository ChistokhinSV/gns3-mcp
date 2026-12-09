"""HTTP to the SSH proxy with the MCP server's GNS3 login (GM-136)

SSH proxy 0.6.0+ refuses callers without a GNS3 login. Every request to a proxy
carries the GNS3 access token this server already uses (`Authorization: Bearer`): the
proxy asks GNS3 whose token it is (superadmins only by default). `X-API-Key` is added
when GNS3_PROXY_API_KEY is set: the fallback for lab proxies that cannot reach GNS3.
Proxies before 0.6.0 ignore both headers.

Credentials go only to the GNS3 host and the SSH_PROXY_URL host (lab proxies are
reached through GNS3 console ports on the GNS3 host); other hosts get none.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

if TYPE_CHECKING:
    from gns3_client import GNS3Client

logger = logging.getLogger(__name__)

_client_getter: Callable[[], GNS3Client | None] | None = None


def bind_gns3(getter: Callable[[], GNS3Client | None]) -> None:
    """Tell the proxy calls where the GNS3 client (and so the token) lives; app start-up"""
    global _client_getter
    _client_getter = getter


def _gns3_host() -> str:
    return os.getenv("GNS3_HOST", "localhost")


def proxy_base_url() -> str:
    """The main SSH proxy: SSH_PROXY_URL, else port 8022 on the GNS3 host"""
    return os.getenv("SSH_PROXY_URL", f"http://{_gns3_host()}:8022")


def _credential_hosts() -> set[str]:
    hosts = {_gns3_host().lower(), (urlsplit(proxy_base_url()).hostname or "").lower()}
    client = _client_getter() if _client_getter else None
    base = getattr(client, "base_url", "") if client else ""
    if base:
        hosts.add((urlsplit(str(base)).hostname or "").lower())
    hosts.discard("")
    return hosts


def sends_credentials(url: httpx.URL) -> bool:
    return (url.host or "").lower() in _credential_hosts()


async def _token(rejected: str | None = None) -> str | None:
    """The GNS3 access token; with `rejected`, a fresh one after the proxy refused it"""
    client = _client_getter() if _client_getter else None
    if client is None:
        return None
    try:
        if rejected:
            return await client.renew_access_token(rejected)
        return await client.access_token()
    except Exception as e:  # no GNS3 login: the proxy will say what is missing
        logger.debug(f"No GNS3 token for the SSH proxy: {e}")
        return None


class ProxyAuth(httpx.Auth):
    """Adds the GNS3 token (and the optional key); one retry with a new token on 401"""

    def _apply(self, request: httpx.Request, token: str | None) -> None:
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        key = os.getenv("GNS3_PROXY_API_KEY", "").strip()
        if key:
            request.headers["X-API-Key"] = key

    def sync_auth_flow(self, request: httpx.Request) -> Any:  # pragma: no cover
        raise RuntimeError("ProxyAuth works with httpx.AsyncClient only")

    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        if not sends_credentials(request.url):
            yield request
            return
        token = await _token()
        self._apply(request, token)
        response = yield request
        if response.status_code == 401 and token:
            # GNS3 tokens expire; the proxy then answers 401. Log in again once.
            fresh = await _token(rejected=token)
            if fresh and fresh != token:
                self._apply(request, fresh)
                yield request


def proxy_client(timeout: float, **kwargs: Any) -> httpx.AsyncClient:
    """httpx client for SSH proxy calls: same as httpx.AsyncClient(timeout=...) plus the login"""
    return httpx.AsyncClient(timeout=timeout, auth=ProxyAuth(), **kwargs)
