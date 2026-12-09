"""A fake GNS3 controller on httpx.MockTransport (the tests import it; conftest makes a fixture)"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
from gns3v3 import AsyncGNS3Client

Route = Callable[[httpx.Request], httpx.Response]


class FakeGNS3:
    """Issues tokens, checks them, and answers routes registered per test

    routes: {(METHOD, "/v3/path"): handler or (status, body)}
    fallback: handler for requests no route names (stateful fakes such as FakePools)
    """

    def __init__(self, version: str = "3.0.6", password: str = "secret") -> None:
        self.version = version
        self.password = password
        self.logins = 0
        self.valid_tokens: set[str] = set()
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], Route | tuple[int, Any]] = {}
        self.fallback: Route | None = None

    def expire_tokens(self) -> None:
        self.valid_tokens.clear()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v3/access/users/authenticate":
            body = json.loads(request.content)
            if body.get("password") != self.password:
                return httpx.Response(401, json={"message": "Authentication was unsuccessful."})
            self.logins += 1
            token = f"token-{self.logins}"
            self.valid_tokens.add(token)
            return httpx.Response(200, json={"access_token": token, "token_type": "bearer"})
        if path == "/v3/version" and request.method == "GET":
            return httpx.Response(200, json={"version": self.version, "local": False})
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.valid_tokens:
            return httpx.Response(401, json={"message": "Could not validate credentials"})
        route = self.routes.get((request.method, path))
        if route is None and self.fallback is not None:
            return self.fallback(request)
        if route is None:
            return httpx.Response(404, json={"message": f"no route {request.method} {path}"})
        if callable(route):
            return route(request)
        status, body = route
        if body is None:
            return httpx.Response(status)
        return httpx.Response(status, json=body)

    def client(self, **kwargs: Any) -> AsyncGNS3Client:
        kwargs.setdefault("password", self.password)
        return AsyncGNS3Client(
            "gns3.test", 80, "admin", transport=httpx.MockTransport(self.handler), **kwargs
        )
