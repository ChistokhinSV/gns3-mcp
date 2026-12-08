"""Unit tests for the MCP server's GNS3Client (gns3_client.py)

The REST calls themselves are tested in packages/gns3v3/tests. These tests cover what the
MCP subclass adds: connection status, authenticate() returning bool with retries, the
"GNS3 server unavailable" message, link errors as RuntimeError, README helpers.
"""

import inspect
import json

import httpx
import pytest
from gns3_client import GNS3Client
from interfaces import IGns3Client

BASE = "http://testhost:8080"


class FakeServer:
    """Minimal GNS3: login with password 'testpass', then routes by (method, path)"""

    def __init__(self, routes=None, down_for_logins: int = 0):
        self.routes = routes or {}
        self.down_for_logins = down_for_logins
        self.logins = 0
        self.valid = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v3/access/users/authenticate":
            if self.down_for_logins:
                self.down_for_logins -= 1
                raise httpx.ConnectError("All connection attempts failed", request=request)
            if json.loads(request.content)["password"] != "testpass":
                return httpx.Response(401, json={"message": "Authentication was unsuccessful."})
            self.logins += 1
            token = f"t{self.logins}"
            self.valid.add(token)
            return httpx.Response(200, json={"access_token": token, "token_type": "bearer"})
        if request.headers.get("Authorization", "")[7:] not in self.valid:
            return httpx.Response(401, json={"message": "Could not validate credentials"})
        status, body = self.routes.get((request.method, path), (404, {"message": "Not found"}))
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body) if body is not None else httpx.Response(status)


def make_client(server: FakeServer, password: str = "testpass") -> GNS3Client:
    client = GNS3Client(host="testhost", port=8080, username="testuser", password=password)
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(server.handler))
    return client


def test_is_a_complete_igns3client():
    client = GNS3Client(host="testhost", port=8080)
    assert isinstance(client, IGns3Client)
    assert not inspect.isabstract(GNS3Client)
    assert (client.base_url, client.token, client.is_connected) == (BASE, None, False)


class TestConnectionStatus:
    async def test_successful_authentication_sets_status(self):
        client = make_client(FakeServer())
        assert await client.authenticate() is True
        assert (client.token, client.is_connected, client.connection_error) == ("t1", True, None)
        assert client.last_auth_attempt is not None

    async def test_wrong_password_returns_false_with_gns3_message(self):
        client = make_client(FakeServer(), password="nope")
        assert await client.authenticate() is False
        assert client.is_connected is False
        assert client.connection_error == "Authentication was unsuccessful."

    async def test_network_error_returns_false(self):
        client = make_client(FakeServer(down_for_logins=1))
        assert await client.authenticate() is False
        assert client.connection_error == "All connection attempts failed"

    async def test_retry_until_server_is_back(self):
        server = FakeServer(down_for_logins=1)
        client = make_client(server)
        assert await client.authenticate(retry=True, retry_interval=0, max_retries=1) is True
        assert client.is_connected is True

    async def test_call_without_token_and_server_down_says_unavailable(self):
        client = make_client(FakeServer(down_for_logins=1))
        with pytest.raises(RuntimeError) as exc:
            await client.get_projects()
        assert str(exc.value) == (
            f"GNS3 server unavailable: All connection attempts failed ({BASE})"
        )

    async def test_call_without_token_logs_in(self):
        server = FakeServer({("GET", "/v3/projects"): (200, [{"name": "lab"}])})
        client = make_client(server)
        assert await client.get_projects() == [{"name": "lab"}]
        assert client.is_connected is True

    async def test_expired_token_logs_in_again(self):
        server = FakeServer({("GET", "/v3/projects"): (200, [])})
        client = make_client(server)
        await client.authenticate()
        server.valid.clear()  # GNS3 restarted with a new secret, or the token expired
        assert await client.get_projects() == []
        assert (server.logins, client.token, client.is_connected) == (2, "t2", True)


class TestErrors:
    async def test_http_errors_stay_httpx_errors_with_response(self):
        """Tools catch httpx.HTTPStatusError and read e.response (node/project tools)"""
        client = make_client(FakeServer())
        with pytest.raises(httpx.HTTPStatusError) as exc:
            await client.get_nodes("missing")
        assert exc.value.response.status_code == 404
        assert exc.value.response.json() == {"message": "Not found"}

    def test_extract_error_prefers_gns3_message(self):
        request = httpx.Request("GET", f"{BASE}/v3/projects")
        plain = httpx.HTTPStatusError(
            "boom", request=request, response=httpx.Response(500, text="oops", request=request)
        )
        client = GNS3Client(host="testhost", port=8080)
        assert client._extract_error(plain) == "HTTP 500: oops"
        assert client._extract_error(ValueError("generic")) == "generic"

    async def test_create_link_error_is_runtime_error_with_reason(self):
        server = FakeServer(
            {("POST", "/v3/projects/p-1/links"): (409, {"message": "Port 0/0 is already used"})}
        )
        client = make_client(server)
        with pytest.raises(RuntimeError, match="^Failed to create link: Port 0/0 is already used$"):
            await client.create_link("p-1", {"nodes": []})

    async def test_delete_link_error_names_link(self):
        client = make_client(FakeServer())
        with pytest.raises(RuntimeError, match="^Failed to delete link l-1: Not found$"):
            await client.delete_link("p-1", "l-1")


class TestReadme:
    async def test_missing_readme_is_empty(self):
        client = make_client(FakeServer())
        assert await client.get_project_readme("p-1") == ""

    async def test_readme_text(self):
        server = FakeServer({("GET", "/v3/projects/p-1/files/README.txt"): (200, "# Lab\n")})
        assert await make_client(server).get_project_readme("p-1") == "# Lab\n"

    async def test_update_readme_true_on_success_false_on_error(self):
        server = FakeServer({("POST", "/v3/projects/p-1/files/README.txt"): (204, None)})
        client = make_client(server)
        assert await client.update_project_readme("p-1", "notes ü") is True
        assert await client.update_project_readme("p-2", "notes") is False


# ===== GM-98: timeouts carry a message =====


class TestTimeoutMessages:
    """httpx timeouts have an empty message; tools report str(e)"""

    @staticmethod
    def _client(exc_type):
        from gns3_client import _ExplainTimeouts

        def handler(request):
            raise exc_type("", request=request)

        return httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=12.0),
            transport=_ExplainTimeouts(httpx.MockTransport(handler)),
        )

    async def test_read_timeout_names_call_and_cause(self):
        async with self._client(httpx.ReadTimeout) as http:
            with pytest.raises(httpx.ReadTimeout) as exc:
                await http.get("http://gns3/v3/projects")

        assert "did not answer within 12s (GET /v3/projects)" in str(exc.value)
        assert "disk images" in str(exc.value)

    async def test_connect_timeout_points_at_reachability(self):
        async with self._client(httpx.ConnectTimeout) as http:
            with pytest.raises(httpx.ConnectTimeout) as exc:
                await http.get("http://gns3/v3/projects")

        assert "did not accept a connection within 30s" in str(exc.value)

    async def test_create_node_passes_its_own_timeout(self):
        seen = {}

        def handler(request):
            seen.update(request.extensions["timeout"])
            return httpx.Response(201, json={"node_id": "n-1"})

        client = GNS3Client(host="testhost", port=8080)
        client.token = "t"
        client.client = httpx.AsyncClient(timeout=30.0, transport=httpx.MockTransport(handler))
        await client.create_node_from_template("p-1", "t-1", {}, timeout=180)

        assert seen["read"] == 180
