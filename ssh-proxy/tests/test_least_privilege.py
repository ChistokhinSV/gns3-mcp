"""No Docker socket, no `pid: host`, commands not as root (GM-139)

Run inside the proxy image as root (see tests/README.md): the /local/execute tests
switch to the image's `runner` user. GNS3 is faked with httpx.MockTransport.
"""

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from server import main, ubridge_ports
from server.gns3_api import GNS3Login
from server.models import LocalExecuteRequest
from server.proxy_discovery import GNS3ProxyDiscovery, proxy_from_node
from server.widget_manager import WidgetManager

from tests.test_auth import make

KEY = "s3cret-key"
PROXY_IMAGE = "chistokhinsv/gns3-ssh-proxy:0.7.0"


def node(name, node_id, project_id, node_type="docker", image=PROXY_IMAGE, status="started", console=5005):
    return {
        "name": name,
        "node_id": node_id,
        "project_id": project_id,
        "node_type": node_type,
        "status": status,
        "console": console,
        "properties": {"image": image, "container_id": "0123456789abcdef0123"},
    }


class FakeGNS3:
    """Projects, nodes and logins; a token older than `expire_after` calls is refused"""

    def __init__(self):
        self.logins = 0
        self.token = None
        self.projects = [
            {"project_id": "p-open", "name": "lab", "status": "opened"},
            {"project_id": "p-closed", "name": "old", "status": "closed"},
        ]
        self.nodes = {
            "p-open": [
                node("A-PROXY", "n1", "p-open"),
                node("B-PROXY", "n2", "p-open", status="stopped"),
                node("alpine", "n3", "p-open", image="alpine:latest"),
                node("R1", "n4", "p-open", node_type="qemu", image=""),
                node("C-PROXY", "n5", "p-open", console=None),
            ],
            "p-closed": [node("D-PROXY", "n6", "p-closed")],
        }

    def expire(self):
        self.token = "expired"

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v3/access/users/authenticate":
            if json.loads(request.content) != {"username": "admin", "password": "secret"}:
                return httpx.Response(401, json={"detail": "Authentication was unsuccessful."})
            self.logins += 1
            self.token = f"token-{self.logins}"
            return httpx.Response(200, json={"access_token": self.token, "token_type": "bearer"})
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"detail": "Could not validate credentials"})
        if path == "/v3/projects":
            return httpx.Response(200, json=self.projects)
        if path.startswith("/v3/projects/") and path.endswith("/nodes"):
            project_id = path.split("/")[3]
            if project_id == "p-closed":
                return httpx.Response(409, json={"detail": "project closed"})
            return httpx.Response(200, json=self.nodes[project_id])
        if path == "/v3/access/users/me":
            return httpx.Response(200, json={"username": "admin"})
        return httpx.Response(404)


def gns3_client(fake, password="secret"):
    return httpx.AsyncClient(
        base_url="http://gns3.test",
        auth=GNS3Login("http://gns3.test", "admin", password),
        transport=httpx.MockTransport(fake.handler),
    )


# --- discovery through the GNS3 API -------------------------------------------


def test_discovery_lists_started_proxies_of_opened_projects():
    fake = FakeGNS3()

    async def run():
        async with gns3_client(fake) as client:
            return await GNS3ProxyDiscovery(client, "localhost").discover_proxies()

    proxies = asyncio.run(run())
    assert [p.to_dict() for p in proxies] == [
        {
            "proxy_id": "n1",
            "hostname": "A-PROXY",
            "project_id": "p-open",
            "container_id": "0123456789ab",
            "image": PROXY_IMAGE,
            "url": "http://localhost:5005",
            "console_port": 5005,
            "discovered_via": "gns3_api",
        }
    ]
    assert fake.logins == 1


def test_node_filter():
    assert proxy_from_node(node("X", "n", "p"), "h") is not None
    assert proxy_from_node(node("X", "n", "p", image="chistokhinsv/other"), "h") is None
    assert proxy_from_node(node("X", "n", "p", status="suspended"), "h") is None
    bare = node("X", "n", "p")
    del bare["properties"]
    assert proxy_from_node(bare, "h") is None


def test_gns3_token_is_renewed_on_401():
    fake = FakeGNS3()

    async def run():
        async with gns3_client(fake) as client:
            discovery = GNS3ProxyDiscovery(client, "localhost")
            first = await discovery.discover_proxies()
            fake.expire()  # GNS3 tokens expire after a day
            second = await discovery.discover_proxies()
            return first, second

    first, second = asyncio.run(run())
    assert len(first) == len(second) == 1
    assert fake.logins == 2


def test_wrong_gns3_password_raises_http_error():
    async def run():
        async with gns3_client(FakeGNS3(), password="wrong") as client:
            await GNS3ProxyDiscovery(client, "localhost").discover_proxies()

    with pytest.raises(httpx.HTTPStatusError, match="GNS3 login as 'admin' failed: HTTP 401"):
        asyncio.run(run())


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "access", make(api_key=KEY))
    monkeypatch.setattr(main, "TFTP_ROOT", tmp_path / "tftp")
    (tmp_path / "tftp").mkdir()
    return TestClient(main.app)


def key():
    return {"X-API-Key": KEY}


def test_registry_without_controller_password(client, monkeypatch):
    monkeypatch.setattr(main, "proxy_discovery", None)
    body = client.get("/proxy/registry", headers=key()).json()
    assert body["available"] is False and "CONTROLLER_PASSWORD" in body["message"]


def test_registry_lists_lab_proxies(client, monkeypatch):
    fake = FakeGNS3()
    monkeypatch.setattr(main, "proxy_discovery", GNS3ProxyDiscovery(gns3_client(fake), "localhost"))
    body = client.get("/proxy/registry", headers=key()).json()
    assert body["available"] is True and body["count"] == 1
    assert body["proxies"][0]["hostname"] == "A-PROXY"


def test_registry_when_gns3_refuses_the_login(client, monkeypatch):
    discovery = GNS3ProxyDiscovery(gns3_client(FakeGNS3(), password="wrong"), "localhost")
    monkeypatch.setattr(main, "proxy_discovery", discovery)
    response = client.get("/proxy/registry", headers=key())
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is False and "HTTP 401" in body["message"] and "wrong" not in body["message"]


# --- ubridge ports from the scanner container ---------------------------------


def fake_proc(tmp_path, cmdlines):
    proc = tmp_path / "proc"
    for pid, args in cmdlines.items():
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(b"\x00".join(args) + b"\x00")
    (proc / "self").mkdir()
    return str(proc)


def test_scan_finds_ubridge_ports(tmp_path):
    proc = fake_proc(
        tmp_path,
        {
            10: [b"/usr/bin/ubridge", b"-H", b"0.0.0.0:35797"],
            11: [b"ubridge", b"-H", b"[::]:40089"],
            12: [b"/usr/bin/ubridge", b"-H", b"44635"],
            13: [b"/usr/bin/python3", b"ubridge", b"-H", b"0.0.0.0:1"],  # not ubridge itself
            14: [b"/usr/bin/ubridge", b"-v"],  # no -H
            15: [b"/usr/bin/ubridge", b"-H"],  # no value
        },
    )
    assert ubridge_ports.scan(proc) == [35797, 40089, 44635]
    assert ubridge_ports.scan(str(tmp_path / "missing")) == []


def test_ports_file_round_trip_and_staleness(tmp_path, monkeypatch):
    path = str(tmp_path / "ubridge-ports.json")
    assert ubridge_ports.read(path) is None
    ubridge_ports.write(path, [35797, 40089])
    assert ubridge_ports.read(path) == [35797, 40089]
    assert os.listdir(tmp_path) == ["ubridge-ports.json"]  # no temp file left

    later = time.time() + ubridge_ports.MAX_AGE + 1
    monkeypatch.setattr(ubridge_ports, "time", SimpleNamespace(time=lambda: later))
    assert ubridge_ports.read(path) is None  # scanner stopped

    (tmp_path / "ubridge-ports.json").write_text("{not json")
    assert ubridge_ports.read(path) is None


def test_widgets_prefer_the_scanner_file(tmp_path, monkeypatch):
    path = str(tmp_path / "ubridge-ports.json")
    monkeypatch.setenv("UBRIDGE_PORTS_FILE", path)
    monkeypatch.setattr(ubridge_ports, "scan", lambda proc="/proc": [11111])
    manager = WidgetManager("gns3.test", 80, "admin", "secret")

    assert asyncio.run(manager._discover_ubridge_ports()) == [11111]  # no file: own /proc
    ubridge_ports.write(path, [35797])
    assert asyncio.run(manager._discover_ubridge_ports()) == [35797]


def test_scanner_once(tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, {10: [b"/usr/bin/ubridge", b"-H", b"0.0.0.0:35797"]})
    out = str(tmp_path / "ports.json")
    monkeypatch.setattr("sys.argv", ["ubridge_ports", "--proc", proc, "--out", out, "--once"])
    ubridge_ports.main()
    assert ubridge_ports.read(out) == [35797]


# --- /local/execute as runner, without the proxy's secrets ----------------------

needs_root = pytest.mark.skipif(os.geteuid() != 0, reason="switching users needs root (run in the image)")


def run(client, command, **extra):
    response = client.post("/local/execute", json={"command": command, **extra}, headers=key())
    assert response.status_code == 200
    return response.json()


@needs_root
def test_commands_run_as_runner(client, monkeypatch):
    monkeypatch.delenv("PROXY_EXEC_USER", raising=False)
    out = run(client, "id -un; id -u; echo $HOME; cat /proc/1/environ >/dev/null 2>&1 || echo no-environ")
    assert out["output"].split() == ["runner", "10001", "/home/runner", "no-environ"]


@needs_root
def test_commands_do_not_see_proxy_secrets(client, monkeypatch):
    monkeypatch.setenv("CONTROLLER_PASSWORD", "gns3-admin-password")
    monkeypatch.setenv("PROXY_API_KEY", KEY)
    monkeypatch.setenv("ANSIBLE_HOST_KEY_CHECKING", "False")
    out = run(client, "env")
    assert "gns3-admin-password" not in out["output"] and KEY not in out["output"]
    assert "ANSIBLE_HOST_KEY_CHECKING=False" in out["output"] and "USER=runner" in out["output"]


@needs_root
def test_exec_user_root_keeps_the_old_behaviour(client, monkeypatch):
    monkeypatch.setenv("PROXY_EXEC_USER", "root")
    assert run(client, "id -u")["output"] == "0"


@needs_root
def test_unknown_exec_user_is_reported(client, monkeypatch):
    monkeypatch.setenv("PROXY_EXEC_USER", "nobody-here")
    out = run(client, "id")
    assert out["success"] is False and "nobody-here" in out["error"]


def sleepers():
    """PIDs of `sleep 37` processes (the image has no ps)"""
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and (entry / "cmdline").read_bytes() == b"sleep\x0037\x00":
                found.append(entry.name)
        except OSError:
            pass
    return found


def test_timeout_kills_the_whole_command(client):
    start = time.time()
    out = run(client, "sleep 37 & sleep 37; echo never", timeout=1)
    assert out["success"] is False and "timed out" in out["error"]
    assert time.time() - start < 10
    time.sleep(0.5)
    assert sleepers() == []  # the background sleep went with the shell


def test_shell_false_splits_arguments(client):
    assert run(client, "echo 'a b' c", shell=False)["output"] == "a b c"


def test_proxy_answers_while_a_command_runs():
    """The command runs in a thread, so the event loop keeps serving other calls"""

    async def both():
        task = asyncio.create_task(main.local_execute(LocalExecuteRequest(command="sleep 2")))
        start = time.monotonic()
        await asyncio.sleep(0.2)
        lag = time.monotonic() - start
        await task
        return lag

    assert asyncio.run(both()) < 1


def test_process_running_without_pgrep(tmp_path):
    proc = fake_proc(
        tmp_path,
        {
            20: [b"/usr/sbin/in.tftpd", b"--foreground"],
            21: [b"nginx: master process /usr/sbin/nginx -g daemon off;"],
        },
    )
    assert main.process_running("in.tftpd", proc) and main.process_running("nginx", proc)
    assert not main.process_running("sshd", proc)


def test_widget_finds_vpcs_bridges(monkeypatch):
    manager = WidgetManager("gns3.test", 80, "admin", "secret")

    async def link(project_id, link_id):
        return {"nodes": [{"node_id": "pc1", "adapter_number": 0}, {"node_id": "pc2", "adapter_number": 0}]}

    async def ports():
        return [39219, 44673]

    async def bridges(port):
        return {39219: ["VPCS-pc1"], 44673: ["VPCS-pc2"]}[port]

    monkeypatch.setattr(manager, "_get_link", link)
    monkeypatch.setattr(manager, "_discover_ubridge_ports", ports)
    monkeypatch.setattr(manager, "_ubridge_list_bridges", bridges)
    assert asyncio.run(manager._discover_bridge("l1", "p1")) == (39219, "VPCS-pc1")
