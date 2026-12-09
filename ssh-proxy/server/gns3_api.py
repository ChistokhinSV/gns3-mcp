"""GNS3 controller login for the proxy's own GNS3 calls (GM-139)

The proxy calls GNS3 with CONTROLLER_USERNAME/PASSWORD for lab proxy discovery and
traffic widgets. GNS3 tokens expire (24 h by default), so the token is renewed when
GNS3 answers 401, once per request.
"""

import logging
from typing import Generator, Optional

import httpx

logger = logging.getLogger(__name__)


class GNS3Login(httpx.Auth):
    """Bearer token of one GNS3 user: logs in on first use and again on 401."""

    requires_response_body = True

    def __init__(self, base_url: str, username: str, password: str):
        self.login_url = f"{base_url.rstrip('/')}/v3/access/users/authenticate"
        self.username = username
        self.password = password
        self.token: Optional[str] = None

    def _login(self) -> httpx.Request:
        return httpx.Request(
            "POST", self.login_url, json={"username": self.username, "password": self.password}
        )

    def _keep(self, response: httpx.Response) -> None:
        if response.status_code != 200:
            self.token = None
            raise httpx.HTTPStatusError(
                f"GNS3 login as {self.username!r} failed: HTTP {response.status_code}",
                request=response.request,
                response=response,
            )
        self.token = response.json()["access_token"]
        logger.info("Logged in to GNS3 as %s", self.username)

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        if self.token is None:
            self._keep((yield self._login()))
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401:
            self._keep((yield self._login()))
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request
