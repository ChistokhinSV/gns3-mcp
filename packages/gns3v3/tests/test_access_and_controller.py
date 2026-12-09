"""GM-117: users, groups, roles, ACL, pools, appliances, symbols and controller routes"""

import json
from typing import Any

import httpx
import pytest
from fake_gns3 import FakeGNS3
from gns3v3 import GNS3Client, GNS3ConflictError, GNS3Error
from gns3v3.access import acl_path, check_ace, membership_changes

A = "/v3/access"
U1, U2, U3 = "u-1", "u-2", "u-3"
ROLE = "r-1"


def answer(fake: FakeGNS3, method: str, path: str, status: int = 200, body: Any = None) -> None:
    fake.routes[(method, path)] = (status, body if body is not None or status == 204 else {})


def sent(fake: FakeGNS3, method: str, path: str | None = None) -> list[httpx.Request]:
    return [
        r
        for r in fake.requests
        if r.method == method
        and (path is None or r.url.path == path)
        and r.url.path != f"{A}/users/authenticate"
    ]


def body(request: httpx.Request) -> Any:
    return json.loads(request.content)


class TestAcl:
    def test_check_ace(self) -> None:
        with pytest.raises(GNS3Error, match="needs user_id"):
            check_ace({"ace_type": "user", "path": "/", "role_id": ROLE, "group_id": "g-1"})
        with pytest.raises(GNS3Error, match="ace_type"):
            check_ace({"ace_type": "nobody", "path": "/", "role_id": ROLE})
        checked = check_ace(
            {
                "ace_type": "group",
                "path": f"/users/{U1}",
                "role_id": ROLE,
                "group_id": "g",
                "user_id": U1,
            }
        )
        assert checked["path"] == f"/access/users/{U1}"
        assert checked["user_id"] is None
        assert acl_path("/projects/p-1") == "/projects/p-1"
        assert acl_path("/roles/r-9") == "/access/roles/r-9"

    async def test_create_checks_before_sending(self, fake: FakeGNS3) -> None:
        answer(fake, "POST", f"{A}/acl", 201, {"ace_id": "a-1"})
        async with fake.client() as gns3:
            with pytest.raises(GNS3Error):
                await gns3.create_ace({"ace_type": "user", "path": "/projects", "role_id": ROLE})
            assert not sent(fake, "POST", f"{A}/acl")
            await gns3.create_ace(
                {"ace_type": "user", "path": "/groups/g-1", "role_id": ROLE, "user_id": U1}
            )
        assert body(sent(fake, "POST", f"{A}/acl")[0])["path"] == "/access/groups/g-1"

    async def test_update_sends_the_whole_entry(self, fake: FakeGNS3) -> None:
        current = {
            "ace_id": "a-1",
            "ace_type": "user",
            "path": "/projects",
            "propagate": True,
            "allowed": True,
            "user_id": U1,
            "group_id": None,
            "role_id": ROLE,
            "created_at": "x",
        }
        answer(fake, "GET", f"{A}/acl/a-1", body=current)
        answer(fake, "PUT", f"{A}/acl/a-1", body=current)
        async with fake.client() as gns3:
            await gns3.update_ace("a-1", {"allowed": False})
            assert body(sent(fake, "PUT")[-1]) == {
                "ace_type": "user",
                "path": "/projects",
                "propagate": True,
                "allowed": False,
                "user_id": U1,
                "group_id": None,
                "role_id": ROLE,
            }
            await gns3.update_ace("a-1", {"ace_type": "group", "group_id": "g-1"})
            last = body(sent(fake, "PUT")[-1])
            assert (last["group_id"], last["user_id"]) == ("g-1", None)

    async def test_endpoints_come_with_accepted_paths(self, fake: FakeGNS3) -> None:
        answer(
            fake,
            "GET",
            f"{A}/acl/endpoints",
            201,
            [
                {"endpoint": "/", "name": "All endpoints", "endpoint_type": "root"},
                {"endpoint": f"/users/{U1}", "name": 'User "bob"', "endpoint_type": "user"},
            ],
        )
        async with fake.client() as gns3:
            paths = [e["endpoint"] for e in await gns3.get_acl_endpoints()]
        assert paths == ["/", f"/access/users/{U1}"]

    async def test_delete_removes_aces_left_on_the_path(self, fake: FakeGNS3) -> None:
        aces = [
            {"ace_id": "a-1", "path": f"/access/users/{U1}"},
            {"ace_id": "a-2", "path": f"/access/users/{U1}/groups"},
            {"ace_id": "a-3", "path": f"/access/users/{U1}0"},
            {"ace_id": "a-4", "path": "/projects"},
        ]
        answer(fake, "DELETE", f"{A}/users/{U1}", 204)
        answer(fake, "GET", f"{A}/acl", body=aces)
        for ace in aces:
            answer(fake, "DELETE", f"{A}/acl/{ace['ace_id']}", 204)
        async with fake.client() as gns3:
            await gns3.delete_user(U1)
        assert [r.url.path for r in sent(fake, "DELETE")] == [
            f"{A}/users/{U1}",
            f"{A}/acl/a-1",
            f"{A}/acl/a-2",
        ]

    async def test_find_aces(self, fake: FakeGNS3) -> None:
        aces = [
            {"ace_id": "a-1", "path": f"/access/users/{U2}", "role_id": ROLE, "user_id": U1},
            {"ace_id": "a-2", "path": "/projects", "role_id": ROLE, "user_id": U1},
        ]
        answer(fake, "GET", f"{A}/acl", body=aces)
        async with fake.client() as gns3:
            found = await gns3.find_aces(path=f"/users/{U2}", user_id=U1)
        assert [a["ace_id"] for a in found] == ["a-1"]


class TestUsersGroupsRoles:
    async def test_update_user_leaves_out_unchanged_name_and_email(self, fake: FakeGNS3) -> None:
        user = {"user_id": U1, "username": "bob", "email": "bob@example.com", "is_active": True}
        answer(fake, "GET", f"{A}/users/{U1}", body=user)
        answer(fake, "PUT", f"{A}/users/{U1}", body=user)
        async with fake.client() as gns3:
            assert (
                await gns3.update_user(U1, {"username": "bob", "email": "bob@example.com"}) == user
            )
            assert not sent(fake, "PUT")
            await gns3.update_user(U1, {"username": "bob", "full_name": "Bob"})
            assert body(sent(fake, "PUT")[-1]) == {"full_name": "Bob"}
            await gns3.update_user(U1, {"is_active": False})
            assert body(sent(fake, "PUT")[-1]) == {"is_active": False}

    async def test_remove_checks_membership_first(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", f"{A}/groups/g-1/members", body=[{"user_id": U1}])
        answer(fake, "DELETE", f"{A}/groups/g-1/members/{U1}", 204)
        answer(fake, "GET", f"{A}/roles/{ROLE}/privileges", body=[{"privilege_id": "p-1"}])
        async with fake.client() as gns3:
            with pytest.raises(GNS3Error, match="not a member"):
                await gns3.remove_group_member("g-1", U2)
            with pytest.raises(GNS3Error, match="does not have"):
                await gns3.remove_role_privilege(ROLE, "p-2")
            assert not sent(fake, "DELETE")
            await gns3.remove_group_member("g-1", U1)
        assert sent(fake, "DELETE", f"{A}/groups/g-1/members/{U1}")

    async def test_set_group_members(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", f"{A}/groups/g-1/members", body=[{"user_id": U1}, {"user_id": U2}])
        for user in (U1, U2, U3):
            answer(fake, "PUT", f"{A}/groups/g-1/members/{user}", 204)
            answer(fake, "DELETE", f"{A}/groups/g-1/members/{user}", 204)
        async with fake.client() as gns3:
            result = await gns3.set_group_members("g-1", [U2, U3, U3])
        assert result == {"added": [U3], "removed": [U1]}
        assert [r.url.path.rsplit("/", 1)[1] for r in sent(fake, "PUT")] == [U3]
        assert [r.url.path.rsplit("/", 1)[1] for r in sent(fake, "DELETE")] == [U1]

    async def test_set_role_privileges_by_name(self, fake: FakeGNS3) -> None:
        known = [
            {"privilege_id": "p-1", "name": "Project.Audit"},
            {"privilege_id": "p-2", "name": "Node.Console"},
            {"privilege_id": "p-3", "name": "Link.Capture"},
        ]
        answer(fake, "GET", f"{A}/privileges", body=known)
        answer(fake, "GET", f"{A}/roles/{ROLE}/privileges", body=[known[0], known[2]])
        for p in known:
            answer(fake, "PUT", f"{A}/roles/{ROLE}/privileges/{p['privilege_id']}", 204)
            answer(fake, "DELETE", f"{A}/roles/{ROLE}/privileges/{p['privilege_id']}", 204)
        async with fake.client() as gns3:
            with pytest.raises(GNS3Error, match="unknown privilege 'Node.Reboot'"):
                await gns3.set_role_privileges(ROLE, ["Node.Reboot"])
            assert not sent(fake, "PUT") and not sent(fake, "DELETE")
            result = await gns3.set_role_privileges(ROLE, ["Project.Audit", "p-2"])
        assert result == {"added": ["Node.Console"], "removed": ["Link.Capture"]}

    def test_membership_changes(self) -> None:
        assert membership_changes(["a", "b", "b"], ["c", "a", "c"]) == (["c"], ["b"])

    async def test_find_user_by_username(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", f"{A}/users", body=[{"user_id": U1, "username": "bob"}])
        async with fake.client() as gns3:
            assert await gns3.find_user("bob") == {"user_id": U1, "username": "bob"}
            assert await gns3.find_user("alice") is None


class FakePools:
    """Pools as GNS3 3.0.6 keeps them: one record per project, shared by every pool"""

    def __init__(self, fake: FakeGNS3, pools: dict[str, list[str]], projects: set[str]) -> None:
        self.pools = pools
        self.projects = projects
        fake.routes[("GET", "/v3/pools")] = lambda r: httpx.Response(
            200, json=[{"resource_pool_id": p, "name": p} for p in self.pools]
        )
        for pool in pools:
            for project in ("prj-1", "prj-2", "prj-gone"):
                route = f"/v3/pools/{pool}/resources/{project}"
                fake.routes[("PUT", route)] = self.add
                fake.routes[("DELETE", route)] = self.remove
            fake.routes[("GET", f"/v3/pools/{pool}/resources")] = self.list

    @staticmethod
    def ids(request: httpx.Request) -> tuple[str, str]:
        parts = request.url.path.split("/")
        return parts[3], parts[5]

    def list(self, request: httpx.Request) -> httpx.Response:
        pool = request.url.path.split("/")[3]
        return httpx.Response(200, json=[{"resource_id": p} for p in self.pools[pool]])

    def add(self, request: httpx.Request) -> httpx.Response:
        pool, project = self.ids(request)
        if project not in self.projects:
            return httpx.Response(404, json={"message": f"Project ID {project} doesn't exist"})
        self.pools[pool].append(project)
        return httpx.Response(204)

    def remove(self, request: httpx.Request) -> httpx.Response:
        _, project = self.ids(request)
        for members in self.pools.values():
            if project in members:
                members.remove(project)
        return httpx.Response(204)


class TestPools:
    async def test_remove_keeps_the_project_in_other_pools(self, fake: FakeGNS3) -> None:
        pools = FakePools(
            fake, {"a": ["prj-1"], "b": ["prj-1", "prj-2"], "c": ["prj-2"]}, {"prj-1", "prj-2"}
        )
        async with fake.client() as gns3:
            assert await gns3.remove_pool_resource("a", "prj-1") == ["b"]
        assert pools.pools == {"a": [], "b": ["prj-2", "prj-1"], "c": ["prj-2"]}

    async def test_deleted_project_is_not_put_back(self, fake: FakeGNS3) -> None:
        pools = FakePools(fake, {"a": ["prj-gone"], "b": ["prj-gone"]}, set())
        async with fake.client() as gns3:
            assert await gns3.remove_pool_resource("a", "prj-gone") == []
        assert pools.pools == {"a": [], "b": []}

    async def test_set_pool_resources(self, fake: FakeGNS3) -> None:
        pools = FakePools(fake, {"a": ["prj-1"], "b": ["prj-1"]}, {"prj-1", "prj-2"})
        async with fake.client() as gns3:
            result = await gns3.set_pool_resources("a", ["prj-2"])
        assert result == {"added": ["prj-2"], "removed": ["prj-1"]}
        assert pools.pools == {"a": ["prj-2"], "b": ["prj-1"]}


class TestAppliancesSymbolsController:
    async def test_install_returns_the_new_template(self, fake: FakeGNS3) -> None:
        templates = [{"template_id": "t-1", "name": "old"}]

        def install(request: httpx.Request) -> httpx.Response:
            templates.append({"template_id": "t-2", "name": "ipterm"})
            return httpx.Response(204)

        fake.routes[("GET", "/v3/templates")] = lambda r: httpx.Response(200, json=templates)
        fake.routes[("POST", "/v3/appliances/ap-1/install")] = install
        answer(fake, "POST", "/v3/appliances/ap-2/install", 204)
        async with fake.client() as gns3:
            assert await gns3.install_appliance("ap-1", "1.0") == {
                "template_id": "t-2",
                "name": "ipterm",
            }
            assert sent(fake, "POST")[-1].url.params["version"] == "1.0"
            assert await gns3.install_appliance("ap-2") is None
            assert "version" not in sent(fake, "POST")[-1].url.params

    async def test_upload_symbol_never_replaces_by_accident(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", "/v3/symbols", body=[{"symbol_id": "mine.svg", "builtin": False}])
        answer(fake, "POST", "/v3/symbols/mine.svg/raw", 204)
        async with fake.client() as gns3:
            with pytest.raises(GNS3Error, match="overwrite=True"):
                await gns3.upload_symbol("mine.svg", b"<svg/>")
            for bad in ("dir/x.svg", ":/symbols/classic/router.svg", ""):
                with pytest.raises(GNS3Error, match="file name"):
                    await gns3.upload_symbol(bad, b"<svg/>")
            assert not sent(fake, "POST")
            entry = await gns3.upload_symbol("mine.svg", b"<svg/>", overwrite=True)
        request = sent(fake, "POST")[0]
        assert (request.content, request.headers["Content-Type"]) == (
            b"<svg/>",
            "application/octet-stream",
        )
        assert entry["symbol_id"] == "mine.svg"

    async def test_iou_license_and_version_check(self, fake: FakeGNS3) -> None:
        answer(fake, "GET", "/v3/iou_license", body={"iourc_content": "x", "license_check": True})
        answer(fake, "PUT", "/v3/iou_license", 201, {"iourc_content": "x", "license_check": False})
        answer(
            fake, "POST", "/v3/version", 409, {"message": "Client version 2.2.0 is not the same"}
        )
        async with fake.client() as gns3:
            await gns3.update_iou_license({"license_check": False})
            assert body(sent(fake, "PUT")[0]) == {"iourc_content": "x", "license_check": False}
            with pytest.raises(GNS3ConflictError, match="not the same"):
                await gns3.check_version("2.2.0")

    def test_blocking_client_has_the_new_methods(self) -> None:
        for name in ("create_user", "set_role_privileges", "install_appliance", "upload_symbol"):
            assert callable(getattr(GNS3Client, name))
