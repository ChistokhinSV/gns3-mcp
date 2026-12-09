"""Access control of the SSH proxy (GM-136): server/auth.py without the app

Run inside the proxy image (see tests/README.md); GNS3 is faked with httpx.MockTransport.
"""

import asyncio

import httpx
import pytest
from server import auth
from server.auth import AccessControl, is_header_only, safe_next

GOOD = "good-token"
PLAIN = "plain-user-token"
DISABLED = "disabled-user-token"


def fake_gns3(calls: list):
    """GNS3 controller: /users/me for three tokens, /users/authenticate for admin:secret"""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/v3/access/users/authenticate":
            body = request.read()
            if b'"secret"' in body and b'"admin"' in body:
                return httpx.Response(200, json={"access_token": GOOD, "token_type": "bearer"})
            return httpx.Response(401, json={"detail": "Authentication was unsuccessful."})
        if request.url.path == "/v3/access/users/me":
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            users = {
                GOOD: {"username": "admin", "is_active": True, "is_superadmin": True},
                PLAIN: {"username": "alice", "is_active": True, "is_superadmin": False},
                DISABLED: {"username": "bob", "is_active": False, "is_superadmin": True},
            }
            if token in users:
                return httpx.Response(200, json=users[token])
            return httpx.Response(401, json={"detail": "Could not validate credentials"})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def unreachable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    return httpx.MockTransport(handler)


def make(api_key="", superadmin=True, transport=None, calls=None):
    calls = [] if calls is None else calls
    return AccessControl(
        gns3_host="gns3.test",
        gns3_port=80,
        api_key=api_key,
        require_superadmin=superadmin,
        transport=transport or fake_gns3(calls),
    )


def check(ac, path, headers=None, cookies=None):
    return asyncio.run(ac.check(path, headers or {}, cookies or {}))


def bearer(token):
    return {"authorization": f"Bearer {token}"}


# ---- paths ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/health", "/version", "/login", "/logout", "/api/proxy-mode"])
def test_public_paths_need_nothing(path):
    assert check(make(), path).allowed


@pytest.mark.parametrize("path", ["/local/execute", "/ssh/configure", "/tftp", "/http-client", "/proxy/registry", "/", "/api/widgets", "/http-proxy/10.1.1.1:80/"])
def test_everything_else_needs_a_login(path):
    verdict = check(make(), path)
    assert verdict.status == 401
    assert "Bearer" in verdict.reason


def test_public_paths_match_exactly():
    assert check(make(), "/health/x").status == 401
    assert check(make(), "/%68ealth").status == 401


def test_header_only_paths():
    for path in ["/local/execute", "/ssh/send_command", "/tftp", "/http-client", "/proxy/registry", "/http-proxy"]:
        assert is_header_only(path), path
    for path in ["/", "/app.js", "/widgets", "/api/widgets", "/http-proxy/10.1.1.1:80/x"]:
        assert not is_header_only(path), path


# ---- GNS3 token --------------------------------------------------------------------------


def test_superadmin_token_is_let_in_and_cached():
    calls = []
    ac = make(calls=calls)
    first = check(ac, "/local/execute", bearer(GOOD))
    second = check(ac, "/ssh/configure", bearer(GOOD))
    assert first.allowed and second.allowed and first.user == "admin"
    assert calls == ["/v3/access/users/me"]  # second answer came from the cache


def test_plain_user_refused_unless_allowed():
    verdict = check(make(), "/local/execute", bearer(PLAIN))
    assert verdict.status == 403 and "superadmin" in verdict.reason
    assert check(make(superadmin=False), "/local/execute", bearer(PLAIN)).allowed


def test_disabled_user_refused():
    assert check(make(superadmin=False), "/tftp", bearer(DISABLED)).status == 403


def test_unknown_token_refused():
    verdict = check(make(), "/tftp", bearer("forged"))
    assert verdict.status == 401 and "rejected" in verdict.reason


def test_unreachable_gns3_is_503_with_hint():
    verdict = check(make(transport=unreachable()), "/tftp", bearer(GOOD))
    assert verdict.status == 503
    assert "PROXY_API_KEY" in verdict.reason and "gns3.test:80" in verdict.reason


def test_unreachable_answer_is_not_cached():
    ac = make(transport=unreachable())
    check(ac, "/tftp", bearer(GOOD))
    assert ac._tokens == {}


# ---- API key -----------------------------------------------------------------------------


def test_api_key():
    ac = make(api_key="s3cret-key")
    assert check(ac, "/local/execute", {"x-api-key": "s3cret-key"}).allowed
    assert check(ac, "/local/execute", {"x-api-key": "wrong"}).status == 401


def test_no_key_configured_accepts_no_key():
    verdict = check(make(api_key=""), "/local/execute", {"x-api-key": ""})
    assert verdict.status == 401
    verdict = check(make(api_key=""), "/local/execute", {"x-api-key": "anything"})
    assert verdict.status == 401 and "no PROXY_API_KEY" in verdict.reason


def test_wrong_key_does_not_hide_a_good_token():
    ac = make(api_key="s3cret-key")
    assert check(ac, "/tftp", {"x-api-key": "wrong", **bearer(GOOD)}).allowed


def test_key_works_when_gns3_is_unreachable():
    ac = make(api_key="s3cret-key", transport=unreachable())
    assert check(ac, "/tftp", {"x-api-key": "s3cret-key", **bearer(GOOD)}).allowed


def test_summary_never_shows_the_key():
    summary = make(api_key="s3cret-key").summary()
    assert summary["api_key"] is True and "s3cret" not in str(summary)


# ---- browser sessions --------------------------------------------------------------------


def test_session_opens_browser_paths_only():
    ac = make()
    session = ac.open_session("admin")
    cookies = {ac.cookie_name: session}
    for path in ["/", "/widgets", "/api/widgets", "/http-proxy/10.1.1.1:80/"]:
        assert check(ac, path, cookies=cookies).allowed, path
    for path in ["/local/execute", "/ssh/configure", "/tftp", "/http-client", "/proxy/registry"]:
        verdict = check(ac, path, cookies=cookies)
        assert verdict.status == 401 and "browser login does not open" in verdict.reason, path


def test_unknown_and_closed_sessions():
    ac = make()
    assert check(ac, "/", cookies={ac.cookie_name: "made-up"}).status == 401
    session = ac.open_session("admin")
    ac.close_session(session)
    assert check(ac, "/", cookies={ac.cookie_name: session}).status == 401


def test_expired_session(monkeypatch):
    ac = make()
    session = ac.open_session("admin")
    real = auth.time.monotonic
    monkeypatch.setattr(auth.time, "monotonic", lambda: real() + auth.SESSION_SECONDS + 1)
    assert check(ac, "/", cookies={ac.cookie_name: session}).status == 401


def test_cookie_name_is_per_proxy(monkeypatch):
    monkeypatch.setenv("PROXY_ID", "lab-proxy-7")
    assert make().cookie_name == "gns3proxy_labproxy7"


# ---- browser login -----------------------------------------------------------------------


def test_login_with_gns3_password():
    ac = make()
    assert asyncio.run(ac.login("admin", "secret")).user == "admin"
    assert asyncio.run(ac.login("admin", "wrong")).status == 401


def test_login_with_key():
    ac = make(api_key="s3cret-key")
    assert asyncio.run(ac.login("", "s3cret-key")).allowed
    assert asyncio.run(ac.login("", "nope")).status == 401
    assert asyncio.run(ac.login("", "")).status == 401


@pytest.mark.parametrize(
    "target, expected",
    [
        ("/widgets", "/widgets"),
        ("/http-proxy/10.1.1.1:80/a?b=1&c=2", "/http-proxy/10.1.1.1:80/a?b=1&c=2"),
        ("//evil.test/x", "/"),
        ("https://evil.test/", "/"),
        ("/\\evil.test", "/"),
        ("/ok\r\nSet-Cookie: x=1", "/"),
        ("", "/"),
    ],
)
def test_safe_next(target, expected):
    assert safe_next(target) == expected
