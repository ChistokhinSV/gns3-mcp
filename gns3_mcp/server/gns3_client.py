"""GNS3 API v3 client of the MCP server

The REST calls live in the gns3v3 package (packages/gns3v3, GM-113): login on demand, one
re-login after a 401, errors with GNS3's message, readable timeouts. This subclass keeps what
only the MCP server needs:

- connection status for gns3_connection (is_connected, connection_error, last_auth_attempt)
- authenticate() with optional retries that returns a bool (background keep-alive)
- the "GNS3 server unavailable" message when logging in fails
- link errors as RuntimeError("Failed to create link: ..."), README helpers
"""

import asyncio
import logging
from datetime import datetime
from typing import Any, Dict

import httpx
from gns3v3 import AsyncGNS3Client
from gns3v3.client import ExplainTimeouts, timeout_message
from interfaces import IGns3Client

logger = logging.getLogger(__name__)

# Older imports of the timeout helpers from this module keep working
_ExplainTimeouts = ExplainTimeouts
__all__ = ["GNS3Client", "timeout_message"]


class GNS3Client(AsyncGNS3Client, IGns3Client):
    """Async client for GNS3 v3 API with connection status for the MCP server"""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 80,
        username: str = "admin",
        password: str = "",
        use_https: bool = False,
        verify_ssl: bool = True,
    ):
        """Initialize GNS3 API client

        Args:
            host: GNS3 server hostname/IP
            port: GNS3 server port
            username: GNS3 username
            password: GNS3 password
            use_https: Use HTTPS instead of HTTP (default: False)
            verify_ssl: Verify SSL certificate, set False for self-signed (default: True)
        """
        super().__init__(host, port, username, password, use_https=use_https, verify_ssl=verify_ssl)
        # Connection status tracking (v0.38.0)
        self.is_connected: bool = False
        self.connection_error: str | None = None
        self.last_auth_attempt: datetime | None = None

    async def login(self) -> str:
        """Log in (gns3v3) and record the outcome for gns3_connection"""
        self.last_auth_attempt = datetime.now()
        try:
            token = await super().login()
        except Exception as e:
            self.is_connected = False
            self.connection_error = self._extract_error(e)
            raise
        self.is_connected = True
        self.connection_error = None
        return token

    async def authenticate(
        self, retry: bool = False, retry_interval: int = 30, max_retries: int | None = None
    ) -> bool:
        """Authenticate and obtain JWT token

        POST /v3/access/users/authenticate

        Args:
            retry: If True, retry on failure (default: False)
            retry_interval: Seconds to wait between retries (default: 30)
            max_retries: Maximum number of retry attempts, None = infinite (default: None)

        Returns:
            True if authentication succeeded, False if failed without retry
        """
        attempt = 0
        while True:
            attempt += 1
            try:
                await self.login()
                if attempt > 1:
                    logger.info(
                        f"[{datetime.now().strftime('%H:%M:%S %d.%m.%Y')}] Authentication succeeded on attempt {attempt}"
                    )
                else:
                    logger.info(
                        f"[{datetime.now().strftime('%H:%M:%S %d.%m.%Y')}] Authenticated to GNS3 server at {self.base_url}"
                    )
                return True
            except Exception as e:
                if not retry or (max_retries is not None and attempt > max_retries):
                    logger.error(
                        f"[{datetime.now().strftime('%H:%M:%S %d.%m.%Y')}] Authentication failed: {e}"
                    )
                    return False

                retry_msg = f"attempt {attempt}"
                if max_retries is not None:
                    retry_msg = f"attempt {attempt}/{max_retries}"
                logger.warning(
                    f"[{datetime.now().strftime('%H:%M:%S %d.%m.%Y')}] Authentication failed ({retry_msg}): {e}"
                )
                logger.info(
                    f"[{datetime.now().strftime('%H:%M:%S %d.%m.%Y')}] Retrying in {retry_interval} seconds..."
                )
                await asyncio.sleep(retry_interval)

    async def _ensure_token(self) -> str:
        """Token for the next call; a failed login reads "GNS3 server unavailable: ..." """
        try:
            return await super()._ensure_token()
        except Exception as e:
            reason = self.connection_error or self._extract_error(e)
            raise RuntimeError(f"GNS3 server unavailable: {reason} ({self.base_url})") from e

    async def access_token(self) -> str:
        """The GNS3 access token (logs in first if needed); sent to the SSH proxy (GM-136)"""
        return await self._ensure_token()

    async def renew_access_token(self, rejected: str) -> str | None:
        """A new token after `rejected` was refused (expired), unless another call renewed it"""
        await self._relogin(rejected)
        return self.token

    def _extract_error(self, exception: Exception) -> str:
        """GNS3's error message from an exception, else str(exception)"""
        detail = getattr(exception, "detail", None)
        if detail:
            return str(detail)
        if isinstance(exception, httpx.HTTPStatusError):
            return f"HTTP {exception.response.status_code}: {exception.response.text[:200]}"
        return str(exception)

    async def create_link(
        self, project_id: str, link_spec: Dict[str, Any], timeout: float = 10.0
    ) -> Dict[str, Any]:
        """POST /v3/projects/{id}/links; errors as RuntimeError("Failed to create link: ...")"""
        try:
            return await super().create_link(project_id, link_spec, timeout)
        except Exception as e:
            raise RuntimeError(f"Failed to create link: {self._extract_error(e)}") from e

    async def delete_link(self, project_id: str, link_id: str, timeout: float = 10.0) -> None:
        """DELETE /v3/projects/{id}/links/{link_id}; errors as RuntimeError"""
        try:
            await super().delete_link(project_id, link_id, timeout)
        except Exception as e:
            raise RuntimeError(f"Failed to delete link {link_id}: {self._extract_error(e)}") from e

    # Project Files API

    async def get_project_readme(self, project_id: str) -> str:
        """Project README.txt; empty string if it doesn't exist yet"""
        try:
            return await self.get_project_file(project_id, "README.txt")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return ""
            logger.error(f"Failed to get README: {e}")
            raise
        except Exception as e:
            logger.error(f"Error reading README: {e}")
            raise

    async def update_project_readme(self, project_id: str, content: str) -> bool:
        """Write the project README.txt; True if GNS3 accepted it"""
        try:
            await self.write_project_file(project_id, "README.txt", content.encode("utf-8"))
            return True
        except Exception as e:
            logger.error(f"Failed to update README: {e}")
            return False
