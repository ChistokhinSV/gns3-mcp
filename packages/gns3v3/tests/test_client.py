import asyncio

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import (
    AsyncGNS3Client,
    GNS3APIError,
    GNS3AuthError,
    GNS3ConflictError,
    GNS3NotFoundError,
    GNS3UnsupportedError,
)


class TestAuth:
    async def test_first_call_logs_in_and_sends_bearer(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/projects")] = (200, [{"name": "lab"}])
        async with fake.client() as gns3:
            assert await gns3.get_projects() == [{"name": "lab"}]
        assert fake.logins == 1
        assert fake.requests[-1].headers["Authorization"] == "Bearer token-1"

    async def test_expired_token_logs_in_again_once(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/projects")] = (200, [])
        async with fake.client() as gns3:
            await gns3.get_projects()
            fake.expire_tokens()
            assert await gns3.get_projects() == []
            assert gns3.token == "token-2"
        assert fake.logins == 2

    async def test_rejected_twice_raises_auth_error(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/projects")] = (401, {"message": "token revoked"})
        async with fake.client() as gns3:
            with pytest.raises(GNS3AuthError, match="token revoked"):
                await gns3.get_projects()
        assert fake.logins == 2  # first login + one retry, no loop

    async def test_wrong_password(self, fake: FakeGNS3):
        async with fake.client(password="wrong") as gns3:
            with pytest.raises(GNS3AuthError) as info:
                await gns3.get_projects()
        assert info.value.detail == "Authentication was unsuccessful."
        assert isinstance(info.value, httpx.HTTPStatusError)  # old `except` clauses still match
        assert gns3.token is None

    async def test_concurrent_calls_share_one_login(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/projects")] = (200, [])
        async with fake.client() as gns3:
            await asyncio.gather(*(gns3.get_projects() for _ in range(5)))
        assert fake.logins == 1

    async def test_given_token_is_used_then_replaced_when_rejected(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/projects")] = (200, [])
        async with fake.client(token="stale") as gns3:
            await gns3.get_projects()
            assert gns3.token == "token-1"

    async def test_version_needs_no_login(self, fake: FakeGNS3):
        async with fake.client() as gns3:
            assert (await gns3.get_version())["version"] == "3.0.6"
        assert fake.logins == 0
        assert "Authorization" not in fake.requests[0].headers


class TestErrors:
    async def test_status_maps_to_class_with_gns3_message(self, fake: FakeGNS3):
        fake.routes[("POST", "/v3/projects/p1/nodes/n1/start")] = (
            409,
            {"message": "Node is locked"},
        )
        async with fake.client() as gns3:
            with pytest.raises(GNS3ConflictError) as info:
                await gns3.start_node("p1", "n1")
        err = info.value
        assert (err.status_code, err.method, err.path) == (
            409,
            "POST",
            "/v3/projects/p1/nodes/n1/start",
        )
        assert str(err) == "409 Conflict for POST /v3/projects/p1/nodes/n1/start: Node is locked"

    async def test_not_found(self, fake: FakeGNS3):
        async with fake.client() as gns3:
            with pytest.raises(GNS3NotFoundError):
                await gns3.get_nodes("missing")

    async def test_validation_errors_are_readable(self, fake: FakeGNS3):
        fake.routes[("POST", "/v3/projects")] = (
            422,
            {"detail": [{"loc": ["body", "name"], "msg": "Field required", "type": "missing"}]},
        )
        async with fake.client() as gns3:
            with pytest.raises(GNS3APIError) as info:
                await gns3.create_project("")
        assert info.value.detail == "name: Field required"

    async def test_non_json_error_body(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/templates")] = lambda r: httpx.Response(502, text="Bad Gateway\n")
        async with fake.client() as gns3:
            with pytest.raises(GNS3APIError) as info:
                await gns3.get_templates()
        assert info.value.detail == "Bad Gateway"
        assert info.value.status_code == 502

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (httpx.ReadTimeout, "did not answer within 30s (GET /v3/projects)"),
            (httpx.ConnectTimeout, "did not accept a connection within 30s"),
        ],
    )
    async def test_timeouts_keep_type_and_get_a_message(self, exc, expected):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/authenticate"):
                return httpx.Response(200, json={"access_token": "t"})
            raise exc("", request=request)

        gns3 = AsyncGNS3Client("gns3.test", transport=httpx.MockTransport(handler))
        with pytest.raises(exc, match=expected.replace("(", r"\(").replace(")", r"\)")):
            await gns3.get_projects()
        await gns3.close()


class TestCalls:
    async def test_204_returns_empty_dict(self, fake: FakeGNS3):
        fake.routes[("POST", "/v3/projects/p1/close")] = (204, None)
        async with fake.client() as gns3:
            assert await gns3.close_project("p1") == {}

    async def test_write_node_file_sends_plain_text(self, fake: FakeGNS3):
        fake.routes[("POST", "/v3/projects/p1/nodes/n1/files/etc/hosts")] = (201, None)
        async with fake.client() as gns3:
            await gns3.write_node_file("p1", "n1", "etc/hosts", "127.0.0.1 localhost\n")
        sent = fake.requests[-1]
        assert sent.headers["Content-Type"] == "text/plain"
        assert sent.content == b"127.0.0.1 localhost\n"

    async def test_symbol_id_is_one_path_segment(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/symbols/:/symbols/classic/router.svg/raw")] = lambda r: (
            httpx.Response(200, content=b"<svg/>")
        )
        async with fake.client() as gns3:
            assert await gns3.get_symbol_raw(":/symbols/classic/router.svg") == b"<svg/>"
        assert "%2Fsymbols%2Fclassic%2Frouter.svg" in fake.requests[-1].url.raw_path.decode()

    async def test_call_reaches_unwrapped_endpoints(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/computes")] = (200, [{"compute_id": "local"}])
        async with fake.client() as gns3:
            assert await gns3.call("GET", "computes") == [{"compute_id": "local"}]


class TestStream:
    async def test_stream_logs_in_again_after_401(self, fake: FakeGNS3):
        fake.routes[("GET", "/v3/notifications")] = lambda r: httpx.Response(
            200, content=b'{"action": "ping"}\n{"action": "node.updated"}\n'
        )
        async with fake.client() as gns3:
            await gns3.login()
            fake.expire_tokens()
            async with gns3.stream("GET", "/notifications") as response:
                lines = [line async for line in response.aiter_lines()]
        assert lines == ['{"action": "ping"}', '{"action": "node.updated"}']
        assert fake.logins == 2

    async def test_stream_error_has_detail(self, fake: FakeGNS3):
        async with fake.client() as gns3:
            with pytest.raises(GNS3NotFoundError, match="no route GET /v3/projects/x/export"):
                async with gns3.stream("GET", "/projects/x/export"):
                    pass


class TestFeatures:
    @pytest.mark.parametrize(("version", "expected"), [("3.0.6", False), ("3.1.0a8", True)])
    async def test_supports_follows_server_version(self, version, expected):
        fake = FakeGNS3(version=version)
        async with fake.client() as gns3:
            assert await gns3.supports("nodes_batch") is expected
            assert await gns3.supports("api_keys") is expected
        assert len([r for r in fake.requests if r.url.path == "/v3/version"]) == 1  # cached

    async def test_require_names_feature_and_versions(self, fake: FakeGNS3):
        async with fake.client() as gns3:
            with pytest.raises(GNS3UnsupportedError, match="'links_batch' needs GNS3 3.1 .* 3.0.6"):
                await gns3.require("links_batch")

    async def test_unknown_feature(self, fake: FakeGNS3):
        async with fake.client() as gns3:
            with pytest.raises(ValueError, match="unknown GNS3 feature 'teleport'"):
                await gns3.supports("teleport")
