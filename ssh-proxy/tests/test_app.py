"""The proxy app with access control and the TFTP folder check (GM-136)

Run inside the proxy image (see tests/README.md). No lifespan: no GNS3, no Docker.
"""

import base64

import pytest
from fastapi.testclient import TestClient
from server import main

from tests.test_auth import GOOD, PLAIN, make

KEY = "s3cret-key"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "access", make(api_key=KEY))
    monkeypatch.setattr(main, "TFTP_ROOT", tmp_path / "tftp")
    (tmp_path / "tftp").mkdir()
    (tmp_path / "outside.txt").write_text("not for you")
    return TestClient(main.app)


def key():
    return {"X-API-Key": KEY}


def test_health_is_public_and_shows_auth(client):
    body = client.get("/health").json()
    assert body["version"] == main.__version__
    assert body["auth"]["api_key"] is True and KEY not in str(body)


def test_local_execute_needs_login(client):
    response = client.post("/local/execute", json={"command": "echo hi"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "Bearer" in response.json()["detail"]


def test_local_execute_with_key_and_token(client):
    for headers in (key(), {"Authorization": f"Bearer {GOOD}"}):
        response = client.post("/local/execute", json={"command": "echo hi"}, headers=headers)
        assert response.status_code == 200 and response.json()["output"] == "hi"


def test_plain_gns3_user_gets_403(client):
    response = client.post("/local/execute", json={"command": "id"}, headers={"Authorization": f"Bearer {PLAIN}"})
    assert response.status_code == 403


def test_browser_page_redirects_to_login(client):
    response = client.get("/widgets", headers={"Accept": "text/html"}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/login?next=/widgets"


def test_login_sets_cookie_for_browser_paths_only(client):
    page = client.get("/login?next=/http-proxy/10.1.1.1:80/a?b=1&c=2")
    assert 'value="/http-proxy/10.1.1.1:80/a?b=1&amp;c=2"' in page.text

    response = client.post(
        "/login",
        data={"username": "admin", "password": "secret", "next": "/widgets"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == "/widgets"
    cookie = response.headers["set-cookie"]
    assert main.access.cookie_name in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie

    assert client.get("/widgets").status_code == 200  # TestClient keeps the cookie
    assert client.post("/local/execute", json={"command": "id"}).status_code == 401
    assert client.post("/tftp", json={"action": "list"}).status_code == 401

    client.get("/logout", follow_redirects=False)
    assert client.get("/widgets", headers={"Accept": "text/html"}, follow_redirects=False).status_code == 303


def test_wrong_login_shows_the_reason(client):
    response = client.post("/login", data={"username": "admin", "password": "nope", "next": "//evil.test"})
    assert response.status_code == 401 and "Wrong GNS3 user or password" in response.text
    assert 'value="/"' in response.text  # unsafe next replaced


def test_nginx_subrequest(client):
    def auth(uri, **kw):
        return client.get("/_auth", headers={"X-Original-URI": uri, **kw.get("headers", {})}).status_code

    assert auth("/http-proxy/10.1.1.1:80/") == 401
    assert auth("/http-proxy/10.1.1.1:80/", headers=key()) == 204
    assert auth("/health?x=1") == 204
    assert auth("/%68ealth") == 401  # encoded paths never count as public
    assert auth("/", headers={"Authorization": f"Bearer {PLAIN}"}) == 403


def test_cors_does_not_echo_origin_with_credentials(client):
    response = client.get("/version", headers={"Origin": "http://other.test:5000", "Cookie": "a=1"})
    assert response.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in response.headers


# ---- TFTP folder -------------------------------------------------------------------------


def tftp(client, **body):
    return client.post("/tftp", json=body, headers=key())


def test_tftp_round_trip(client):
    content = base64.b64encode(b"hostname R1\n").decode()
    assert tftp(client, action="upload", filename="r1.cfg", content=content).json()["success"]
    assert tftp(client, action="download", filename="r1.cfg").json()["content"] == content
    assert [f["filename"] for f in tftp(client, action="list").json()["files"]] == ["r1.cfg"]
    assert tftp(client, action="delete", filename="r1.cfg").json()["success"]


@pytest.mark.parametrize("name", ["../outside.txt", "/etc/passwd", "a/../../outside.txt", ".", "x\x00y"])
@pytest.mark.parametrize("action", ["download", "delete", "upload"])
def test_tftp_refuses_paths_outside_the_folder(client, tmp_path, name, action):
    body = {"action": action, "filename": name}
    if action == "upload":
        body["content"] = base64.b64encode(b"x").decode()
    response = tftp(client, **body)
    assert response.status_code == 400, response.text
    assert (tmp_path / "outside.txt").read_text() == "not for you"


def test_tftp_refuses_symlink_out_of_the_folder(client, tmp_path):
    (tmp_path / "tftp" / "link").symlink_to(tmp_path / "outside.txt")
    assert tftp(client, action="download", filename="link").status_code == 400


def test_whoami(client):
    assert client.get("/whoami", headers=key()).json()["user"] == "api-key"
    assert client.get("/whoami", headers={"Authorization": f"Bearer {GOOD}"}).json()["user"] == "admin"
    assert client.get("/whoami").status_code == 401
