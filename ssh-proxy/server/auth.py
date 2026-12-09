"""
Access control for the SSH proxy (v0.6.0, GM-136)

Before 0.6.0 every endpoint was open: anyone who reached port 8022 could run shell
commands (/local/execute) in a container that has the Docker socket, i.e. root on the
GNS3 VM. Now a caller needs one of:

- a GNS3 login: `Authorization: Bearer <GNS3 access token>`. The proxy asks the GNS3
  controller (CONTROLLER_HOST / CONTROLLER_PORT) whose token it is
  (`GET /v3/access/users/me`) and remembers the answer for a minute. Only superadmins
  by default (`PROXY_REQUIRE_SUPERADMIN=false` lets any active GNS3 user in). The MCP
  server sends the token it already uses for GNS3, so nothing has to be configured.
- the fallback key: `X-API-Key: <PROXY_API_KEY>`, for lab proxies that cannot reach
  the GNS3 controller. Unset = no key accepted.
- a browser session: the login page (/login) checks a GNS3 username and password (or
  the key) and sets an HttpOnly cookie. The cookie counts only for browser paths, not
  for /ssh, /tftp, /local, /http-client, /proxy: a lab device's web UI shown through
  /http-proxy/ runs on the proxy's origin and could otherwise use it.

Nothing set up (GNS3 unreachable and no key) = every protected path is refused.
"""

import hashlib
import hmac
import logging
import os
import re
import secrets
import socket
import time
from dataclasses import dataclass
from typing import Mapping

import httpx

logger = logging.getLogger(__name__)

# Paths anyone may call: health checks, the version (the browser UI of a lab proxy
# reads the main proxy's version cross-origin), the lab-proxy redirect check, login.
PUBLIC_PATHS = frozenset(
    {"/health", "/version", "/api/proxy-mode", "/login", "/logout", "/favicon.ico", "/nginx-health"}
)

# Paths that never accept the browser cookie (shell, files, sessions, outgoing requests)
HEADER_ONLY_PREFIXES = ("/ssh/", "/local/", "/proxy/")
HEADER_ONLY_PATHS = frozenset({"/tftp", "/http-client", "/http-proxy", "/whoami"})

TOKEN_CACHE_SECONDS = 60.0
REJECTED_CACHE_SECONDS = 10.0
SESSION_SECONDS = 12 * 3600
MAX_CACHE_ENTRIES = 512
GNS3_TIMEOUT = 5.0


@dataclass(frozen=True)
class Verdict:
    """Outcome of an access check: `status` 200 = allowed, else the HTTP status to answer"""

    status: int
    reason: str = ""
    user: str = ""

    @property
    def allowed(self) -> bool:
        return self.status == 200


ALLOWED_PUBLIC = Verdict(200, user="public")


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS


def is_header_only(path: str) -> bool:
    """True for API paths that a browser cookie may not open"""
    return path in HEADER_ONLY_PATHS or path.startswith(HEADER_ONLY_PREFIXES)


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value not in {"0", "false", "no", "off"}


def _cookie_name() -> str:
    # Browsers keep cookies per host, not per port: the main proxy (8022) and lab
    # proxies (GNS3 console ports) on one GNS3 VM need different cookie names.
    ident = os.getenv("PROXY_ID") or socket.gethostname() or "main"
    return "gns3proxy_" + (re.sub(r"[^A-Za-z0-9]", "", ident)[:32] or "main")


def safe_next(target: str) -> str:
    """Where to go after login: a path on this proxy only (no open redirect)"""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if any(ch in target for ch in "\r\n"):
        return "/"
    return target


class AccessControl:
    """Checks callers; one instance per proxy process"""

    def __init__(
        self,
        gns3_host: str | None = None,
        gns3_port: int | None = None,
        api_key: str | None = None,
        require_superadmin: bool | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.gns3_host = gns3_host or os.getenv("CONTROLLER_HOST", "localhost")
        self.gns3_port = int(gns3_port or os.getenv("CONTROLLER_PORT", "80"))
        key = os.getenv("PROXY_API_KEY", "") if api_key is None else api_key
        self._api_key = key.strip().encode()
        self.require_superadmin = (
            _env_flag("PROXY_REQUIRE_SUPERADMIN", True)
            if require_superadmin is None
            else require_superadmin
        )
        self.cookie_name = _cookie_name()
        self._transport = transport
        self._tokens: dict[str, tuple[Verdict, float]] = {}
        self._sessions: dict[str, tuple[str, float]] = {}

    # ---- description ----------------------------------------------------------------------

    @property
    def api_key_enabled(self) -> bool:
        return bool(self._api_key)

    def summary(self) -> dict:
        """What /health shows (never the key)"""
        return {
            "gns3_login": f"{self.gns3_host}:{self.gns3_port}",
            "superadmin_only": self.require_superadmin,
            "api_key": self.api_key_enabled,
        }

    # ---- the check ------------------------------------------------------------------------

    async def check(
        self, path: str, headers: Mapping[str, str], cookies: Mapping[str, str]
    ) -> Verdict:
        """May this request reach `path`?"""
        if is_public(path):
            return ALLOWED_PUBLIC

        # Any one valid credential is enough; on failure the last reason is reported.
        failure: Verdict | None = None
        key = headers.get("x-api-key")
        if key:
            failure = self.check_api_key(key)
            if failure.allowed:
                return failure

        authorization = headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            failure = await self.check_gns3_token(token.strip())
            if failure.allowed:
                return failure

        session = cookies.get(self.cookie_name)
        if session and not is_header_only(path):
            verdict = self.check_session(session)
            if verdict.allowed or failure is None:
                return verdict

        if failure is not None:
            return failure
        if session:
            return Verdict(
                401,
                "This API path needs a GNS3 token (Authorization: Bearer <token>) or "
                "X-API-Key; the browser login does not open it.",
            )
        return Verdict(
            401,
            "Login required: send Authorization: Bearer <GNS3 access token> of a GNS3 "
            "superadmin (the gns3-mcp server does this itself), or X-API-Key with the "
            "proxy's PROXY_API_KEY. Browsers: open /login.",
        )

    def check_api_key(self, key: str) -> Verdict:
        if not self._api_key:
            return Verdict(401, "This proxy has no PROXY_API_KEY set; X-API-Key is not accepted.")
        if hmac.compare_digest(key.strip().encode(), self._api_key):
            return Verdict(200, user="api-key")
        return Verdict(401, "Wrong X-API-Key.")

    async def check_gns3_token(self, token: str) -> Verdict:
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        cached = self._tokens.get(digest)
        if cached and cached[1] > now:
            return cached[0]

        verdict = await self._ask_gns3(token)
        if verdict.status in (200, 401, 403):
            ttl = TOKEN_CACHE_SECONDS if verdict.allowed else REJECTED_CACHE_SECONDS
            self._remember(self._tokens, digest, (verdict, now + ttl))
        return verdict

    async def _ask_gns3(self, token: str) -> Verdict:
        url = f"http://{self.gns3_host}:{self.gns3_port}/v3/access/users/me"
        try:
            async with httpx.AsyncClient(timeout=GNS3_TIMEOUT, transport=self._transport) as client:
                response = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            logger.warning(f"[AUTH] GNS3 controller unreachable for token check: {type(e).__name__}")
            return self._gns3_unreachable()

        if response.status_code == 401:
            return Verdict(401, "GNS3 rejected the access token (expired or not issued by this GNS3 server).")
        if response.status_code != 200:
            logger.warning(f"[AUTH] GNS3 answered {response.status_code} to the token check")
            return self._gns3_unreachable()
        return self._judge_user(response.json())

    def _judge_user(self, user: dict) -> Verdict:
        name = str(user.get("username") or "?")
        if not user.get("is_active", True):
            return Verdict(403, f"GNS3 user '{name}' is disabled.")
        if self.require_superadmin and not user.get("is_superadmin", False):
            return Verdict(
                403,
                f"GNS3 user '{name}' is not a superadmin; the proxy runs shell commands, so "
                "it accepts superadmins only (PROXY_REQUIRE_SUPERADMIN=false on the proxy "
                "lets any active GNS3 user in).",
            )
        return Verdict(200, user=name)

    def _gns3_unreachable(self) -> Verdict:
        hint = (
            "" if self._api_key
            else " Set PROXY_API_KEY on this proxy and send it as X-API-Key "
            "(gns3-mcp: GNS3_PROXY_API_KEY)."
        )
        return Verdict(
            503,
            f"Cannot check the GNS3 login: GNS3 controller {self.gns3_host}:{self.gns3_port} "
            f"is not reachable from this proxy (CONTROLLER_HOST / CONTROLLER_PORT).{hint}",
        )

    # ---- browser sessions -----------------------------------------------------------------

    def check_session(self, session_id: str) -> Verdict:
        entry = self._sessions.get(session_id)
        if not entry or entry[1] <= time.monotonic():
            self._sessions.pop(session_id, None)
            return Verdict(401, "Browser session expired; log in again at /login.")
        return Verdict(200, user=entry[0])

    def open_session(self, user: str) -> str:
        session_id = secrets.token_urlsafe(32)
        self._remember(self._sessions, session_id, (user, time.monotonic() + SESSION_SECONDS))
        return session_id

    def close_session(self, session_id: str | None) -> None:
        if session_id:
            self._sessions.pop(session_id, None)

    async def login(self, username: str, password: str) -> Verdict:
        """Browser login: GNS3 username + password, or empty username + the API key"""
        if not username:
            return self.check_api_key(password) if password else Verdict(401, "Enter a GNS3 user and password.")
        url = f"http://{self.gns3_host}:{self.gns3_port}/v3/access/users/authenticate"
        try:
            async with httpx.AsyncClient(timeout=GNS3_TIMEOUT, transport=self._transport) as client:
                response = await client.post(url, json={"username": username, "password": password})
        except httpx.HTTPError as e:
            logger.warning(f"[AUTH] GNS3 controller unreachable for login: {type(e).__name__}")
            return self._gns3_unreachable()
        if response.status_code == 401:
            return Verdict(401, "Wrong GNS3 user or password.")
        if response.status_code != 200:
            return self._gns3_unreachable()
        token = response.json().get("access_token", "")
        return await self.check_gns3_token(token) if token else self._gns3_unreachable()

    # ---- housekeeping ---------------------------------------------------------------------

    @staticmethod
    def _remember(store: dict, key: str, value: tuple) -> None:
        if len(store) >= MAX_CACHE_ENTRIES:
            now = time.monotonic()
            for stale in [k for k, v in store.items() if v[1] <= now]:
                del store[stale]
            if len(store) >= MAX_CACHE_ENTRIES:
                store.pop(next(iter(store)))
        store[key] = value
