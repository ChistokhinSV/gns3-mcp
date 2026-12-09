"""SSH proxy calls carry the MCP server's GNS3 login (GM-136, proxy 0.6.0+)"""

import ast
from pathlib import Path

import httpx
import proxy_http
import pytest
from proxy_http import proxy_client

SERVER = Path(__file__).resolve().parents[2] / "gns3_mcp" / "server"


class FakeGNS3:
    base_url = "http://gns3.test:80"

    def __init__(self, tokens=("t1", "t2"), fail=False):
        self.tokens = list(tokens)
        self.fail = fail
        self.renewed = []

    async def access_token(self):
        if self.fail:
            raise RuntimeError("GNS3 server unavailable")
        return self.tokens[0]

    async def renew_access_token(self, rejected):
        self.renewed.append(rejected)
        self.tokens.pop(0)
        return self.tokens[0]


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("GNS3_HOST", "gns3.test")
    monkeypatch.delenv("SSH_PROXY_URL", raising=False)
    monkeypatch.delenv("GNS3_PROXY_API_KEY", raising=False)
    yield monkeypatch
    proxy_http.bind_gns3(lambda: None)


def recorder(status_for=None):
    """Mock transport that records request headers; status_for(token) -> status"""
    seen = []

    def handler(request):
        seen.append(dict(request.headers))
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        return httpx.Response(status_for(token) if status_for else 200, json={})

    return seen, httpx.MockTransport(handler)


async def call(url, transport):
    async with proxy_client(timeout=5.0, transport=transport) as client:
        return await client.get(url)


async def test_token_goes_to_the_proxy_on_the_gns3_host(env):
    proxy_http.bind_gns3(lambda: FakeGNS3())
    seen, transport = recorder()
    await call("http://gns3.test:8022/proxy/registry", transport)
    await call("http://gns3.test:5005/ssh/status/R1", transport)  # lab proxy via console port
    assert [h["authorization"] for h in seen] == ["Bearer t1", "Bearer t1"]
    assert "x-api-key" not in seen[0]


async def test_no_credentials_for_other_hosts(env):
    proxy_http.bind_gns3(lambda: FakeGNS3())
    env.setenv("GNS3_PROXY_API_KEY", "k")
    seen, transport = recorder()
    await call("http://elsewhere.test:8022/health", transport)
    assert "authorization" not in seen[0] and "x-api-key" not in seen[0]


async def test_ssh_proxy_url_host_counts(env):
    env.setenv("SSH_PROXY_URL", "http://proxy.test:8022")
    proxy_http.bind_gns3(lambda: FakeGNS3())
    seen, transport = recorder()
    await call("http://proxy.test:8022/health", transport)
    assert seen[0]["authorization"] == "Bearer t1"


async def test_api_key_is_added_when_set(env):
    env.setenv("GNS3_PROXY_API_KEY", " lab-key ")
    proxy_http.bind_gns3(lambda: FakeGNS3())
    seen, transport = recorder()
    await call("http://gns3.test:8022/tftp", transport)
    assert seen[0]["x-api-key"] == "lab-key" and seen[0]["authorization"] == "Bearer t1"


async def test_expired_token_is_renewed_once(env):
    gns3 = FakeGNS3(tokens=("old", "new"))
    proxy_http.bind_gns3(lambda: gns3)
    seen, transport = recorder(lambda token: 401 if token == "old" else 200)
    response = await call("http://gns3.test:8022/local/execute", transport)
    assert response.status_code == 200
    assert [h["authorization"] for h in seen] == ["Bearer old", "Bearer new"]
    assert gns3.renewed == ["old"]


async def test_401_with_fresh_token_is_returned_not_looped(env):
    gns3 = FakeGNS3(tokens=("a", "b"))
    proxy_http.bind_gns3(lambda: gns3)
    seen, transport = recorder(lambda token: 401)
    response = await call("http://gns3.test:8022/local/execute", transport)
    assert response.status_code == 401 and len(seen) == 2


async def test_no_gns3_login_sends_no_token(env):
    proxy_http.bind_gns3(lambda: FakeGNS3(fail=True))
    seen, transport = recorder()
    await call("http://gns3.test:8022/health", transport)
    assert "authorization" not in seen[0]


def test_every_proxy_call_uses_proxy_client():
    """A plain httpx.AsyncClient in a proxy-calling module would send no login"""
    for name in [
        "tools/ssh_tools.py",
        "tools/tftp_tools.py",
        "tools/http_client_tools.py",
        "tools/node_tools.py",
        "resources/session_resources.py",
    ]:
        tree = ast.parse((SERVER / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "AsyncClient":
                pytest.fail(
                    f"{name}:{node.lineno} uses httpx.AsyncClient; use proxy_http.proxy_client"
                )


async def test_status_shows_whether_the_login_is_accepted(env, monkeypatch):
    import json

    from resources import session_resources

    proxy_http.bind_gns3(lambda: FakeGNS3())
    monkeypatch.setattr(session_resources, "SSH_PROXY_URL", "http://gns3.test:8022")

    def answer(whoami_status):
        def handler(request):
            if request.url.path == "/health":
                return httpx.Response(200, json={"version": "0.6.0", "auth": {"api_key": False}})
            if whoami_status == 200:
                return httpx.Response(200, json={"user": "admin"})
            return httpx.Response(
                whoami_status, json={"detail": "GNS3 user 'alice' is not a superadmin"}
            )

        transport = httpx.MockTransport(handler)
        monkeypatch.setattr(
            session_resources,
            "proxy_client",
            lambda timeout: proxy_client(timeout=timeout, transport=transport),
        )

    answer(200)
    status = json.loads(await session_resources.get_proxy_status_impl(None))
    assert status["login"] == "accepted as admin" and status["auth"] == {"api_key": False}

    answer(403)
    status = json.loads(await session_resources.get_proxy_status_impl(None))
    assert status["login"].startswith("refused (HTTP 403)") and "superadmin" in status["login"]
